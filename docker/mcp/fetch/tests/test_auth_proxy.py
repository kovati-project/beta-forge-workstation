"""
mcp-fetch bearer auth (issue #138): mcp_proxy_auth.py in front of mcp-proxy.

Runs the real entry point against a stub stdio server. Needs the packages the
image has: mcp and mcp-proxy==0.14.0 (skipped when mcp-proxy is not installed).
If a mcp-proxy upgrade stops applying the middleware these tests fail, which is
the point: the server would otherwise start without auth.
"""

import asyncio
import contextlib
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
import types
import urllib.error
import urllib.request
from functools import partial
from pathlib import Path

import pytest

pytest.importorskip("mcp_proxy")

HERE = Path(__file__).resolve().parent
ENTRY = HERE.parent / "mcp_proxy_auth.py"
STUB = HERE / "stub_server.py"
COMMON = HERE.parents[1] / "common"

TOKEN = "t0ken-" + "e5f6a7b8" * 6
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start(env_token, **extra):
    port = _free_port()
    env = {k: v for k, v in os.environ.items()
           if k not in ("MCP_AUTH_TOKEN", "MCP_LEGACY_TOKEN", "MCP_ACCEPT_LEGACY_TOKEN")}
    env.update(PYTHONPATH=str(COMMON), **extra)
    if env_token is not None:
        env["MCP_AUTH_TOKEN"] = env_token
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "--host", "127.0.0.1", "--port", str(port),
         "--", sys.executable, str(STUB)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return proc, port


def _serve(**extra):
    proc, port = _start(TOKEN, **extra)
    _serve.pid = proc.pid
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"proxy exited early:\n{proc.stdout.read()}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("proxy did not start")
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        if proc.stdout:
            proc.stdout.close()


@pytest.fixture
def proxy():
    yield from _serve()


SHARED = "shared-" + "9f8e7d6c" * 6


@pytest.mark.parametrize("accept, expected", [(None, True), ("0", False)])
def test_shared_token_is_accepted_until_switched_off(accept, expected):
    """#215: the wrapper passes the legacy token on to the middleware."""
    extra = {"MCP_LEGACY_TOKEN": SHARED} | ({} if accept is None else {"MCP_ACCEPT_LEGACY_TOKEN": accept})
    serving = _serve(**extra)
    url = next(serving) + "/mcp"
    try:
        assert (_request(url, auth="Bearer " + SHARED) != 401) is expected
        assert _request(url, auth="Bearer " + TOKEN) != 401
    finally:
        serving.close()


def _request(url, method="POST", auth=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if auth is not None:
        headers["Authorization"] = auth
    data = json.dumps(INIT).encode() if method == "POST" else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@pytest.mark.parametrize("path", ["/mcp", "/sse", "/status"])
@pytest.mark.parametrize("auth", [None, "", "Bearer", "Bearer wrong-token-wrong-token",
                                  "Bearer " + TOKEN[:-1], "Basic " + TOKEN, TOKEN])
def test_requests_without_the_right_token_get_401(proxy, path, auth):
    assert _request(proxy + path, "POST" if path == "/mcp" else "GET", auth) == 401


def test_the_token_opens_a_working_mcp_session(proxy):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(proxy + "/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                result = await s.call_tool("env_names", {})
                return [c.text for c in result.content]     # one text item per name

    names = asyncio.run(asyncio.wait_for(go(), 60))
    assert "PATH" in names                      # the call worked
    assert "MCP_AUTH_TOKEN" not in names        # the wrapped server never sees the token
    assert "MCP_LEGACY_TOKEN" not in names


class _Session:
    """A session over plain HTTP that shows every answer as it is, and is never closed."""

    def __init__(self, url):
        self.url, self.id, self.count = url, None, 0
        self.call("initialize", INIT["params"])
        self.call("notifications/initialized", None)

    def call(self, method, params, timeout=30):
        self.count += 1
        message = {"jsonrpc": "2.0", "method": method} | ({"id": self.count, "params": params} if params is not None else {})
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + TOKEN} | ({"Mcp-Session-Id": self.id} if self.id else {})
        with urllib.request.urlopen(urllib.request.Request(self.url, json.dumps(message).encode(), headers), timeout=timeout) as answer:
            self.id = answer.headers.get("Mcp-Session-Id", self.id)
            text = answer.read()
        return json.loads(text) if text else None


def _memory_mb(pid):
    return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1024 / 1024


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_open_sessions_do_not_keep_their_last_answer(proxy):
    def answer(session):
        got = session.call("tools/call", {"name": "large", "arguments": {}})
        assert got["id"] == session.count and len(got["result"]["content"][0]["text"]) == 3_000_000
    sessions = [_Session(proxy + "/mcp") for _ in range(25)]
    for session in sessions[:5]:
        answer(session)
    before = _memory_mb(_serve.pid)
    for session in sessions[5:]:
        answer(session)
    assert _memory_mb(_serve.pid) - before < 30            # 20 answers of 3 MB, 60 MB at the least
    answer(sessions[0])                                     # and all of them are still open


def test_the_message_after_each_answer_never_reaches_a_client(proxy):
    """Nor the stream a client keeps open for messages from the server."""
    session = _Session(proxy + "/mcp")
    headers = {"Accept": "text/event-stream", "Authorization": "Bearer " + TOKEN, "Mcp-Session-Id": session.id}
    with urllib.request.urlopen(urllib.request.Request(proxy + "/mcp", headers=headers), timeout=8) as stream:
        for _ in range(5):
            assert session.call("tools/call", {"name": "env_names", "arguments": {}})["id"] == session.count
        with pytest.raises(TimeoutError):
            while line := stream.readline():
                assert not line.startswith(b"data:"), line          # a ping (": ...") may come
            pytest.fail("the stream was closed")


@pytest.fixture
def entry(monkeypatch):
    """The entry point as a module. Loading it replaces parts of the packages; monkeypatch puts them back."""
    import mcp_proxy.mcp_server
    from mcp.client.session import ClientSession
    from mcp.server.streamable_http import StreamableHTTPServerTransport
    from mcp.shared.session import RequestResponder
    monkeypatch.setattr(RequestResponder, "respond", RequestResponder.respond)
    monkeypatch.setattr(RequestResponder, "__exit__", RequestResponder.__exit__)
    monkeypatch.setattr(mcp_proxy.mcp_server, "Starlette", mcp_proxy.mcp_server.Starlette)
    monkeypatch.setattr(StreamableHTTPServerTransport, "connect", StreamableHTTPServerTransport.connect)
    monkeypatch.setattr(ClientSession, "_handle_response", ClientSession._handle_response)
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    monkeypatch.setenv("MCP_LEGACY_TOKEN", "")
    monkeypatch.syspath_prepend(str(COMMON))
    spec = importlib.util.spec_from_file_location("entry_point_under_test", ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("stuck", [False, True])
def test_a_cancel_while_the_message_is_sent_does_not_reach_the_session(entry, stuck):
    import anyio
    sent, finished = [], []

    async def run():
        taken = anyio.Event()

        async def send(message):
            sent.append(message)
            if len(sent) == 2:
                await taken.wait()

        @contextlib.asynccontextmanager
        async def connect(transport):
            yield None, types.SimpleNamespace(send=send)

        async def answer(stream, scope):
            with scope:
                await stream.send(entry.SessionMessage(entry.JSONRPCMessage(entry.JSONRPCResponse(jsonrpc="2.0", id=1, result={}))))
                finished.append(True)

        async with entry.released_answers(connect)(None) as (_, stream), anyio.create_task_group() as group:
            scope = anyio.CancelScope()
            group.start_soon(answer, stream, scope)
            while len(sent) < 2:
                await anyio.sleep(0)
            scope.cancel()
            await anyio.sleep(0.05)
            if not stuck:
                taken.set()
    asyncio.run(asyncio.wait_for(run(), 10))
    assert finished and len(sent) == 2


def test_a_call_cancelled_as_its_answer_arrives_does_not_stop_the_others(entry):
    """The cancel comes 0 to 9 steps of the event loop after the answer, so one hits the moment it is handed on."""
    import anyio

    async def connection_survives(steps):
        to_client, from_server = anyio.create_memory_object_stream(0)
        to_server, from_client = anyio.create_memory_object_stream(0)
        answering = anyio.Event()

        async def server():
            async for message in from_client:
                answering.set()
                with contextlib.suppress(anyio.BrokenResourceError):        # the client has stopped reading
                    await to_client.send(entry.SessionMessage(entry.JSONRPCMessage(
                        entry.JSONRPCResponse(jsonrpc="2.0", id=message.message.root.id, result={}))))

        async def first(scope):
            with scope:
                await session.send_ping()

        async with anyio.create_task_group() as group:
            group.start_soon(server)
            async with entry.ClientSession(from_server, to_server) as session:
                scope = anyio.CancelScope()
                group.start_soon(first, scope)
                await answering.wait()
                for _ in range(steps):
                    await asyncio.sleep(0)
                scope.cancel()
                try:
                    with anyio.fail_after(2):
                        await session.send_ping()
                except Exception:
                    return False
                finally:
                    group.cancel_scope.cancel()
        return True

    assert [steps for steps in range(10) if not asyncio.run(connection_survives(steps))] == []


def test_a_call_cancelled_once_its_result_is_there_does_not_end_the_session(entry):
    """The cancel comes up to 9 steps of the event loop before or after the result."""
    import anyio
    from mcp.types import JSONRPCMessage
    from mcp.server.lowlevel import Server

    async def answers(steps):
        to_server, requests = anyio.create_memory_object_stream(0)
        replies, from_server = anyio.create_memory_object_stream(0)
        started, result = anyio.Event(), anyio.Event()
        server, seen = Server("test"), []

        @server.list_tools()
        async def tools():
            started.set()
            await result.wait()
            return []

        async def send(**message):
            await to_server.send(entry.SessionMessage(JSONRPCMessage.model_validate({"jsonrpc": "2.0", **message})))

        async def read():
            async for message in from_server:
                seen.append(message.message.root.id)

        async def cancel():
            await send(method="notifications/cancelled", params={"requestId": 1})

        async with anyio.create_task_group() as group:
            group.start_soon(read)
            group.start_soon(partial(server.run, requests, replies, server.create_initialization_options(),
                                     stateless=True))
            await send(id=1, method="tools/list")
            await started.wait()
            if steps < 0:
                group.start_soon(cancel)
            else:
                result.set()
            for _ in range(abs(steps)):
                await asyncio.sleep(0)
            if steps < 0:
                result.set()
            else:
                await cancel()
            await send(id=2, method="ping")
            with anyio.move_on_after(2):
                while 2 not in seen:
                    await anyio.sleep(0.001)
            group.cancel_scope.cancel()
        return seen

    async def attempt(steps):
        try:
            return await answers(steps)
        except Exception as error:
            return [type(error).__name__]

    results = {steps: asyncio.run(attempt(steps)) for steps in range(-9, 10)}
    assert {steps: seen for steps, seen in results.items() if sorted(seen) != [1, 2]} == {}


def test_without_the_token_the_mcp_client_cannot_connect(proxy):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(proxy + "/mcp") as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()

    with pytest.raises(BaseException):
        asyncio.run(asyncio.wait_for(go(), 30))


@pytest.mark.parametrize("env_token", [None, "", "short"])
def test_refuses_to_start_without_a_usable_token(env_token):
    proc, port = _start(env_token)
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode not in (0, None)
    assert "MCP_AUTH_TOKEN" in out
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
