"""
The stable LLM address (api/llm_proxy.py) when something behind it is wrong
(#682): a model server that drops the request, an unreadable profiles file, a
setting that is no number. Routing and auth are in test_llm_proxy_290.py.

vLLM is that file's MockTransport. Not proven here: what a real vLLM does while it
loads, or what a real client makes of the answers.
"""

import gzip
import json
from types import SimpleNamespace

import httpx
import pytest

from test_llm_proxy_290 import (_assert_openai_error, _chat, _llm_proxy_module,  # noqa: F401
                                proxy)


def test_a_server_that_refuses_the_request_is_not_ready_and_retryable(proxy):
    proxy.vllm.raise_on_send = httpx.ConnectError("refused at vllm-internal-7c1e")

    r = _chat(proxy)

    _assert_openai_error(r, 503, "model_not_ready")
    assert r.headers["retry-after"] and "7c1e" not in r.text
    assert "vllm-4gpu" in r.json()["error"]["message"]


def test_an_unreadable_profiles_file_does_not_hide_what_is_running(proxy, caplog):
    def broken():
        raise ValueError("bad yaml")
    proxy.host.load_profiles = broken

    r = _chat(proxy)

    assert r.status_code == 200, r.text
    assert r.json()["served_by"] == "vllm-4gpu"
    assert "could not load profiles" in caplog.text


def test_one_model_by_id_needs_the_key_too(proxy, monkeypatch):
    monkeypatch.setenv("LLM_PROXY_API_KEY", "k-test")

    r = proxy.client.get("/v1/models/kovati-chat")

    _assert_openai_error(r, 401, "invalid_api_key")
    assert proxy.vllm.calls == []


def test_one_model_by_id_says_that_a_switch_is_running(proxy):
    proxy.host.state["switching"] = True
    _assert_openai_error(proxy.client.get("/v1/models/kovati-chat"), 503, "loadout_switching")


def test_a_compressed_answer_keeps_its_content_encoding(proxy, monkeypatch):
    from api import llm_proxy

    def answer(request):
        if request.url.path == "/v1/models":
            return proxy.vllm(request)

        async def body():
            yield gzip.compress(b'{"ok": true}')
        return httpx.Response(200, content=body(), headers={
            "content-type": "application/json", "content-encoding": "gzip"})

    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(answer))

    r = _chat(proxy)

    assert r.headers["content-encoding"] == "gzip"
    assert r.json() == {"ok": True}         # the client could decode it


@pytest.mark.parametrize("raw", ["lots", "-1", "0"])
def test_a_body_limit_that_is_no_positive_number_keeps_the_default(proxy, monkeypatch, raw):
    from api import llm_proxy
    monkeypatch.setenv("LLM_PROXY_MAX_BODY_BYTES", raw)

    assert llm_proxy.max_body_bytes() == llm_proxy.DEFAULT_MAX_BODY_BYTES
    assert _chat(proxy).status_code == 200


def _upstream(monkeypatch, proxy, answer):
    """Every request but the model list is answered by `answer`, which records it."""
    from api import llm_proxy
    sent = []

    def handle(request):
        if request.url.path == "/v1/models":
            return proxy.vllm(request)
        sent.append(request)
        return answer(request)

    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(handle))
    return sent


def _ok(request, status=200, headers=None):
    async def body():
        yield b'{"ok": true}'
    return httpx.Response(status, content=body(),
                          headers={"content-type": "application/json", **(headers or {})})


def test_the_model_servers_refusal_reaches_the_client_as_it_is(proxy, monkeypatch):
    _upstream(monkeypatch, proxy, lambda r: _ok(r, 400, {
        "x-request-id": "req-1", "cache-control": "no-store", "set-cookie": "s=1"}))

    r = _chat(proxy)

    assert r.status_code == 400 and r.json() == {"ok": True}
    assert r.headers["x-request-id"] == "req-1" and r.headers["cache-control"] == "no-store"
    assert "set-cookie" not in r.headers


def test_headers_go_to_the_model_server_but_no_credential_does(proxy, monkeypatch):
    sent = _upstream(monkeypatch, proxy, _ok)

    credentials = {"Authorization": "Bearer made-up", "Cookie": "s=made-up",
                   "X-API-Key": "made-up", "Proxy-Authorization": "Basic made-up"}

    proxy.client.post("/v1/chat/completions", json={"model": "kovati-chat"},
                      headers={**credentials, "X-Trace": "t-1"})

    headers = sent[-1].headers
    for name in credentials:
        assert name not in headers, name
    assert headers["x-trace"] == "t-1" and headers["content-type"] == "application/json"


@pytest.mark.parametrize("content_type, body", [
    ("multipart/form-data; boundary=x", b"--x\r\nnot json\r\n--x--\r\n"),
    ("application/json", b'[{"model": "kovati-chat"}]'),
    ("application/json", b'{"model": 5}'),
], ids=["not JSON", "a list", "a model that is no name"])
def test_a_body_without_a_model_name_is_passed_on_untouched(proxy, monkeypatch, content_type, body):
    sent = _upstream(monkeypatch, proxy, _ok)

    r = proxy.client.post("/v1/chat/completions", content=body,
                          headers={"Content-Type": content_type})

    assert r.status_code == 200, r.text
    assert sent[-1].content == body and sent[-1].url.host == "vllm-4gpu"


def test_a_body_of_exactly_the_limit_is_accepted(proxy, monkeypatch):
    body = json.dumps({"model": "kovati-chat"}).encode()
    monkeypatch.setenv("LLM_PROXY_MAX_BODY_BYTES", str(len(body)))
    headers = {"Content-Type": "application/json"}

    assert proxy.client.post("/v1/chat/completions", content=body,
                             headers=headers).status_code == 200
    r = proxy.client.post("/v1/chat/completions", content=body + b" ", headers=headers)
    _assert_openai_error(r, 413, "request_too_large")


def test_the_model_list_still_answers_while_another_server_is_not_ready(proxy):
    proxy.vllm.down.add("vllm-embed")

    r = proxy.client.get("/v1/models")

    assert r.status_code == 200, r.text
    assert [m["id"] for m in r.json()["data"]] == ["kovati-chat", "qwen3.8-27b"]


def test_a_server_that_answers_its_model_list_with_an_error_is_not_a_missing_model(proxy, monkeypatch):
    # an answer, unlike the refused connection in test_llm_proxy_290.py
    from api import llm_proxy
    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(
        lambda request: httpx.Response(503, json={"error": "loading"})))

    _assert_openai_error(_chat(proxy, model="qwen3.8-27b"), 503, "model_not_ready")


def test_the_served_names_are_asked_for_again_after_a_switch_and_after_a_while(proxy, monkeypatch):
    from api import llm_proxy
    now, name = [100.0], ["first"]
    # not time.monotonic itself: the event loop goes by it
    monkeypatch.setattr(llm_proxy, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(
        lambda request: httpx.Response(200, json={"data": [{"id": name[0]}]})))

    def real_name():
        return proxy.client.get("/v1/models").json()["data"][0]["root"]

    assert real_name() == "first"
    name[0] = "after-the-switch"
    proxy.host.state["last_switched"] = "t2"
    assert real_name() == "after-the-switch"
    name[0] = "after-a-while"
    now[0] += llm_proxy.MODELS_TTL_S + 1
    assert real_name() == "after-a-while"


def test_looking_up_the_served_names_does_not_wait_as_long_as_a_generation(proxy, monkeypatch):
    from api import llm_proxy
    waits = []

    def handle(request):
        waits.append(request.extensions["timeout"]["read"])
        return proxy.vllm(request)

    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(handle))
    assert proxy.client.get("/v1/models").status_code == 200

    assert waits and all(w < llm_proxy.DEFAULT_READ_TIMEOUT / 10 for w in waits)


def test_an_embedder_listed_first_is_not_the_chat_model(proxy):
    proxy.host.load_profiles = lambda: {
        "inference-4gpu": {"services": ["vllm-embed", "vllm-4gpu"]}}

    assert _chat(proxy).json()["served_by"] == "vllm-4gpu"


def test_the_model_servers_are_not_reached_through_an_http_proxy(proxy, monkeypatch):
    from api import llm_proxy
    built = []

    class Recorded(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = llm_proxy.TRANSPORT      # no client gets to the network
            super().__init__(*args, **kwargs)
            built.append(self)
    monkeypatch.setattr(llm_proxy.httpx, "AsyncClient", Recorded)

    assert proxy.client.get("/v1/models").status_code == 200    # looks the names up
    assert _chat(proxy).status_code == 200                      # forwards

    assert built and all(client.trust_env is False for client in built)
