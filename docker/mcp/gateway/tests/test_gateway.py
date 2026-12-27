"""
mcp-relay and mcp-egress (#68), the containers around mcp-browser and mcp-fetch,
and the browser filter's `upstream` mode that sends requests on through mcp-egress.

Runs the real scripts under node on loopback, no container. Needs `node` (skipped
without it). The network itself is checked by isolation_probe.sh in CI.
"""

import http.client
import http.server
import json
import re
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

MCP = Path(__file__).resolve().parents[2]
RELAY = MCP / "gateway" / "relay.mjs"
EGRESS = MCP / "browser" / "egress-proxy.mjs"
LISTEN = "--listen=127.0.0.1"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_listening(port, proc):
    for _ in range(100):
        assert proc.poll() is None, proc.stderr.read()
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return
        except OSError:
            time.sleep(0.1)
    pytest.fail(f"nothing listens on {port}")


# ── relay ───────────────────────────────────────────────────────────────────

class _Echo:
    """Sends back what it gets, in upper case, until the client half-closes."""

    def __init__(self, port=0):
        self.listener = socket.create_server(("127.0.0.1", port))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(conn,), daemon=True).start()

    @staticmethod
    def _echo(conn):
        with conn:
            try:
                while data := conn.recv(65536):
                    conn.sendall(data.upper())
                conn.sendall(b"<end>")
            except OSError:
                pass

    def close(self):
        self.listener.close()


@pytest.fixture
def relay():
    procs = []

    def run(*routes):
        proc = subprocess.Popen([NODE, str(RELAY), LISTEN, *routes], stderr=subprocess.PIPE, text=True)
        procs.append(proc)
        for route in routes:
            _wait_listening(int(route.split("=")[0]), proc)
        return proc

    yield run
    for proc in procs:
        proc.kill()
        proc.wait(10)
        proc.stderr.close()


def _exchange(port, data):
    with socket.create_connection(("127.0.0.1", port), 10) as s:
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        got = b""
        while chunk := s.recv(65536):
            got += chunk
        return got


def test_the_relay_passes_bytes_both_ways_unchanged_and_an_early_end_on(relay):
    echo = _Echo()
    port = _free_port()
    relay(f"{port}=127.0.0.1:{echo.port}")
    data = b"post /mcp http/1.1\r\nauthorization: bearer x\r\n\r\n" + b"\x00\xff" * 200_000
    assert _exchange(port, data) == data.upper() + b"<end>"
    echo.close()


def test_a_missing_server_does_not_hurt_the_other_and_can_come_back(relay):
    echo = _Echo()
    ok, missing, target = _free_port(), _free_port(), _free_port()
    proc = relay(f"{ok}=127.0.0.1:{echo.port}", f"{missing}=127.0.0.1:{target}")
    for _ in range(3):
        with pytest.raises(ConnectionError):      # a reset, not a hang or an empty answer
            if _exchange(missing, b"x") == b"":
                raise ConnectionError
    assert _exchange(ok, b"a") == b"A<end>"
    late = _Echo(target)                          # recreated: looked up on every connection
    assert _exchange(missing, b"b") == b"B<end>"
    proc.kill()
    log = proc.stderr.read()
    assert log.count(f"127.0.0.1:{target} is not reachable (ECONNREFUSED)") == 1   # once, not per try
    assert log.count(f"127.0.0.1:{target} is reachable again") == 1
    echo.close()
    late.close()


@pytest.mark.parametrize("side", ["client", "server"])
def test_when_one_side_is_gone_so_is_the_other(relay, side):
    listener = socket.create_server(("127.0.0.1", 0))
    port = _free_port()
    proc = relay(f"{port}=127.0.0.1:{listener.getsockname()[1]}")
    listener.accept()[0].close()                  # the start-up check's connection
    client = socket.create_connection(("127.0.0.1", port), 10)
    server, _ = listener.accept()
    gone, left = (client, server) if side == "client" else (server, client)
    gone.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00"[:8 if sys.platform != "win32" else 4])
    gone.close()
    left.settimeout(10)
    try:
        assert left.recv(10) == b""
    except ConnectionError:
        pass
    left.close()
    listener.close()
    assert proc.poll() is None


def test_the_relay_listens_on_one_address_only(relay):
    echo = _Echo()
    port = _free_port()
    relay(f"{port}=127.0.0.1:{echo.port}")
    assert _exchange(port, b"a") == b"A<end>"
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.2", port), 3).close()
    echo.close()


def test_a_port_takes_256_connections_and_the_other_port_still_answers(relay):
    echo = _Echo()
    held, other = _free_port(), _free_port()
    relay(f"{held}=127.0.0.1:{echo.port}", f"{other}=127.0.0.1:{echo.port}")
    open_ = []

    def answered():
        s = socket.create_connection(("127.0.0.1", held), 10)
        open_.append(s)
        try:
            s.sendall(b"a")
            return s.recv(1) == b"A"
        except ConnectionError:
            return False

    deadline = time.monotonic() + 10      # the start-up check's connection may still count
    while not answered() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert sum(answered() for _ in range(270)) == 255
    assert _exchange(other, b"b") == b"B<end>"
    for s in open_:
        s.close()
    echo.close()


@pytest.mark.parametrize("args", [[], [LISTEN], ["3101=host:1"], ["--listen=", "3101=host:1"],
                                  ["3101=host:1", LISTEN],
                                  *([LISTEN, *bad] for bad in (
                                      ["3101"], ["3101=host"], ["0=host:1"], ["1=host:70000"], ["1=:2"],
                                      ["3101=a:1", "3101=b:1"], ["--host=0.0.0.0"]))])
def test_the_relay_refuses_a_bad_command_line(args):
    r = subprocess.run([NODE, str(RELAY), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and "mcp-relay:" in r.stderr


# ── mcp-egress ──────────────────────────────────────────────────────────────

def test_mcp_egress_refuses_internal_targets_and_does_not_name_their_address(tmp_path):
    for script in (EGRESS, MCP / "gateway" / "egress.mjs"):     # side by side, as in the image
        shutil.copy(script, tmp_path)
    port = _free_port()
    proc = subprocess.Popen([NODE, str(tmp_path / "egress.mjs"), str(port)], stderr=subprocess.PIPE, text=True)
    try:
        _wait_listening(port, proc)
        for host in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "[::1]", "localhost"):
            status, body = _post(port, f"http://{host}/")
            assert status == 403 and b"mcp-egress egress policy" in body
            conn = _tunnel(port, f"{host}:443")
            with pytest.raises(OSError, match="403"):
                conn.request("POST", "/", "x")
            conn.close()
        assert b"127.0.0.1" not in body and b"::1" not in body   # localhost: only the log says
    finally:
        proc.kill()
    assert re.search(r"refused localhost: .*\((127\.0\.0\.1|::1)", proc.stderr.read())
    proc.stderr.close()


# ── the browser filter, sending on through a second proxy ───────────────────
# Two real proxies: `outer` stands for mcp-egress, `inner` for the filter in
# mcp-browser. As in egress_harness.mjs 127.0.0.1 counts as public, for both.
# Only the outer one can look up site.stubbed.invalid, as on the real networks.

CHAIN = """
import dns from 'node:dns/promises';
import { createEgressProxy } from %s;
const isBlocked = (a) => a !== '127.0.0.1';
const answers = { 'site.stubbed.invalid': '127.0.0.1', 'lan.stubbed.invalid': '192.168.1.5' };
const lookup = dns.lookup;
let from = 'inner';
dns.lookup = async (host, opts) => {
  if (from === 'outer' && Object.hasOwn(answers, host)) return [{ address: answers[host], family: 4 }];
  if (host === 'internal.stubbed.invalid') return [{ address: '172.18.0.9', family: 4 }];
  if (host.endsWith('.invalid')) throw new Error('ENOTFOUND');
  return lookup(host, opts);
};
const listen = (server) => new Promise((r) => server.listen(0, '127.0.0.1', () => r(server.address().port)));
// Whose lookup it is: the outer proxy handles a request only once the inner has sent it on.
const outer = createEgressProxy({ isBlocked, name: 'outer' });
for (const event of ['request', 'connect']) outer.prependListener(event, () => { from = 'outer'; });
const outerPort = await listen(outer);
const inner = createEgressProxy({ isBlocked, name: 'inner', upstream: { host: '127.0.0.1', port: outerPort } });
for (const event of ['request', 'connect']) inner.prependListener(event, () => { from = 'inner'; });
const dead = createEgressProxy({ isBlocked, name: 'dead', upstream: { host: '127.0.0.1', port: 1 } });
console.log(JSON.stringify({ inner: await listen(inner), dead: await listen(dead) }));
"""


class _Site(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        answer = json.dumps({"path": self.path, "host": self.headers["Host"], "body": body.decode()}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


@pytest.fixture
def chain():
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    proc = subprocess.Popen([NODE, "--input-type=module", "-e", CHAIN % json.dumps(EGRESS.as_uri())],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    line = proc.stdout.readline()
    assert line, proc.stderr.read()
    yield {**json.loads(line), "site": site.server_address[1], "proc": proc}
    proc.kill()
    proc.wait(10)
    proc.stdout.close()
    proc.stderr.close()
    site.shutdown()
    site.server_close()


def _post(proxy, url, body="hi"):
    conn = http.client.HTTPConnection("127.0.0.1", proxy, timeout=15)
    try:
        conn.request("POST", url, body)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def _tunnel(proxy, authority):
    conn = http.client.HTTPConnection("127.0.0.1", proxy, timeout=15)
    host, port = authority.rsplit(":", 1)
    conn.set_tunnel(host, int(port))
    return conn


def _refused(chain, authority):
    conn = _tunnel(chain["inner"], authority)
    with pytest.raises(OSError, match="403"):
        conn.request("POST", "/", "x")
    conn.close()


def _log(chain):
    chain["proc"].kill()
    return chain["proc"].stderr.read()


def test_a_public_name_goes_through_both_proxies(chain):
    where = f"site.stubbed.invalid:{chain['site']}"
    status, body = _post(chain["inner"], f"http://{where}/a?b=1")
    assert status == 200
    assert json.loads(body) == {"path": "/a?b=1", "host": where, "body": "hi"}
    conn = _tunnel(chain["inner"], where)
    conn.request("POST", "/through", "x")
    assert json.loads(conn.getresponse().read())["path"] == "/through"
    conn.close()


@pytest.mark.parametrize("host, by", [
    ("10.0.0.1", "inner"),                    # an address is judged at once
    ("internal.stubbed.invalid", "inner"),    # so is a name that resolves there
    ("lan.stubbed.invalid", "outer"),         # only the second proxy can look this one up
    ("nowhere.stubbed.invalid", "outer"),
])
def test_an_internal_target_is_refused_by_the_first_proxy_that_can_tell(chain, host, by):
    status, body = _post(chain["inner"], f"http://{host}/")
    assert status == 403
    assert f"{by} egress policy (#272)".encode() in body
    _refused(chain, f"{host}:443")
    log = _log(chain)
    assert f"{by} egress: refused {host}" in log
    if by == "outer":
        assert f"inner egress: refused {host}:443: the upstream proxy refused it" in log
    else:
        assert "outer egress" not in log


def test_without_the_second_proxy_nothing_is_reached_directly(chain):
    assert _post(chain["dead"], f"http://127.0.0.1:{chain['site']}/")[0] == 502
    conn = _tunnel(chain["dead"], f"127.0.0.1:{chain['site']}")
    with pytest.raises(OSError, match="502"):
        conn.request("POST", "/", "x")
    conn.close()
    assert chain["proc"].poll() is None
