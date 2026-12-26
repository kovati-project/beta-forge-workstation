"""
A client of the stable LLM address (api/llm_proxy.py) that gives up: the request to
vLLM must be closed, so that vLLM can stop generating for it. vLLM sends the headers
of a non-streamed completion only when it is done, so most of the wait is before them.

However a request ends, vLLM must be left with no connection open. vLLM is a small
server on loopback that the test answers by hand. The proxy runs in uvicorn
(make_server), or, where a test must decide what receive() and send() do, is called
as an app.
"""

import asyncio
import contextlib
import gc
import json
import socket
import time
from types import SimpleNamespace

import httpx
import pytest

# Imported through the session's main_module, never at collection time (see
# test_llm_proxy_290.py).
llm_proxy = None

DEADLINE = 10       # for anything that should happen at once, on a loaded test machine
CHAT = {"model": "kovati-chat", "messages": []}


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
    monkeypatch.setattr(llm_proxy, "_client", None)
    for var in ("LLM_PROXY_API_KEY", "LLM_PROXY_LAN_API_KEY", "LLM_PROXY_MAX_BODY_BYTES",
                "LLM_PROXY_READ_TIMEOUT", "LLM_PROXY_CONNECT_TIMEOUT"):
        monkeypatch.delenv(var, raising=False)
    llm_proxy._models_cache.clear()
    # known already, so that the only connections to vLLM are those of completions
    llm_proxy._models_cache["vllm-4gpu"] = (llm_proxy._switch_key(), time.monotonic() + 600,
                                            [{"id": "qwen3.8-27b"}])
    yield
    llm_proxy._models_cache.clear()


# ── a vLLM that the test answers by hand ─────────────────────────────────────

class Call:
    """One forwarded request, waiting for its answer."""

    def __init__(self, method, writer):
        self.method, self.writer = method, writer

    def answer(self, body: bytes):
        self.writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))

    def start_stream(self):
        self.writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                          b"Transfer-Encoding: chunked\r\n\r\n")

    def chunk(self, data: bytes):
        self.writer.write(b"%x\r\n%s\r\n" % (len(data), data))


class FakeVllm:
    def __init__(self):
        self.calls = asyncio.Queue()
        self.open = set()           # connections the proxy has not closed
        self.tasks = set()          # one per connection
        self.silent = False         # answers nothing
        self.hangs_up = False       # closes instead of answering

    async def serve(self, reader, writer):
        self.tasks.add(asyncio.current_task())
        self.open.add(writer)
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            headers = dict(line.lower().split(": ", 1) for line in head.split("\r\n")[1:] if line)
            await reader.readexactly(int(headers.get("content-length", 0)))
            if not (self.silent or self.hangs_up):
                self.calls.put_nowait(Call(head.split()[0], writer))
            if not self.hangs_up:
                await reader.read()         # until the proxy closes
        self.open.discard(writer)
        writer.close()

    async def next_call(self) -> Call:
        return await asyncio.wait_for(self.calls.get(), DEADLINE)


def _run(main, loop="asyncio"):
    """Run main(), and fail on anything the event loop had to report, such as a task
    whose exception nobody looked at. The garbage collector is off meanwhile: the proxy
    has to close its connections itself."""
    run = asyncio.run if loop == "asyncio" else pytest.importorskip("uvloop").run
    errors = []

    async def checked():
        asyncio.get_running_loop().set_exception_handler(lambda _, context: errors.append(context))
        await main()
        gc.collect()

    gc.disable()
    try:
        run(checked())
    finally:
        gc.enable()
    assert not errors


async def _until(condition):
    async with asyncio.timeout(DEADLINE):
        while not condition():
            await asyncio.sleep(0.005)


async def _ended(task):
    """Not wait_for(), which would itself wait on a handler that cannot end."""
    done, _ = await asyncio.wait({task}, timeout=DEADLINE)
    assert done, "the request handler is stuck"


@contextlib.asynccontextmanager
async def _vllm(monkeypatch):
    vllm = FakeVllm()
    server = await asyncio.start_server(vllm.serve, "127.0.0.1", 0)
    monkeypatch.setitem(llm_proxy.VLLM_URLS, "vllm-4gpu",
                        "http://127.0.0.1:%d" % server.sockets[0].getsockname()[1])
    try:
        yield vllm
    finally:
        for task in vllm.tasks:
            task.cancel()
        server.close()


@contextlib.asynccontextmanager
async def _stack(monkeypatch):
    """The proxy in uvicorn in front of a FakeVllm, both on loopback."""
    server, sock = llm_proxy.make_server(0)
    sock.close()                    # it listens on every interface; a test needs loopback only
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    async with _vllm(monkeypatch) as vllm:
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        clients = []
        try:
            await _until(lambda: server.started)
            idle = asyncio.all_tasks()

            async def send(method="POST", stream=False):
                """A client on its own socket, so the test decides when it leaves."""
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                clients.append(writer)
                path, body = "/v1/some/slow-thing", b""
                if method == "POST":
                    path, body = "/v1/chat/completions", json.dumps({**CHAT, "stream": stream}).encode()
                writer.write(f"{method} {path} HTTP/1.1\r\nHost: proxy\r\nContent-Type: application/json\r\n"
                             f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
                return reader, writer

            async def settled():
                """No connection to vLLM is open, and no request or task of one is left."""
                await _until(lambda: not vllm.open and not server.server_state.tasks
                             and not asyncio.all_tasks() - idle - vllm.tasks)

            yield SimpleNamespace(vllm=vllm, server=server, send=send, settled=settled,
                                  url=f"http://127.0.0.1:{port}")
        finally:
            for writer in clients:          # ends whatever a failed test left open
                writer.close()
            server.should_exit = True
            await _ended(serving)


def _client():
    return httpx.AsyncClient(trust_env=False, timeout=DEADLINE)


# ── in uvicorn ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("method, stream", [("POST", False), ("POST", True), ("GET", False)],
                         ids=["completion", "stream", "get"])
def test_a_client_that_leaves_before_the_answer_closes_the_upstream_request(monkeypatch, method, stream):
    async def run():
        async with _stack(monkeypatch) as s:
            _, client = await s.send(method, stream)
            assert (await s.vllm.next_call()).method == method
            client.close()
            await s.settled()

    _run(run)


def test_a_client_that_leaves_during_a_streamed_answer_closes_the_upstream_request(monkeypatch):
    async def run():
        async with _stack(monkeypatch) as s:
            reader, client = await s.send(stream=True)
            call = await s.vllm.next_call()
            call.start_stream()
            call.chunk(b"data: 1\n\n")
            await asyncio.wait_for(reader.readuntil(b"data: 1\n\n"), DEADLINE)
            client.close()
            await s.settled()

    _run(run)


def test_a_cancelled_handler_closes_the_upstream_request(monkeypatch):
    """What uvicorn does to a request that outlasts a shutdown."""
    async def run():
        async with _stack(monkeypatch) as s:
            await s.send()
            await s.vllm.next_call()
            for task in s.server.server_state.tasks:
                task.cancel()
            await s.settled()

    _run(run)


@pytest.mark.parametrize("method", ["POST", "GET"])
def test_a_slow_answer_reaches_a_client_that_waits_for_it(monkeypatch, method):
    """A GET's body is not read by the proxy: its first ASGI message is not a disconnect."""
    async def run():
        async with _stack(monkeypatch) as s, _client() as client:
            path = "/v1/chat/completions" if method == "POST" else "/v1/some/slow-thing"
            waiting = asyncio.create_task(client.request(method, s.url + path,
                                                         json=CHAT if method == "POST" else None))
            (await s.vllm.next_call()).answer(b'{"ok": true}')
            r = await waiting
            assert (r.status_code, r.content) == (200, b'{"ok": true}')
            await s.settled()

    _run(run)


def test_a_streamed_answer_arrives_chunk_by_chunk_and_in_order(monkeypatch):
    chunks = [b"data: %d\n\n" % i for i in range(5)] + [b"data: [DONE]\n\n"]

    async def run():
        async with _stack(monkeypatch) as s, _client() as client:
            request = client.build_request("POST", s.url + "/v1/chat/completions",
                                           json={**CHAT, "stream": True})
            waiting = asyncio.create_task(client.send(request, stream=True))
            call = await s.vllm.next_call()
            call.start_stream()
            r = await waiting
            body = r.aiter_raw()
            got = b""
            for i, chunk in enumerate(chunks):
                call.chunk(chunk)           # the next one only after this one is through
                while got != b"".join(chunks[:i + 1]):
                    got += await asyncio.wait_for(anext(body), DEADLINE)
            call.chunk(b"")                 # the end
            assert [c async for c in body] == []
            await r.aclose()
            await s.settled()

    _run(run)


@pytest.mark.parametrize("does, status, code", [("silent", 504, "upstream_timeout"),
                                                ("hangs_up", 503, "model_not_ready")])
def test_a_model_server_that_does_not_answer_is_still_an_error_answer(monkeypatch, does, status, code):
    monkeypatch.setenv("LLM_PROXY_READ_TIMEOUT", "0.2")

    async def run():
        async with _stack(monkeypatch) as s, _client() as client:
            setattr(s.vllm, does, True)
            r = await client.post(s.url + "/v1/chat/completions", json=CHAT)
            assert (r.status_code, r.json()["error"]["code"]) == (status, code)
            await s.settled()

    _run(run)


@pytest.mark.parametrize("how", ["hang up", "stall"])
def test_a_stream_that_breaks_off_is_a_failed_request(monkeypatch, how):
    monkeypatch.setenv("LLM_PROXY_READ_TIMEOUT", "0.2")

    async def run():
        async with _stack(monkeypatch) as s:
            reader, _ = await s.send(stream=True)
            call = await s.vllm.next_call()
            call.start_stream()
            call.chunk(b"data: 1\n\n")
            await asyncio.wait_for(reader.readuntil(b"data: 1\n\n"), DEADLINE)
            if how == "hang up":
                call.writer.close()
            rest = await asyncio.wait_for(reader.read(), DEADLINE)
            assert not rest.endswith(b"0\r\n\r\n")      # not ended as if it were complete
            await s.settled()

    _run(run)


# ── called as an app ─────────────────────────────────────────────────────────

def _chat_in_the_app(receive_after_the_body, send=None):
    """One completion straight into the app. Returns (the call as a task, the
    messages it sent, unless send() is given)."""
    messages, sent = [{"type": "http.request", "body": json.dumps(CHAT).encode(), "more_body": False}], []

    async def receive():
        return messages.pop(0) if messages else await receive_after_the_body()

    async def collect(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
             "method": "POST", "scheme": "http", "path": "/v1/chat/completions",
             "raw_path": b"/v1/chat/completions", "query_string": b"", "root_path": "",
             "server": ("loadout-manager", 8801), "client": ("172.18.0.5", 40000),
             "headers": [(b"content-type", b"application/json")]}
    return asyncio.create_task(llm_proxy.app(scope, receive, send or collect)), sent


def _leaving_when(event):
    async def receive():
        await event.wait()
        return {"type": "http.disconnect"}
    return receive


async def _stays():
    await asyncio.Event().wait()


@pytest.mark.parametrize("vllm_does", ["silent", "hangs_up"])
@pytest.mark.parametrize("loop", ["asyncio", "uvloop"])
def test_clients_leaving_at_every_moment_leave_no_connection_behind(monkeypatch, loop, vllm_does):
    """Five give up in the same turn of the event loop, 0 to 39 turns after they asked:
    before, while and after the proxy connects and sends, and (when vLLM hangs up)
    while the send is failing by itself. receive() tells the departure, because a
    client socket cannot be timed to one turn."""
    async def run():
        async with _vllm(monkeypatch) as vllm:
            setattr(vllm, vllm_does, True)
            for turns in range(40):
                leave = asyncio.Event()
                asking = [_chat_in_the_app(_leaving_when(leave))[0] for _ in range(5)]
                for _ in range(turns):
                    await asyncio.sleep(0)
                leave.set()
                for task in asking:
                    await _ended(task)
            await _until(lambda: not vllm.open and len(asyncio.all_tasks() - vllm.tasks) == 1)

            setattr(vllm, vllm_does, False)
            chat, sent = _chat_in_the_app(_stays)
            (await vllm.next_call()).answer(b"{}")
            await _ended(chat)
            assert sent[0]["status"] == 200

    _run(run, loop)


@pytest.mark.parametrize("ending", ["leaves", "is cancelled"])
def test_a_stream_nobody_takes_is_closed_before_its_body_starts(monkeypatch, ending):
    """The response headers are still being sent when the client leaves, or the handler
    is cancelled."""
    async def run():
        async with _vllm(monkeypatch) as vllm:
            starting = asyncio.Event()

            async def send(message):
                starting.set()
                await _stays()

            chat, _ = _chat_in_the_app(_leaving_when(starting) if ending == "leaves" else _stays, send)
            (await vllm.next_call()).start_stream()
            await asyncio.wait_for(starting.wait(), DEADLINE)
            if ending == "is cancelled":
                chat.cancel()
            await _ended(chat)
            await _until(lambda: not vllm.open)

    _run(run)


async def _gone_at_once():
    return {"type": "http.disconnect"}


def test_an_error_that_comes_together_with_the_disconnect_is_not_left_unread(monkeypatch):
    def refuses(request):       # at once, in the turn in which the departure is told
        raise httpx.ConnectError("connection refused", request=request)

    async def run():
        monkeypatch.setattr(llm_proxy, "TRANSPORT", httpx.MockTransport(refuses))
        chat, sent = _chat_in_the_app(_gone_at_once)
        await _ended(chat)
        assert sent[0]["status"] == 499

    _run(run)


def test_a_second_cancel_does_not_stop_the_close(monkeypatch):
    async def run():
        closing, may_close, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class SlowToClose(httpx.MockTransport):
            async def aclose(self):
                closing.set()
                await may_close.wait()
                closed.set()

        async def never_answers(request):
            await _stays()

        monkeypatch.setattr(llm_proxy, "TRANSPORT", SlowToClose(never_answers))
        chat, _ = _chat_in_the_app(_gone_at_once)
        try:
            await asyncio.wait_for(closing.wait(), DEADLINE)
            for _ in range(2):
                chat.cancel()
                for _ in range(5):
                    await asyncio.sleep(0)
        finally:
            may_close.set()     # a failing test must not hang on the shielded close
        await asyncio.wait_for(closed.wait(), DEADLINE)
        await _ended(chat)

    _run(run)


def test_a_receive_that_fails_is_not_taken_for_a_disconnect(monkeypatch, caplog):
    async def run():
        async with _vllm(monkeypatch) as vllm:
            failed = asyncio.Event()

            async def broken_once():
                if not failed.is_set():
                    failed.set()
                    raise RuntimeError("receive broke")
                await _stays()

            chat, sent = _chat_in_the_app(broken_once)
            call = await vllm.next_call()
            await asyncio.wait_for(failed.wait(), DEADLINE)
            call.answer(b"{}")
            await _ended(chat)
            assert sent[0]["status"] == 200

    _run(run)
    assert "cannot watch for a disconnect: RuntimeError" in caplog.text


def test_the_disconnect_watch_is_over_before_the_answer_is_sent(monkeypatch):
    """StreamingResponse reads receive() itself: it must be the only one left doing so."""
    waiting, most = 0, 0

    async def nothing_more():
        nonlocal waiting, most
        waiting += 1
        most = max(most, waiting)
        try:
            await _stays()
        finally:
            waiting -= 1

    async def run():
        async with _vllm(monkeypatch) as vllm:
            chat, sent = _chat_in_the_app(nothing_more)
            (await vllm.next_call()).answer(b"{}")
            await _ended(chat)
            assert sent[0]["status"] == 200

    _run(run)
    assert most == 1
