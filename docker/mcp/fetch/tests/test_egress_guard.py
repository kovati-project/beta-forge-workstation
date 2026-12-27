"""
mcp-fetch egress guard (issue #272): egress_guard.py refuses connections to
anything but public addresses, whatever opens them, redirects included.

Unit tests, no container. The image build checks that the fetch venv loads the
guard; the CI workflow also checks it in the running container.
"""

import errno
import http.server
import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import egress_guard  # noqa: E402  (installs the guard on import)

egress_guard.uninstall()   # this test process needs loopback; each test turns it on itself


@pytest.fixture
def guard():
    egress_guard.install()
    try:
        yield egress_guard
    finally:
        egress_guard.uninstall()


BLOCKED = [
    "127.0.0.1", "127.255.255.254", "0.0.0.0", "10.0.0.1", "172.16.0.1", "172.18.0.5", "172.31.255.255",
    "192.168.1.104", "169.254.169.254", "100.64.0.1", "100.127.255.255", "224.0.0.1", "239.255.255.250",
    "255.255.255.255", "240.0.0.1", "192.0.2.1", "198.18.0.1", "203.0.113.9",
    "::", "::1", "fe80::1", "fe80::1%eth0", "fc00::1", "fd12:3456::1", "ff02::1",
    "::ffff:127.0.0.1", "::ffff:10.1.2.3", "::ffff:169.254.169.254", "64:ff9b::a00:1", "2002:a00:1::1",
    "2001:0:4136:e378::1", "2001:db8::1", "192.0.0.9", "192.88.99.1",
    # IETF protocol assignments (2001::/23), some of which ipaddress calls global
    "2001:1::1", "2001:3::1", "2001:4:112::1", "2001:20::1", "2001:30::1", "2001:1ff:ffff::1",
    # outside global unicast (2000::/3): site-local, IPv4-compatible and -translated, unassigned
    "fec0::1", "::7f00:1", "::a00:1", "::ffff:0:a00:1", "100::1", "4000::1", "5f00::1", "3fff::1",
    "localhost", "mcp-filesystem", "", "not an ip",
]
ALLOWED = ["1.1.1.1", "8.8.8.8", "93.184.215.14", "172.15.255.255", "172.32.0.1", "100.128.0.1",
           "2606:4700:4700::1111", "2001:200::1", "2a00:1450:4001:81d::200e", "::ffff:8.8.8.8"]


@pytest.mark.parametrize("host", BLOCKED)
def test_non_public_addresses_are_blocked(host):
    assert egress_guard.is_blocked(host)


@pytest.mark.parametrize("host", ALLOWED)
def test_public_addresses_are_allowed(host):
    assert not egress_guard.is_blocked(host)


@pytest.fixture
def server():
    """A loopback HTTP server: GET / redirects to the URL in the class attribute, /ok answers 200."""
    class Handler(http.server.BaseHTTPRequestHandler):
        redirect_to = None
        hits = []

        def log_message(self, *args):
            pass

        def do_GET(self):
            Handler.hits.append(self.path)
            if self.path == "/" and Handler.redirect_to:
                self.send_response(302)
                self.send_header("Location", Handler.redirect_to)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv, Handler
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_listening_loopback_server_is_refused(guard, server):
    srv, handler = server
    port = srv.server_address[1]
    with pytest.raises(PermissionError, match="#272"):
        socket.create_connection(("127.0.0.1", port), timeout=2)
    with pytest.raises(PermissionError):
        socket.create_connection(("localhost", port), timeout=2)
    s = socket.socket()
    try:
        assert s.connect_ex(("127.0.0.1", port)) == errno.EACCES
    finally:
        s.close()
    assert handler.hits == []                       # nothing reached it


def test_a_host_name_is_checked_on_every_address_it_resolves_to(guard, monkeypatch):
    # A name with one public and one private answer is refused as a whole.
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 80))])
    s = socket.socket()
    try:
        with pytest.raises(PermissionError):
            s.connect(("mixed.example", 80))
    finally:
        s.close()


def test_a_name_is_connected_to_on_the_address_that_was_checked(guard, server, monkeypatch):
    # The name is resolved once, by the guard, and the connection goes to that
    # answer. Passing the name on would resolve it a second time, which may give
    # another address (and here, gives none: .invalid never resolves).
    srv, _ = server
    port = srv.server_address[1]
    lookups = []

    def getaddrinfo(host, *args, **kwargs):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    with monkeypatch.context() as m:
        m.setattr(egress_guard, "is_blocked", lambda host: host != "127.0.0.1")
        m.setattr(socket, "getaddrinfo", getaddrinfo)
        with socket.socket() as s:
            s.connect(("public.invalid", port))
            assert s.getpeername() == ("127.0.0.1", port)
        with socket.socket() as s:
            assert s.connect_ex(("public.invalid", port)) == 0
    assert lookups == ["public.invalid"] * 2


@pytest.mark.parametrize("answer, error", [
    (socket.gaierror(socket.EAI_AGAIN, "temporary failure in name resolution"), socket.gaierror),
    ([], PermissionError),
], ids=["lookup-fails", "no-addresses"])
def test_a_name_that_cannot_be_checked_is_never_connected_to(guard, monkeypatch, answer, error):
    def getaddrinfo(*args, **kwargs):
        if isinstance(answer, Exception):
            raise answer
        return answer

    connected = []
    with monkeypatch.context() as m:
        m.setattr(socket, "getaddrinfo", getaddrinfo)
        m.setattr(egress_guard, "_connect", lambda *a: connected.append(a))
        m.setattr(egress_guard, "_connect_ex", lambda *a: connected.append(a))
        with socket.socket() as s:
            with pytest.raises(error):
                s.connect(("unknown.example", 80))
            try:
                assert s.connect_ex(("unknown.example", 80)) == errno.EACCES
            except socket.gaierror:
                assert error is socket.gaierror      # as socket.connect_ex itself does
    assert connected == []


def test_without_the_guard_the_same_server_is_reachable(server):
    # The control for the test above: the refusal comes from the guard.
    srv, _ = server
    socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=2).close()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no unix sockets")
def test_unix_sockets_are_not_affected(guard, tmp_path):
    path = str(tmp_path / "s")
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    listener.listen()
    client = socket.socket(socket.AF_UNIX)
    try:
        client.connect(path)
    finally:
        client.close()
        listener.close()


def test_a_redirect_to_a_blocked_address_is_refused(guard, server, monkeypatch):
    # The way mcp-server-fetch fetches: httpx, redirects followed. The test
    # server is on loopback, so here loopback 127.0.0.1 counts as public and
    # 127.0.0.2 stands in for an internal service; the redirect hop is checked
    # like the first request.
    httpx = pytest.importorskip("httpx")
    srv, handler = server
    port = srv.server_address[1]
    monkeypatch.setattr(egress_guard, "is_blocked", lambda host: host != "127.0.0.1")

    assert httpx.get(f"http://127.0.0.1:{port}/ok", timeout=5).text == "ok"     # allowed hop works

    handler.redirect_to = f"http://127.0.0.2:{port}/ok"
    with pytest.raises(httpx.ConnectError, match="#272"):
        httpx.get(f"http://127.0.0.1:{port}/", follow_redirects=True, timeout=5)
    assert handler.hits == ["/ok", "/"]             # the redirect was served, the target never reached


async def _async_get(httpx, url):
    async with httpx.AsyncClient(follow_redirects=True, timeout=5) as client:
        return await client.get(url)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows' proactor loop connects without socket.connect; "
                                                    "the image is Linux, where asyncio uses sock.connect")
def test_the_async_client_is_guarded_too(guard, server):
    # mcp-server-fetch uses httpx.AsyncClient (asyncio's sock_connect path).
    import asyncio

    httpx = pytest.importorskip("httpx")
    srv, handler = server
    with pytest.raises(httpx.ConnectError):
        asyncio.run(_async_get(httpx, f"http://127.0.0.1:{srv.server_address[1]}/ok"))
    assert handler.hits == []


# ── the one private address that is allowed: --proxy-url (#68) ─────────────

def _argv(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["/opt/fetch/bin/mcp-server-fetch", *args])


@pytest.mark.parametrize("form", [["--proxy-url", "{}"], ["--proxy-url={}"]])
@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_the_configured_proxy_is_reached_on_its_port_only(guard, server, monkeypatch, form, host):
    srv, _ = server
    port = srv.server_address[1]
    _argv(monkeypatch, *[a.format(f"http://localhost:{port}") for a in form])
    socket.create_connection((host, port), timeout=2).close()
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) == 0
    with pytest.raises(PermissionError):                    # same host, another port
        socket.create_connection((host, port + 1 if port < 65535 else port - 1), timeout=2)
    with pytest.raises(PermissionError):                    # same port, another host
        socket.create_connection(("127.0.0.2", port), timeout=2)


@pytest.mark.parametrize("args", [
    [], ["--proxy-url"], ["--proxy-url="], ["--proxy-url", "nonsense"], ["--proxy-url=http://127.0.0.1"],
    ["--proxy-url=http://127.0.0.1:99999"], ["--proxy-url=http://proxy.invalid:{port}"], ["--user-agent={url}"],
])
def test_nothing_private_is_allowed_without_a_usable_proxy(guard, server, monkeypatch, args):
    srv, handler = server
    port = srv.server_address[1]
    _argv(monkeypatch, *[a.format(port=port, url=f"http://127.0.0.1:{port}") for a in args])
    with pytest.raises(PermissionError):
        socket.create_connection(("127.0.0.1", port), timeout=2)
    assert handler.hits == []
