"""
mcp-browser bearer auth (issue #164): auth-proxy.mjs in front of Playwright MCP.

Runs the real proxy under node, with stub_upstream.py standing in for Playwright
MCP (it takes --host and --port like Playwright does). Same accept/reject cases
as the python middleware tests (code-exec/tests/test_auth.py), because the proxy
is a second implementation of the same rules. Needs `node` (skipped without it);
the checks against the real image are in test_browser_container.py.
"""

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

HERE = Path(__file__).resolve().parent
PROXY = HERE.parent / "auth-proxy.mjs"
STUB = HERE / "stub_upstream.py"

TOKEN = "t0ken-" + "9f8e7d6c" * 6
INIT = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
BAD_CREDENTIALS = [
    None,
    "",
    "Bearer",
    "Bearer ",
    "Bearer wrong",
    "Bearer " + TOKEN[:-1],             # prefix of the token
    "Bearer " + TOKEN + "x",            # token plus a suffix
    "Bearer " + TOKEN.upper(),          # right length, wrong case
    "Bearer " + "x" * len(TOKEN),       # right length, wrong content
    "Basic " + TOKEN,                   # wrong scheme
    TOKEN,                              # no scheme
    "Token " + TOKEN,
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start(env_token, *, upstream=None, extra=(), env_extra=None):
    """Start the proxy. ``upstream``: the command it wraps (default: the stub)."""
    listen, up = _free_port(), _free_port()
    env = {k: v for k, v in os.environ.items()
           if k not in ("MCP_AUTH_TOKEN", "MCP_LEGACY_TOKEN", "MCP_ACCEPT_LEGACY_TOKEN")}
    env.update(env_extra or {})
    if env_token is not None:
        env["MCP_AUTH_TOKEN"] = env_token
    # What compose passes as `command:` comes after `--`; the proxy must still
    # force the loopback bind, whatever those options say.
    command = upstream or [sys.executable, str(STUB), "--host=0.0.0.0", f"--port={listen}", *extra]
    proc = subprocess.Popen(
        [NODE, str(PROXY), "--listen-port", str(listen), "--upstream-port", str(up), "--", *command],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return proc, listen, up


def _wait_listening(proc, port):
    deadline = time.time() + 30
    while time.time() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"proxy exited early:\n{proc.stdout.read()}")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            time.sleep(0.05)
    pytest.fail("proxy did not start")


def _stop(proc):
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    if proc.stdout:
        proc.stdout.close()


def _wait_upstream(port):
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            if _request(port, "POST", "/mcp", "Bearer " + TOKEN)[0] == 200:
                return
        except OSError:
            pass
        time.sleep(0.05)
    pytest.fail("upstream stub did not start")


@pytest.fixture
def proxy():
    proc, listen, up = _start(TOKEN)
    try:
        _wait_listening(proc, listen)
        _wait_upstream(listen)
        yield listen
    finally:
        _stop(proc)


def _request(port, method, path, auth, *, body=None, headers=None, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if auth is not None:
        h["Authorization"] = auth
    if host:
        h["Host"] = host
    h.update(headers or {})
    if body is None and method == "POST":
        body = INIT
    conn.request(method, path, body, h)
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r.status, data, r


@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
@pytest.mark.parametrize("auth", BAD_CREDENTIALS)
def test_requests_without_the_right_token_get_401(proxy, method, auth):
    status, data, resp = _request(proxy, method, "/mcp", auth)
    assert status == 401
    assert json.loads(data) == {"error": "unauthorized"}
    assert resp.getheader("WWW-Authenticate") == 'Bearer realm="mcp"'
    assert TOKEN.encode() not in data


@pytest.mark.parametrize("path", ["/sse", "/mcp", "/", "/anything", "/message?sessionId=1"])
def test_every_path_is_protected(proxy, path):
    assert _request(proxy, "GET", path, None)[0] == 401
    assert _request(proxy, "GET", path, "Bearer nope")[0] == 401


def test_unauthenticated_requests_never_reach_the_upstream(proxy):
    # A flood of bad requests, then a good one: the upstream only saw the good one.
    for _ in range(20):
        assert _request(proxy, "POST", "/mcp", "Bearer nope")[0] == 401
    status, data, _ = _request(proxy, "POST", "/mcp", "Bearer " + TOKEN)
    assert status == 200 and json.loads(data)["body_length"] == len(INIT)


@pytest.mark.parametrize("auth", ["Bearer " + TOKEN, "bearer " + TOKEN, "BEARER " + TOKEN, "Bearer  " + TOKEN])
def test_the_token_is_accepted(proxy, auth):
    assert _request(proxy, "POST", "/mcp", auth)[0] == 200


def test_authorization_is_checked_not_other_headers(proxy):
    status, _, _ = _request(proxy, "POST", "/mcp", None, headers={
        "X-Api-Key": TOKEN, "Proxy-Authorization": "Bearer " + TOKEN, "Mcp-Session-Id": "abc"})
    assert status == 401


def test_the_upstream_does_not_see_the_token_or_the_credential(proxy):
    _, data, _ = _request(proxy, "POST", "/mcp", "Bearer " + TOKEN, host="mcp-browser:3101")
    seen = json.loads(data)
    assert seen["authorization"] is None                 # credential stripped
    assert "MCP_AUTH_TOKEN" not in seen["env_names"]     # not inherited by the child
    assert seen["host"] == "mcp-browser:3101"            # Playwright's own Host check still applies
    assert TOKEN not in data.decode()


def test_the_upstream_is_forced_onto_loopback_and_the_internal_port():
    # The command line (compose `command:`) asks for 0.0.0.0 and the public
    # port; the proxy's own options come last and win.
    proc, listen, up = _start(TOKEN)
    try:
        _wait_listening(proc, listen)
        _wait_upstream(listen)
        _, data, _ = _request(listen, "POST", "/mcp", "Bearer " + TOKEN)
        argv = json.loads(data)["argv"]
        assert argv[-4:] == ["--host", "127.0.0.1", "--port", str(up)]
        assert argv[:2] == ["--host=0.0.0.0", f"--port={listen}"]
        # the stub really bound where the proxy said: loopback, internal port
        socket.create_connection(("127.0.0.1", up), timeout=2).close()
    finally:
        _stop(proc)


def test_large_and_chunked_bodies_pass_through(proxy):
    big = "x" * (3 * 1024 * 1024)
    status, data, _ = _request(proxy, "POST", "/mcp", "Bearer " + TOKEN, body=big)
    assert status == 200 and json.loads(data)["body_length"] == len(big)

    conn = http.client.HTTPConnection("127.0.0.1", proxy, timeout=15)
    conn.request("POST", "/mcp", iter([b"abc", b"defgh"]), {
        "Authorization": "Bearer " + TOKEN, "Transfer-Encoding": "chunked", "Content-Type": "application/json"},
                 encode_chunked=True)
    r = conn.getresponse()
    assert r.status == 200 and json.loads(r.read())["body_length"] == 8


def test_sse_streams_without_buffering(proxy):
    conn = http.client.HTTPConnection("127.0.0.1", proxy, timeout=15)
    conn.request("GET", "/sse", headers={"Authorization": "Bearer " + TOKEN, "Accept": "text/event-stream"})
    r = conn.getresponse()
    assert r.status == 200 and r.getheader("Content-Type") == "text/event-stream"
    t0 = time.time()
    assert r.readline() == b"data: first\n"
    assert time.time() - t0 < 0.7                    # arrived before the stub's pause ended
    r.readline()
    assert r.readline() == b"data: second\n"


def test_a_client_that_disconnects_mid_stream_does_not_hurt_the_proxy(proxy):
    for _ in range(5):
        conn = http.client.HTTPConnection("127.0.0.1", proxy, timeout=15)
        conn.request("GET", "/sse", headers={"Authorization": "Bearer " + TOKEN})
        r = conn.getresponse()
        r.readline()
        conn.close()
    assert _request(proxy, "POST", "/mcp", "Bearer " + TOKEN)[0] == 200


@pytest.mark.parametrize("token", [TOKEN, None])
def test_protocol_upgrades_are_not_tunnelled(proxy, token):
    s = socket.create_connection(("127.0.0.1", proxy), timeout=5)
    auth = f"Authorization: Bearer {token}\r\n" if token else ""
    s.sendall(f"GET /mcp HTTP/1.1\r\nHost: x\r\n{auth}Connection: Upgrade\r\nUpgrade: websocket\r\n\r\n".encode())
    assert s.recv(1024) == b""                       # closed, no 101
    s.close()


def test_502_while_the_upstream_is_not_listening():
    # An upstream that never opens its port: the proxy answers 502 to a good
    # token and 401 to a bad one, and does not crash.
    proc, listen, _ = _start(TOKEN, upstream=[sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        _wait_listening(proc, listen)
        assert _request(listen, "POST", "/mcp", "Bearer " + TOKEN)[0] == 502
        assert _request(listen, "POST", "/mcp", "Bearer nope")[0] == 401
        assert proc.poll() is None
    finally:
        _stop(proc)


@pytest.mark.parametrize("env_token", [None, "", "   ", "short"])
def test_refuses_to_start_without_a_usable_token(env_token):
    proc, listen, _ = _start(env_token)
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode not in (0, None)
    assert "MCP_AUTH_TOKEN" in out
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", listen), timeout=1).close()


def test_exits_when_the_upstream_exits():
    # Fail closed, and let the restart policy bring both back together.
    proc, _, _ = _start(TOKEN, upstream=[sys.executable, "-c", "import sys; sys.exit(3)"])
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode == 3
    assert "exited" in out


def test_exits_when_the_upstream_cannot_be_started():
    proc, _, _ = _start(TOKEN, upstream=["/nonexistent/playwright"])
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode not in (0, None)
    assert "cannot start" in out


def test_sigterm_stops_proxy_and_upstream():
    proc, listen, up = _start(TOKEN)
    try:
        _wait_listening(proc, listen)
        _wait_upstream(listen)
        proc.terminate()
        proc.wait(15)
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", up), timeout=1).close()
    finally:
        _stop(proc)


@pytest.mark.parametrize("argv", [["--bogus", "1", "--", "true"], ["--listen-port", "abc", "--", "true"],
                                  ["--listen-port", "5", "--upstream-port", "5", "--", "true"], []])
def test_bad_command_lines_are_refused(argv):
    env = dict(os.environ, MCP_AUTH_TOKEN=TOKEN)
    r = subprocess.run([NODE, str(PROXY), *argv], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 1


# ── per-server token plus the legacy shared one (#215) ───────────────────────

SHARED = "shared-" + "9f8e7d6c" * 6


@pytest.mark.parametrize("env_extra, expected", [
    ({}, 401),                                                           # no legacy token passed
    ({"MCP_LEGACY_TOKEN": SHARED}, 200),                                 # default: accepted
    ({"MCP_LEGACY_TOKEN": SHARED, "MCP_ACCEPT_LEGACY_TOKEN": "1"}, 200),
    ({"MCP_LEGACY_TOKEN": SHARED, "MCP_ACCEPT_LEGACY_TOKEN": "0"}, 401),
    ({"MCP_LEGACY_TOKEN": SHARED, "MCP_ACCEPT_LEGACY_TOKEN": "nope"}, 401),
])
def test_the_shared_token_is_accepted_until_switched_off(env_extra, expected):
    proc, listen, _ = _start(TOKEN, env_extra=env_extra)
    try:
        _wait_listening(proc, listen)
        _wait_upstream(listen)
        assert _request(listen, "POST", "/mcp", "Bearer " + SHARED)[0] == expected
        status, data, _ = _request(listen, "POST", "/mcp", "Bearer " + TOKEN)
        assert status == 200
        assert "MCP_LEGACY_TOKEN" not in json.loads(data)["env_names"]   # not inherited
        proc.terminate()
        out, _ = proc.communicate(timeout=15)
        assert SHARED not in out and TOKEN not in out
        assert ("used the shared MCP_AUTH_TOKEN" in out) is (expected == 200)
    finally:
        _stop(proc)


def test_a_weak_shared_token_is_never_accepted():
    """As test_middleware_never_accepts_an_unusable_legacy_token: both the
    reading of the variable and the check itself refuse an empty or short one."""
    script = f"""
      import {{ makeAuthorizer, legacyTokenFromEnv }} from {json.dumps(PROXY.as_uri())};
      const out = ['', 'short', 'x'.repeat(15)].map((legacy) => [
        legacyTokenFromEnv({{ MCP_LEGACY_TOKEN: legacy }}),
        makeAuthorizer({json.dumps(TOKEN)}, legacy)('Bearer ' + legacy),
      ]);
      console.log(JSON.stringify(out));
    """
    r = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [["", False]] * 3


@pytest.fixture
def own_upstream():
    """(the proxy, its port, a listening socket where Playwright MCP would be)."""
    proc, listen, up = _start(TOKEN, upstream=[sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        with socket.create_server(("127.0.0.1", up)) as upstream:
            upstream.settimeout(10)
            _wait_listening(proc, listen)
            yield proc, listen, upstream
    finally:
        _stop(proc)


def _accept(upstream):
    conn, _ = upstream.accept()
    conn.settimeout(10)
    conn.recv(65536)
    return conn


@pytest.mark.parametrize("answer, error", [
    # accepted by Node's parser, refused by writeHead
    (b"HTTP/1.1 099 Weird\r\nContent-Length: 2\r\n\r\nok", http.client.RemoteDisconnected),
    # the connection ends in the middle of the body
    (b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\npartial", http.client.IncompleteRead),
], ids=["invalid-status", "cut-off"])
def test_a_broken_upstream_response_is_dropped_and_the_proxy_keeps_serving(own_upstream, answer, error):
    proc, listen, upstream = own_upstream

    def serve():
        conn = _accept(upstream)
        conn.sendall(answer)
        time.sleep(0.2)
        conn.close()

    server = threading.Thread(target=serve, daemon=True)
    server.start()
    with pytest.raises(error):                       # a time-out here would mean it hangs
        _request(listen, "POST", "/mcp", "Bearer " + TOKEN)
    server.join(10)
    time.sleep(0.2)
    assert proc.poll() is None
    assert _request(listen, "POST", "/mcp", "Bearer nope")[0] == 401


def test_a_client_that_goes_away_closes_its_upstream_request(own_upstream):
    proc, listen, upstream = own_upstream
    client = http.client.HTTPConnection("127.0.0.1", listen, timeout=10)
    client.request("GET", "/sse", headers={"Authorization": "Bearer " + TOKEN})
    conn = _accept(upstream)
    try:
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: first\n\n")
        response = client.getresponse()
        assert response.readline() == b"data: first\n"
        response.close()
        client.close()
        assert conn.recv(4096) == b""                # not left open for the life of the server
    finally:
        conn.close()
    assert proc.poll() is None
