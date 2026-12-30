"""POST /api/assistant/chat stops when its caller has gone: no further model call, no
tool call, and nothing left waiting for a confirmation. (GET /api/traces does the same
with api/caller_left.py: test_traces_api.py.)

The app gets the ASGI messages uvicorn would send; that a proxy passes the closed
connection on is not proven here."""

import asyncio
import json
import logging

import pytest

from test_loadout_assistant import PAIR_B, _call

HANG = 30


def _leave(lm, monkeypatch, steps, leave_at, body=None):
    """Chat with a model that answers with `steps`; the caller leaves while the model
    works on answer number `leave_at` (from 1; 0: never). (messages sent to the caller,
    the number of model calls, the calls that were cancelled)."""
    a = lm.main.assistant_api
    calls, cancelled, sent = [], [], []

    async def run():
        waiting, disconnect = asyncio.Event(), asyncio.Event()

        async def complete(cfg, messages, tools):
            calls.append(len(calls) + 1)
            step = steps[len(calls) - 1]
            if calls[-1] == leave_at:
                waiting.set()
                try:
                    await asyncio.sleep(0.5)
                except asyncio.CancelledError:
                    cancelled.append(calls[-1])
                    raise
            if isinstance(step, str):
                return {"role": "assistant", "content": step}
            return {"role": "assistant", "content": "", "tool_calls": step}
        monkeypatch.setattr(a, "_complete", complete)

        data = json.dumps(body or {"messages": [{"role": "user", "content": "hi"}]}).encode()
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                 "method": "POST", "scheme": "http", "path": "/api/assistant/chat",
                 "raw_path": b"/api/assistant/chat", "query_string": b"",
                 "headers": [(b"host", b"t"), (b"content-type", b"application/json"),
                             (b"content-length", str(len(data)).encode())],
                 "client": ("c", 1), "server": ("t", 80)}
        parts = [{"type": "http.request", "body": data, "more_body": False}]

        async def receive():
            if parts:
                return parts.pop()
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        task = asyncio.ensure_future(lm.client.app(scope, receive, send))
        if leave_at:
            await asyncio.wait_for(waiting.wait(), HANG)
            disconnect.set()
        await asyncio.wait_for(task, HANG)

    asyncio.run(run())
    return sent, len(calls), cancelled


@pytest.fixture
def outside(lm):
    """A model that no loadout serves, so that switches may be proposed."""
    r = lm.client.put("/api/assistant/config",
                      json={"base_url": "https://api.example.com/v1", "model": "m"})
    assert r.status_code == 200, r.text
    return lm


def _create(name):
    return [_call("create_loadout", {**PAIR_B, "name": name})]


def test_nothing_more_happens_once_the_caller_has_gone(outside, monkeypatch, caplog):
    lm = outside
    with caplog.at_level(logging.INFO, logger="api.assistant"):
        _, count, cancelled = _leave(
            lm, monkeypatch, [_create("before"), _create("after"), "done"], leave_at=2)
    assert (count, cancelled) == (2, [2])       # and the model's connection is closed
    names = lm.client.get("/loadouts").text
    assert '"before"' in names and '"after"' not in names
    assert 'turn stopped; already done: created loadout "before"' in caplog.text


def test_what_it_proposed_is_withdrawn(outside, monkeypatch, caplog):
    lm = outside
    other = lm.main.assistant_api.create_proposal("stop", None, "from another tab")
    with caplog.at_level(logging.INFO, logger="api.assistant"):
        _leave(lm, monkeypatch, [[_call("activate_loadout", {"name": "image-studio"})], "press Confirm"],
               leave_at=2)
    assert list(lm.main.assistant_api._proposals) == [other["id"]]
    assert "already done: nothing" in caplog.text


def test_leaving_while_the_model_list_is_read_is_logged_too(outside, monkeypatch, caplog):
    a = outside.main.assistant_api

    async def run():
        asked = asyncio.Event()

        async def list_models(cfg):
            asked.set()
            await asyncio.sleep(HANG)
        monkeypatch.setattr(a, "list_models", list_models)
        turn = asyncio.ensure_future(a.chat(
            [{"role": "user", "content": "hi"}],
            {**a.default_config(), "base_url": "https://api.example.com/v1", "model": ""},
            None, {}, 4, 24))
        await asyncio.wait({asked_task := asyncio.ensure_future(asked.wait()), turn}, timeout=HANG,
                           return_when=asyncio.FIRST_COMPLETED)
        asked_task.cancel()
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
    with caplog.at_level(logging.INFO, logger="api.assistant"):
        asyncio.run(run())
    assert "turn stopped; already done: nothing" in caplog.text


def test_a_fault_of_the_watcher_does_not_stop_the_work(caplog):
    from api.caller_left import unless_gone

    class Request:
        url = type("Url", (), {"path": "/x"})

        async def receive(self):
            raise RuntimeError("no more messages")

    async def work():
        await asyncio.sleep(0.05)
        return {"ok": True}

    assert asyncio.run(unless_gone(Request(), work())) == {"ok": True}
    assert "/x: cannot watch for a disconnect: RuntimeError" in caplog.text


def test_a_caller_that_waits_gets_the_whole_turn(outside, monkeypatch):
    lm = outside
    sent, count, _ = _leave(
        lm, monkeypatch, [_create("before"), [_call("activate_loadout", {"name": "image-studio"})], "done"],
        leave_at=0)
    body = json.loads(b"".join(m.get("body", b"") for m in sent))
    assert (sent[0]["status"], count, body["reply"]) == (200, 3, "done")
    assert [a["tool"] for a in body["actions"]] == ["create_loadout", "activate_loadout"]
    assert list(lm.main.assistant_api._proposals) == [body["proposals"][0]["id"]]
