"""The supervisor's real client against a stand-in on loopback: what each failure means,
whether it can have cost money, and that a cancelled call closes its connection."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from anthropic import BetaFallbackState
from anthropic.lib.aws._auth import _get_session

from overseer import runner
from overseer.supervisor import ModelRefused, ModelUnreachable, Supervisor, SupervisorError

from test_review_wait import ASK, WORK
from test_supervisor import GOOD, REVIEW


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
                 "AWS_BEARER_TOKEN_BEDROCK", "ANTHROPIC_API_KEY", "AWS_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAMADEUPMADEUP0000")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "made-up-secret")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/dev/null")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/dev/null")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


def response(status, body: bytes) -> bytes:
    return (f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
            "retry-after-ms: 1\r\nConnection: close\r\n\r\n").encode() + body


def error(status) -> bytes:
    return response(status, json.dumps({"type": "error", "error": {"type": "x", "message": "made up"}}).encode())


def message(text, stop_reason="end_turn") -> bytes:
    return response(200, json.dumps({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "anthropic.claude-opus-5-5",
        "content": [{"type": "text", "text": text}], "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1}}).encode())


class Server:
    def __init__(self, answers):
        self.answers, self.requests, self.bodies = list(answers), 0, []
        self.closed = asyncio.Event()  # the client closed a connection that had no answer yet

    async def handle(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = next((int(line.split(b":")[1]) for line in head.lower().split(b"\r\n")
                           if line.startswith(b"content-length")), 0)
            body = await reader.readexactly(length)
            self.requests += 1
            self.bodies.append(json.loads(body))
            answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
            if callable(answer):
                answer = answer(self.bodies[-1])
            if answer == "drop":
                return
            if answer in ("hang", "trickle"):
                if answer == "trickle":
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 9999\r\n\r\n")
                gone = asyncio.create_task(reader.read())
                while not gone.done():
                    if answer == "trickle":
                        writer.write(b" ")
                    await asyncio.wait({gone}, timeout=0.01)
                self.closed.set()
                return
            writer.write(answer)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            self.closed.set()
        finally:
            writer.close()


@asynccontextmanager
async def stand_in(monkeypatch, *answers):
    server = Server(answers)
    listening = await asyncio.start_server(server.handle, "127.0.0.1", 0)
    port = listening.sockets[0].getsockname()[1]
    monkeypatch.setenv("ANTHROPIC_BEDROCK_MANTLE_BASE_URL", f"http://127.0.0.1:{port}/anthropic")
    try:
        yield server, Supervisor("us-east-1", "anthropic.claude-opus-5-5", "anthropic.claude-opus-4-8", "medium")
    finally:
        listening.close()


async def failure(sup):
    with pytest.raises(Exception) as caught:
        await asyncio.wait_for(sup.review(REVIEW, BetaFallbackState()), 30)
    return caught.value


@pytest.mark.asyncio
async def test_an_answer_is_read(monkeypatch):
    async with stand_in(monkeypatch, message(GOOD)) as (server, sup):
        d, usage = await sup.review(REVIEW, BetaFallbackState())
        await sup.probe()
    assert d.action == "steer" and usage["input_tokens"] == 1 and server.requests == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, kind, free", [
    (error(408), ModelUnreachable, True), (error(409), ModelUnreachable, True),
    (error(429), ModelUnreachable, True), (error(500), ModelUnreachable, True),
    (error(529), ModelUnreachable, True), ("drop", ModelUnreachable, False),
    (error(400), ModelRefused, True), (error(401), ModelRefused, True),
    (error(403), ModelRefused, True), (error(404), ModelRefused, True),
], ids=["408", "409", "429", "500", "529", "dropped", "400", "401", "403", "404"])
async def test_what_a_failure_means(monkeypatch, answer, kind, free):
    async with stand_in(monkeypatch, answer) as (_, sup):
        e = await failure(sup)
    assert type(e) is kind and e.free is free


@pytest.mark.asyncio
async def test_no_connection_is_free(monkeypatch):
    async with stand_in(monkeypatch, "drop") as (_, sup):
        pass  # nothing listens on its port any more
    e = await failure(sup)
    assert type(e) is ModelUnreachable and e.free and "ConnectError" in str(e)


@pytest.mark.asyncio
async def test_missing_credentials_are_a_refusal(monkeypatch):
    monkeypatch.delenv("AWS_ACCESS_KEY_ID")
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY")
    _get_session.cache_clear()  # the SDK keeps a session, with the credentials it found
    async with stand_in(monkeypatch, message(GOOD)) as (server, sup):
        e = await failure(sup)
    assert type(e) is ModelRefused and e.free and server.requests == 0


@pytest.mark.asyncio
async def test_the_probe_asks_as_a_review_does(monkeypatch):
    async with stand_in(monkeypatch, message(GOOD)) as (server, sup):
        await sup.review(REVIEW, BetaFallbackState())
        await sup.probe()
    review, probe = server.bodies
    own = ("messages", "max_tokens")  # all that may differ
    assert {k: v for k, v in probe.items() if k not in own} == {k: v for k, v in review.items() if k not in own}
    assert {"model", "system", "output_config"} <= probe.keys() and probe["max_tokens"] <= 16
    assert len(json.dumps(probe["messages"])) < 100


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [message("{\"act", "max_tokens"), message("ok"), message("")],
                         ids=["cut-off", "no-decision", "empty"])
async def test_the_probe_does_not_judge_the_answer(monkeypatch, answer):
    async with stand_in(monkeypatch, answer) as (_, sup):
        await sup.probe()


@pytest.mark.asyncio
@pytest.mark.parametrize("option", ["output_config", "system"])
async def test_a_model_that_refuses_reviews_keeps_the_queue_waiting(monkeypatch, harness, option):
    """Refused is what a review is asked with, not every request."""
    refusing = [True]
    done = json.dumps({**json.loads(GOOD), "action": "done"})

    def answer(body):
        return error(400) if refusing[0] and option in body else message(done)

    ov, oh, _, clock = harness(None, scripts=[[WORK, ASK], [WORK, ASK]])

    async def sleep(seconds):  # the requests are real: give each the time to arrive
        clock.t += seconds
        await asyncio.sleep(0.005)

    ov.sleep = sleep
    monkeypatch.setattr(runner, "REVIEW_TIMEOUT", 10**9)
    async with stand_in(monkeypatch, answer) as (server, sup):
        ov.supervisor = sup
        first, second = ov.submit("First task, made up."), ov.submit("Second task, made up.")
        await asyncio.wait_for(ov.runs[first].handle, 30)
        assert ov.store.task(first)["status"] == "failed"
        asked = server.requests

        async def two_probes():
            while server.requests < asked + 2:
                await asyncio.sleep(0.01)

        await asyncio.wait_for(two_probes(), 30)
        assert ov.store.task(second)["status"] == "queued" and len(oh.created) == 1
        refusing[0] = False
        await asyncio.wait_for(ov.runs[second].handle, 30)
    assert ov.store.task(second)["status"] == "done" and len(oh.created) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [("drop", error(429)), (message("", "refusal"), error(429))],
                         ids=["dropped-then-429", "declined-then-429"])
async def test_an_earlier_request_that_may_have_cost_something_counts(monkeypatch, answers):
    async with stand_in(monkeypatch, *answers) as (server, sup):
        e = await failure(sup)
    assert type(e) is ModelUnreachable and not e.free and server.requests > 1


@pytest.mark.asyncio
async def test_an_unusable_answer_counts(monkeypatch):
    async with stand_in(monkeypatch, message("I think it is fine.")) as (_, sup):
        e = await failure(sup)
    assert type(e) is SupervisorError and not e.free


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["hang", "trickle"])
async def test_a_cancelled_call_closes_its_connection(monkeypatch, answer):
    async with stand_in(monkeypatch, answer) as (server, sup):
        call = asyncio.create_task(sup.review(REVIEW, BetaFallbackState()))
        while not server.requests:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert not call.done() and not server.closed.is_set()
        call.cancel()
        await asyncio.wait_for(server.closed.wait(), 5)
        assert call.cancelled() and server.requests == 1
