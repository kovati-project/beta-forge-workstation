"""
The stable LLM address (api/llm_proxy.py) accepts only plain /v1 paths.

The requests are built as ASGI scopes, the way uvicorn builds them (`raw_path` as
sent, `path` decoded). vLLM is test_llm_proxy_290.py's MockTransport.
"""

import asyncio
import json
from urllib.parse import unquote

import httpx
import pytest

import test_llm_proxy_290 as base
from test_llm_proxy_290 import _llm_proxy_module, proxy  # noqa: F401


@pytest.fixture
def upstream(proxy, monkeypatch):
    """Every request httpx would send, answered with a body that can be streamed."""
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        if request.url.path == "/v1/models":
            return proxy.vllm(request)

        async def one():
            yield b"{}"

        return httpx.Response(200, content=one())

    monkeypatch.setattr(base.llm_proxy, "TRANSPORT", httpx.MockTransport(handler))
    return seen


def _send(sent: str, method: str = "POST", query: bytes = b"", raw_path: bool = True):
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "scheme": "http", "path": unquote(sent), "root_path": "",
             "query_string": query, "headers": [(b"host", b"loadout-manager:8801")],
             "client": ("172.18.0.9", 40000), "server": ("loadout-manager", 8801)}
    if raw_path:
        scope["raw_path"] = sent.encode("latin-1")
    incoming = [{"type": "http.request", "body": b""}]
    status, body = [], bytearray()

    async def receive():
        if incoming:
            return incoming.pop()
        await asyncio.Event().wait()        # the client stays connected

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])
        else:
            body.extend(message.get("body", b""))

    asyncio.run(base.llm_proxy.app(scope, receive, send))
    return status[0], bytes(body)


def _assert_not_found(status, body):
    assert status == 404, body
    error = json.loads(body)["error"]
    assert error["code"] == "not_found" and error["type"] == "invalid_request_error"


NOT_PLAIN = [
    "/v1/../x", "/v1/a/../../x", "/v1/./x", "/v1/..", "/v1/%2e%2e/x", "/v1/.%2E/x",
    "/v1/..%2fx", "/v1/%2e%2e%2fx", "/v1/%252e%252e/x", "/v1/..%5cx", "/v1/..\\x",
    "/v1//x", "/v1//../x", "/v1/..%3f", "/v1/..%23", "/v1/..;/x", "/v1/x%00",
    "/v1/.x", "/v1/x.", "/v1/%63hat", "/v1/a%2Fb",
]


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("path", NOT_PLAIN)
def test_a_path_that_is_not_plain_is_not_found_and_not_forwarded(upstream, path, method):
    # GET /v1/models/... is answered by the model list route, which forwards no path
    _assert_not_found(*_send(path, method))
    assert upstream == []


@pytest.mark.parametrize("path", ["/v1/../x", "/v1/%2e%2e/x", "/v1/x%3f", "/v1//x"])
def test_without_raw_path_the_same_paths_are_not_found(upstream, path):
    _assert_not_found(*_send(path, raw_path=False))
    assert upstream == []


def test_it_is_answered_before_the_active_loadout_is_looked_up(proxy, upstream):
    proxy.host.state.update(active_profile=None, running_services=[])

    _assert_not_found(*_send("/v1/../x"))


def test_a_caller_without_the_key_still_gets_401(upstream, monkeypatch):
    monkeypatch.setenv("LLM_PROXY_API_KEY", "k-test")

    status, body = _send("/v1/../x")

    assert status == 401, body
    assert upstream == []


PLAIN = [
    "/v1/chat/completions", "/v1/completions", "/v1/embeddings", "/v1/responses",
    "/v1/responses/resp_0a1b-2c", "/v1/responses/resp_0a1b/cancel", "/v1/rerank",
    "/v1/score", "/v1/messages", "/v1/audio/transcriptions", "/v1/audio/speech",
    "/v1/audio/translations", "/v1/files/report.v2.pdf", "/v1/chat/completions/",
]


@pytest.mark.parametrize("raw_path", [True, False])
@pytest.mark.parametrize("path", PLAIN)
def test_a_plain_path_is_forwarded_as_sent(upstream, path, raw_path):
    status, body = _send(path, query=b"a=1&b=%2F..", raw_path=raw_path)

    assert status == 200, body
    assert upstream[-1].url.raw_path == path.encode() + b"?a=1&b=%2F.."


@pytest.mark.parametrize("path", ["/v1/models", "/v1/models/qwen3.8-27b"])
def test_the_model_paths_still_answer(upstream, path):
    status, body = _send(path, "GET")

    assert status == 200, body


@pytest.mark.parametrize("sent", ["org/name.v2", "org%2Fname.v2", "name:tag", "name%3Atag"])
def test_a_model_id_is_looked_up_whatever_it_contains(proxy, upstream, monkeypatch, sent):
    monkeypatch.setitem(base.SERVED, "vllm-4gpu", [unquote(sent)])

    status, body = _send(f"/v1/models/{sent}", "GET")

    assert status == 200, body
    assert json.loads(body)["id"] == unquote(sent)
    assert {r.url.path for r in upstream} == {"/v1/models"}
