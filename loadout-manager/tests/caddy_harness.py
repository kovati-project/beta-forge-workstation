"""
Run the REAL configs/caddy/Caddyfile.security site blocks under a real Caddy, with
Python stand-ins for the upstreams, and send raw requests (no client-side path
cleaning), so route behaviour is tested rather than a copy of a regex.

Needs a `caddy` binary: $CADDY_BIN, or `caddy` on PATH. Tests skip without one; the
`caddy` workflow in CI extracts it from the image that
docker/compose.caddy.yml names.

Every snippet is included. What is rewritten, and nothing else: the site address (plain
http on a loopback port instead of the hostname with `tls internal`; the `https://`
catch-all takes any other Host), `log` blocks (no /var/log/caddy), and upstream
addresses (container names become loopback ports). That is CaddySite; WholeFile, below,
keeps the global options and the logs.

Ports: Python stand-ins bind port 0. Caddy cannot say which port it picked, so its ports
are chosen at random below the ephemeral ones, and Caddy is started again with new ones
if one is taken. Caddy binds with SO_REUSEPORT, so two of them, or Caddy and another such
listener, can share a port without an error. Harness runs keep off each other's ports by
claiming them (abstract unix sockets, so Linux), and "ready" also means that nothing else
listens on Caddy's ports (read from /proc, Linux too).
"""

import http.client
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from functools import cached_property
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CADDYFILE = REPO / "configs" / "caddy" / "Caddyfile.security"


def caddy_binary():
    return os.environ.get("CADDY_BIN") or shutil.which("caddy")


def block(text, header):
    """Text of the `{ ... }` block that starts at the line `header {` (header included)."""
    m = re.search(rf"^{re.escape(header)} \{{", text, re.M)
    if not m:
        raise AssertionError(f"no block {header!r}")
    depth, i = 0, text.index("{", m.start())
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        if depth == 0:
            return text[m.start():j + 1]
    raise AssertionError(f"unbalanced block {header!r}")


_claims = {}            # port -> the socket that keeps other harness runs off it (None off Linux)


def free_port():
    """A port for Caddy that nothing listens on and no harness run has claimed, claimed
    until _release(). Random, so that runs seldom try the same one, and below Linux's
    ephemeral range (port 0, outgoing connections)."""
    while True:
        port = 20000 + secrets.randbelow(12768)
        if port in _claims:
            continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        claim = None
        if sys.platform == "linux":
            # an abstract name: seen by every process, gone when its socket closes, no file
            claim = socket.socket(socket.AF_UNIX)
            try:
                claim.bind(f"\0caddy-harness-port-{port}")
            except OSError:
                claim.close()
                continue
        _claims[port] = claim
        return port


def _release(ports):
    for port in ports:
        claim = _claims.pop(port, None)
        if claim:
            claim.close()


def _listeners(port):
    """How many TCP sockets listen on `port`, on any address (0 where /proc has no list)."""
    inodes = set()
    for table in Path("/proc/net").glob("tcp*"):
        for line in table.read_text().splitlines()[1:]:
            fields = line.split()
            if fields[3] == "0A" and int(fields[1].rsplit(":", 1)[1], 16) == port:
                inodes.add(fields[9])
    return len(inodes)


class Upstream:
    """Records every request it receives and answers 200 {"upstream": name, ...}."""

    def __init__(self, name, handler=None):
        self.name, self.seen = name, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if handler and handler(self):
                    return
                outer.seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
                body = json.dumps({"upstream": outer.name, "path": self.path}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_HEAD = do_POST = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def apps():
    """Every app a sign-in check of Caddyfile.security names."""
    text = CADDYFILE.read_text(encoding="utf-8")
    return sorted(set(re.findall(r"^\s*import authentik_forward_auth ([\w-]+)", text, re.M)))


def _authentik(handler):
    """Stand-in for the Authentik outpost: a request with `Cookie: session=ok` is signed in as
    alice, who has every app's entitlement (test_caddy_app_access.py has the people who don't)."""
    if handler.path.startswith("/outpost.goauthentik.io/auth/caddy"):
        signed_in = "session=ok" in (handler.headers.get("Cookie") or "")
        handler.send_response(200 if signed_in else 401)
        if signed_in:
            handler.send_header("X-Authentik-Username", "alice")
            handler.send_header("X-Authentik-Groups", "staff")
            handler.send_header("X-authentik-entitlements", "|".join(apps()))
            handler.send_header("X-Authentik-Email", "alice@example.com")
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return True
    return False


class CaddySite:
    """The named site block(s) of Caddyfile.security running under a real Caddy."""

    START_SECONDS = 10
    TRIES = 5           # of new ports, when one is taken

    def __init__(self, hostnames, upstreams):
        """hostnames: site-block headers to run, e.g. ["dify.ai.local"].
        upstreams: {"container-name": Upstream}; "authentik" is added automatically."""
        self.hostnames = hostnames
        self.upstreams = dict(upstreams)
        self._choose_ports()
        self.proc = None
        self._entered = False
        # made on entering, so an object that is never entered leaves nothing behind
        self.dir = Path(tempfile.gettempdir()) / f"caddy-harness-{secrets.token_hex(8)}"

    @cached_property
    def authentik(self):
        """The Authentik stand-in, started when first asked for; a test may set its own."""
        return Upstream("authentik", _authentik)

    def _choose_ports(self):
        self.port = free_port()

    def _ports(self):
        """Every port Caddy is to listen on."""
        return [self.port]

    def config(self):
        text = CADDYFILE.read_text(encoding="utf-8")
        snippets = re.findall(r"^\(([\w-]+)\) \{", text, re.M)        # in file order
        parts = [block(text, f"({s})") for s in snippets] + [block(text, h) for h in self.hostnames]
        cfg = "\n\n".join(parts)
        cfg = re.sub(r"\n\tlog \{.*?\n\t\}\n", "\n", cfg, flags=re.S)          # access log file
        cfg = re.sub(r"^\timport access_log\n", "", cfg, flags=re.M)
        cfg = re.sub(r"^\ttls internal\n", "", cfg, flags=re.M)
        for host in self.hostnames:
            # "ai.local, localhost" runs as its first name only
            first = host.split(",")[0].strip().removeprefix("https://")      # catch-all: any Host
            cfg = re.sub(rf"^{re.escape(host)} \{{", f"http://{first}:{self.port} {{", cfg, flags=re.M)
        cfg = cfg.replace("authentik:9000", f"127.0.0.1:{self.authentik.port}")
        for name, up in self.upstreams.items():
            cfg = re.sub(rf"\b{re.escape(name)}:\d+\b", f"127.0.0.1:{up.port}", cfg)
        left = [h for h in re.findall(r"reverse_proxy ([\w.-]+):\d+", cfg) if h != "127.0.0.1"]
        assert not left, f"unmapped upstreams: {left}"
        return "{\n\tadmin off\n\tauto_https off\n\tdefault_bind 127.0.0.1\n}\n\n" + cfg

    def _env(self):
        return {**os.environ, "XDG_DATA_HOME": str(self.dir / "data"), "XDG_CONFIG_HOME": str(self.dir / "cfg")}

    def __enter__(self):
        # its stand-in, folder and ports are given up on exit
        if self._entered:
            raise RuntimeError(f"a {type(self).__name__} can be entered only once: make a new one")
        self._entered = True
        try:
            self.dir.mkdir(mode=0o700)
            for attempt in range(1, self.TRIES + 1):
                error = self._start()
                if error is None:
                    return self
                self._stop_caddy()
                if "address already in use" not in error or attempt == self.TRIES:
                    raise RuntimeError(error)
                old = self._ports()
                self._choose_ports()        # before releasing, so none of the old ones comes back
                _release(old)
        except BaseException:
            self.__exit__()
            raise

    def _start(self):
        """Start Caddy and wait until it serves: None then, else what went wrong."""
        path = self.dir / "Caddyfile"
        path.write_text(self.config(), encoding="utf-8")
        # a file, not a pipe: a pipe nobody reads fills up and blocks Caddy
        self.stderr_log = self.dir / "stderr.log"
        with open(self.stderr_log, "wb") as err:
            self.proc = subprocess.Popen([caddy_binary(), "run", "--config", str(path), "--adapter", "caddyfile"],
                                         stdout=subprocess.DEVNULL, stderr=err, env=self._env())
        end = time.monotonic() + self.START_SECONDS
        while time.monotonic() < end:
            exited = self.proc.poll() is not None
            log = self.stderr_log.read_text(errors="replace")
            if exited:
                return "caddy exited: " + log[-2000:]
            if '"serving initial configuration"' in log:
                shared = [p for p in self._ports() if _listeners(p) > 1]
                return f"address already in use: another listener shares port {shared}" if shared else None
            time.sleep(0.02)
        return "caddy did not start: " + self.stderr_log.read_text(errors="replace")[-2000:]

    def _stop_caddy(self):
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()

    def __exit__(self, *exc):
        self._stop_caddy()
        if "authentik" in vars(self):       # asking for it would start one
            self.authentik.stop()
        _release(self._ports())
        shutil.rmtree(self.dir, ignore_errors=True)

    def request(self, host, raw_path, headers=None, method="GET"):
        """Send `raw_path` exactly as given (http.client does not normalise it).
        Returns (status, parsed JSON body or None, response headers: case-insensitive,
        `.get_all(name)` shows a header sent twice)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest(method, raw_path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"{host}:{self.port}")
            for k, v in (headers or {}).items():
                conn.putheader(k, v)
            conn.putheader("Content-Length", "0")
            conn.endheaders()
            r = conn.getresponse()
            data = r.read()
            try:
                body = json.loads(data)
            except ValueError:
                body = None
            return r.status, body, r.headers
        finally:
            conn.close()


class WholeFile(CaddySite):
    """All of Caddyfile.security under a real Caddy, global options and `log` blocks included,
    for what CaddySite leaves out. Rewritten: site addresses as above (`:80` and `:2021` get
    loopback ports too), no `tls internal`, the access log goes to a file in the harness
    directory, upstreams as above, and global options that keep Caddy to loopback and
    this run. `edits` are (old, new) pairs, each of which must be in the file: a test that
    shortens a time limit says so there. With `tls`, the sites that are HTTPS stay HTTPS,
    with certificates from an internal CA that lives in the harness directory and is not
    installed on the machine (`root_certificate`)."""

    # top-level lines that open a site block
    SITE = r"^([^\s#({}][^\n]*?)[ \t]+\{[ \t]*(?:#[^\n]*)?$"

    def __init__(self, upstreams, edits=(), admin=False, debug=False, tls=False):
        self._admin = admin
        super().__init__([], upstreams)
        self.edits, self.debug, self.tls = list(edits), debug, tls
        self.access_log = self.dir / "access.log"
        self.root_certificate = self.dir / "data" / "caddy" / "pki" / "authorities" / "local" / "root.crt"

    def _choose_ports(self):
        self.port, self.http_port, self.metrics_port = free_port(), free_port(), free_port()
        self.admin_port = free_port() if self._admin else None

    def _ports(self):
        return [p for p in (self.port, self.http_port, self.metrics_port, self.admin_port) if p]

    def config(self):
        cfg = CADDYFILE.read_text(encoding="utf-8")
        for old, new in self.edits:
            assert old in cfg, f"not in the Caddyfile: {old!r}"
            cfg = cfg.replace(old, new)
        admin = f"127.0.0.1:{self.admin_port}" if self.admin_port else "off"
        https = "auto_https off"
        if self.tls:
            https = (f"auto_https disable_redirects\n\tskip_install_trust\n\thttp_port {self.http_port}\n"
                     f"\thttps_port {self.port}")
        options = (f"\tadmin {admin}\n\t{https}\n\tpersist_config off\n\tdefault_bind 127.0.0.1\n"
                   + ("\tdebug\n" if self.debug else ""))
        cfg, found = re.subn(r"^\{\n", lambda m: "{\n" + options, cfg, count=1, flags=re.M)
        assert found, "no global options block"

        def address(match):
            header = match.group(1)
            if header == ":80":
                return f"http://:{self.http_port} {{"
            if header == "http://:2021":
                return f"http://:{self.metrics_port} {{"
            names = [a.strip().removeprefix("https://") for a in header.split(",")]
            scheme = "https" if self.tls else "http"
            return ", ".join(f"{scheme}://{n}:{self.port}" for n in names) + " {"

        cfg = re.sub(self.SITE, address, cfg, flags=re.M)
        if not self.tls:
            cfg = re.sub(r"^\s*tls internal\n", "", cfg, flags=re.M)
        cfg = cfg.replace("/var/log/caddy/access.log", str(self.access_log))
        cfg = cfg.replace("authentik:9000", f"127.0.0.1:{self.authentik.port}")
        for name, up in self.upstreams.items():
            cfg = re.sub(rf"\b{re.escape(name)}:\d+\b", f"127.0.0.1:{up.port}", cfg)
        left = [h for h in re.findall(r"reverse_proxy ([\w.-]+):\d+", cfg) if h != "127.0.0.1"]
        assert not left, f"unmapped upstreams: {left}"
        return cfg

    def reload(self, edits=()):
        """`caddy reload` with the file as it runs now plus `edits` (needs admin=True)."""
        cfg = self.config()
        for old, new in edits:
            assert old in cfg, f"not in the running config: {old!r}"
            cfg = cfg.replace(old, new)
        path = self.dir / "Caddyfile"
        path.write_text(cfg, encoding="utf-8")
        subprocess.run([caddy_binary(), "reload", "--config", str(path), "--adapter", "caddyfile",
                        "--address", f"127.0.0.1:{self.admin_port}"],
                       check=True, capture_output=True, timeout=30, env=self._env())


def containers():
    """Every upstream Caddyfile.security names, Authentik aside."""
    text = CADDYFILE.read_text(encoding="utf-8")
    return sorted(set(re.findall(r"^\s*reverse_proxy ([a-z][\w-]*):\d+", text, re.M)) - {"authentik"})


def adapted():
    """Caddy's own reading of the real file, as JSON."""
    out = subprocess.run([caddy_binary(), "adapt", "--config", str(CADDYFILE), "--adapter", "caddyfile"],
                         capture_output=True, check=True, timeout=30).stdout
    return json.loads(out)
