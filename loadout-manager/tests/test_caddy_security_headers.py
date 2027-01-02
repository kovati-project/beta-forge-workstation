"""
The response headers of the Caddy front door, against a REAL Caddy (tests/caddy_harness.py
runs every HTTPS site block of Caddyfile.security at once, with stand-in upstreams).

Every answer gets `X-Content-Type-Options`, `Referrer-Policy` and `X-Frame-Options`
(docs/runbooks/caddy-subpaths.md, "Response headers"). A value an app sends itself is
kept and not doubled, and Dify's published web apps get no frame header, because other
pages embed them. The sites are read from the Caddyfile, so a new one without the
headers fails here. Skipped without a caddy binary (CADDY_BIN, or `caddy` on PATH).
"""

import http.client
import json
import re
import socket
import subprocess
import threading
import time

import pytest

from caddy_harness import CADDYFILE, CaddySite, Upstream, caddy_binary

needs_caddy = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

TEXT = CADDYFILE.read_text(encoding="utf-8")
# A top-level line that opens a site block (a comment may follow the brace).
# :80 only redirects to HTTPS and :2021 is the metrics port inside the Docker networks
HTTPS_SITES = [s for s in re.findall(r"^([^\s#({}][^\n]*?)[ \t]+\{[ \t]*(?:#[^\n]*)?$", TEXT, re.M)
               if s not in (":80", "http://:2021")]
CONTAINERS = sorted(set(re.findall(r"^\s*reverse_proxy ([a-z][\w-]*):\d+", TEXT, re.M)) - {"authentik"})

DEFAULTS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "SAMEORIGIN",
}
SESSION = {"Cookie": "session=ok"}
BEARER = {"Authorization": "Bearer sk-test-0123456789"}
BASIC = {"Authorization": "Basic cGstbGY6c2stbGY="}
REPLY = "X-Test-Reply"      # request header: JSON of the headers the stand-in answers with
LOGIN = "https://auth.ai.local/application/o/authorize/"


def test_the_sites_and_upstreams_were_parsed():
    assert {"ai.local, localhost", "webui.ai.local", "dify.ai.local", "auth.ai.local",
            "https://"} <= set(HTTPS_SITES)
    assert {"grafana", "dify-web", "loadout-manager-caddy"} <= set(CONTAINERS)


@needs_caddy
def test_no_site_was_missed_by_the_parser():
    """Caddy's own reading of the file, so that no way of writing a site slips past."""
    out = subprocess.run([caddy_binary(), "adapt", "--config", str(CADDYFILE), "--adapter", "caddyfile"],
                         capture_output=True, check=True, timeout=30).stdout
    hosts = {host for server in json.loads(out)["apps"]["http"]["servers"].values()
             for route in server["routes"] for match in route.get("match", [])
             for host in match.get("host", [])}
    assert hosts == {a.strip() for s in HTTPS_SITES for a in s.split(",")} - {"https://"}


# ── stand-ins ───────────────────────────────────────────────────────────────

def _send(handler, status, headers, body=b""):
    handler.send_response(status)
    for name, value in headers:
        handler.send_header(name, value)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _own_headers(handler):
    return list(json.loads(handler.headers.get(REPLY) or "{}").items())


class Stream:
    """An SSE answer that holds its second event back until `release` is set."""

    def __init__(self):
        self.release = threading.Event()


STREAM = Stream()


def _app(handler):
    """Any app: echoes with the headers asked for, speaks a WebSocket-like upgrade, streams."""
    if (handler.headers.get("Upgrade") or "").lower() == "websocket":
        handler.protocol_version = "HTTP/1.1"
        handler.send_response(101)
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.end_headers()
        while data := handler.rfile.read1(4096):     # a read may hold any part of a message
            handler.wfile.write(data.upper())        # so change it byte for byte, add nothing
        handler.close_connection = True
        return True
    if handler.headers.get("Accept") == "text/event-stream":
        handler.protocol_version = "HTTP/1.1"
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Transfer-Encoding", "chunked")
        # said aloud, or Caddy may send its next request down the connection as it closes
        handler.send_header("Connection", "close")
        handler.end_headers()
        for event in (b"data: one\n\n", b"data: two\n\n"):
            handler.wfile.write(b"%x\r\n%s\r\n" % (len(event), event))
            STREAM.release.wait(20)
        handler.wfile.write(b"0\r\n\r\n")
        handler.close_connection = True
        return True
    if handler.headers.get(REPLY):
        _send(handler, 200, _own_headers(handler), b"ok")
        return True
    return False


def _authentik(handler):
    """The outpost's forward-auth check (302 to the login without a session); else an app."""
    if not handler.path.startswith("/outpost.goauthentik.io/auth/caddy"):
        return _app(handler)
    if "session=ok" in (handler.headers.get("Cookie") or ""):
        _send(handler, 200, [("X-Authentik-Username", "alice"), ("X-Authentik-Groups", "authentik Admins")])
    else:
        _send(handler, 302, [("Location", LOGIN), *_own_headers(handler)])
    return True


@pytest.fixture(scope="module")
def site():
    ups = {name: Upstream(name, _app) for name in CONTAINERS}
    caddy = CaddySite(HTTPS_SITES, ups)
    caddy.authentik.stop()
    caddy.authentik = Upstream("authentik", _authentik)
    with caddy:
        yield caddy
    STREAM.release.set()
    for up in ups.values():
        up.stop()


def _host(block_header):
    name = block_header.split(",")[0]
    return "unknown.invalid" if name == "https://" else name


def _get(site, host, path, headers=None, reply=None, method="GET"):
    headers = dict(headers or {})
    if reply is not None:
        headers[REPLY] = json.dumps(reply)
    return site.request(host, path, headers, method=method)


def _security_headers(headers):
    """Every value of each header, so that a doubled one shows."""
    return {name: headers.get_all(name) or [] for name in DEFAULTS}


ALL_SET = {name: [value] for name, value in DEFAULTS.items()}


# ── present on proxied answers ──────────────────────────────────────────────

PROXIED = [
    ("ai.local", "/loadout/", SESSION), ("ai.local", "/grafana/", SESSION),
    ("ai.local", "/prometheus/", SESSION), ("ai.local", "/n8n/", SESSION),
    ("ai.local", "/rest/sentry.js", SESSION), ("ai.local", "/label-studio/", SESSION),
    ("ai.local", "/jupyter/", SESSION), ("ai.local", "/minio/", SESSION),
    ("ai.local", "/v1/models", SESSION), ("ai.local", "/v1/models", BEARER),
    ("ai.local", "/if/flow/x/", {}), ("ai.local", "/outpost.goauthentik.io/start", {}),
    ("auth.ai.local", "/if/flow/x/", {}),
    ("webui.ai.local", "/", SESSION), ("openhands.ai.local", "/", SESSION),
    ("comfyui.ai.local", "/", SESSION), ("invokeai.ai.local", "/", SESSION),
    ("kohya.ai.local", "/", SESSION), ("unsloth.ai.local", "/", SESSION),
    ("langfuse.ai.local", "/", SESSION), ("langfuse.ai.local", "/api/public/traces", BASIC),
    ("dify.ai.local", "/", SESSION), ("dify.ai.local", "/apps", SESSION),
    ("dify.ai.local", "/console/api/setup", SESSION), ("dify.ai.local", "/v1/parameters", BEARER),
    ("dify.ai.local", "/e/hook123/x", {}), ("dify.ai.local", "/triggers/webhook/abc", {}),
]


@needs_caddy
@pytest.mark.parametrize("host,path,headers", PROXIED)
def test_a_proxied_answer_has_each_header_once(site, host, path, headers):
    status, _, got = _get(site, host, path, headers)
    assert status == 200, (host, path, status)
    assert _security_headers(got) == ALL_SET, (host, path)
    # not part of this change: no CSP of Caddy's and no HSTS
    assert got.get_all("Content-Security-Policy") is None
    assert got.get_all("Strict-Transport-Security") is None


# ── Caddy's own answers and the login redirect ──────────────────────────────

@needs_caddy
@pytest.mark.parametrize("block_header", HTTPS_SITES)
def test_every_https_site_sets_the_headers(site, block_header):
    """Whatever "/" answers on a site (app, login redirect, redir or 404)."""
    _, _, got = _get(site, _host(block_header), "/")
    assert _security_headers(got) == ALL_SET, block_header


@needs_caddy
@pytest.mark.parametrize("host,path,status", [
    ("ai.local", "/", 302), ("ai.local", "/webui", 302), ("ai.local", "/dify/apps", 302),
    ("ai.local", "/grafana", 301), ("ai.local", "/user/login/", 302), ("ai.local", "/v1", 301),
    ("ai.local", "/.health", 200), ("ai.local", "/nothing-here", 404),
    ("unknown.invalid", "/", 404),
])
def test_caddys_own_redirects_and_errors_have_the_headers(site, host, path, status):
    got_status, _, got = _get(site, host, path)
    assert got_status == status
    assert _security_headers(got) == ALL_SET


@needs_caddy
@pytest.mark.parametrize("host,path", [
    ("ai.local", "/grafana/"), ("ai.local", "/v1/models"), ("webui.ai.local", "/"),
    ("dify.ai.local", "/apps"), ("langfuse.ai.local", "/"), ("openhands.ai.local", "/"),
])
def test_the_login_redirect_has_the_headers(site, host, path):
    status, _, got = _get(site, host, path)
    assert status == 302 and got["Location"] == LOGIN
    assert _security_headers(got) == ALL_SET


# ── an app's own values win ─────────────────────────────────────────────────

# stricter than ours, as Authentik, Grafana and the MinIO console send DENY
OWN = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
}


@needs_caddy
@pytest.mark.parametrize("host,path,headers", PROXIED)
def test_an_apps_own_headers_are_kept_and_not_doubled(site, host, path, headers):
    status, _, got = _get(site, host, path, headers, reply=OWN)
    assert status == 200
    assert {name: got.get_all(name) for name in OWN} == {name: [value] for name, value in OWN.items()}


@needs_caddy
@pytest.mark.parametrize("host", ["ai.local", "webui.ai.local", "auth.ai.local"])
@pytest.mark.parametrize("name,value", [
    ("X-Frame-Options", "DENY"), ("x-frame-options", "deny"),
    ("Referrer-Policy", "same-origin"),                 # Django: Authentik, Label Studio
    ("X-Content-Type-Options", "nosniff"),
])
def test_one_own_header_does_not_stop_the_others(site, host, name, value):
    path = "/grafana/" if host == "ai.local" else "/"
    _, _, got = _get(site, host, path, SESSION, reply={name: value})
    expected = {**ALL_SET, **{k: [value] for k in DEFAULTS if k.lower() == name.lower()}}
    assert _security_headers(got) == expected


@needs_caddy
def test_an_apps_own_frame_ancestors_is_not_added_to(site):
    """Browsers ignore X-Frame-Options beside a CSP with frame-ancestors, so an app that
    lets another origin frame it still does; the CSP itself passes unchanged."""
    csp = "frame-ancestors 'self' https://intranet.example"
    _, _, got = _get(site, "ai.local", "/jupyter/", SESSION, reply={"Content-Security-Policy": csp})
    assert got.get_all("Content-Security-Policy") == [csp]
    assert got.get_all("X-Frame-Options") == ["SAMEORIGIN"]


@needs_caddy
def test_authentiks_own_headers_on_the_login_redirect_are_kept(site):
    status, _, got = _get(site, "ai.local", "/grafana/", reply={"X-Frame-Options": "DENY"})
    assert status == 302
    assert _security_headers(got) == {**ALL_SET, "X-Frame-Options": ["DENY"]}


# ── the one frame exception: Dify's published web apps ──────────────────────

WITHOUT_FRAME = {name: ([] if name == "X-Frame-Options" else value) for name, value in ALL_SET.items()}
# dify-web 1.20.0, web/proxy.ts, EMBEDDABLE_PATH_SEGMENTS
EMBEDDABLE = ["/agent", "/chat", "/chatbot", "/completion", "/webapp-signin", "/workflow"]


@needs_caddy
@pytest.mark.parametrize("path", [p + tail for p in EMBEDDABLE for tail in ("", "/AbC123", "?x=1")])
def test_difys_published_web_apps_can_still_be_framed(site, path):
    status, body, got = _get(site, "dify.ai.local", path, SESSION)
    assert status == 200 and body["upstream"] == "dify-web"
    assert _security_headers(got) == WITHOUT_FRAME, path


@needs_caddy
def test_dify_web_apps_login_redirect_gets_no_frame_header_from_caddy(site):
    status, _, got = _get(site, "dify.ai.local", "/chatbot/AbC123")
    assert status == 302 and _security_headers(got) == WITHOUT_FRAME


@needs_caddy
@pytest.mark.parametrize("path", [
    "/", "/signin", "/apps", "/device", "/chats", "/chat-messages", "/agents", "/workflows",
    "/app/chat", "/console/api/apps", "/api/chat-messages", "/files/x", "/chat/../apps",
])
def test_the_rest_of_dify_cannot_be_framed_by_another_origin(site, path):
    status, _, got = _get(site, "dify.ai.local", path, SESSION)
    assert status == 200
    assert _security_headers(got) == ALL_SET, path


@needs_caddy
@pytest.mark.parametrize("host,path", [
    ("ai.local", "/n8n/chat"), ("webui.ai.local", "/chat/x"), ("openhands.ai.local", "/workflow/x"),
])
def test_the_exception_is_difys_alone(site, host, path):
    _, _, got = _get(site, host, path, SESSION)
    assert _security_headers(got) == ALL_SET


# ── WebSockets and streams still work ───────────────────────────────────────

@needs_caddy
@pytest.mark.parametrize("host,path", [
    ("ai.local", "/loadout/ws"), ("ai.local", "/n8n/rest/push"), ("ai.local", "/grafana/api/live/ws"),
    ("ai.local", "/jupyter/api/kernels/k1/channels"), ("ai.local", "/minio/ws/objectManager"),
    ("webui.ai.local", "/ws/socket.io/?transport=websocket"),
    ("openhands.ai.local", "/socket.io/?transport=websocket"), ("dify.ai.local", "/console/api/ws"),
    ("comfyui.ai.local", "/ws"), ("invokeai.ai.local", "/ws/socket.io/"),
    ("kohya.ai.local", "/queue/join"), ("unsloth.ai.local", "/ws"),
])
def test_websockets_still_upgrade_and_carry_data_both_ways(site, host, path):
    request = (f"GET {path} HTTP/1.1\r\nHost: {host}:{site.port}\r\nUpgrade: websocket\r\n"
               "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
               "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nCookie: session=ok\r\n\r\n")
    with socket.create_connection(("127.0.0.1", site.port), timeout=10) as sock:
        sock.sendall(request.encode())
        reader = sock.makefile("rb")
        assert reader.readline().split()[1] == b"101"
        while reader.readline() not in (b"\r\n", b""):
            pass
        for message in (b"ping", b"again"):
            # in two pieces, as a busy network may deliver it
            sock.sendall(message[:2])
            time.sleep(0.02)
            sock.sendall(message[2:])
            assert reader.read(len(message)) == message.upper()


@needs_caddy
@pytest.mark.parametrize("host,path,headers", [
    ("ai.local", "/v1/chat/completions", BEARER), ("ai.local", "/loadout/logs/stream", SESSION),
    ("webui.ai.local", "/api/chat/completions", SESSION), ("dify.ai.local", "/v1/chat-messages", BEARER),
])
def test_an_event_stream_is_not_held_back(site, host, path, headers):
    """The first event arrives while the app is still holding the second one."""
    STREAM.release.clear()
    conn = http.client.HTTPConnection("127.0.0.1", site.port, timeout=5)
    try:
        conn.request("GET", path, headers={**headers, "Host": f"{host}:{site.port}",
                                           "Accept": "text/event-stream"})
        response = conn.getresponse()
        assert _security_headers(response.headers) == ALL_SET
        assert response.readline() == b"data: one\n"
        STREAM.release.set()
        assert response.read() == b"\ndata: two\n\n"
    finally:
        STREAM.release.set()
        conn.close()
