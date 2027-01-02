"""
A model server that took the request and then closed or reset the connection before
answering (llm-proxy-run L3) is not one that "may still be starting": vLLM stopped,
or the request itself made it fail (out of memory on a long prompt). The answer is a
502 `upstream_closed` without Retry-After and with `x-should-retry: false`, so that
openai-python and the tools built on it do not send the same generation again. A
server that was never reached stays the 503 `model_not_ready` with Retry-After, and
one cut off while a switch or Stop runs is the 503 `loadout_switching` (the switch took
it down, not the request).

vLLM is a small socket server on loopback that reads the whole request and then
closes the connection in the way each test asks for.
"""

import socket
import struct
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

# Imported through the session's main_module, never at collection time (see
# test_llm_proxy_290.py).
llm_proxy = None

CHAT = {"model": "kovati-chat", "messages": [{"role": "user", "content": "hi"}]}


@pytest.fixture(autouse=True)
def _proxy_state(main_module, monkeypatch):
    global llm_proxy
    llm_proxy = main_module.llm_proxy
    host = SimpleNamespace(
        state={"active_profile": "inference-4gpu", "switching": False, "last_switched": "t1",
               "running_services": ["vllm-4gpu"]},
        load_profiles=lambda: {"inference-4gpu": {"services": ["vllm-4gpu"]}})
    monkeypatch.setattr(llm_proxy, "_host", host)
    monkeypatch.setattr(llm_proxy, "TRANSPORT", None)
    for var in ("LLM_PROXY_API_KEY", "LLM_PROXY_LAN_API_KEY", "LLM_PROXY_MAX_BODY_BYTES",
                "LLM_PROXY_READ_TIMEOUT", "LLM_PROXY_CONNECT_TIMEOUT"):
        monkeypatch.delenv(var, raising=False)
    llm_proxy._models_cache.clear()
    # known already, so that the only connections to vLLM are those of completions
    llm_proxy._models_cache["vllm-4gpu"] = (llm_proxy._switch_key(), time.monotonic() + 600,
                                            [{"id": "qwen3.8-27b"}])
    yield
    llm_proxy._models_cache.clear()


class ClosingVllm:
    """Accepts each connection, reads the whole request, then ends it as `how` says:
    "close" (nothing sent), "partial headers" (a cut-off status line and header, then
    close) or "reset" (an RST instead of a FIN)."""

    def __init__(self, how: str):
        self.how = how
        self.before_close = lambda: None    # called once the request is read
        self.requests = 0
        self._sock = socket.create_server(("127.0.0.1", 0))
        self._sock.settimeout(0.05)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d" % self._sock.getsockname()[1]

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                self._read_request(conn)
                self.requests += 1
                self.before_close()
                if self.how == "partial headers":
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: applic")
                elif self.how == "reset":
                    # l_onoff=1, l_linger=0: close() sends an RST (Windows: two u_shorts)
                    linger = struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0)
                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)

    @staticmethod
    def _read_request(conn):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(65536)
            if not chunk:
                return
            data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        length = 0
        for line in head.split(b"\r\n")[1:]:
            name, _, value = line.partition(b":")
            if name.strip().lower() == b"content-length":
                length = int(value.strip())
        while len(body) < length:
            chunk = conn.recv(65536)
            if not chunk:
                return
            body += chunk

    def stop(self):
        self._stop.set()
        self._thread.join(5)
        self._sock.close()


@pytest.fixture
def vllm(request, monkeypatch):
    server = ClosingVllm(request.param)
    monkeypatch.setitem(llm_proxy.VLLM_URLS, "vllm-4gpu", server.url)
    yield server
    server.stop()


def _assert_error(r, status, code):
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert err["code"] == code
    assert set(err) == {"message", "type", "param", "code"} and err["message"]


@pytest.mark.parametrize("vllm", ["close", "partial headers", "reset"], indirect=True)
@pytest.mark.parametrize("stream", [False, True], ids=["plain", "stream"])
def test_a_server_that_took_the_request_and_closed_is_not_retried(vllm, stream):
    r = TestClient(llm_proxy.app).post("/v1/chat/completions", json={**CHAT, "stream": stream})
    _assert_error(r, 502, "upstream_closed")
    assert "closed the connection before answering" in r.json()["error"]["message"]
    assert "retry-after" not in r.headers
    assert r.headers["x-should-retry"] == "false"
    assert vllm.requests == 1


def test_a_server_never_reached_may_still_be_starting(monkeypatch):
    """A connect timeout reached nothing, like a refused connection (whose headers
    test_llm_proxy_290.py checks): the server may still be starting, so retrying
    is right. Before, it was a 504 "did not answer in time" with no retry header."""
    reached = []

    def transport(request: httpx.Request):
        reached.append(request)
        raise httpx.ConnectTimeout("timed out", request=request)

    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(transport))
    r = TestClient(llm_proxy.app).post("/v1/chat/completions", json=CHAT)
    _assert_error(r, 503, "model_not_ready")
    assert "may still be starting" in r.json()["error"]["message"]
    assert r.headers["retry-after"] == "30"
    assert "x-should-retry" not in r.headers
    assert len(reached) == 1


@pytest.mark.parametrize("vllm", ["close", "partial headers", "reset"], indirect=True)
@pytest.mark.parametrize("stream", [False, True], ids=["plain", "stream"])
def test_a_request_a_switch_or_stop_cuts_off_is_retried(vllm, stream):
    """A switch or Stop sets state["switching"] (main._claim_switch, _claim_stop) and then
    stops the model server: what it cuts off is not the request's fault, and a new
    request at that moment gets the same retryable answer (review of #1120)."""
    state = llm_proxy._host.state
    vllm.before_close = lambda: state.update(switching=True)
    r = TestClient(llm_proxy.app).post("/v1/chat/completions", json={**CHAT, "stream": stream})
    _assert_error(r, 503, "loadout_switching")
    assert r.headers["retry-after"] == "30"
    assert "x-should-retry" not in r.headers
    assert vllm.requests == 1
    _assert_error(TestClient(llm_proxy.app).post("/v1/chat/completions", json=CHAT),
                  503, "loadout_switching")
    assert vllm.requests == 1       # the new one is not forwarded


@pytest.mark.parametrize("error, status, code", [
    (httpx.WriteError("connection reset while sending the body"), 502, "upstream_closed"),
    (httpx.LocalProtocolError("the request never left"), 503, "model_not_ready"),
], ids=["write error", "never sent"])
def test_other_errors_before_the_answer(monkeypatch, error, status, code):
    """A reset while the body is still being sent reached the server; an error raised
    before anything was sent did not."""
    def transport(request: httpx.Request):
        raise error

    monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(transport))
    r = TestClient(llm_proxy.app).post("/v1/chat/completions", json=CHAT)
    _assert_error(r, status, code)
    assert ("retry-after" in r.headers) == (status == 503)
    assert ("x-should-retry" in r.headers) == (status == 502)
