"""
mcp-browser egress filter (issue #272): egress-proxy.mjs, the forward proxy
Chromium is pointed at, and its wiring in auth-proxy.mjs.

Runs the real proxy under node through tests/egress_harness.mjs. In "real" mode
it has its real policy (everything a test can reach here is loopback, so every
request must be refused); in "test" mode 127.0.0.1 counts as public, so a stub
on loopback can show that allowed requests and tunnels are forwarded. Needs
`node` (skipped without it). The checks with the real Chromium are in
test_browser_container.py.
"""

import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

HERE = Path(__file__).resolve().parent
EGRESS = HERE.parent / "egress-proxy.mjs"
AUTH_PROXY = HERE.parent / "auth-proxy.mjs"
HARNESS = HERE / "egress_harness.mjs"
STUB = HERE / "stub_upstream.py"
BROWSER_CONFIG = HERE.parent / "egress-browser.json"
TOKEN = "t0ken-" + "1a2b3c4d" * 6


def _harness(mode, *args):
    proc = subprocess.Popen([NODE, str(HARNESS), mode, *args],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    line = proc.stdout.readline()
    if not line:
        proc.kill()
        pytest.fail(f"harness did not start: {proc.stderr.read()}")
    ports = json.loads(line)
    return proc, ports["proxy"], ports["stub"], ports["bad"]


@pytest.fixture(scope="module")
def real():
    proc, proxy, stub, _ = _harness("real")
    yield proxy, stub
    proc.kill()
    proc.wait(10)


@pytest.fixture(scope="module")
def permissive():
    proc, proxy, stub, _ = _harness("test")
    yield proxy, stub
    proc.kill()
    proc.wait(10)


@pytest.fixture
def misbehaving():
    proc, proxy, stub, bad = _harness("test")
    yield proc, proxy, stub, bad
    proc.kill()
    proc.wait(10)


def _get(proxy, url, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", proxy, timeout=15)
    conn.request("GET", url, headers=headers or {})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, body


def _connect(proxy, authority):
    """CONNECT through the proxy: (the status line, the open socket)."""
    s = socket.create_connection(("127.0.0.1", proxy), timeout=15)
    s.sendall(f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = s.recv(4096)
        if not chunk:
            break
        head += chunk
    return head.split(b"\r\n", 1)[0].decode(), s


# ── the address policy ─────────────────────────────────────────────────────

BLOCKED = [
    "127.0.0.1", "127.255.255.254", "0.0.0.0", "10.0.0.1", "172.16.0.1", "172.18.0.5", "172.31.255.255",
    "192.168.1.104", "169.254.169.254", "100.64.0.1", "100.127.255.255", "224.0.0.1", "239.255.255.250",
    "255.255.255.255", "240.0.0.1", "192.0.2.1", "198.18.0.1", "203.0.113.9",
    "::", "::1", "fe80::1", "fc00::1", "fd12:3456::1", "ff02::1",
    "::ffff:127.0.0.1", "::ffff:10.1.2.3", "::ffff:169.254.169.254", "64:ff9b::a00:1", "2002:a00:1::1",
    "2001:0:4136:e378::1", "2001:db8::1", "192.0.0.9", "192.88.99.1",
    # IETF protocol assignments (2001::/23), some of which ipaddress calls global
    "2001:1::1", "2001:3::1", "2001:4:112::1", "2001:20::1", "2001:30::1", "2001:1ff:ffff::1",
    # outside global unicast (2000::/3): site-local, IPv4-compatible and -translated, unassigned
    "fec0::1", "::7f00:1", "::a00:1", "::ffff:0:a00:1", "100::1", "4000::1", "5f00::1", "3fff::1",
    "localhost", "mcp-filesystem", "", "not an ip",
]
ALLOWED = ["1.1.1.1", "8.8.8.8", "93.184.215.14", "172.15.255.255", "172.32.0.1", "100.128.0.1",
           "2606:4700:4700::1111", "2001:200::1", "2a00:1450:4001:81d::200e"]


def _classify(addresses):
    script = (f"import {{ isBlockedAddress }} from {json.dumps(EGRESS.as_uri())};"
              f"console.log(JSON.stringify({json.dumps(addresses)}.map(isBlockedAddress)));")
    r = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return dict(zip(addresses, json.loads(r.stdout)))


def test_non_public_addresses_are_blocked():
    got = _classify(BLOCKED)
    assert [a for a, blocked in got.items() if not blocked] == []


def test_public_addresses_are_allowed():
    got = _classify(ALLOWED)
    assert [a for a, blocked in got.items() if blocked] == []


# ── the real policy: everything reachable from a test is internal ──────────

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:{stub}/",
    "http://localhost:{stub}/",
    "http://[::1]:{stub}/",
    "http://0x7f000001:{stub}/",           # numeric forms are canonicalised, then checked
    "http://2130706433:{stub}/",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.1/",
    "http://172.18.0.2:8800/api/",
    "http://192.168.1.104:3000/",
    "http://kovati-272-does-not-exist.invalid/",
])
def test_internal_http_requests_get_403(real, url):
    proxy, stub = real
    status, body = _get(proxy, url.format(stub=stub))
    assert status == 403
    assert b"#272" in body and b"public internet" in body
    assert b'"method"' not in body                 # not the stub's answer


@pytest.mark.parametrize("authority", ["127.0.0.1:{stub}", "localhost:{stub}", "[::1]:443", "10.0.0.1:443",
                                       "169.254.169.254:80", "mcp-filesystem:3100"])
def test_internal_connect_tunnels_get_403(real, authority):
    proxy, stub = real
    status, s = _connect(proxy, authority.format(stub=stub))
    s.close()
    assert status == "HTTP/1.1 403 Forbidden"


@pytest.mark.parametrize("authority", ["127.0.0.1", "127.0.0.1:0", "127.0.0.1:99999", ":443", "a:b:c"])
def test_malformed_connect_targets_get_400(real, authority):
    status, s = _connect(real[0], authority)
    s.close()
    assert status == "HTTP/1.1 400 Bad Request"


@pytest.mark.parametrize("url", ["/", "/mcp", "https://example.com/", "ftp://example.com/"])
def test_only_absolute_http_urls_are_proxied(real, url):
    assert _get(real[0], url)[0] == 400


def test_websocket_upgrades_are_not_forwarded(real):
    proxy, stub = real
    s = socket.create_connection(("127.0.0.1", proxy), timeout=5)
    s.sendall(f"GET http://127.0.0.1:{stub}/ HTTP/1.1\r\nHost: x\r\nConnection: Upgrade\r\n"
              "Upgrade: websocket\r\n\r\n".encode())
    assert s.recv(1024) == b""
    s.close()


# ── allowed destinations are forwarded (127.0.0.1 counts as public here) ───

def test_allowed_http_requests_are_forwarded(permissive):
    proxy, stub = permissive
    status, body = _get(proxy, f"http://127.0.0.1:{stub}/path?q=1",
                        headers={"Proxy-Authorization": "Basic eDp5", "Proxy-Connection": "keep-alive"})
    assert status == 200
    seen = json.loads(body)
    assert seen["path"] == "/path?q=1"
    assert seen["host"] == f"127.0.0.1:{stub}"
    assert seen["proxyAuth"] is None               # proxy headers are not passed on


def test_a_blocked_address_is_still_refused(permissive):
    proxy, stub = permissive
    assert _get(proxy, f"http://127.0.0.2:{stub}/")[0] == 403
    status, s = _connect(proxy, f"127.0.0.2:{stub}")
    s.close()
    assert status == "HTTP/1.1 403 Forbidden"


def test_allowed_connect_opens_a_tunnel(permissive):
    proxy, stub = permissive
    status, s = _connect(proxy, f"127.0.0.1:{stub}")
    try:
        assert status == "HTTP/1.1 200 Connection Established"
        s.sendall(f"GET /through-the-tunnel HTTP/1.1\r\nHost: 127.0.0.1:{stub}\r\nConnection: close\r\n\r\n".encode())
        data = b""
        while chunk := s.recv(4096):
            data += chunk
    finally:
        s.close()
    assert data.startswith(b"HTTP/1.1 200")
    assert json.loads(data.split(b"\r\n\r\n", 1)[1])["path"] == "/through-the-tunnel"


def test_a_name_is_reached_on_the_address_that_was_checked(permissive):
    proxy, stub = permissive
    status, body = _get(proxy, f"http://public.stubbed.invalid:{stub}/by-name")
    assert status == 200
    assert json.loads(body)["host"] == f"public.stubbed.invalid:{stub}"      # the name is kept for the site
    status, s = _connect(proxy, f"public.stubbed.invalid:{stub}")
    s.close()
    assert status == "HTTP/1.1 200 Connection Established"


@pytest.mark.parametrize("name", ["mixed.stubbed.invalid", "empty.stubbed.invalid"])
def test_a_name_is_refused_unless_every_address_it_has_is_public(permissive, name):
    proxy, stub = permissive
    status, body = _get(proxy, f"http://{name}:{stub}/")
    assert status == 403 and b'"method"' not in body
    status, s = _connect(proxy, f"{name}:{stub}")
    s.close()
    assert status == "HTTP/1.1 403 Forbidden"


class _Origin:
    """A one-connection server on loopback, driven by the test."""

    def __enter__(self):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(10)
        self.port = self.listener.getsockname()[1]
        self.conn = None
        return self

    def accept(self, *, request=False):
        self.conn, _ = self.listener.accept()
        self.conn.settimeout(10)
        if request:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = self.conn.recv(4096)
                assert chunk, "closed before the request arrived"
                head += chunk
        return self.conn

    def closed_by_peer(self) -> bool:
        try:
            while self.conn.recv(4096):
                pass
        except ConnectionResetError:
            pass
        except TimeoutError:
            return False
        return True

    def __exit__(self, *exc):
        if self.conn:
            self.conn.close()
        self.listener.close()


def _abort(sock):
    """Close with a reset, as a client that dies does (not an orderly shutdown)."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    sock.close()


def test_a_response_that_dies_halfway_is_cut_off_not_left_hanging(permissive):
    proxy, stub = permissive
    with _Origin() as origin:
        def serve():
            conn = origin.accept(request=True)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\npartial")
            time.sleep(0.2)
            conn.close()

        server = threading.Thread(target=serve, daemon=True)
        server.start()
        conn = http.client.HTTPConnection("127.0.0.1", proxy, timeout=5)
        conn.request("GET", f"http://127.0.0.1:{origin.port}/")
        response = conn.getresponse()
        with pytest.raises(http.client.IncompleteRead):      # a time-out here would mean it hangs
            response.read()
        conn.close()
        server.join(10)
    assert _get(proxy, f"http://127.0.0.1:{stub}/after")[0] == 200


@pytest.mark.parametrize("kind", ["tunnel", "request"])
def test_a_client_that_goes_away_takes_the_upstream_connection_with_it(permissive, kind):
    proxy, _ = permissive
    with _Origin() as origin:
        if kind == "tunnel":
            status, client = _connect(proxy, f"127.0.0.1:{origin.port}")
            assert status == "HTTP/1.1 200 Connection Established"
            origin.accept()
        else:                                                # an answer that never ends
            client = socket.create_connection(("127.0.0.1", proxy), timeout=5)
            client.sendall(f"GET http://127.0.0.1:{origin.port}/ HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            conn = origin.accept(request=True)
            conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nfirst\r\n")
            assert b"200" in client.recv(4096)
        _abort(client)
        assert origin.closed_by_peer()


def _ask_slow(via, origin, method, with_it=b""):
    """Ask for a name whose lookup takes a second, and return once the lookup runs.

    `origin` is what the proxy would connect to: the site, or its upstream proxy.
    """
    mode = ("test",) if via == "direct" else ("chained", str(origin.port))
    proc, proxy, _, _ = _harness(*mode)
    target = f"slow.stubbed.invalid:{origin.port if via == 'direct' else 80}"
    client = socket.create_connection(("127.0.0.1", proxy), timeout=10)
    url = target if method == "CONNECT" else f"http://{target}/"
    client.sendall(f"{method} {url} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode() + with_it)
    assert proc.stderr.readline().startswith("looking up")
    return proc, client


@pytest.mark.parametrize("via", ["direct", "upstream"])
@pytest.mark.parametrize("method, leave", [("CONNECT", _abort), ("CONNECT", socket.socket.close),
                                           ("GET", _abort), ("GET", socket.socket.close)],
                         ids=["connect-reset", "connect-close", "get-reset", "get-close"])
def test_a_client_that_leaves_during_the_lookup_gets_no_connection_opened(via, method, leave):
    with _Origin() as origin:
        proc, client = _ask_slow(via, origin, method)
        try:
            leave(client)
            origin.listener.settimeout(3)                    # the lookup ends after one
            with pytest.raises(TimeoutError):
                origin.accept()
            assert proc.poll() is None
        finally:
            proc.kill()
            proc.wait(10)


@pytest.mark.parametrize("via", ["direct", "upstream"])
@pytest.mark.parametrize("method", ["CONNECT", "GET"])
def test_a_client_that_waits_through_the_lookup_is_connected(via, method):
    with _Origin() as origin:
        proc, client = _ask_slow(via, origin, method)
        try:
            origin.accept()
        finally:
            client.close()
            proc.kill()
            proc.wait(10)


def _read_all(sock):
    data = b""
    while chunk := sock.recv(4096):
        data += chunk
    return data


@pytest.mark.parametrize("via", ["direct", "upstream"])
def test_a_client_that_half_closes_with_nothing_sent_is_hung_up_on(via):
    with _Origin() as origin:
        proc, client = _ask_slow(via, origin, "CONNECT")
        try:
            client.shutdown(socket.SHUT_WR)                  # it could still read an answer
            assert client.recv(4096) == b""                  # not left half open
            origin.listener.settimeout(3)
            with pytest.raises(TimeoutError):
                origin.accept()
        finally:
            client.close()
            proc.kill()
            proc.wait(10)


@pytest.mark.parametrize("via", ["direct", "upstream"])
@pytest.mark.parametrize("when", ["with the request", "during the lookup", "after the 200"])
def test_a_half_closed_client_with_data_or_with_its_200_keeps_the_tunnel(via, when):
    with _Origin() as origin:
        proc, client = _ask_slow(via, origin, "CONNECT", b"hello" if when == "with the request" else b"")
        try:
            if when == "during the lookup":
                client.sendall(b"hello")
            if when != "after the 200":
                client.shutdown(socket.SHUT_WR)
            site = origin.accept(request=via == "upstream")  # an upstream proxy reads a CONNECT first
            if via == "upstream":
                site.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            got = b""
            if when == "after the 200":
                while b"\r\n\r\n" not in got:
                    got += client.recv(4096)
                client.shutdown(socket.SHUT_WR)
            assert _read_all(site) == (b"" if when == "after the 200" else b"hello")
            site.sendall(b"the answer")
            site.close()
            got += _read_all(client)
            assert got == b"HTTP/1.1 200 Connection Established\r\n\r\nthe answer"
        finally:
            client.close()
            proc.kill()
            proc.wait(10)


@pytest.mark.parametrize("sent", [b"", b"hello"], ids=["nothing-sent", "data-sent"])
def test_a_half_close_while_the_upstream_proxy_has_not_answered(sent):
    with _Origin() as origin:
        proc, proxy, _, _ = _harness("chained", str(origin.port))
        try:
            status = b"HTTP/1.1 200 Connection Established\r\n\r\n"
            client = socket.create_connection(("127.0.0.1", proxy), timeout=10)
            client.sendall(b"CONNECT 127.0.0.1:80 HTTP/1.1\r\nHost: x\r\n\r\n")
            upstream = origin.accept(request=True)           # past the address check
            client.sendall(sent)
            client.shutdown(socket.SHUT_WR)
            if sent:
                time.sleep(0.2)
                upstream.sendall(status)
                assert _read_all(upstream) == sent
                upstream.close()
                assert _read_all(client) == status
            else:
                assert origin.closed_by_peer()               # given up, not left waiting
                assert client.recv(4096) == b""
            client.close()
        finally:
            proc.kill()
            proc.wait(10)


def test_unreachable_allowed_destination_gets_502(permissive):
    proxy, _ = permissive
    with socket.socket() as s:                     # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    assert _get(proxy, f"http://127.0.0.1:{closed}/")[0] == 502
    status, s = _connect(proxy, f"127.0.0.1:{closed}")
    s.close()
    assert status == "HTTP/1.1 502 Bad Gateway"


# ── the connect limit: 1 s in the harness, a connection to port 9 never opens ──

SILENT = 9


def _timed(fn, *args):
    start = time.monotonic()
    result = fn(*args)
    return result, time.monotonic() - start


def _connect_answer(proxy, authority):
    """The whole answer to a CONNECT that the proxy turns down."""
    with socket.create_connection(("127.0.0.1", proxy), timeout=10) as s:
        s.sendall(f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n".encode())
        return _read_all(s)


def test_a_site_that_does_not_answer_the_connection_gets_504_with_a_text(permissive):
    proxy, _ = permissive
    (status, body), took = _timed(_get, proxy, f"http://127.0.0.1:{SILENT}/")
    assert status == 504
    assert body == b"mcp-browser egress proxy: 127.0.0.1:9 did not accept a connection within 1 s\n"
    assert 0.9 < took < 5
    got, took = _timed(_connect_answer, proxy, f"127.0.0.1:{SILENT}")
    assert got.startswith(b"HTTP/1.1 504 Gateway Timeout\r\n")
    assert got.endswith(b"\r\n\r\nmcp-browser egress proxy: 127.0.0.1:9 did not accept a connection within 1 s\n")
    assert 0.9 < took < 5


def test_the_limit_is_logged_and_the_proxy_keeps_serving():
    proc, proxy, stub, _ = _harness("test")
    try:
        assert _get(proxy, f"http://127.0.0.1:{SILENT}/")[0] == 504
        assert "127.0.0.1:9 did not accept a connection within 1 s" in proc.stderr.readline()
        assert _get(proxy, f"http://127.0.0.1:{stub}/after")[0] == 200
    finally:
        proc.kill()
        proc.wait(10)


def test_a_connection_that_opened_is_not_cut_by_the_limit(permissive):
    proxy, _ = permissive
    with _Origin() as origin:                                 # a tunnel, quiet for longer than the limit
        status, client = _connect(proxy, f"127.0.0.1:{origin.port}")
        assert status == "HTTP/1.1 200 Connection Established"
        site = origin.accept()
        time.sleep(1.5)
        site.sendall(b"late but fine")
        site.close()
        assert _read_all(client) == b"late but fine"
        client.close()
    with _Origin() as origin:                                 # an answer that comes after the limit
        client = socket.create_connection(("127.0.0.1", proxy), timeout=10)
        client.sendall(f"GET http://127.0.0.1:{origin.port}/ HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        site = origin.accept(request=True)
        time.sleep(1.5)
        site.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nslow")
        site.close()
        got = _read_all(client)
        client.close()
        assert got.startswith(b"HTTP/1.1 200") and got.endswith(b"slow")


@pytest.mark.parametrize("method", ["CONNECT", "GET"])
def test_an_upstream_proxy_that_does_not_answer_the_connection_gets_504(method):
    proc, proxy, _, _ = _harness("chained", str(SILENT))
    try:
        if method == "GET":
            status, body = _get(proxy, "http://127.0.0.1:80/")
            assert status == 504
        else:
            body = _connect_answer(proxy, "127.0.0.1:443")
            assert body.startswith(b"HTTP/1.1 504 Upstream Proxy Timeout\r\n")
        assert b"the upstream proxy (on the way to 127.0.0.1" in body
    finally:
        proc.kill()
        proc.wait(10)


def test_a_504_from_the_upstream_proxy_is_passed_on_with_a_text():
    with _Origin() as origin:
        proc, proxy, _, _ = _harness("chained", str(origin.port))
        try:
            client = socket.create_connection(("127.0.0.1", proxy), timeout=10)
            client.sendall(b"CONNECT 127.0.0.1:443 HTTP/1.1\r\nHost: x\r\n\r\n")
            upstream = origin.accept(request=True)
            upstream.sendall(b"HTTP/1.1 504 Gateway Timeout\r\nConnection: close\r\n\r\n")
            upstream.close()
            got = _read_all(client)
            client.close()
            assert got.startswith(b"HTTP/1.1 504 Gateway Timeout\r\n")
            assert got.endswith(b"127.0.0.1:443 did not accept a connection from the upstream proxy in time\n")
        finally:
            proc.kill()
            proc.wait(10)


def test_the_real_limit_is_ten_seconds_and_the_gateway_keeps_it():
    script = (f"import {{ CONNECT_TIMEOUT_MS }} from {json.dumps(EGRESS.as_uri())};"
              "console.log(CONNECT_TIMEOUT_MS);")
    r = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "10000"
    gateway = (HERE.parent.parent / "gateway" / "egress.mjs").read_text()
    assert "connectTimeoutMs" not in gateway and "connect:" not in gateway
    assert "connectTimeoutMs" not in AUTH_PROXY.read_text()


@pytest.mark.parametrize("path", ["/s099", "/s000", "/s700", "/garbage", "/reset", "/trailer"])
def test_a_malformed_upstream_response_gets_502_and_the_proxy_keeps_serving(misbehaving, path):
    proc, proxy, stub, bad = misbehaving
    status, body = _get(proxy, f"http://127.0.0.1:{bad}{path}")
    assert status == 502
    assert b"ok" not in body
    time.sleep(0.2)
    assert proc.poll() is None, proc.stderr.read()      # the process survived
    assert _get(proxy, f"http://127.0.0.1:{stub}/after")[0] == 200


def test_a_reason_phrase_writehead_would_refuse_is_dropped(misbehaving):
    # "200 O\x7fK": passing the reason on would throw; it is not passed on.
    proc, proxy, stub, bad = misbehaving
    assert _get(proxy, f"http://127.0.0.1:{bad}/reason") == (200, b"ok")
    assert proc.poll() is None, proc.stderr.read()
    assert _get(proxy, f"http://127.0.0.1:{stub}/after")[0] == 200


def test_clients_that_vanish_do_not_hurt_the_proxy(misbehaving):
    proc, proxy, stub, _ = misbehaving
    for request in (f"GET http://127.0.0.1:{stub}/ HTTP/1.1\r\nHost: x\r\n\r\n",
                    f"CONNECT 127.0.0.1:{stub} HTTP/1.1\r\nHost: x\r\n\r\n",
                    "GET http://127.0.0.1:1/ HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\npartial"):
        for _ in range(5):
            s = socket.create_connection(("127.0.0.1", proxy), timeout=5)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
            s.sendall(request.encode())
            s.close()                                    # RST, before or during the answer
    time.sleep(0.5)
    assert proc.poll() is None, proc.stderr.read()
    assert _get(proxy, f"http://127.0.0.1:{stub}/after")[0] == 200


# ── auth-proxy.mjs --egress-port ────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_auth_proxy_starts_the_filter_and_forces_chromium_through_it():
    listen, up, egress = _free_port(), _free_port(), _free_port()
    env = dict(os.environ, MCP_AUTH_TOKEN=TOKEN)
    # compose options that try to route around the filter come first and lose
    command = [sys.executable, str(STUB), "--proxy-server=http://evil:1", "--proxy-bypass=*"]
    proc = subprocess.Popen(
        [NODE, str(AUTH_PROXY), "--listen-port", str(listen), "--upstream-port", str(up),
         "--egress-port", str(egress), "--", *command],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.time() + 30
        argv = None
        while time.time() < deadline and argv is None:
            if proc.poll() is not None:
                pytest.fail(f"proxy exited early:\n{proc.stdout.read()}")
            try:
                conn = http.client.HTTPConnection("127.0.0.1", listen, timeout=5)
                conn.request("POST", "/mcp", "{}", {"Authorization": "Bearer " + TOKEN})
                r = conn.getresponse()
                if r.status == 200:
                    argv = json.loads(r.read())["argv"]
                conn.close()
            except OSError:
                time.sleep(0.1)
        assert argv is not None, "upstream stub did not start"
        assert argv[-10:-1] == ["--host", "127.0.0.1", "--port", str(up),
                                "--proxy-server", f"http://127.0.0.1:{egress}", "--proxy-bypass", "<-loopback>",
                                "--config"]
        assert Path(argv[-1]) == BROWSER_CONFIG
        # the filter is up on loopback with the real policy
        status, s = _connect(egress, f"127.0.0.1:{listen}")
        s.close()
        assert status == "HTTP/1.1 403 Forbidden"
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        proc.stdout.close()


def test_the_forced_config_turns_non_proxied_webrtc_udp_off():
    args = json.loads(BROWSER_CONFIG.read_text())["browser"]["launchOptions"]["args"]
    # full Chromium reads the first switch, the headless shell the second
    assert "--webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    dockerfile = (HERE.parent / "Dockerfile").read_text()
    assert any(line.startswith("COPY ") and BROWSER_CONFIG.name in line.split() for line in dockerfile.splitlines())


@pytest.mark.parametrize("extra_args, extra_env", [
    (["--config", "/tmp/other.json"], {}),
    (["--config=/tmp/other.json"], {}),
    ([], {"PLAYWRIGHT_MCP_CONFIG": "/tmp/other.json"}),
])
def test_auth_proxy_refuses_another_playwright_config(extra_args, extra_env):
    # Playwright MCP takes one config file; the forced one must not be swapped out or swap one out silently.
    env = dict(os.environ, MCP_AUTH_TOKEN=TOKEN, **extra_env)
    r = subprocess.run([NODE, str(AUTH_PROXY), "--listen-port", str(_free_port()), "--upstream-port",
                        str(_free_port()), "--egress-port", str(_free_port()), "--", "true", *extra_args],
                       env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 1
    assert "PLAYWRIGHT_MCP_CONFIG cannot be used" in r.stderr


def test_playwright_is_not_started_when_the_filter_cannot_listen(tmp_path):
    started = tmp_path / "started"
    command = [sys.executable, "-c", "import sys, time; open(sys.argv[1], 'w').close(); time.sleep(60)",
               str(started)]
    with socket.create_server(("127.0.0.1", 0)) as taken:     # something else has the filter's port
        r = subprocess.run(
            [NODE, str(AUTH_PROXY), "--listen-port", str(_free_port()), "--upstream-port", str(_free_port()),
             "--egress-port", str(taken.getsockname()[1]), "--", *command],
            env=dict(os.environ, MCP_AUTH_TOKEN=TOKEN), capture_output=True, text=True, timeout=30)
    assert r.returncode == 1
    assert "cannot start the egress proxy" in r.stderr
    time.sleep(0.5)
    assert not started.exists()


@pytest.mark.parametrize("ports", [("5", "6", "5"), ("5", "6", "6"), ("5", "6", "abc")])
def test_auth_proxy_refuses_a_bad_egress_port(ports):
    listen, up, egress = ports
    env = dict(os.environ, MCP_AUTH_TOKEN=TOKEN)
    r = subprocess.run([NODE, str(AUTH_PROXY), "--listen-port", listen, "--upstream-port", up,
                        "--egress-port", egress, "--", "true"], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 1


# ── disable-tools.cjs: the image build step that keeps code out of Playwright's own process ──

def _bundle(*tools):
    return "".join(f'defineTool({{\n  capability: "core",\n  schema: {{\n    name: "{t}",\n  }},\n}});\n' for t in tools)


def _disable(tmp_path, source, *tools):
    bundle = tmp_path / "node_modules" / "playwright-core" / "lib" / "coreBundle.js"
    bundle.parent.mkdir(parents=True)
    bundle.write_text(source)
    r = subprocess.run([NODE, str(HERE.parent / "disable-tools.cjs"), str(tmp_path), *tools],
                       capture_output=True, text=True, timeout=30)
    return r, bundle.read_text()


def test_disable_tools_moves_only_the_listed_tools_out_of_core(tmp_path):
    r, after = _disable(tmp_path, _bundle("run_code", "keep_me"), "run_code")
    assert r.returncode == 0, r.stderr
    assert after == _bundle("run_code", "keep_me").replace('"core"', '"kovati-disabled"', 1)


@pytest.mark.parametrize("source", [
    _bundle("first"),                                   # the second tool is not there (renamed upstream)
    _bundle("first", "second", "second"),               # defined twice
    _bundle("first") + 'name: "second"',                # there, but not written as expected
], ids=["missing", "twice", "other-shape"])
def test_disable_tools_fails_the_build_unless_each_tool_is_found_once(tmp_path, source):
    r, after = _disable(tmp_path, source, "first", "second")
    assert r.returncode == 1
    assert "expected one definition of second" in r.stderr
    assert after == source                              # nothing half-done is written
