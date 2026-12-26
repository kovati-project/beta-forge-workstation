"""
The stable LLM address (api/llm_proxy.py) when something behind it is wrong
(#682): a model server that drops the request, an unreadable profiles file, a
setting that is no number. Routing and auth are in test_llm_proxy_290.py.

vLLM is that file's MockTransport. Not proven here: what a real vLLM does while it
loads, or what a real client makes of the answers.
"""

import gzip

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
