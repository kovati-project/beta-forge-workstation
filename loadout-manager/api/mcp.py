"""MCP server management API endpoints.

The four MCP servers in docker/compose.agentic.yml all speak MCP streamable
HTTP at ``http://<host>:<port>/mcp``. A probe is a real MCP handshake:
``initialize`` (which returns the session id), ``notifications/initialized``,
then optionally ``tools/list``, then the session is closed with DELETE.

loadout-manager is also on the ai-workstation network, so it reaches each
server by container name (``MCP_HOST=mcp-{name}`` in compose.loadout.yml, where
``{name}`` is the server's API name). None of the four is published on the
host, and every one requires a bearer token (#138, #164), its own since #215:
``MCP_<SERVER>_TOKEN``, else the shared ``MCP_AUTH_TOKEN``. Tokens are read from
docker/.env on every probe, so rotating one (POST /api/secrets/<name>/rotate)
needs no restart here.
Outside Docker, MCP_HOST is a plain host name (default ``localhost``).
"""

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import httpx
from fastapi import APIRouter, HTTPException

from .envfile import read_env
from .errors import env_unreadable
from .json_depth import TOO_DEEP, too_deep, well_formed
from .log_limit import warn_env_unreadable

logger = logging.getLogger(__name__)

router = APIRouter()

# MCP servers running via compose.agentic.yml
# "token_env": the docker/.env variable holding that server's own token (#215).
SHARED_TOKEN_ENV = "MCP_AUTH_TOKEN"
MCP_SERVERS = {
    "filesystem": {"port": 3100, "token_env": "MCP_FILESYSTEM_TOKEN", "description": "Read-only access to /data (documents, datasets, outputs, notebooks)"},
    "browser":    {"port": 3101, "token_env": "MCP_BROWSER_TOKEN",    "description": "Playwright headless Chromium browser automation"},
    "code-exec":  {"port": 3102, "token_env": "MCP_CODE_EXEC_TOKEN",  "description": "Sandboxed Python execution (no network, stdlib only)"},
    "fetch":      {"port": 3103, "token_env": "MCP_FETCH_TOKEN",      "description": "HTTP fetch / web retrieval as markdown"},
}

MCP_HOST = os.getenv("MCP_HOST", "localhost")
# docker/.env, bind-mounted at /compose/.env (docker/compose.loadout.yml)
ENV_FILE = Path(os.getenv("ENV_FILE", "/compose/.env"))
MCP_PATH = "/mcp"
PROTOCOL_VERSION = "2025-03-26"
_JSONRPC_TIMEOUT = 5.0
_LABEL_CHARS = 80
_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


class MCPError(Exception):
    """The server answered, but not with a usable MCP response."""


def _canonical(name: str) -> Optional[str]:
    """Accept both the API name ('filesystem') and the container name ('mcp-filesystem')."""
    if name in MCP_SERVERS:
        return name
    if name.startswith("mcp-") and name[4:] in MCP_SERVERS:
        return name[4:]
    return None


def _server_url(name: str, port: int) -> str:
    return f"http://{MCP_HOST.replace('{name}', name)}:{port}{MCP_PATH}"


def _auth_token(name: str) -> Tuple[str, str]:
    """(variable, token) for one server: its own token, else the shared one.

    docker/.env (fresh after a rotation) comes before the environment, as
    compose resolves ``${MCP_X_TOKEN:-${MCP_AUTH_TOKEN}}`` from that file.
    """
    own = MCP_SERVERS[name]["token_env"]
    try:
        env = read_env(ENV_FILE)
    except UnicodeError as e:   # a damaged file: the 503 of every route that reads it
        raise env_unreadable(ENV_FILE, e) from None
    except OSError as e:
        warn_env_unreadable(e)
        env = {}
    for source in (env, os.environ):
        for var in (own, SHARED_TOKEN_ENV):
            value = (source.get(var) or "").strip()
            if value:
                return var, value
    return own, ""


def _dict(value: Any) -> Dict[str, Any]:
    """``value`` if the server sent an object there, else an empty one."""
    return value if isinstance(value, dict) else {}


def _parse_response(resp: httpx.Response, request_id: int) -> Dict[str, Any]:
    """Extract the JSON-RPC response for ``request_id`` from a JSON or SSE body."""
    ctype = resp.headers.get("content-type", "")
    if ctype.startswith("text/event-stream"):
        messages = []
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload:
                    messages.append(json.loads(payload))
    else:
        body = resp.json()
        messages = body if isinstance(body, list) else [body]

    for msg in messages:
        if isinstance(msg, dict) and msg.get("id") == request_id:
            if too_deep(msg):       # the result is returned to our own client
                raise MCPError(f"the reply is {TOO_DEEP}")
            msg = well_formed(msg)
            if "error" in msg:
                code = _dict(msg["error"]).get("code")
                # the server's message is its own text, and so is a code that is not a
                # number: log them, do not return them (#317)
                logger.warning("MCP JSON-RPC error: %.500r", msg["error"])
                known = type(code) is int and abs(code) < 10 ** 9
                raise MCPError(f"JSON-RPC error {code}" if known else "JSON-RPC error")
            return msg.get("result", {})
    raise MCPError("no JSON-RPC response in reply")


class MCPSession:
    """Minimal streamable-HTTP MCP client: enough to initialize and list tools."""

    def __init__(self, client: httpx.AsyncClient, url: str, token: str = "",
                 token_env: str = SHARED_TOKEN_ENV):
        self.client = client
        self.url = url
        self.token = token
        self.token_env = token_env      # named in the 401 error, never the value
        self.session_id: Optional[str] = None
        self._next_id = 0

    def _headers(self) -> Dict[str, str]:
        headers = dict(_HEADERS)
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    async def request(self, method: str, params: Optional[dict] = None) -> Dict[str, Any]:
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params or {}}
        resp = await self.client.post(self.url, json=payload, headers=self._headers())
        if resp.status_code == 401:
            raise MCPError(f"HTTP 401: the server rejected {self.token_env} (missing from docker/.env, "
                           "or the server was not recreated after it changed)")
        if resp.status_code != 200:
            raise MCPError(f"HTTP {resp.status_code} on {method}")
        if method == "initialize":
            self.session_id = resp.headers.get("mcp-session-id")
        return _parse_response(resp, self._next_id)

    async def notify(self, method: str) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        await self.client.post(self.url, json=payload, headers=self._headers())

    async def initialize(self) -> Dict[str, Any]:
        result = await self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "loadout-manager", "version": "1.0"},
        })
        await self.notify("notifications/initialized")
        return result

    async def list_tools(self) -> list:
        """The server's tools. An empty list is an answer; anything else that is
        not a list of objects is an error, not "no tools"."""
        result = await self.request("tools/list")
        tools = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
            raise MCPError("the reply holds no tool list")
        return tools

    async def close(self) -> None:
        if self.session_id:
            try:
                await self.client.delete(self.url, headers=self._headers())
            except httpx.HTTPError:
                pass


async def _probe_server(name: str, port: int, list_tools: bool = False) -> Dict:
    """Probe a single MCP server with a real MCP handshake."""
    url = _server_url(name, port)
    result: Dict[str, Any] = {
        "name": name, "port": port, "url": url,
        "status": "down", "capabilities": [], "error": None,
    }
    token_env, token = _auth_token(name)
    listing = False

    try:
        async with httpx.AsyncClient(timeout=_JSONRPC_TIMEOUT) as client:
            session = MCPSession(client, url, token, token_env)
            try:
                init = await session.initialize()
                if not isinstance(init, dict):
                    raise MCPError("the reply to initialize holds no result")
                result["status"] = "up"
                result["capabilities"] = list(_dict(init.get("capabilities")))
                result["server_info"] = _dict(init.get("serverInfo"))
                if list_tools:
                    listing = True
                    result["tools"] = await session.list_tools()
                    listing = False
            finally:
                await session.close()
    except httpx.ConnectError:
        result["error"] = ("it no longer accepts connections" if listing
                           else "Connection refused — container not running")
    except (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError):
        # mcp-relay answers for mcp-browser and mcp-fetch and drops the connection
        # when the server behind it does not run (#68)
        result["error"] = ("it closed the connection without an answer" if listing else
                           "Connection closed without an answer — container not running or still starting")
    except httpx.TimeoutException:
        result["error"] = f"Timeout after {_JSONRPC_TIMEOUT}s"
    except MCPError as e:  # texts built in this module (status codes, no upstream text)
        result["status"] = "error"
        result["error"] = str(e)
    except ValueError:
        logger.exception("MCP server %s sent an unreadable response", name)
        result["status"] = "error"
        result["error"] = "The MCP server sent an unreadable response"
    except Exception:
        logger.exception("MCP probe of %s failed", name)
        result["error"] = "Could not probe the MCP server (see the loadout-manager log)"

    # A failure after a good start must not pass for "up" with no tools.
    if result["error"] and result["status"] == "up":
        result["status"] = "error"
    if result["error"] and listing:
        result["error"] = f"The server started, but listing its tools failed: {result['error']}"

    return result


@router.get("/mcp/servers")
async def list_mcp_servers() -> Dict:
    """List all configured MCP servers with live health status."""
    results = await asyncio.gather(*(
        _probe_server(name, cfg["port"]) for name, cfg in MCP_SERVERS.items()
    ))
    servers = [
        {**probe, "description": cfg["description"]}
        for probe, cfg in zip(results, MCP_SERVERS.values())
    ]
    up = sum(1 for s in servers if s["status"] == "up")
    return {"servers": servers, "summary": {"total": len(servers), "up": up, "down": len(servers) - up}}


async def _test(name: str) -> Dict:
    key = _canonical(name)
    if key is None:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server: {name}. Known: {list(MCP_SERVERS)}")

    result = await _probe_server(key, MCP_SERVERS[key]["port"], list_tools=True)
    if result["status"] == "down":
        raise HTTPException(status_code=503, detail=result["error"] or "Server unreachable")
    if result["status"] == "error":
        raise HTTPException(status_code=502, detail=result["error"])

    info = result.get("server_info", {})
    # The server's own words, which the UI puts on the card: text only, and not much.
    named = [v[:_LABEL_CHARS] if isinstance(v, str) else "" for v in (info.get("name"), info.get("version"))]
    label = f"{named[0] or key} {named[1]}".strip()
    result["message"] = f"{label}: {len(result.get('tools', []))} tools"
    return result


@router.post("/mcp/test")
async def test_mcp_server(name: str) -> Dict:
    """Test connection to a named MCP server and return capabilities (name as query param)."""
    return await _test(name)


@router.post("/mcp/{name}/test")
async def test_mcp_server_by_path(name: str) -> Dict:
    """Same as POST /mcp/test; the form the UI's Expose page calls (accepts 'mcp-<name>')."""
    return await _test(name)


@router.get("/mcp/servers/{name}/tools")
async def list_server_tools(name: str) -> Dict:
    """Retrieve the tool list from a running MCP server."""
    key = _canonical(name)
    if key is None:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server: {name}")

    port = MCP_SERVERS[key]["port"]
    result = await _probe_server(key, port, list_tools=True)
    if result["status"] == "down":
        raise HTTPException(status_code=503, detail=f"MCP server '{key}' not reachable on port {port}: {result['error']}")
    if result["status"] == "error":
        raise HTTPException(status_code=502, detail=result["error"])
    tools = result.get("tools", [])
    return {"server": key, "tools": tools, "count": len(tools)}
