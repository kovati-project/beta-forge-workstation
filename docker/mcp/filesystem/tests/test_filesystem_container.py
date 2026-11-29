"""
mcp-filesystem checks (issue #164).

The auth wrapper itself (docker/mcp/fetch/mcp_proxy_auth.py, shared with
mcp-fetch) is tested in docker/mcp/fetch/tests. Here:

* no container needed: the image really starts the wrapper, not a bare mcp-proxy
  (a revert to the old entry point would silently remove the auth);
* with MCP_FILESYSTEM_URL set (the CI workflow does, see
  .github/workflows/mcp-code-exec.yml): the built, running container answers 401
  without the token and serves the real filesystem server with it.

  MCP_FILESYSTEM_URL  http://127.0.0.1:3100/mcp  (a loopback port published for the test)
  MCP_AUTH_TOKEN      the token the container was started with
"""

import asyncio
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

DOCKER = Path(__file__).resolve().parents[2]          # docker/mcp
URL = os.environ.get("MCP_FILESYSTEM_URL")
TOKEN = os.environ.get("MCP_AUTH_TOKEN", "")
needs_container = pytest.mark.skipif(not URL, reason="MCP_FILESYSTEM_URL not set (needs the running container)")

INIT = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}).encode()


def test_dockerfile_starts_the_auth_wrapper_and_ships_its_modules():
    text = (DOCKER / "filesystem" / "Dockerfile").read_text()
    entry = re.search(r"^ENTRYPOINT\s+(\[.*\])\s*$", text, re.M)
    assert entry, "no exec-form ENTRYPOINT"
    argv = json.loads(entry.group(1))
    assert argv[-1] == "/opt/mcp-auth/mcp_proxy_auth.py"
    assert "/opt/mcp-proxy/bin/mcp-proxy" not in argv
    copy = re.search(r"^COPY\s+(.*)\s+/opt/mcp-auth/\s*$", text, re.M)
    assert copy and set(copy.group(1).split()) == {"fetch/mcp_proxy_auth.py", "common/bearer_auth.py"}
    assert (DOCKER / "fetch" / "mcp_proxy_auth.py").is_file() and (DOCKER / "common" / "bearer_auth.py").is_file()


def _status(method, auth, host=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if auth is not None:
        headers["Authorization"] = auth
    if host:
        headers["Host"] = host
    req = urllib.request.Request(URL, data=INIT if method == "POST" else None, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@needs_container
@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
@pytest.mark.parametrize("auth", [None, "", "Bearer", "Bearer wrong-token-wrong-token", "Bearer " + TOKEN[:-1],
                                  "Bearer " + TOKEN + "x", "Basic " + TOKEN, TOKEN])
def test_requests_without_the_right_token_get_401(method, auth):
    assert _status(method, auth) == 401


@needs_container
def test_the_token_opens_a_working_filesystem_session():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = {t.name for t in (await s.list_tools()).tools}
                allowed = await s.call_tool("list_allowed_directories", {})
                return tools, "\n".join(getattr(c, "text", "") for c in allowed.content)

    tools, allowed = asyncio.run(asyncio.wait_for(go(), 60))
    assert {"read_text_file", "list_directory"} <= tools
    assert "/data" in allowed
    assert TOKEN not in allowed


@needs_container
def test_without_the_token_the_mcp_client_cannot_connect():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(URL) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()

    with pytest.raises(BaseException):
        asyncio.run(asyncio.wait_for(go(), 30))


@needs_container
def test_the_host_check_still_applies_with_the_token():
    assert _status("POST", f"Bearer {TOKEN}", host="evil.example:3100") != 200
