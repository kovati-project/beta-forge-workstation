"""
/api/mcp/* — probes the MCP servers over streamable HTTP.

A fake MCP server (httpx.MockTransport) stands in for the containers. It
behaves like mcp-proxy / FastMCP: POST /mcp only, requires the streamable-HTTP
Accept header, answers ``initialize`` as SSE with an Mcp-Session-Id, and rejects
later requests that do not carry that session id.
"""

import json
from pathlib import Path

import httpx
import pytest

SESSION = "sess-123"
TOKEN = "mcp-token-0123456789abcdef"
AUTH_PORTS = {3100, 3101, 3102, 3103}   # all four servers require the bearer token (#138, #164)
OWN_VARS = {3100: "MCP_FILESYSTEM_TOKEN", 3101: "MCP_BROWSER_TOKEN",
            3102: "MCP_CODE_EXEC_TOKEN", 3103: "MCP_FETCH_TOKEN"}
OWN = {port: f"own-token-{port}-0123456789abcdef" for port in OWN_VARS}   # per server (#215)


class FakeMCP:
    def __init__(self, json_response=False, down=()):
        self.tokens = dict.fromkeys(AUTH_PORTS, TOKEN)   # port -> the token it accepts
        self.json_response = json_response
        self.init_fields = {}        # replaces fields of the initialize result
        self.down = set(down)
        self.dropped = set()       # ports whose connection is closed without an answer
        self.calls = []
        self.hosts = {}            # port -> Host name the request was addressed to
        self.authorization = {}    # port -> every Authorization header seen (None if absent)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        port = request.url.port
        if port in self.down:
            raise httpx.ConnectError("refused", request=request)
        if port in self.dropped:
            raise httpx.ReadError("reset", request=request)
        self.hosts[port] = request.url.host
        self.authorization.setdefault(port, []).append(request.headers.get("authorization"))
        if port in AUTH_PORTS and request.headers.get("authorization") != f"Bearer {self.tokens[port]}":
            return httpx.Response(401, json={"error": "unauthorized"})
        if request.url.path != "/mcp":
            return httpx.Response(404)
        if request.method == "DELETE":
            self.calls.append((port, "DELETE"))
            return httpx.Response(200)
        if "text/event-stream" not in request.headers.get("accept", ""):
            return httpx.Response(406)

        msg = json.loads(request.content)
        method = msg["method"]
        self.calls.append((port, method))
        if method != "initialize" and request.headers.get("mcp-session-id") != SESSION:
            return httpx.Response(400, json={"error": "missing session"})
        if "id" not in msg:
            return httpx.Response(202)

        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                      "serverInfo": {"name": f"fake-{port}", "version": "9.9"},
                      **self.init_fields}
        elif method == "tools/list":
            result = {"tools": [{"name": "t1"}, {"name": "t2"}]}
        else:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"],
                                             "error": {"code": -32601, "message": "nope"}})
        body = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        headers = {"mcp-session-id": SESSION}
        if self.json_response:
            return httpx.Response(200, json=body, headers=headers)
        return httpx.Response(200, text=f"event: message\ndata: {json.dumps(body)}\n\n",
                              headers={**headers, "content-type": "text/event-stream"})


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    """docker/.env as the container sees it (/compose/.env), holding the token."""
    from api import mcp as mod

    path = tmp_path / ".env"
    path.write_text(f"OTHER=1\nMCP_AUTH_TOKEN={TOKEN}\n")
    monkeypatch.setattr(mod, "ENV_FILE", path)
    for var in ("MCP_AUTH_TOKEN", *OWN_VARS.values()):
        monkeypatch.delenv(var, raising=False)
    return path


@pytest.fixture
def mcp(lm, monkeypatch, env_file):
    from api import mcp as mod

    fake = FakeMCP()
    real = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fake)
        return real(*args, **kwargs)

    monkeypatch.setattr(mod.httpx, "AsyncClient", client)
    return fake


def test_servers_all_up_over_streamable_http(lm, mcp):
    r = lm.client.get("/api/mcp/servers")
    assert r.status_code == 200
    body = r.json()
    assert body["summary"] == {"total": 4, "up": 4, "down": 0}
    fs = next(s for s in body["servers"] if s["name"] == "filesystem")
    assert fs["url"].endswith(":3100/mcp")
    assert fs["capabilities"] == ["tools"]
    # Full handshake, then the session is closed.
    assert [m for p, m in mcp.calls if p == 3100] == ["initialize", "notifications/initialized", "DELETE"]


def test_server_down_is_reported(lm, mcp):
    mcp.down.add(3102)
    body = lm.client.get("/api/mcp/servers").json()
    ce = next(s for s in body["servers"] if s["name"] == "code-exec")
    assert ce["status"] == "down" and "not running" in ce["error"]
    assert body["summary"]["down"] == 1


def test_a_stopped_server_behind_the_relay_is_reported_as_down(lm, mcp):
    # mcp-relay answers for mcp-browser and mcp-fetch and drops the connection (#68)
    mcp.dropped.add(3103)
    body = lm.client.get("/api/mcp/servers").json()
    fetch = next(s for s in body["servers"] if s["name"] == "fetch")
    assert fetch["status"] == "down" and "not running" in fetch["error"]
    assert body["summary"] == {"total": 4, "up": 3, "down": 1}


@pytest.mark.parametrize("name", ["fetch", "mcp-fetch"])
def test_ui_test_route_accepts_container_name(lm, mcp, name):
    r = lm.client.post(f"/api/mcp/{name}/test")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "fetch"
    assert body["message"] == "fake-3103 9.9: 2 tools"


def test_query_param_test_route_still_works(lm, mcp):
    r = lm.client.post("/api/mcp/test", params={"name": "browser"})
    assert r.status_code == 200 and r.json()["port"] == 3101


def test_test_route_down_is_503(lm, mcp):
    mcp.down.add(3101)
    assert lm.client.post("/api/mcp/mcp-browser/test").status_code == 503


def test_unknown_server_is_404(lm, mcp):
    assert lm.client.post("/api/mcp/nope/test").status_code == 404
    assert lm.client.get("/api/mcp/servers/nope/tools").status_code == 404


# ── tools/list fails after a good start ──────────────────────────────────────

UPSTREAM = "upstream-text-that-must-not-be-returned"
FAILED = "The server started, but listing its tools failed: "


def _raise(exc):
    def reply(request, msg):
        raise exc(UPSTREAM, request=request)
    return reply


def _reply(**fields):
    return lambda request, msg: httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], **fields})


def _break_tools_list(mcp, monkeypatch, reply):
    """Answer tools/list with ``reply``; the handshake and DELETE stay as they are."""
    real = FakeMCP.__call__

    def handler(self, request):
        if request.method == "POST":
            msg = json.loads(request.content)
            if msg["method"] == "tools/list":
                return reply(request, msg)
        return real(self, request)

    monkeypatch.setattr(FakeMCP, "__call__", handler)


@pytest.mark.parametrize("reply,reason", [
    (_reply(error={"code": -32000, "message": UPSTREAM}), "JSON-RPC error -32000"),
    # a code that is not a number is the server's own text too
    (_reply(error={"code": UPSTREAM, "message": UPSTREAM}), "JSON-RPC error"),
    (_reply(error={"message": UPSTREAM}), "JSON-RPC error"),
    (_reply(error={"code": True, "message": UPSTREAM}), "failed: JSON-RPC error\n"),
    (_reply(error={"code": 10 ** 400, "message": UPSTREAM}), "failed: JSON-RPC error\n"),
    (_reply(error=UPSTREAM), "JSON-RPC error"),
    (_raise(httpx.ReadTimeout), "Timeout after 5.0s"),
    (_raise(httpx.ConnectError), "it no longer accepts connections"),
    (_raise(httpx.ReadError), "it closed the connection without an answer"),
    (lambda request, msg: httpx.Response(500, text=UPSTREAM), "HTTP 500 on tools/list"),
    (lambda request, msg: httpx.Response(200, text=UPSTREAM), "unreadable response"),
    (lambda request, msg: httpx.Response(200, text=f"data: {{{UPSTREAM}\n\n",
                                         headers={"content-type": "text/event-stream"}),
     "unreadable response"),
    (_reply(), "no tool list"),
    (_reply(result={}), "no tool list"),
    (_reply(result=None), "no tool list"),
    (_reply(result=[UPSTREAM]), "no tool list"),
    (_reply(result={"tools": None}), "no tool list"),
    (_reply(result={"tools": UPSTREAM}), "no tool list"),
    (_reply(result={"tools": [UPSTREAM]}), "no tool list"),
])
def test_failed_tool_listing_is_not_reported_as_zero_tools(lm, mcp, monkeypatch, reply, reason):
    _break_tools_list(mcp, monkeypatch, reply)
    for r in (lm.client.post("/api/mcp/mcp-fetch/test"),
              lm.client.post("/api/mcp/test", params={"name": "fetch"}),
              lm.client.get("/api/mcp/servers/fetch/tools")):
        assert r.status_code == 502
        detail = r.json()["detail"]["message"]
        assert detail.startswith(FAILED) and reason in detail + "\n"
        assert UPSTREAM not in r.text and TOKEN not in r.text
    assert (3103, "DELETE") in mcp.calls      # the session is still closed


def test_empty_tool_list_is_a_success(lm, mcp, monkeypatch):
    _break_tools_list(mcp, monkeypatch, _reply(result={"tools": []}))
    r = lm.client.post("/api/mcp/mcp-fetch/test")
    assert r.status_code == 200
    assert r.json()["message"] == "fake-3103 9.9: 0 tools"
    assert lm.client.get("/api/mcp/servers/fetch/tools").json()["count"] == 0


@pytest.mark.parametrize("info,label", [
    (None, "fetch"), ("fake", "fetch"), ([], "fetch"), ({}, "fetch"),
    ({"name": None, "version": None}, "fetch"), ({"name": "fake"}, "fake"),
])
@pytest.mark.parametrize("capabilities", [None, "tools", {"tools": {}}])
def test_odd_server_info_does_not_break_the_test(lm, mcp, info, label, capabilities):
    mcp.init_fields = {"serverInfo": info, "capabilities": capabilities}
    r = lm.client.post("/api/mcp/mcp-fetch/test")
    assert r.status_code == 200
    body = r.json()
    assert body["message"] == f"{label}: 2 tools"
    assert body["server_info"] == (info if isinstance(info, dict) else {})
    assert body["capabilities"] == (["tools"] if isinstance(capabilities, dict) else [])


@pytest.mark.parametrize("name,version,label", [
    ("n" * 500, "v" * 500, "n" * 80 + " " + "v" * 80),
    ({"a": 1}, ["x"], "fetch"),
    ("\ud800x", "\udfff", "\ufffdx \ufffd"),        # half a pair cannot be encoded
])
def test_the_label_is_short_text_that_can_be_sent(lm, mcp, name, version, label):
    mcp.init_fields = {"serverInfo": {"name": name, "version": version},
                       "capabilities": {"\ud800": 1}}
    r = lm.client.post("/api/mcp/mcp-fetch/test")
    assert r.status_code == 200
    assert r.json()["message"] == f"{label}: 2 tools"
    assert lm.client.get("/api/mcp/servers").status_code == 200


def test_an_error_that_is_plain_text_is_logged(lm, mcp, monkeypatch, caplog):
    _break_tools_list(mcp, monkeypatch, _reply(error=UPSTREAM))
    r = lm.client.post("/api/mcp/mcp-fetch/test")
    assert r.status_code == 502 and UPSTREAM not in r.text
    assert UPSTREAM in caplog.text


def test_an_unexpected_failure_says_where_to_look(lm, mcp, monkeypatch):
    from api import mcp as mod

    async def broken(self):
        raise RuntimeError(UPSTREAM)

    monkeypatch.setattr(mod.MCPSession, "initialize", broken)
    r = lm.client.post("/api/mcp/mcp-fetch/test")
    assert r.status_code == 503 and UPSTREAM not in r.text
    assert "Could not probe the MCP server" in r.json()["detail"]["message"]


def test_unusable_initialize_result_is_not_reported_as_up(lm, mcp, monkeypatch):
    from api import mcp as mod

    async def odd(self):
        return None

    monkeypatch.setattr(mod.MCPSession, "initialize", odd)
    r = lm.client.post("/api/mcp/mcp-fetch/test")
    assert r.status_code == 502
    assert "the reply to initialize holds no result" in r.json()["detail"]["message"]
    servers = lm.client.get("/api/mcp/servers").json()["servers"]
    assert {s["status"] for s in servers} == {"error"}


def test_tools_list_with_json_responses(lm, mcp):
    mcp.json_response = True
    r = lm.client.get("/api/mcp/servers/mcp-filesystem/tools")
    assert r.status_code == 200
    assert r.json() == {"server": "filesystem", "tools": [{"name": "t1"}, {"name": "t2"}], "count": 2}


# ── #138: bearer token and container-name addressing ─────────────────────────

def test_token_goes_to_every_server(lm, mcp):
    lm.client.get("/api/mcp/servers")
    assert set(mcp.authorization) == AUTH_PORTS
    for port in AUTH_PORTS:
        assert set(mcp.authorization[port]) == {f"Bearer {TOKEN}"}   # every request of the session


def test_filesystem_and_browser_without_the_token_are_rejected_not_down(lm, mcp, env_file):
    """#164: they used to be open; a client with no token now gets 401, which is not 'down'."""
    env_file.write_text("OTHER=1\n")
    for name in ("filesystem", "browser"):
        assert lm.client.post(f"/api/mcp/mcp-{name}/test").status_code == 502
        assert lm.client.get(f"/api/mcp/servers/{name}/tools").status_code == 502


def test_missing_token_is_reported_as_an_auth_error(lm, mcp, env_file):
    env_file.write_text("OTHER=1\n")
    body = lm.client.get("/api/mcp/servers").json()
    by_name = {s["name"]: s for s in body["servers"]}
    for name in ("filesystem", "browser", "code-exec", "fetch"):
        assert by_name[name]["status"] == "error" and "401" in by_name[name]["error"]
    assert lm.client.post("/api/mcp/mcp-fetch/test").status_code == 502


def test_wrong_token_is_rejected(lm, mcp, env_file):
    env_file.write_text("MCP_AUTH_TOKEN=some-other-token-0123456789\n")
    assert lm.client.get("/api/mcp/servers/code-exec/tools").status_code == 502


def test_token_is_reread_so_rotation_needs_no_restart(lm, mcp, env_file):
    env_file.write_text("MCP_AUTH_TOKEN=stale-token-0123456789abcdef\n")
    assert lm.client.post("/api/mcp/fetch/test").status_code == 502
    env_file.write_text(f"MCP_AUTH_TOKEN={TOKEN}\n")
    assert lm.client.post("/api/mcp/fetch/test").status_code == 200


def test_token_falls_back_to_the_environment(lm, mcp, env_file, monkeypatch):
    env_file.write_text("OTHER=1\n")
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    assert lm.client.post("/api/mcp/code-exec/test").status_code == 200


def test_unreadable_env_file_does_not_break_the_probe(lm, mcp, env_file, monkeypatch):
    from api import mcp as mod

    monkeypatch.setattr(mod, "read_env", lambda _p: (_ for _ in ()).throw(PermissionError("denied")))
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    assert lm.client.post("/api/mcp/fetch/test").status_code == 200


# ── one token per server (#215) ──────────────────────────────────────────────

def test_each_server_is_sent_its_own_token_only(lm, mcp, env_file):
    mcp.tokens = dict(OWN)
    env_file.write_text(f"MCP_AUTH_TOKEN={TOKEN}\n"
                        + "".join(f"{OWN_VARS[p]}={OWN[p]}\n" for p in OWN))
    body = lm.client.get("/api/mcp/servers").json()
    assert body["summary"]["up"] == 4
    for port, seen in mcp.authorization.items():
        assert set(seen) == {f"Bearer {OWN[port]}"}
    text = json.dumps(body)
    assert TOKEN not in text and not any(t in text for t in OWN.values())


@pytest.mark.parametrize("line", ["", "MCP_FETCH_TOKEN=\n"])
def test_unset_or_empty_server_token_falls_back_to_the_shared_one(lm, mcp, env_file, line):
    env_file.write_text(f"MCP_AUTH_TOKEN={TOKEN}\n{line}")
    assert lm.client.post("/api/mcp/fetch/test").status_code == 200


def test_shared_token_in_the_file_beats_a_stale_one_in_the_environment(lm, mcp, env_file, monkeypatch):
    monkeypatch.setenv("MCP_FETCH_TOKEN", "stale-token-0123456789abcdef")
    assert lm.client.post("/api/mcp/fetch/test").status_code == 200


def test_401_names_the_variable_that_was_sent(lm, mcp, env_file):
    env_file.write_text(f"MCP_AUTH_TOKEN={TOKEN}\nMCP_FETCH_TOKEN={OWN[3103]}\n")
    detail = lm.client.post("/api/mcp/fetch/test").json()["detail"]["message"]
    assert "MCP_FETCH_TOKEN" in detail and OWN[3103] not in detail


def _pipe():
    """configs/open-webui/mcp-pipe.py (its file name is not importable)."""
    import importlib.util
    pytest.importorskip("requests")
    path = Path(__file__).resolve().parents[2] / "configs" / "open-webui" / "mcp-pipe.py"
    spec = importlib.util.spec_from_file_location("mcp_pipe", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_open_webui_pipe_sends_each_server_its_own_token(monkeypatch):
    mod = _pipe()
    pipe = mod.Pipe()
    pipe.valves.mcp_servers = dict.fromkeys(mod.MCP_ENDPOINTS, True)
    variables = {"filesystem": "MCP_FILESYSTEM_TOKEN", "browser": "MCP_BROWSER_TOKEN",
                 "code_exec": "MCP_CODE_EXEC_TOKEN", "fetch": "MCP_FETCH_TOKEN"}
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    for var in variables.values():
        monkeypatch.delenv(var, raising=False)
    assert {pipe._client(s).token for s in variables} == {TOKEN}          # fallback
    for server, var in variables.items():
        monkeypatch.setenv(var, f"own-{server}-token-0123456789")
    for server in variables:
        assert pipe._client(server).token == f"own-{server}-token-0123456789"


def test_mcp_host_template_addresses_servers_by_container_name(lm, mcp, monkeypatch):
    from api import mcp as mod

    monkeypatch.setattr(mod, "MCP_HOST", "mcp-{name}")
    body = lm.client.get("/api/mcp/servers").json()
    assert {s["name"]: s["url"] for s in body["servers"]} == {
        "filesystem": "http://mcp-filesystem:3100/mcp",
        "browser": "http://mcp-browser:3101/mcp",
        "code-exec": "http://mcp-code-exec:3102/mcp",
        "fetch": "http://mcp-fetch:3103/mcp",
    }
    assert mcp.hosts == {3100: "mcp-filesystem", 3101: "mcp-browser", 3102: "mcp-code-exec", 3103: "mcp-fetch"}


def test_plain_mcp_host_is_used_for_every_server(lm, mcp, monkeypatch):
    from api import mcp as mod

    monkeypatch.setattr(mod, "MCP_HOST", "localhost")
    lm.client.get("/api/mcp/servers")
    assert set(mcp.hosts.values()) == {"localhost"}
