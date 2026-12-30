"""The assistant's time limits: one whole answer of a model server, however slowly it
arrives (httpx's own timeout starts again with every byte), and one whole turn."""

import asyncio
import logging
import time

import pytest

from test_loadout_assistant import PAIR_B, _call

SOON = 10       # far above the limits set here, far below a trickled answer


def _trickling(ask):
    """Run ``ask(base_url)`` against a server that sends its answer one byte at a time and
    never gets to the end. (what it raised, the seconds it took, whether the server saw
    the connection close)."""
    async def run():
        closed = asyncio.Event()

        async def serve(reader, writer):
            try:
                await reader.readuntil(b"\r\n\r\n")
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                             b"content-length: 100000\r\n\r\n")
                while True:
                    writer.write(b" ")
                    await writer.drain()
                    await asyncio.sleep(0.05)
            except (ConnectionError, asyncio.IncompleteReadError):
                closed.set()
            finally:
                writer.close()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        started = time.monotonic()
        try:
            with pytest.raises(Exception) as caught:
                await asyncio.wait_for(ask(f"http://127.0.0.1:{port}/v1"), SOON)
            took = time.monotonic() - started
            await asyncio.wait_for(closed.wait(), SOON)
        finally:
            server.close()
        return caught.value, took
    return asyncio.run(run())


MESSAGES = [{"role": "user", "content": "hi"}]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_trickled_answer_is_given_up_on(lm, provider):
    a = lm.main.assistant_api
    error, took = _trickling(lambda url: a._complete(
        {**a.default_config(provider), "base_url": url, "model": "m", "timeout_s": 0.5},
        MESSAGES, []))
    assert isinstance(error, a.AssistantUnavailable), repr(error)
    assert "127.0.0.1" in str(error) and "did not finish its answer within 0.5 s" in str(error)
    assert took >= 0.4


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_so_is_a_trickled_model_list(lm, provider):
    a = lm.main.assistant_api
    error, _ = _trickling(lambda url: a.list_models(
        {**a.default_config(provider), "base_url": url}, timeout=0.5))
    assert isinstance(error, a.AssistantUnavailable), repr(error)
    assert "did not finish its answer within 0.5 s" in str(error)


@pytest.mark.parametrize("timeout_s, limit", [(5, 60), (20, 60), (120, 360), (300, 900), (600, 900)])
def test_a_turn_has_three_times_the_limit_of_one_answer(lm, timeout_s, limit):
    assert lm.main.assistant_api._turn_limit({"timeout_s": timeout_s}) == limit


@pytest.fixture
def slow_model(lm, monkeypatch):
    """Answers each step after 0.35 s, by creating one more loadout, in a turn of 1 s."""
    a = lm.main.assistant_api
    r = lm.client.put("/api/assistant/config",
                      json={"base_url": "https://api.example.com/v1", "model": "m"})
    assert r.status_code == 200, r.text
    calls = []

    async def complete(cfg, messages, tools):
        calls.append(len(calls))
        await asyncio.sleep(0.35)
        return {"role": "assistant", "content": "", "tool_calls": [
            _call("create_loadout", {**PAIR_B, "name": f"step-{calls[-1]}"})]}
    monkeypatch.setattr(a, "_complete", complete)
    monkeypatch.setattr(a, "_turn_limit", lambda cfg: 1)
    return calls


def test_a_turn_ends_after_its_limit_and_says_what_was_done(lm, slow_model, caplog):
    with caplog.at_level(logging.INFO, logger="api.assistant"):
        r = lm.client.post("/api/assistant/chat", json={"messages": MESSAGES})
    assert r.status_code == 502, r.text
    said = r.json()["detail"]["message"]
    assert "the model did not finish within 1 s, the limit for one message" in said
    assert 'Already done before that: created loadout "step-0"' in said
    assert len(slow_model) <= 3
    assert "the caller left" not in caplog.text


def test_a_tool_is_not_cut_off_by_the_limit(lm, slow_model, monkeypatch):
    a = lm.main.assistant_api
    run_tool, finished = a._run_tool, []

    async def slow_tool(*args):
        await asyncio.sleep(1.1)
        result = await run_tool(*args)
        finished.append(args[0])
        return result
    monkeypatch.setattr(a, "_run_tool", slow_tool)
    r = lm.client.post("/api/assistant/chat", json={"messages": MESSAGES})
    assert r.status_code == 502, r.text
    assert finished == ["create_loadout"]
    assert 'created loadout "step-0"' in r.json()["detail"]["message"]
    assert len(slow_model) == 1         # its time was over: the model was not asked again
