"""
The time limits of the Caddy front door, against a REAL Caddy (tests/caddy_harness.py
runs the whole Caddyfile.security, global options included, with stand-in upstreams):
idle limits on a stalled upload or download, a response limit on the sign-in check, and
a grace period on stop that does not cut anything on a reload
(docs/runbooks/caddy-subpaths.md, "Time limits"). Skipped without a caddy binary
(CADDY_BIN, or `caddy` on PATH).

Where waiting out a real limit would take minutes, the test shortens that limit in the
file it runs (SHORT below); the logic is the same, only the number differs. The real
numbers are checked in Caddy's own reading of the file, and by the test that stalls for
longer than Caddy's default of one minute.
"""

import http.client
import re
import socket
import threading
import time

import pytest

from caddy_harness import CADDYFILE, REPO, Upstream, WholeFile, adapted, caddy_binary, containers

needs_caddy = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

IDLE, IDLE_SHORT = 3, ("read_body_idle 10m", "write_idle 1h")
SHORT = [(IDLE_SHORT[0], f"read_body_idle {IDLE}s"), (IDLE_SHORT[1], f"write_idle {IDLE}s"),
         ("response_header_timeout 90s", f"response_header_timeout {IDLE}s")]
DOWNLOAD = 64 * 1024 * 1024      # far more than the socket buffers on the way hold
BODY = 2_000_000


# ── stand-ins ───────────────────────────────────────────────────────────────

HOLD = threading.Event()         # set at the end: lets go of every answer that waits
RECEIVED = {}                    # upload path -> bytes of the body that arrived
SEEN = []                        # paths of the requests that reached an app


def _reply(handler, status, body=b"", headers=()):
    handler.send_response(status)
    for name, value in headers:
        handler.send_header(name, value)
    # said aloud, or Caddy may send its next request down the connection as it closes
    handler.send_header("Connection", "close")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _param(path, name, default=0.0):
    found = re.search(rf"[?&]{name}=([\d.]+)", path)
    return float(found.group(1)) if found else default


def _authentik(handler):
    """The sign-in check. The cookie says how it behaves: `session=ok` at once,
    `session=slow<seconds>` after that long, `session=hang` never."""
    cookie = handler.headers.get("Cookie") or ""
    if "session=hang" in cookie:
        HOLD.wait(120)
        handler.close_connection = True
        return True
    slow = re.search(r"session=slow(\d+)", cookie)
    if slow:
        HOLD.wait(int(slow.group(1)))
    _reply(handler, 200 if "session=" in cookie else 401, headers=[("X-Authentik-Groups", "authentik Admins")])
    return True


def _app(handler):
    handler.protocol_version = "HTTP/1.1"
    handler.close_connection = True
    path = handler.path
    SEEN.append(path)
    if (handler.headers.get("Upgrade") or "").lower() == "websocket":
        handler.send_response(101)
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.end_headers()
        while data := handler.rfile.read1(4096):
            handler.wfile.write(data.upper())
    elif handler.command == "POST":
        size = int(handler.headers.get("Content-Length") or 0)
        RECEIVED[path] = len(handler.rfile.read(size))
        _reply(handler, 200, b"got %d" % RECEIVED[path])
    elif "/download" in path:
        handler.send_response(200)
        handler.send_header("Connection", "close")
        handler.send_header("Content-Length", str(DOWNLOAD))
        handler.end_headers()
        block = bytes(65536)
        for _ in range(DOWNLOAD // len(block)):
            handler.wfile.write(block)
    elif "/sse" in path:        # one event, `quiet` seconds of nothing, one more
        handler.send_response(200)
        handler.send_header("Connection", "close")
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        handler.wfile.write(b"b\r\ndata: one\n\n\r\n")
        HOLD.wait(_param(path, "quiet"))
        handler.wfile.write(b"b\r\ndata: two\n\n\r\n0\r\n\r\n")
    else:
        HOLD.wait(_param(path, "slow"))
        _reply(handler, 200, b"ok")
    return True


def _front(handler):
    if handler.path.startswith("/outpost.goauthentik.io/auth/caddy"):
        return _authentik(handler)
    return _app(handler)


def _caddy(**options):
    # one stand-in for every app: they are told apart by the path
    caddy = WholeFile(dict.fromkeys(containers(), Upstream("app", _app)), **options)
    caddy.authentik.stop()
    caddy.authentik = Upstream("authentik", _front)
    return caddy


def _stop(caddy):
    for up in set(caddy.upstreams.values()):
        up.stop()


@pytest.fixture(scope="module", autouse=True)
def release_held_answers():
    HOLD.clear()
    yield
    HOLD.set()


@pytest.fixture(scope="module")
def short():
    """The file with its limits shortened to IDLE seconds."""
    caddy = _caddy(edits=SHORT)
    with caddy:
        yield caddy
    _stop(caddy)


# ── clients ─────────────────────────────────────────────────────────────────

def _head(site, method, path, cookie="session=ok", extra=""):
    return (f"{method} {path} HTTP/1.1\r\nHost: ai.local:{site.port}\r\nCookie: {cookie}\r\n"
            f"{extra}\r\n").encode()


def upload(site, pause, path="/grafana/upload"):
    """Send half a body, stall for `pause` seconds, send the rest. Status, or None if cut."""
    with socket.create_connection(("127.0.0.1", site.port), timeout=30) as sock:
        sock.sendall(_head(site, "POST", path, extra=f"Content-Length: {BODY}\r\nConnection: close\r\n"))
        sock.sendall(bytes(BODY // 2))
        time.sleep(pause)
        try:
            sock.sendall(bytes(BODY - BODY // 2))
            line = sock.makefile("rb").readline()
        except OSError:
            return None
        return int(line.split()[1]) if line else None


def download(site, pause):
    """Read a little of a large answer, stall for `pause` seconds, read on. Bytes of body read."""
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        sock.settimeout(30)
        sock.connect(("127.0.0.1", site.port))
        sock.sendall(_head(site, "GET", "/grafana/download", extra="Connection: close\r\n"))
        reader = sock.makefile("rb")
        assert reader.readline().split()[1] == b"200"
        while reader.readline() not in (b"\r\n", b""):
            pass
        got = len(reader.read(65536))
        time.sleep(pause)
        try:
            while data := reader.read(1 << 20):
                got += len(data)
        except OSError:
            pass
        return got


def get(site, path, cookie="session=ok", port=None, host="ai.local"):
    conn = http.client.HTTPConnection("127.0.0.1", port or site.port, timeout=60)
    try:
        conn.request("GET", path, headers={"Host": f"{host}:{port or site.port}", "Cookie": cookie})
        response = conn.getresponse()
        return response.status, response.read(), response.headers
    finally:
        conn.close()


def together(**calls):
    """Run the calls at the same time; {name: result}."""
    results = {}
    threads = [threading.Thread(target=lambda n=n, c=c: results.__setitem__(n, c()), daemon=True)
               for n, c in calls.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(150)
    return results


# ── the numbers in the file ─────────────────────────────────────────────────

def _proxies(node):
    if isinstance(node, dict):
        if node.get("handler") == "reverse_proxy":
            yield node
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from _proxies(item)


@needs_caddy
def test_every_server_has_the_idle_limits_and_no_overall_one():
    servers = adapted()["apps"]["http"]["servers"].values()
    assert sorted(s["listen"][0] for s in servers) == [":2021", ":443", ":80"]
    for server in servers:
        assert server["read_idle_timeout"] == 10 * 60 * 10**9, server["listen"]
        assert server["write_idle_timeout"] == 60 * 60 * 10**9, server["listen"]
        # nothing bounds a whole transfer or answer; request headers keep Caddy's minute
        assert not {"read_timeout", "write_timeout", "read_header_timeout"} & set(server)


@needs_caddy
def test_the_grace_period_is_below_dockers_stop_time():
    grace = adapted()["apps"]["http"]["grace_period"] / 10**9
    assert grace == 5
    compose = (REPO / "docker" / "compose.caddy.yml").read_text(encoding="utf-8")
    assert "stop_grace_period" not in compose, "compare grace_period with it"
    assert grace < 10                    # Docker's default stop time


@needs_caddy
def test_every_sign_in_check_has_a_response_limit_and_no_app_has_one():
    proxies = list(_proxies(adapted()["apps"]["http"]))
    checks = [p for p in proxies if p.get("rewrite", {}).get("uri") == "/outpost.goauthentik.io/auth/caddy"]
    assert len(checks) == len(re.findall(r"^\s*import authentik_forward_auth ",
                                         CADDYFILE.read_text(encoding="utf-8"), re.M))
    assert {p["transport"].get("response_header_timeout") for p in checks} == {90 * 10**9}
    # an app may take as long as it likes to start its answer (a model, a long poll)
    assert not [p for p in proxies if p not in checks and "response_header_timeout" in p.get("transport", {})]


# ── real time: longer than Caddy's default minute ──────────────────────────

@needs_caddy
def test_with_the_real_limits_a_stall_of_over_a_minute_is_no_cut():
    """About 70 s. Upload and download stall past Caddy's default idle limit; a sign-in
    check answers after 40 s."""
    caddy = _caddy()
    with caddy:
        got = together(upload=lambda: upload(caddy, 65), download=lambda: download(caddy, 65),
                       check=lambda: get(caddy, "/grafana/", cookie="session=slow40")[:2])
    _stop(caddy)
    assert got == {"upload": 200, "download": DOWNLOAD, "check": (200, b"ok")}


# ── the idle limits (shortened) ─────────────────────────────────────────────

@needs_caddy
def test_a_short_stall_passes_and_a_long_one_lets_the_client_go(short):
    got = together(up=lambda: upload(short, 0.5, "/grafana/upload?short"),
                   up_stuck=lambda: upload(short, IDLE + 4, "/grafana/upload?stuck"),
                   down=lambda: download(short, 0.5), down_stuck=lambda: download(short, IDLE + 4))
    assert got["up"] == 200 and RECEIVED["/grafana/upload?short"] == BODY
    assert got["down"] == DOWNLOAD
    assert got["up_stuck"] != 200
    assert got["down_stuck"] < DOWNLOAD


@needs_caddy
def test_quiet_streams_slow_answers_and_websockets_outlast_the_idle_limits(short):
    def websocket():
        with socket.create_connection(("127.0.0.1", short.port), timeout=30) as sock:
            sock.sendall(_head(short, "GET", "/grafana/api/live/ws",
                               extra="Upgrade: websocket\r\nConnection: Upgrade\r\n"))
            reader = sock.makefile("rb")
            assert reader.readline().split()[1] == b"101"
            while reader.readline() not in (b"\r\n", b""):
                pass
            time.sleep(IDLE + 2)
            sock.sendall(b"ping")
            return reader.read(4)

    got = together(stream=lambda: get(short, f"/grafana/sse?quiet={IDLE + 2}")[:2],
                   answer=lambda: get(short, f"/grafana/x?slow={IDLE + 2}")[:2], socket=websocket)
    assert got == {"stream": (200, b"data: one\n\ndata: two\n\n"), "answer": (200, b"ok"), "socket": b"PING"}


@needs_caddy
def test_the_redirect_and_metrics_ports_still_answer(short):
    status, _, headers = get(short, "/a?b=1", port=short.http_port)
    assert (status, headers["Location"]) == (301, "https://ai.local/a?b=1")
    status, body, _ = get(short, "/metrics", port=short.metrics_port)
    assert status == 200 and b"caddy_http_requests_total" in body


# ── the sign-in check (shortened) ───────────────────────────────────────────

@needs_caddy
@pytest.mark.parametrize("path", ["/grafana/hung", "/v1/hung"])
def test_a_sign_in_check_that_never_answers_ends_refused(short, path):
    start = time.monotonic()
    status, body, _ = get(short, path, cookie="session=hang")
    assert (status, body) == (504, b"")
    assert IDLE - 0.5 < time.monotonic() - start < IDLE + 10
    assert not [p for p in SEEN if "hung" in p]                  # nothing reached the app
    assert get(short, "/grafana/after", cookie="session=ok")[:2] == (200, b"ok")
    assert "/grafana/after" in SEEN


@needs_caddy
def test_a_sign_in_check_inside_the_limit_passes(short):
    assert get(short, "/grafana/", cookie="session=slow1")[:2] == (200, b"ok")


# ── stop and reload ─────────────────────────────────────────────────────────

@needs_caddy
def test_an_open_stream_does_not_keep_caddy_from_stopping():
    """The real grace period: Caddy must be gone before Docker's 10 s stop time."""
    caddy = _caddy()
    with caddy:
        conn = http.client.HTTPConnection("127.0.0.1", caddy.port, timeout=30)
        conn.request("GET", "/grafana/sse?quiet=60",
                     headers={"Host": f"ai.local:{caddy.port}", "Cookie": "session=ok"})
        assert conn.getresponse().readline() == b"data: one\n"
        caddy.proc.terminate()
        caddy.proc.wait(9)
        conn.close()
    _stop(caddy)


@needs_caddy
def test_a_reload_cuts_no_upload_download_stream_or_answer():
    """The grace period is shortened to 1 s; everything below goes on for 5 s after the
    reload was asked for."""
    caddy = _caddy(edits=[("grace_period 5s", "grace_period 1s")], admin=True)
    with caddy:
        def reload():
            time.sleep(1)                # the transfers are under way
            start = time.monotonic()
            caddy.reload([('respond "OK" 200', 'respond "reloaded" 200')])
            took = time.monotonic() - start
            return took < 3, get(caddy, "/.health")[1]

        got = together(upload=lambda: upload(caddy, 6), download=lambda: download(caddy, 6),
                       stream=lambda: get(caddy, "/grafana/sse?quiet=6")[:2],
                       answer=lambda: get(caddy, "/grafana/x?slow=6")[:2], reload=reload)
    _stop(caddy)
    assert got == {"upload": 200, "download": DOWNLOAD, "stream": (200, b"data: one\n\ndata: two\n\n"),
                   "answer": (200, b"ok"), "reload": (True, b"reloaded")}
