"""
voice.py, mcp.py and traces.py no longer put raw exception or upstream text in
responses (issue #317, follows #303 / #310). The real error goes to the log.

Fixtures come from other test modules; nothing from ``api`` is imported at
module level.
"""

import asyncio
import json
import logging

import httpx
import pytest

from test_voice_api import upstream, WAV  # noqa: F401
from test_mcp_api import mcp, env_file, TOKEN  # noqa: F401
from test_traces_api import lf  # noqa: F401

SECRET = "internal-host-9f3a:9000"


def _refused(request):
    raise httpx.ConnectError(f"refused at http://{SECRET}", request=request)


WHISPER = "http://whisper.test"
PIPER = "http://piper.test"
UPLOAD = {"file": ("clip.wav", WAV, "audio/wav")}

CALLS = [
    ("post", "/api/voice/transcribe", {"files": UPLOAD}, "POST", f"{WHISPER}/v1/audio/transcriptions", "Whisper"),
    ("post", "/api/voice/synthesize", {"json": {"text": "hi"}}, "POST", f"{PIPER}/v1/audio/speech", "Piper"),
    ("get", "/api/voice/voices", {}, "GET", f"{PIPER}/v1/audio/voices", "Piper"),
    ("get", "/api/voice/models", {}, "GET", f"{WHISPER}/api/ps", "Whisper"),
]


@pytest.mark.parametrize("verb, path, kw, method, url, name", CALLS)
def test_voice_unreachable_is_fixed_and_logged(api, upstream, caplog, verb, path, kw, method, url, name):
    upstream.routes[(method, url)] = _refused
    with caplog.at_level(logging.ERROR, logger="api.voice"):
        r = getattr(api.client, verb)(path, **kw)
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == f"{name} unreachable"
    assert SECRET not in r.text
    assert SECRET in caplog.text


@pytest.mark.parametrize("verb, path, kw, method, url, name", CALLS)
def test_voice_upstream_body_is_logged_not_returned(api, upstream, caplog, verb, path, kw, method, url, name):
    upstream.routes[(method, url)] = httpx.Response(500, text=f"boom at {SECRET}")
    with caplog.at_level(logging.ERROR, logger="api.voice"):
        r = getattr(api.client, verb)(path, **kw)
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == f"{name} returned HTTP 500"
    assert SECRET not in r.text
    assert SECRET in caplog.text


def test_voice_status_error_is_fixed_and_logged(api, upstream, caplog):
    upstream.routes[("GET", f"{WHISPER}/health")] = httpx.Response(200, text="OK")
    upstream.routes[("GET", f"{PIPER}/health")] = _refused
    with caplog.at_level(logging.ERROR, logger="api.voice"):
        r = api.client.get("/api/voice/status")
    assert r.status_code == 503
    assert r.json()["detail"]["piper"] == "error: unreachable"
    assert SECRET not in r.text
    assert SECRET in caplog.text


def _probe(upstream, coro_fn):
    async def run():
        async with httpx.AsyncClient() as client:
            return await coro_fn(client)
    return asyncio.run(run())


def test_whisper_probe_messages_are_fixed_and_logged(api, upstream, caplog):
    v = upstream.voice
    upstream.routes[("GET", f"{WHISPER}/api/ps")] = _refused
    upstream.routes[("POST", f"{WHISPER}/v1/audio/transcriptions")] = _refused
    with caplog.at_level(logging.ERROR, logger="api.voice"):
        _, verdict = _probe(upstream, v._models_loaded)
        assert verdict == (False, "whisper unreachable")
        assert _probe(upstream, v._transcribe_probe) == (False, "transcription probe failed")
        upstream.routes[("GET", f"{WHISPER}/api/ps")] = httpx.Response(500, text=SECRET)
        upstream.routes[("POST", f"{WHISPER}/v1/audio/transcriptions")] = httpx.Response(500, text=SECRET)
        _, verdict = _probe(upstream, v._models_loaded)
        assert verdict == (False, "whisper /api/ps failed: HTTP 500")
        assert _probe(upstream, v._transcribe_probe) == (False, "transcription probe failed: HTTP 500")
    assert SECRET in caplog.text


def test_whisper_probe_bug_and_recorded_fault_are_fixed(api, upstream, monkeypatch, caplog):
    v = upstream.voice

    async def bug():
        raise RuntimeError(f"bug at {SECRET}")
    monkeypatch.setattr(v, "_check", bug)
    with caplog.at_level(logging.ERROR, logger="api.voice"):
        assert asyncio.run(v._run_check()) == (None, "whisper probe error")
        monkeypatch.setitem(v._transcription, "result", None)
        v.record_transcription(False, f"CUDA out of memory on {SECRET}")
        ok, detail = v._transcription["result"]
    assert ok is False and SECRET not in detail
    assert caplog.text.count(SECRET) >= 2


def test_mcp_probe_errors_are_fixed_and_logged(lm, mcp, caplog, monkeypatch):
    from api import mcp as mod

    async def bug(self):
        raise RuntimeError(f"bug at http://{SECRET}")
    monkeypatch.setattr(mod.MCPSession, "initialize", bug)
    with caplog.at_level(logging.ERROR, logger="api.mcp"):
        r = lm.client.post("/api/mcp/mcp-fetch/test")
        assert r.status_code == 503
        assert SECRET not in r.text
        r = lm.client.get("/api/mcp/servers/fetch/tools")
        assert SECRET not in r.text
        body = lm.client.get("/api/mcp/servers").json()
    assert all(SECRET not in (s["error"] or "") for s in body["servers"])
    assert SECRET in caplog.text

    async def bad_json(self):
        json.loads(f"{{{SECRET}")
    monkeypatch.setattr(mod.MCPSession, "initialize", bad_json)
    r = lm.client.post("/api/mcp/mcp-fetch/test")
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == "The MCP server sent an unreadable response"


def test_mcp_jsonrpc_error_message_is_logged_not_returned(lm, mcp, caplog, monkeypatch):
    from api import mcp as mod

    async def rpc_error(self):
        mod._parse_response(httpx.Response(200, json={
            "jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": f"died at {SECRET}"}}), 1)
    monkeypatch.setattr(mod.MCPSession, "initialize", rpc_error)
    with caplog.at_level(logging.WARNING, logger="api.mcp"):
        r = lm.client.post("/api/mcp/mcp-fetch/test")
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == "JSON-RPC error -32000"
    assert SECRET in caplog.text


def test_traces_unreachable_reason_has_no_url_or_exception(api, lf, caplog):
    def boom(request):
        raise httpx.ConnectError(f"refused at {SECRET}")
    lf.state["handler"] = boom
    with caplog.at_level(logging.ERROR, logger="api.traces"):
        r = api.client.get("/api/traces")
    assert r.status_code == 503
    reason = r.json()["detail"]["message"]
    assert "unreachable" in reason
    assert "langfuse.test" not in reason and SECRET not in reason
    assert "http://langfuse.test:3000" in caplog.text and SECRET in caplog.text
