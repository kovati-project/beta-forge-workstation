"""
Run the REAL configs/caddy/Caddyfile.security site blocks under a real Caddy, with
Python stand-ins for the upstreams, and send raw requests (no client-side path
cleaning), so route behaviour is tested rather than a copy of a regex.

Needs a `caddy` binary: $CADDY_BIN, or `caddy` on PATH. Tests skip without one; the
`caddy` workflow in CI extracts it from the caddy:2.11.9-alpine image (the one in
docker/compose.caddy.yml).

Every snippet is included. What is rewritten, and nothing else: the site address (plain
http on a loopback port instead of the hostname with `tls internal`; the `https://`
catch-all takes any other Host), `log` blocks (no /var/log/caddy), and upstream
addresses (container names become loopback ports).
"""

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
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


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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

        self.port = free_port()
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def _authentik(handler):
    """Stand-in for the Authentik outpost: a request with `Cookie: session=ok` is signed in as alice."""
    if handler.path.startswith("/outpost.goauthentik.io/auth/caddy"):
        signed_in = "session=ok" in (handler.headers.get("Cookie") or "")
        handler.send_response(200 if signed_in else 401)
        if signed_in:
            handler.send_header("X-Authentik-Username", "alice")
            handler.send_header("X-Authentik-Groups", "staff")
            handler.send_header("X-Authentik-Email", "alice@example.com")
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return True
    return False


class CaddySite:
    """The named site block(s) of Caddyfile.security running under a real Caddy."""

    def __init__(self, hostnames, upstreams):
        """hostnames: site-block headers to run, e.g. ["dify.ai.local"].
        upstreams: {"container-name": Upstream}; "authentik" is added automatically."""
        self.hostnames = hostnames
        self.authentik = Upstream("authentik", _authentik)
        self.upstreams = dict(upstreams)
        self.port = free_port()
        self.proc = None
        self.dir = Path(tempfile.mkdtemp(prefix="caddy-harness-"))

    def config(self):
        text = CADDYFILE.read_text(encoding="utf-8")
        snippets = re.findall(r"^\(([\w-]+)\) \{", text, re.M)        # in file order
        parts = [block(text, f"({s})") for s in snippets] + [block(text, h) for h in self.hostnames]
        cfg = "\n\n".join(parts)
        cfg = re.sub(r"\n\tlog \{.*?\n\t\}\n", "\n", cfg, flags=re.S)          # access log file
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
        return "{\n\tadmin off\n\tauto_https off\n}\n\n" + cfg

    def __enter__(self):
        path = self.dir / "Caddyfile"
        path.write_text(self.config(), encoding="utf-8")
        env = {**os.environ, "XDG_DATA_HOME": str(self.dir / "data"), "XDG_CONFIG_HOME": str(self.dir / "cfg")}
        self.proc = subprocess.Popen([caddy_binary(), "run", "--config", str(path), "--adapter", "caddyfile"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return self
            except OSError:
                if self.proc.poll() is not None:
                    raise RuntimeError("caddy exited: " + self.proc.stderr.read().decode()[-2000:])
                time.sleep(0.1)
        raise RuntimeError("caddy did not start")

    def __exit__(self, *exc):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.authentik.stop()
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
