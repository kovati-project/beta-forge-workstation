"""
mcp-fetch bearer auth (issue #138): mcp_proxy_auth.py in front of mcp-proxy.

Runs the real entry point against a stub stdio server. Needs the packages the
image has: mcp and mcp-proxy==0.14.0 (skipped when mcp-proxy is not installed).
If a mcp-proxy upgrade stops applying the middleware these tests fail, which is
the point: the server would otherwise start without auth.
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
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
