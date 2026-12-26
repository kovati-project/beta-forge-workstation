"""
Shared-secret auth of the MCP servers (issue #138). No container needed.

* ``BearerAuthMiddleware`` (docker/mcp/common/bearer_auth.py) is tested directly.
* server.py is started as a subprocess (it needs a socketpair standing in for the
  launcher, and a non-root uid) and driven over HTTP with the real MCP client:
  a missing or wrong token gets 401, the right one gets a working MCP session,
  and the server refuses to start without a token.

The container-level checks live in test_attacks.py (they need the built image).
"""

import asyncio
import hashlib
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

HERE = Path(__file__).resolve().parent
COMMON = HERE.parents[1] / "common"
SERVER = HERE.parent / "server.py"
sys.path.insert(0, str(COMMON))

import bearer_auth  # noqa: E402
from bearer_auth import BearerAuthMiddleware, legacy_token_from_env, token_from_env  # noqa: E402

TOKEN = "t0ken-" + "a1b2c3d4" * 6   # 54 chars
SHARED = "shared-" + "9f8e7d6c" * 6   # the pre-#215 MCP_AUTH_TOKEN
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}


# ── the middleware, in isolation ─────────────────────────────────────────────

async def _call(mw, scope):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    await mw(scope, receive, send)
    return sent


def _app():
    calls = []

    async def app(scope, receive, send):
        calls.append(scope["type"])
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

    return app, calls


def _http(auth=None, headers=()):
    h = list(headers)
    if auth is not None:
        h.append((b"authorization", auth))
    return {"type": "http", "method": "POST", "path": "/mcp", "headers": h}


def _status(sent):
    return sent[0]["status"]


@pytest.mark.parametrize("auth", [
    None,
    b"",
    b"Bearer",
    b"Bearer ",
    b"Bearer wrong",
    b"Bearer " + TOKEN.encode()[:-1],           # prefix of the token
    b"Bearer " + TOKEN.encode() + b"x",         # token plus a suffix
    b"Bearer " + TOKEN.upper().encode(),        # right length, wrong case
    b"Bearer " + b"x" * len(TOKEN),             # right length, wrong content
    b"Basic " + TOKEN.encode(),                 # wrong scheme
    TOKEN.encode(),                             # no scheme
    b"Token " + TOKEN.encode(),
])
def test_middleware_rejects_missing_or_wrong_credentials(auth):
    app, calls = _app()
    sent = asyncio.run(_call(BearerAuthMiddleware(app, TOKEN), _http(auth)))
    assert _status(sent) == 401
    assert calls == []                                       # never reached the app
    assert (b"www-authenticate", b'Bearer realm="mcp"') in sent[0]["headers"]
    assert json.loads(sent[1]["body"]) == {"error": "unauthorized"}
    assert TOKEN.encode() not in json.dumps(sent, default=str).encode()


@pytest.mark.parametrize("auth", [b"Bearer " + TOKEN.encode(), b"bearer " + TOKEN.encode(),
                                  b"BEARER " + TOKEN.encode(), b"Bearer  " + TOKEN.encode()])
def test_middleware_accepts_the_token(auth):
    app, calls = _app()
    sent = asyncio.run(_call(BearerAuthMiddleware(app, TOKEN), _http(auth)))
    assert _status(sent) == 200 and calls == ["http"]


def test_middleware_ignores_unrelated_headers_and_checks_authorization_only():
    app, calls = _app()
    scope = _http(None, headers=[(b"x-api-key", TOKEN.encode()), (b"mcp-session-id", b"abc"),
                                 (b"proxy-authorization", b"Bearer " + TOKEN.encode())])
    assert _status(asyncio.run(_call(BearerAuthMiddleware(app, TOKEN), scope))) == 401
    assert calls == []


def test_middleware_compares_in_constant_time(monkeypatch):
    seen = []
    real = bearer_auth.hmac.compare_digest

    def spy(a, b):
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(bearer_auth.hmac, "compare_digest", spy)
    app, _ = _app()
    mw = BearerAuthMiddleware(app, TOKEN)
    for auth in (b"Bearer nope", b"Bearer " + TOKEN.encode(), b"Bearer " + TOKEN.encode()[:-1]):
        asyncio.run(_call(mw, _http(auth)))
    assert len(seen) == 3
    # digests, so both sides are always 32 bytes whatever the client sent
    assert all(len(a) == len(b) == 32 for a, b in seen)
    assert seen[1] == (hashlib.sha256(TOKEN.encode()).digest(),) * 2


def test_middleware_lets_lifespan_through_and_closes_websockets():
    app, calls = _app()
    mw = BearerAuthMiddleware(app, TOKEN)
    asyncio.run(_call(mw, {"type": "lifespan"}))
    assert calls == ["lifespan"]
    sent = asyncio.run(_call(mw, {"type": "websocket", "headers": []}))
    assert sent == [{"type": "websocket.close", "code": 1008}] and calls == ["lifespan"]


def test_middleware_passes_no_other_kind_of_request_on_without_the_token():
    app, calls = _app()
    sent = asyncio.run(_call(BearerAuthMiddleware(app, TOKEN), {"type": "something-new", "headers": []}))
    assert sent == [] and calls == []


def test_middleware_refuses_a_weak_token():
    for weak in ("", "short", "x" * (bearer_auth.MIN_TOKEN_LENGTH - 1)):
        with pytest.raises(ValueError):
            BearerAuthMiddleware(_app()[0], weak)


def test_token_from_env():
    assert token_from_env({"MCP_AUTH_TOKEN": f"  {TOKEN}\n"}) == TOKEN
    for env in ({}, {"MCP_AUTH_TOKEN": ""}, {"MCP_AUTH_TOKEN": "  "}, {"MCP_AUTH_TOKEN": "short"}):
        with pytest.raises(RuntimeError, match="MCP_AUTH_TOKEN"):
            token_from_env(env)
    env = {"MCP_AUTH_TOKEN": TOKEN, "OTHER": "1"}
    assert token_from_env(env, pop=True) == TOKEN and env == {"OTHER": "1"}


# ── per-server tokens and the legacy shared token (#215) ─────────────────────

def _auth_status(mw, token, client=("172.18.0.9", 50000)):
    scope = _http(b"Bearer " + token.encode())
    scope["client"] = client
    return _status(asyncio.run(_call(mw, scope)))


def test_middleware_without_a_legacy_token_refuses_the_shared_one():
    app, calls = _app()
    mw = BearerAuthMiddleware(app, TOKEN)
    assert _auth_status(mw, SHARED) == 401 and calls == []


def test_middleware_accepts_own_and_legacy_token_but_nothing_else():
    app, _ = _app()
    mw = BearerAuthMiddleware(app, TOKEN, legacy_token=SHARED)
    assert _auth_status(mw, TOKEN) == 200
    assert _auth_status(mw, SHARED) == 200
    assert _auth_status(mw, "another-servers-token-0123456789") == 401


@pytest.mark.parametrize("legacy", ["", "short"])
def test_middleware_never_accepts_an_unusable_legacy_token(legacy):
    app, _ = _app()
    mw = BearerAuthMiddleware(app, TOKEN, legacy_token=legacy)
    assert _auth_status(mw, legacy) == 401


def test_legacy_use_is_logged_once_per_client_without_the_token(caplog):
    mw = BearerAuthMiddleware(_app()[0], TOKEN, legacy_token=SHARED)
    with caplog.at_level("WARNING", logger="mcp.auth"):
        _auth_status(mw, TOKEN)
        assert caplog.records == []                      # the own token is silent
        for _ in range(3):
            _auth_status(mw, SHARED)
        _auth_status(mw, SHARED, client=("172.18.0.10", 1))
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2 and "172.18.0.9" in messages[0] and "172.18.0.10" in messages[1]
    assert SHARED not in caplog.text and TOKEN not in caplog.text


@pytest.mark.parametrize("flag", [None, "", "1", "true", "YES", " on "])
def test_legacy_token_is_accepted_by_default_and_when_switched_on(flag):
    env = {"MCP_LEGACY_TOKEN": SHARED} | ({} if flag is None else {"MCP_ACCEPT_LEGACY_TOKEN": flag})
    assert legacy_token_from_env(env) == SHARED


@pytest.mark.parametrize("flag", ["0", "false", "No", "off", "O", "disabled"])
def test_legacy_token_is_refused_when_switched_off_or_unclear(flag):
    assert legacy_token_from_env({"MCP_LEGACY_TOKEN": SHARED, "MCP_ACCEPT_LEGACY_TOKEN": flag}) == ""


def test_legacy_token_is_popped_even_when_switched_off():
    env = {"MCP_LEGACY_TOKEN": SHARED, "MCP_ACCEPT_LEGACY_TOKEN": "0"}
    legacy_token_from_env(env, pop=True)
    assert "MCP_LEGACY_TOKEN" not in env
    assert legacy_token_from_env({}) == ""


# ── server.py, started for real ──────────────────────────────────────────────

pytestmark_server = pytest.mark.skipif(os.getuid() == 0, reason="server.py refuses to run as root")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start(env_token, **extra):
    port = _free_port()
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    env = {k: v for k, v in os.environ.items()
           if k not in ("MCP_AUTH_TOKEN", "MCP_LEGACY_TOKEN", "MCP_ACCEPT_LEGACY_TOKEN")}
    env.update(MCP_HOST="127.0.0.1", MCP_PORT=str(port), LAUNCHER_FD=str(theirs.fileno()),
               PYTHONPATH=str(COMMON), **extra)
    if env_token is not None:
        env["MCP_AUTH_TOKEN"] = env_token
    proc = subprocess.Popen([sys.executable, str(SERVER)], env=env, pass_fds=[theirs.fileno()],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    theirs.close()
    return proc, ours, port


def _serve(**extra):
    proc, ours, port = _start(TOKEN, **extra)
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"server exited early:\n{proc.stdout.read()}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("server did not start")
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        ours.close()
        if proc.stdout:
            proc.stdout.close()


@pytest.fixture
def server():
    yield from _serve()


@pytestmark_server
@pytest.mark.parametrize("accept, expected", [("1", 200), ("0", 401)])
def test_server_accepts_the_shared_token_only_while_told_to(accept, expected):
    serving = _serve(MCP_LEGACY_TOKEN=SHARED, MCP_ACCEPT_LEGACY_TOKEN=accept)
    url = next(serving)
    try:
        assert _request(url, auth=f"Bearer {SHARED}")[0] == expected
        assert _request(url, auth=f"Bearer {TOKEN}")[0] == 200
    finally:
        serving.close()


def _request(url, method="POST", auth=None, body=INIT):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if auth is not None:
        headers["Authorization"] = auth
    data = json.dumps(body).encode() if method == "POST" else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers)


@pytestmark_server
@pytest.mark.parametrize("auth", [None, "", "Bearer", "Bearer wrong-token-wrong-token",
                                  "Bearer " + TOKEN[:-1], "Basic " + TOKEN, TOKEN])
@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
def test_server_returns_401_without_the_right_token(server, method, auth):
    status, headers = _request(server, method, auth)
    assert status == 401
    assert {k.lower(): v for k, v in headers.items()}.get("www-authenticate") == 'Bearer realm="mcp"'


@pytestmark_server
def test_server_accepts_the_token_and_serves_mcp(server):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(server, headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                info = await s.initialize()
                tools = await s.list_tools()
                return info.serverInfo.name, [t.name for t in tools.tools]

    assert asyncio.run(asyncio.wait_for(go(), 30)) == ("code-exec", ["run_python"])


@pytestmark_server
def test_server_mcp_client_without_token_cannot_connect(server):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(server) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()

    with pytest.raises(BaseException):
        asyncio.run(asyncio.wait_for(go(), 30))


@pytestmark_server
def test_server_still_checks_the_host_header_after_auth(server):
    req = urllib.request.Request(server, data=json.dumps(INIT).encode(), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {TOKEN}", "Host": "evil.example"})
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req, timeout=15)
    assert exc.value.code in (400, 421)


@pytestmark_server
@pytest.mark.parametrize("env_token", [None, "", "   ", "short"])
def test_server_refuses_to_start_without_a_usable_token(env_token):
    proc, ours, port = _start(env_token)
    try:
        out, _ = proc.communicate(timeout=30)
    finally:
        ours.close()
    assert proc.returncode not in (0, None)
    assert "MCP_AUTH_TOKEN" in out
    with pytest.raises(OSError):                      # and nothing is listening
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
