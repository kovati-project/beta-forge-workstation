"""
/api/mcp/* — probes the MCP servers over streamable HTTP.

A fake MCP server (httpx.MockTransport) stands in for the containers. It
behaves like mcp-proxy / FastMCP: POST /mcp only, requires the streamable-HTTP
Accept header, answers ``initialize`` as SSE with an Mcp-Session-Id, and rejects
later requests that do not carry that session id.
"""

import json

import httpx
import pytest

SESSION = "sess-123"
TOKEN = "mcp-token-0123456789abcdef"
AUTH_PORTS = {3100, 3101, 3102, 3103}   # all four servers require the bearer token (#138, #164)


class FakeMCP:
    def __init__(self, json_response=False, down=()):
        self.json_response = json_response
        self.down = set(down)
        self.calls = []
        self.hosts = {}            # port -> Host name the request was addressed to
        self.authorization = {}    # port -> every Authorization header seen (None if absent)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        port = request.url.port
        if port in self.down:
            raise httpx.ConnectError("refused", request=request)
        self.hosts[port] = request.url.host
        self.authorization.setdefault(port, []).append(request.headers.get("authorization"))
        if port in AUTH_PORTS and request.headers.get("authorization") != f"Bearer {TOKEN}":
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
                      "serverInfo": {"name": f"fake-{port}", "version": "9.9"}}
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
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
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
