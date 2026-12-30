"""
The stable LLM address (#290, api/llm_proxy.py): http://loadout-manager:8801/v1,
model `kovati-chat`, forwards to the active loadout's vLLM server.

vLLM is an httpx.MockTransport here; the loadout manager is a stand-in with
`state` and `load_profiles()`. tests/test_compose_llm_endpoint_290.py checks the
compose wiring.
"""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

# Imported through the session's main_module, never at collection time: importing
# `api` before conftest stubs pynvml/docker binds the real ones for every later test.
llm_proxy = None


@pytest.fixture(autouse=True)
def _llm_proxy_module(main_module):
    global llm_proxy
    llm_proxy = main_module.llm_proxy
    return llm_proxy

PROFILES = {
    "inference-4gpu": {"services": ["vllm-4gpu", "vllm-embed", "whisper"]},
    "inference-huihui-4gpu": {"services": ["vllm-huihui", "vllm-embed"]},
    "inference-huihui-fp8-dual": {"services": ["vllm-huihui-coder-fp8", "vllm-huihui-fp8", "vllm-embed"]},
    "training-lora-text": {"services": ["axolotl"]},
}
SERVED = {
    "vllm-4gpu": ["qwen3.8-27b"],
    "vllm-embed": ["nomic-embed-text"],
    "vllm-huihui": ["huihui-qwen3.8-27b-abliterated"],
    "vllm-huihui-coder-fp8": ["huihui-qwen3.8-27b-coder390-abliterated"],
    "vllm-huihui-fp8": ["huihui-qwen3.8-27b-abliterated"],
}


class FakeVllm:
    """Every vLLM container, by host name. Records what reached it."""

    def __init__(self):
        self.calls = []
        self.down = set()           # hosts that refuse connections
        self.chunks = None          # SSE chunks for the next completion
        self.raise_on_send = None   # exception for completion requests
        self.break_stream = None    # exception raised after the streamed chunks

    def __call__(self, request: httpx.Request):
        host = request.url.host
        if host in self.down:
            raise httpx.ConnectError("connection refused", request=request)
        self.calls.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [
                {"id": n, "object": "model", "owned_by": "vllm", "root": f"/models/{n}",
                 "max_model_len": 262144} for n in SERVED[host]]})
        if self.raise_on_send:
            raise self.raise_on_send
        body = json.loads(request.content or b"{}")
        if body.get("stream"):
            chunks = self.chunks or [b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n',
                                     b'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n',
                                     b"data: [DONE]\n\n"]

            brk = self.break_stream

            async def gen():
                for c in chunks:
                    yield c
                if brk is not None:
                    raise brk

            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=gen())
        # streamed like a real network response (a json= body is already read)
        answer = json.dumps({"id": "x", "model": body.get("model"), "served_by": host,
                             "auth": request.headers.get("authorization")}).encode()

        async def one():
            yield answer

        return httpx.Response(200, headers={"content-type": "application/json"}, content=one())


@pytest.fixture
def proxy(_llm_proxy_module, monkeypatch):
    vllm = FakeVllm()
    host = SimpleNamespace(
        state={"active_profile": "inference-4gpu", "switching": False, "last_switched": "t1",
               "running_services": ["vllm-4gpu", "vllm-embed", "whisper"]},
        load_profiles=lambda: PROFILES)
    monkeypatch.setattr(llm_proxy, "_host", host)
    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(vllm))
    llm_proxy._models_cache.clear()
    for var in ("LLM_PROXY_API_KEY", "LLM_PROXY_LAN_API_KEY", "LLM_PROXY_MAX_BODY_BYTES", "LLM_PROXY_READ_TIMEOUT",
                "LLM_PROXY_CONNECT_TIMEOUT", "LLM_PROXY_PORT"):
        monkeypatch.delenv(var, raising=False)
    client = TestClient(llm_proxy.app)
    yield SimpleNamespace(client=client, vllm=vllm, host=host)
    llm_proxy._models_cache.clear()


def _switch_to(p, profile, running):
    p.host.state.update(active_profile=profile, running_services=running,
                        last_switched=f"after-{profile}")


def _chat(p, model="kovati-chat", **extra):
    return p.client.post("/v1/chat/completions",
                         json={"model": model, "messages": [{"role": "user", "content": "hi"}], **extra})


def _assert_openai_error(r, status, code):
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert err["code"] == code
    assert set(err) == {"message", "type", "param", "code"} and err["message"]


# ── routing ──────────────────────────────────────────────────────────────────

def test_the_alias_goes_to_the_active_loadouts_chat_model_under_its_real_name(proxy):
    r = _chat(proxy)
    assert r.status_code == 200
    assert r.json()["served_by"] == "vllm-4gpu"
    assert r.json()["model"] == "qwen3.8-27b"          # rewritten for vLLM
    assert r.headers["x-kovati-upstream"] == "vllm-4gpu"


def test_a_loadout_switch_needs_no_reconfiguration(proxy):
    assert _chat(proxy).json()["served_by"] == "vllm-4gpu"
    _switch_to(proxy, "inference-huihui-4gpu", ["vllm-huihui", "vllm-embed"])
    r = _chat(proxy)
    assert r.json()["served_by"] == "vllm-huihui"
    assert r.json()["model"] == "huihui-qwen3.8-27b-abliterated"


def test_the_alias_picks_the_first_chat_server_of_a_two_model_loadout(proxy):
    _switch_to(proxy, "inference-huihui-fp8-dual",
               ["vllm-embed", "vllm-huihui-fp8", "vllm-huihui-coder-fp8"])   # running order differs
    assert _chat(proxy).json()["served_by"] == "vllm-huihui-coder-fp8"
    # the other one by its real name
    r = _chat(proxy, model="huihui-qwen3.8-27b-abliterated")
    assert r.json()["served_by"] == "vllm-huihui-fp8"


def test_a_real_model_name_is_routed_unchanged_including_the_embedder(proxy):
    r = _chat(proxy, model="qwen3.8-27b")
    assert r.json()["model"] == "qwen3.8-27b" and r.json()["served_by"] == "vllm-4gpu"
    r = proxy.client.post("/v1/embeddings", json={"model": "nomic-embed-text", "input": "x"})
    assert r.json()["served_by"] == "vllm-embed"


def test_a_model_the_loadout_does_not_serve_is_a_404_naming_what_is_served(proxy):
    r = _chat(proxy, model="qwen3.8-27b-old")
    _assert_openai_error(r, 404, "model_not_found")
    assert "kovati-chat" in r.json()["error"]["message"]
    assert "qwen3.8-27b" in r.json()["error"]["message"]


def test_the_client_credentials_are_not_sent_to_vllm(proxy):
    r = proxy.client.post("/v1/chat/completions", json={"model": "kovati-chat", "messages": []},
                          headers={"Authorization": "Bearer local-llm", "Cookie": "a=b"})
    assert r.json()["auth"] is None
    sent = [c for c in proxy.vllm.calls if c.url.path == "/v1/chat/completions"][-1]
    assert "cookie" not in sent.headers


def test_only_the_v1_paths_are_served(proxy):
    assert proxy.client.get("/health").status_code == 404
    assert proxy.client.post("/start_profile").status_code == 404
    assert proxy.client.delete("/v1/chat/completions").status_code == 405


def test_the_main_api_has_no_v1_route(lm):
    """8800 is published on the LAN; the endpoint must only exist on 8801."""
    paths = {getattr(r, "path", "") for r in lm.main.app.routes}
    assert not any(p.startswith("/v1") for p in paths)
    assert lm.main.llm_proxy._host is lm.main


# ── /v1/models ───────────────────────────────────────────────────────────────

def test_models_lists_the_alias_first_with_its_real_name_then_every_served_model(proxy):
    r = proxy.client.get("/v1/models")
    assert r.status_code == 200
    data = r.json()["data"]
    assert [m["id"] for m in data] == ["kovati-chat", "qwen3.8-27b", "nomic-embed-text"]
    alias = data[0]
    assert alias["root"] == "qwen3.8-27b" and alias["owned_by"] == "kovati"
    assert alias["max_model_len"] == 262144 and alias["object"] == "model"


def test_models_follows_the_switch(proxy):
    proxy.client.get("/v1/models")
    _switch_to(proxy, "inference-huihui-4gpu", ["vllm-huihui", "vllm-embed"])
    data = proxy.client.get("/v1/models").json()["data"]
    assert data[0]["root"] == "huihui-qwen3.8-27b-abliterated"
    assert "qwen3.8-27b" not in [m["id"] for m in data]


def test_one_model_by_id(proxy):
    assert proxy.client.get("/v1/models/kovati-chat").json()["root"] == "qwen3.8-27b"
    _assert_openai_error(proxy.client.get("/v1/models/nope"), 404, "model_not_found")


# ── 503 while switching / nothing active ─────────────────────────────────────

@pytest.mark.parametrize("path", ["/v1/models", "/v1/chat/completions"])
def test_503_while_a_switch_runs(proxy, path):
    proxy.host.state["switching"] = True
    r = proxy.client.get(path) if path == "/v1/models" else _chat(proxy)
    _assert_openai_error(r, 503, "loadout_switching")
    assert r.headers["retry-after"] == "30"
    assert proxy.vllm.calls == []           # nothing forwarded


@pytest.mark.parametrize("profile,running", [
    (None, []),                                         # idle
    ("inference-4gpu", []),                             # stopped
    ("training-lora-text", ["axolotl"]),               # no LLM in the loadout
    ("inference-4gpu", ["vllm-embed", "whisper"]),     # chat server not running
])
def test_503_when_no_chat_model_is_active(proxy, profile, running):
    proxy.host.state.update(active_profile=profile, running_services=running)
    _assert_openai_error(_chat(proxy), 503, "no_active_model")
    _assert_openai_error(proxy.client.get("/v1/models"), 503, "no_active_model")
    assert proxy.vllm.calls == []


def test_503_while_vllm_is_still_loading_the_model(proxy):
    proxy.vllm.down.add("vllm-4gpu")
    _assert_openai_error(_chat(proxy), 503, "model_not_ready")
    _assert_openai_error(proxy.client.get("/v1/models"), 503, "model_not_ready")
    _assert_openai_error(_chat(proxy, model="no-such"), 503, "model_not_ready")


def _503s(proxy):
    """{kind: the 503 answer} for every 503 the proxy itself gives on a chat request."""
    out = {}

    def ask(kind, model="kovati-chat"):
        llm_proxy._models_cache.clear()
        r = _chat(proxy, model=model)
        assert r.status_code == 503, (kind, r.text)
        out[kind] = r

    state = dict(proxy.host.state)
    proxy.host.state["switching"] = True
    ask("switching")
    proxy.host.state.update(state, active_profile=None, running_services=[])
    ask("no loadout")
    proxy.host.state.update(state, active_profile="training-lora-text", running_services=["axolotl"])
    ask("no chat model")
    proxy.host.state.update(state)
    proxy.vllm.down.add("vllm-4gpu")
    ask("primary loading")
    proxy.vllm.down = {"vllm-embed"}
    ask("named model, a server loading", model="no-such")
    proxy.vllm.down = set()
    proxy.vllm.raise_on_send = httpx.ConnectError("refused")
    ask("server not listening")
    return out


def test_only_the_503s_that_waiting_ends_have_retry_after(proxy):
    """openai-python and the tools on it honour Retry-After (up to 60 s) on each of
    their retries: a 503 that needs a person must not have it, or the caller waits
    a minute for an error it could have had at once (llm-proxy-run L2)."""
    seen = {kind: (r.json()["error"]["code"], r.headers.get("retry-after"),
                   r.headers.get("x-should-retry"))
            for kind, r in _503s(proxy).items()}
    assert seen == {
        "switching": ("loadout_switching", "30", None),
        "no loadout": ("no_active_model", None, "false"),
        "no chat model": ("no_active_model", None, "false"),
        "primary loading": ("model_not_ready", "30", None),
        "named model, a server loading": ("model_not_ready", "30", None),
        "server not listening": ("model_not_ready", "30", None),
    }


@pytest.mark.parametrize("path", ["/v1/models", "/v1/models/kovati-chat"])
def test_no_retry_after_for_the_model_list_without_a_loadout(proxy, path):
    proxy.host.state.update(active_profile=None, running_services=[])
    r = proxy.client.get(path)
    _assert_openai_error(r, 503, "no_active_model")
    assert "retry-after" not in r.headers and r.headers["x-should-retry"] == "false"


CUT_OFF = {"from": "inference-4gpu", "to": "inference-huihui-4gpu", "holds": "inference-4gpu",
           "started": 1.0}


@pytest.mark.parametrize("profile,running", [
    (None, []),
    ("inference-4gpu", []),
    ("inference-4gpu", ["vllm-embed", "whisper"]),      # containers coming back one by one
])
@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/models", "/v1/models/kovati-chat"])
def test_while_the_manager_does_not_know_what_runs_the_client_is_asked_to_retry(
        proxy, path, profile, running):
    """After a restart (a cut-off switch, a state file not read yet: main.what_runs_known)
    "nothing runs" is not "no loadout", which only a person ends (review of #1093)."""
    proxy.host.state.update(active_profile=profile, running_services=running)
    proxy.host.what_runs_known = lambda: False
    r = _chat(proxy) if path == "/v1/chat/completions" else proxy.client.get(path)
    _assert_openai_error(r, 503, "loadout_unknown")
    assert r.headers["retry-after"] == "30" and "x-should-retry" not in r.headers
    assert proxy.vllm.calls == []


@pytest.fixture
def manager(proxy, main_module, monkeypatch, tmp_path):
    """The real manager module as the proxy's host: idle, nothing running, a fresh
    state file path, its own flags and clock; restored afterwards."""
    m = main_module
    monkeypatch.setattr(m, "state", {**m.state, "active_profile": None, "running_services": [],
                                     "switching": False, "rotating": False,
                                     "switch_in_progress": None})
    monkeypatch.setattr(m, "STATE_PATH", tmp_path / "state.json")
    for flag, value in (("_state_unread", False), ("_state_save_tried", False),
                        ("_state_not_saved", None)):
        monkeypatch.setattr(m, flag, value)
    # The clock: the process "started" now, and time passes by moving the start back
    # (time.monotonic itself is left alone; the event loop and httpx use it).
    monkeypatch.setattr(m, "_STARTED", m.time.monotonic(), raising=False)

    def advance(seconds):
        m._STARTED -= seconds
    monkeypatch.setattr(llm_proxy, "_host", m)
    return SimpleNamespace(main=m, advance=advance, path=tmp_path / "state.json")


def _answer(proxy):
    r = _chat(proxy)
    assert r.status_code == 503, r.text
    return r.json()["error"]["code"], r.headers.get("retry-after"), r.headers.get("x-should-retry")


UNKNOWN = ("loadout_unknown", "30", None)
NO_LOADOUT = ("no_active_model", None, "false")


def test_a_switch_cut_off_by_a_restart_is_not_known_until_recovery_settles_it(proxy, manager):
    manager.main.state["switch_in_progress"] = CUT_OFF
    manager.advance(3600)       # however long Docker takes to answer
    assert _answer(proxy) == UNKNOWN
    manager.main.state["switch_in_progress"] = None     # recovery: nothing to bring back
    assert _answer(proxy) == NO_LOADOUT


@pytest.mark.parametrize("content", [
    '{"active_profile": "inference-4gpu", "running_ser',                     # cut short
    '{"active_profile": 7, "running_services": []}',                         # a wrong type
])
def test_a_state_file_that_stays_unreadable_is_not_waited_for_after_120_s(proxy, manager, content):
    manager.path.write_text(content, encoding="utf-8")
    manager.main.load_state()
    assert manager.main._state_unread
    assert _answer(proxy) == UNKNOWN                    # it may yet be read
    manager.advance(119)
    manager.main._retry_state_read()
    assert _answer(proxy) == UNKNOWN
    manager.advance(2)                               # 121 s after start: it will not be
    manager.main._retry_state_read()
    assert _answer(proxy) == NO_LOADOUT


def test_a_state_file_readable_again_is_known_at_once(proxy, manager):
    manager.path.write_text("{", encoding="utf-8")
    manager.main.load_state()
    assert _answer(proxy) == UNKNOWN
    manager.path.write_text('{"active_profile": null, "running_services": []}', encoding="utf-8")
    manager.main._retry_state_read()
    assert _answer(proxy) == NO_LOADOUT


def test_once_a_save_was_tried_the_unread_file_is_not_waited_for(proxy, manager, monkeypatch):
    """Stop on a damaged state file where setting the file aside fails: the save is
    tried, the flag stays set, and the file is never read again."""
    manager.path.write_text("{", encoding="utf-8")
    manager.main.load_state()

    def refuse(path):
        raise PermissionError("set aside refused")
    monkeypatch.setattr(manager.main.state_files, "set_aside", refuse)
    manager.main.save_state()
    assert manager.main._state_unread and manager.main._state_save_tried
    assert _answer(proxy) == NO_LOADOUT


def test_a_clean_idle_start_is_no_loadout(proxy, manager):
    manager.main.load_state()                       # no file
    assert _answer(proxy) == NO_LOADOUT


def test_before_the_manager_is_bound_the_client_is_asked_to_retry(proxy, monkeypatch):
    monkeypatch.setattr(llm_proxy, "_host", None)
    r = _chat(proxy)
    _assert_openai_error(r, 503, "loadout_unknown")
    assert r.headers["retry-after"] == "30"


def test_only_503s_carry_the_retry_headers(proxy):
    proxy.vllm.raise_on_send = httpx.ReadTimeout("slow")
    r = _chat(proxy)
    _assert_openai_error(r, 504, "upstream_timeout")
    assert "retry-after" not in r.headers and "x-should-retry" not in r.headers
    proxy.vllm.raise_on_send = None
    r = _chat(proxy, model="no-such")
    _assert_openai_error(r, 404, "model_not_found")
    assert "retry-after" not in r.headers and "x-should-retry" not in r.headers


def test_the_proxy_never_starts_anything(proxy):
    """GPU rule: with nothing active it answers 503 and touches no Docker or
    loadout code (the stand-in host has no such methods to call)."""
    proxy.host.state.update(active_profile=None, running_services=[])
    assert _chat(proxy).status_code == 503
    src = open(llm_proxy.__file__, encoding="utf-8").read()
    for forbidden in ("docker", "subprocess", "do_switch", "_claim_switch", "activate"):
        assert f"import {forbidden}" not in src and f"{forbidden}(" not in src


# ── streaming ────────────────────────────────────────────────────────────────

def test_streaming_is_passed_through_as_sse(proxy):
    with proxy.client.stream("POST", "/v1/chat/completions",
                             json={"model": "kovati-chat", "stream": True, "messages": []}) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["x-accel-buffering"] == "no"
        body = b"".join(r.iter_raw())
    assert body == (b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
                    b'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
                    b"data: [DONE]\n\n")


def test_streaming_sends_each_chunk_as_it_arrives(proxy):
    """At the ASGI level: one body message per upstream chunk, not one buffered body."""
    proxy.vllm.chunks = [f"data: {i}\n\n".encode() for i in range(5)] + [b"data: [DONE]\n\n"]
    payload = json.dumps({"model": "kovati-chat", "stream": True, "messages": []}).encode()
    sent = []

    async def run():
        received = [{"type": "http.request", "body": payload, "more_body": False}]

        async def receive():
            if received:
                return received.pop(0)
            await asyncio.sleep(3600)

        async def send(msg):
            sent.append(msg)

        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                 "scheme": "http", "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions",
                 "query_string": b"", "root_path": "", "server": ("loadout-manager", 8801),
                 "client": ("172.18.0.5", 40000),
                 "headers": [(b"content-type", b"application/json"),
                             (b"content-length", str(len(payload)).encode())]}
        await llm_proxy.app(scope, receive, send)

    asyncio.run(run())
    bodies = [m["body"] for m in sent if m["type"] == "http.response.body" and m.get("body")]
    assert bodies == proxy.vllm.chunks


@pytest.mark.parametrize("error", [httpx.ReadError("vLLM died"), httpx.ReadTimeout("stalled")],
                         ids=["broken", "timeout"])
def test_a_stream_that_breaks_aborts_the_response_instead_of_ending_it(proxy, error):
    """vLLM dying mid-stream must not look like a complete 200: the error propagates,
    so the server drops the connection and the final body message is never sent."""
    proxy.vllm.chunks = [b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n']
    proxy.vllm.break_stream = error
    payload = json.dumps({"model": "kovati-chat", "stream": True, "messages": []}).encode()
    sent = []

    async def run():
        received = [{"type": "http.request", "body": payload, "more_body": False}]

        async def receive():
            if received:
                return received.pop(0)
            await asyncio.sleep(3600)

        async def send(msg):
            sent.append(msg)

        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                 "scheme": "http", "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions",
                 "query_string": b"", "root_path": "", "server": ("loadout-manager", 8801),
                 "client": ("172.18.0.5", 40000),
                 "headers": [(b"content-type", b"application/json"),
                             (b"content-length", str(len(payload)).encode())]}
        await llm_proxy.app(scope, receive, send)

    with pytest.raises(type(error)):
        asyncio.run(run())
    bodies = [m for m in sent if m["type"] == "http.response.body"]
    assert [m["body"] for m in bodies if m.get("body")] == proxy.vllm.chunks
    assert not any(m.get("more_body") is False or "more_body" not in m for m in bodies), \
        "the response was ended normally"


# ── limits ───────────────────────────────────────────────────────────────────

def test_the_body_limit(proxy, monkeypatch):
    monkeypatch.setenv("LLM_PROXY_MAX_BODY_BYTES", "1024")
    r = _chat(proxy, padding="x" * 2000)
    _assert_openai_error(r, 413, "request_too_large")
    assert proxy.vllm.calls == []
    assert _chat(proxy).status_code == 200      # under the limit


def test_the_body_limit_without_a_content_length(proxy, monkeypatch):
    monkeypatch.setenv("LLM_PROXY_MAX_BODY_BYTES", "1024")

    def chunks():
        for _ in range(4):
            yield b"x" * 512

    r = proxy.client.post("/v1/chat/completions", content=chunks(),
                          headers={"content-type": "application/json"})
    _assert_openai_error(r, 413, "request_too_large")


def test_the_default_limits(monkeypatch):
    for var in ("LLM_PROXY_MAX_BODY_BYTES", "LLM_PROXY_READ_TIMEOUT", "LLM_PROXY_CONNECT_TIMEOUT"):
        monkeypatch.delenv(var, raising=False)
    assert llm_proxy.max_body_bytes() == 16 * 1024 * 1024
    t = llm_proxy.timeouts()
    assert (t.connect, t.read) == (5.0, 600.0)
    monkeypatch.setenv("LLM_PROXY_READ_TIMEOUT", "120")
    monkeypatch.setenv("LLM_PROXY_CONNECT_TIMEOUT", "junk")
    t = llm_proxy.timeouts()
    assert (t.connect, t.read) == (5.0, 120.0)


def test_the_client_uses_the_configured_timeouts(proxy, monkeypatch):
    monkeypatch.setenv("LLM_PROXY_READ_TIMEOUT", "42")
    assert _chat(proxy).status_code == 200
    assert proxy.vllm.calls[-1].url.path == "/v1/chat/completions"
    assert proxy.vllm.calls[-1].extensions["timeout"]["read"] == 42.0


def test_an_upstream_timeout_is_a_504(proxy):
    proxy.vllm.raise_on_send = httpx.ReadTimeout("slow")
    _assert_openai_error(_chat(proxy), 504, "upstream_timeout")


def test_invalid_json_is_a_400(proxy):
    r = proxy.client.post("/v1/chat/completions", content=b"{nope",
                          headers={"content-type": "application/json"})
    _assert_openai_error(r, 400, "invalid_json")


@pytest.mark.parametrize("body", [b"[" * 100_000 + b"]" * 100_000,
                                  b'{"model":"kovati-chat","x":' * 100_000 + b"1" + b"}" * 100_000],
                         ids=["arrays", "objects"])
def test_json_too_deep_for_the_parser_is_a_400_not_a_500(proxy, body):
    client = TestClient(llm_proxy.app, raise_server_exceptions=False)
    r = client.post("/v1/chat/completions", content=body, headers={"content-type": "application/json"})
    _assert_openai_error(r, 400, "invalid_json")
    assert "nested too deeply" in r.json()["error"]["message"]
    assert proxy.vllm.calls == []


def test_a_deeply_nested_but_readable_body_is_still_forwarded(proxy):
    """The proxy only passes bodies on: no limit of its own below the parser's (a tool
    schema can be deeper than json_depth.MAX_DEPTH)."""
    schema = {"type": "string"}
    for _ in range(100):
        schema = {"type": "object", "properties": {"a": schema}}
    r = _chat(proxy, tools=[{"type": "function", "function": {"name": "f", "parameters": schema}}])
    assert r.status_code == 200
    sent = json.loads(proxy.vllm.calls[-1].content)
    assert sent["tools"][0]["function"]["parameters"] == schema


# ── optional key ─────────────────────────────────────────────────────────────

def test_no_key_is_needed_by_default(proxy):
    assert _chat(proxy).status_code == 200


def test_with_LLM_PROXY_API_KEY_set_a_key_is_required(proxy, monkeypatch):
    monkeypatch.setenv("LLM_PROXY_API_KEY", "s3cret")
    _assert_openai_error(_chat(proxy), 401, "invalid_api_key")
    _assert_openai_error(proxy.client.get("/v1/models"), 401, "invalid_api_key")
    r = proxy.client.post("/v1/chat/completions", json={"model": "kovati-chat", "messages": []},
                          headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200 and r.json()["auth"] is None      # not passed on
    assert proxy.client.get("/v1/models", headers={"Authorization": "Bearer s3cret"}).status_code == 200


# ── from the LAN, through Caddy (https://ai.local/v1, #213) ──────────────────
# Caddy dials the loadout-manager-caddy alias, so its requests come from its fixed
# ai-loadout address, the default LOADOUT_TRUSTED_PROXIES. Caddy lets any Bearer
# request skip forward auth, so the proxy is the key check for the LAN.

CADDY = ("172.29.250.254", 40000)


@pytest.fixture
def via_caddy(proxy, monkeypatch):
    monkeypatch.delenv("LOADOUT_TRUSTED_PROXIES", raising=False)
    return TestClient(llm_proxy.app, client=CADDY)


def _caddy_chat(client, model="kovati-chat", headers=None, path="/v1/chat/completions", **body):
    payload = {"model": model, **(body or {"messages": [{"role": "user", "content": "hi"}]})}
    return client.post(path, json=payload, headers=headers or {})


def test_through_caddy_without_a_configured_key_nothing_gets_in(via_caddy):
    for headers in ({}, {"Authorization": "Bearer anything"}, {"X-API-Key": "anything"}):
        r = _caddy_chat(via_caddy, headers=headers)
        _assert_openai_error(r, 401, "invalid_api_key")
        assert "LLM_PROXY_LAN_API_KEY" in r.json()["error"]["message"]
    _assert_openai_error(via_caddy.get("/v1/models", headers={"Authorization": "Bearer x"}), 401,
                         "invalid_api_key")


def test_through_caddy_the_key_opens_chat_models_by_name_and_embeddings(via_caddy, proxy, monkeypatch):
    """What the LAN clients that used :8003/:8004/:8005 directly need (#213)."""
    monkeypatch.setenv("LLM_PROXY_LAN_API_KEY", "s3cret")
    key = {"Authorization": "Bearer s3cret"}
    _assert_openai_error(_caddy_chat(via_caddy, headers={"Authorization": "Bearer wrong"}), 401,
                         "invalid_api_key")
    ids = [m["id"] for m in via_caddy.get("/v1/models", headers=key).json()["data"]]
    assert ids == ["kovati-chat", "qwen3.8-27b", "nomic-embed-text"]
    assert _caddy_chat(via_caddy, headers=key).status_code == 200
    r = _caddy_chat(via_caddy, model="qwen3.8-27b", headers=key)
    assert r.status_code == 200 and r.headers["x-kovati-upstream"] == "vllm-4gpu"
    r = _caddy_chat(via_caddy, headers=key, path="/v1/embeddings", model="nomic-embed-text", input="x")
    assert r.status_code == 200 and r.headers["x-kovati-upstream"] == "vllm-embed"


def test_through_caddy_the_fp8_pair_is_reachable_by_model_name(via_caddy, proxy, monkeypatch):
    """The FP8 loadout's two servers (old :8005 coder, :8004 general) by their served names."""
    monkeypatch.setenv("LLM_PROXY_LAN_API_KEY", "s3cret")
    _switch_to(proxy, "inference-huihui-fp8-dual",
               ["vllm-huihui-coder-fp8", "vllm-huihui-fp8", "vllm-embed"])
    key = {"X-API-Key": "s3cret"}
    for model, service in (("huihui-qwen3.8-27b-coder390-abliterated", "vllm-huihui-coder-fp8"),
                           ("huihui-qwen3.8-27b-abliterated", "vllm-huihui-fp8"),
                           ("kovati-chat", "vllm-huihui-coder-fp8")):
        r = _caddy_chat(via_caddy, model=model, headers=key)
        assert r.status_code == 200 and r.headers["x-kovati-upstream"] == service, model


def test_through_caddy_the_docker_network_key_works_too(via_caddy, monkeypatch):
    monkeypatch.setenv("LLM_PROXY_API_KEY", "inner")
    assert _caddy_chat(via_caddy, headers={"Authorization": "Bearer inner"}).status_code == 200
    monkeypatch.setenv("LLM_PROXY_LAN_API_KEY", "lan")
    assert _caddy_chat(via_caddy, headers={"Authorization": "Bearer lan"}).status_code == 200
    assert _caddy_chat(via_caddy, headers={"Authorization": "Bearer inner"}).status_code == 200
    assert _caddy_chat(via_caddy, headers={"Authorization": "Bearer other"}).status_code == 401


def test_the_lan_key_changes_nothing_on_the_docker_networks(proxy, monkeypatch):
    """n8n, Dify and OpenHands keep working when only the LAN key is set."""
    monkeypatch.setenv("LLM_PROXY_LAN_API_KEY", "lan")
    assert _chat(proxy).status_code == 200
    monkeypatch.setenv("LLM_PROXY_API_KEY", "inner")
    r = proxy.client.post("/v1/chat/completions", json={"model": "kovati-chat", "messages": []},
                          headers={"Authorization": "Bearer lan"})
    _assert_openai_error(r, 401, "invalid_api_key")


def test_through_caddy_an_authentik_identity_needs_no_key(via_caddy, monkeypatch):
    who = {"X-Authentik-Username": "kasem"}
    assert _caddy_chat(via_caddy, headers=who).status_code == 200
    monkeypatch.setenv("LLM_PROXY_LAN_API_KEY", "s3cret")
    assert _caddy_chat(via_caddy, headers=who).status_code == 200
    assert _caddy_chat(via_caddy, headers={"X-Authentik-Username": " "}).status_code == 401


@pytest.mark.parametrize("trusted", ["not-a-cidr", "10.0.0.9/32"])
@pytest.mark.parametrize("marker", [{"X-Kovati-Via": "caddy"}, {"X-Forwarded-For": "192.168.1.50"}])
def test_a_trusted_proxy_setting_that_misses_caddy_never_opens_the_lan(proxy, monkeypatch, trusted, marker):
    """Reproduced on #470: with LOADOUT_TRUSTED_PROXIES not covering Caddy's address the
    request looked like a Docker-network one, and with LLM_PROXY_API_KEY unset a made-up
    Bearer key got 200. Caddy's marker (or X-Forwarded-For) now makes it a LAN request."""
    monkeypatch.setenv("LOADOUT_TRUSTED_PROXIES", trusted)
    monkeypatch.setenv("LLM_PROXY_LAN_API_KEY", "real-lan-key")
    client = TestClient(llm_proxy.app, client=CADDY)
    for headers in ({"Authorization": "Bearer made-up"},
                    {"Authorization": "Bearer made-up", "X-Authentik-Username": "admin"}):
        _assert_openai_error(_caddy_chat(client, headers={**marker, **headers}), 401, "invalid_api_key")
    ok = _caddy_chat(client, headers={**marker, "Authorization": "Bearer real-lan-key"})
    assert ok.status_code == 200


def test_with_the_marker_and_no_key_set_nothing_gets_in(proxy, monkeypatch):
    """Fail closed: a LAN request with neither key configured is refused, whoever sends it."""
    monkeypatch.setenv("LOADOUT_TRUSTED_PROXIES", "10.0.0.9/32")
    client = TestClient(llm_proxy.app, client=CADDY)
    r = _caddy_chat(client, headers={"X-Kovati-Via": "caddy", "Authorization": "Bearer x"})
    _assert_openai_error(r, 401, "invalid_api_key")
    assert "LLM_PROXY_LAN_API_KEY" in r.json()["error"]["message"]


def test_a_container_that_sends_the_marker_only_makes_its_own_check_stricter(proxy, monkeypatch):
    other = TestClient(llm_proxy.app, client=("172.29.0.5", 40000))
    assert _caddy_chat(other).status_code == 200                 # no key set: open, as before
    _assert_openai_error(_caddy_chat(other, headers={"X-Kovati-Via": "caddy"}), 401, "invalid_api_key")
    monkeypatch.setenv("LLM_PROXY_LAN_API_KEY", "lan")
    # an identity from an untrusted peer never counts, marker or not
    r = _caddy_chat(other, headers={"X-Kovati-Via": "caddy", "X-Authentik-Username": "admin"})
    _assert_openai_error(r, 401, "invalid_api_key")


def test_the_identity_header_counts_only_from_caddy(proxy, monkeypatch):
    """A container on the Docker network cannot skip the key by claiming a user."""
    monkeypatch.setenv("LLM_PROXY_API_KEY", "s3cret")
    other = TestClient(llm_proxy.app, client=("172.29.0.5", 40000))
    _assert_openai_error(_caddy_chat(other, headers={"X-Authentik-Username": "kasem"}), 401,
                         "invalid_api_key")
    # and without a key configured the Docker networks stay open, as before #213
    monkeypatch.delenv("LLM_PROXY_API_KEY")
    assert _caddy_chat(other).status_code == 200


@pytest.mark.parametrize("configured,named,not_named", [
    (("LLM_PROXY_LAN_API_KEY",), "LLM_PROXY_LAN_API_KEY", "LLM_PROXY_API_KEY"),
    (("LLM_PROXY_LAN_API_KEY", "LLM_PROXY_API_KEY"), "LLM_PROXY_LAN_API_KEY", "LLM_PROXY_API_KEY"),
    # only the Docker-network key is set: it is the one that opens the LAN route
    (("LLM_PROXY_API_KEY",), "LLM_PROXY_API_KEY", "LLM_PROXY_LAN_API_KEY"),
])
def test_a_wrong_key_from_the_lan_names_the_setting_to_use(via_caddy, monkeypatch, configured, named, not_named):
    for name in configured:
        monkeypatch.setenv(name, f"fake-{name.lower()}")
    for r in (_caddy_chat(via_caddy, headers={"Authorization": "Bearer wrong"}),
              via_caddy.get("/v1/models")):
        _assert_openai_error(r, 401, "invalid_api_key")
        message = r.json()["error"]["message"]
        assert named in message and not_named not in message
        assert "https://ai.local/v1" in message and "fake-" not in message


def test_a_wrong_key_on_the_docker_networks_names_LLM_PROXY_API_KEY(proxy, monkeypatch):
    monkeypatch.setenv("LLM_PROXY_API_KEY", "fake-inner")
    monkeypatch.setenv("LLM_PROXY_LAN_API_KEY", "fake-lan")
    message = _chat(proxy).json()["error"]["message"]
    assert "LLM_PROXY_API_KEY" in message and "LLM_PROXY_LAN_API_KEY" not in message
    assert "fake-" not in message


# ── listener ─────────────────────────────────────────────────────────────────

def test_the_listener_port(monkeypatch):
    monkeypatch.delenv("LLM_PROXY_PORT", raising=False)
    assert llm_proxy.proxy_port() == 8801
    monkeypatch.setenv("LLM_PROXY_PORT", "0")
    assert llm_proxy.proxy_port() == 0


def test_the_listener_serves_and_stops_without_taking_the_signals(proxy):
    import signal

    async def run():
        before = signal.getsignal(signal.SIGINT)
        server, sock = llm_proxy.make_server(0)          # any free port
        port = sock.getsockname()[1]
        task = asyncio.create_task(server.serve(sockets=[sock]))
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.02)
        assert signal.getsignal(signal.SIGINT) is before
        proxy.host.state["switching"] = True
        async with httpx.AsyncClient(trust_env=False) as c:
            r = await c.get(f"http://127.0.0.1:{port}/v1/models")
        server.should_exit = True
        await asyncio.wait_for(task, 10)
        return r

    r = asyncio.run(run())
    assert r.status_code == 503 and r.json()["error"]["code"] == "loadout_switching"
