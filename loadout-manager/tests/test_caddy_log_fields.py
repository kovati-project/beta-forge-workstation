"""
What the Caddy front door leaves out of its logs, against a REAL Caddy (tests/caddy_harness.py
runs the whole Caddyfile.security, global options and `log` blocks included, with stand-in
upstreams): credential headers, credential query values and Dify's URL secrets are not
written to the access log or to Caddy's own log, and everything else is
(docs/runbooks/caddy-subpaths.md, "What the logs leave out"). Skipped without a caddy
binary (CADDY_BIN, or `caddy` on PATH).

Every made-up secret starts with `madeup` (in some letter case), and nothing else does: a
log with that word in it wrote one down. The same requests are sent signed in, signed out
(refused), with every upstream down (502) and with `debug` on.
"""

import http.client
import itertools
import json
import re
import socket
import time
from urllib.parse import quote

import pytest

from caddy_harness import CADDYFILE, Upstream, WholeFile, adapted, caddy_binary, containers

needs_caddy = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

SITE_NAMES = sorted({a.strip() for s in re.findall(WholeFile.SITE, CADDYFILE.read_text(encoding="utf-8"), re.M)
                     if s not in (":80", "http://:2021", "https://") for a in s.split(",")})

_numbers = itertools.count()


def secret():
    return f"MadeUp{next(_numbers):04d}xq"


# ── what is sent: (host, path, headers) ─────────────────────────────────────

CREDENTIAL_HEADERS = [
    "X-API-Key", "x-api-key", "X-N8N-API-KEY", "x-n8n-api-KEY", "api-key", "apikey", "X-Auth-Token",
    "X-Access-Token", "X-Session-API-Key", "X-App-Passport", "X-Amz-Security-Token", "X-CSRF-Token",
    "X-CSRFToken", "X-XSRF-TOKEN", "X-XSRFToken", "X-authentik-CSRF", "Authorization", "Proxy-Authorization",
    "X-Api-Token", "X-Goog-Api-Key", "Private-Token", "X-Gitlab-Token", "X-Webhook-Secret",
    "Sec-WebSocket-Protocol",
    # written with `_`
    "X_API_KEY", "X_N8N_API_KEY", "api_key", "X_Api_Token", "X_Goog_Api_Key", "X_Auth_Token",
    "X_Access_Token", "Private_Token", "X_Gitlab_Token", "X_Webhook_Secret", "X_Session_API_Key",
    "X_App_Passport", "X_Amz_Security_Token", "X_CSRF_Token", "X_CSRFToken", "X_XSRF_TOKEN",
    "X_XSRFToken", "X_authentik_CSRF", "Sec_WebSocket_Protocol", "Proxy_Authorization",
]
PARAMETERS = [
    "token", "Token", "TOKEN", "access_token", "accessToken", "refresh_token", "id_token", "auth_token",
    "flow_token", "itoken", "code", "CODE", "app_code", "code_verifier", "state", "sign", "sig",
    "signature", "key", "api_key", "apikey", "API-Key", "session_api_key", "secretKey", "client_secret",
    "password", "jwt", "ticket", "_xsrf", "X-Amz-Signature", "X-Amz-Credential", "X-Amz-Security-Token",
    # names with escaped letters, which an app decodes
    "%74oken", "toke%6E", "api%5Fkey", "%73ign", "%2574oken", "c%6Fde",
    "authorization", "session", "sessionid", "session_id", "sid", "keys", "key[]", "code[]",
    "key%5B%5D", "code%5b0%5d", "api.key", "api%20key", "api+key", "api%2Ekey", "authkey", "authcode",
    "privatekey", "clientkey", "passphrase", "pw", "otp", "bearer", "cookie", "hmac", "SAMLResponse",
]
# `{}` is where a secret goes
QUERIES = [
    "/grafana/d/x?orgId=1&token={}&from=now-1h", "/grafana/x?a=1;token={}", "/grafana/x?token={}&token={}",
    "/grafana/x?token={}#frag",
    # an app's address without the slash: the redirect repeats the query in Location
    "/grafana?token={}", "/webui?token={}",
    # a `;` inside a value is part of it: the whole value goes
    "/grafana/x?token={};{}", "/grafana/x?%74oken={};{}", "/grafana/x?next=%2F{};{}",
    # nested addresses: a literal colon, a relative one, a user name and password
    "/grafana/x?next=https:%2F%2Fdify.ai.local%2Fe%2F{}", "/grafana/x?next=https:/%2Fdify.ai.local%2Fe%2F{}",
    "/grafana/x?next=triggers%2Fwebhook%2F{}", "/grafana/x?next=dify%2Fmcp%2Fserver%2F{}%2Fmcp",
    "/grafana/x?next=e%2F{}", "/grafana/x?url=http://user:{}@host/x", "/grafana/x?url=http://{}:x@host",
    "/grafana/x?url=http://user:{}%40host/x",
    "/grafana/x?next=/user/login?token={}", "/grafana/x?next=%2Fuser%2Flogin%3Ftoken%3D{}",
    "/grafana/x?query=next%253D%252Fapplication%252Fo%252F%253Fstate%253D{}",
    "/grafana/x?redirect_uri=https%3A%2F%2Fai.local%2Fcb%3Fx%3D{}", "/grafana/x?rd=%2Ftriggers%2Fwebhook%2F{}",
    "/grafana/x?rd=https%3A%2F%2Fdify.ai.local%2Fmcp%2Fserver%2F{}%2Fmcp", "/grafana/x?url=%2fe%2f{}%2fx",
    "/grafana/x?rd=https://dify.ai.local/triggers/webhook/{}", "/grafana/x?next=/e/{}/x&a=1",
    "/outpost.goauthentik.io/callback?code={}&state={}&X-authentik-auth-callback=true",
    "/if/flow/x/?next=%2Fapplication%2Fo%2Fauthorize%2F%3Fstate%3D{}",
]
# Dify's URL secrets, on its own host; some spelled so that Caddy does not route them to Dify
DIFY_PATHS = [
    "/triggers/webhook/{}", "/triggers/webhook-debug/{}", "/triggers/plugin/{}?x=1", "/triggers/{}",
    "/mcp/server/{}/mcp", "/mcp/{}", "/e/{}", "/e/{}/path/x", "/TRIGGERS/Webhook/{}", "/MCP/Server/{}/mcp",
    "/E/{}/x", "//triggers//webhook//{}", "/./triggers/webhook/{}", "/x/../triggers/webhook/{}",
    "/triggers/./webhook/{}", "/mcp/server/../server/{}/mcp", "/%74riggers/webhook/{}", "/triggers/%77ebhook/{}",
    "/triggers/webhook/{}%41", "/triggers%2Fwebhook%2F{}", "/e%2F{}", "/%65/{}", "/mcp%2fserver/{}/mcp",
]
# URL-carrying headers (some a client sends, one Caddy adds itself)
URL_HEADERS = ["Referer", "X-Forwarded-Uri", "X-Authentik-Redirect-Uri", "Dify-Hook-Url",
               "X-Original-Url", "X-Original-Uri", "X_Forwarded_Uri", "X_Authentik_Redirect_Uri",
               "Dify_Hook_Url", "X_Original_URL", "X_Original_URI"]
URL_VALUES = [
    "http://user:{}@ai.local/x",
    "https://ai.local/grafana/x?token={}", "https://dify.ai.local/triggers/webhook/{}",
    "https://dify.ai.local/e/{}/x", "/mcp/server/{}/mcp",
    "https://auth.ai.local/if/flow/x/?next=%2Fo%2F%3Fstate%3D{}",
]


def _fill(template):
    return re.sub(r"\{\}", lambda _: secret(), template)


def cases():
    out = []
    for name in CREDENTIAL_HEADERS:
        value = f"Bearer {secret()}" if name.endswith("Authorization") else secret()
        out.append(("ai.local", "/grafana/h", {name: value}))
        out.append(("dify.ai.local", "/v1/parameters", {name: value}))
    out.append(("ai.local", "/grafana/c", {"Cookie": f"session=ok; other={secret()}"}))
    out += [("ai.local", f"/grafana/q?orgId=1&{p}={secret()}", {}) for p in PARAMETERS]
    out += [("ai.local", _fill(q), {}) for q in QUERIES]
    out += [("dify.ai.local", _fill(p), {}) for p in DIFY_PATHS]
    out += [("ai.local", _fill("/dify" + p), {}) for p in DIFY_PATHS[:8]]      # redirected, Location repeats it
    out += [("ai.local", "/grafana/r", {name: _fill(value)}) for name in URL_HEADERS for value in URL_VALUES]
    # every site with a log
    for host in SITE_NAMES:
        out.append((host, f"/?token={secret()}", {"X-API-Key": secret()}))
        out.append((host, _fill("/v1/x?api_key={}"), {"Authorization": f"Bearer {secret()}"}))
        out.append((host, _fill("/api/public/x?key={}"), {"Authorization": f"Basic {secret()}"}))
    out.append(("unknown.invalid", _fill("/?token={}"), {"X-API-Key": secret()}))
    return out


# ── stand-ins ───────────────────────────────────────────────────────────────

def _send(handler, status, headers=(), body=b""):
    handler.send_response(status)
    for name, value in headers:
        handler.send_header(name, value)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(body)


def _authentik(handler):
    """Signed out: a redirect to the login that carries a state and the URL asked for."""
    if "session=ok" in (handler.headers.get("Cookie") or ""):
        _send(handler, 200, [("X-Authentik-Groups", "authentik Admins")])
    else:
        asked = "{}://{}{}".format(handler.headers.get("X-Forwarded-Proto"), handler.headers.get("X-Forwarded-Host"),
                                   handler.headers.get("X-Forwarded-Uri"))
        _send(handler, 302, [("Location", "https://auth.ai.local/application/o/authorize/?client_id=x"
                                          f"&state={secret()}&rd={quote(asked, safe='')}")])


def _app(handler):
    if handler.path.startswith("/outpost.goauthentik.io/auth/caddy"):
        _authentik(handler)
    elif "halfway" in handler.path:          # dies in the middle of its answer
        handler.send_response(200)
        handler.send_header("Content-Length", "100")
        handler.end_headers()
        handler.wfile.write(b"only the start")
        handler.close_connection = True
    elif "moved" in handler.path:
        _send(handler, 302, [("Location", f"https://ai.local/cb?code={secret()}&state={secret()}"),
                             ("X-Plain", "kept")])
    elif "answers" in handler.path:         # every credential header, on an answer
        _send(handler, 200, [(name, secret()) for name in CREDENTIAL_HEADERS], b"ok")
    elif "refresh" in handler.path:
        _send(handler, 200, [("Refresh", _fill("0; url=https://dify.ai.local/triggers/webhook/{}")),
                             ("Content-Location", _fill("/x?token={}"))], b"ok")
    elif "located" in handler.path:
        _send(handler, 200, [("Refresh", _fill("5;url=/cb?code={}")),
                             ("Content-Location", _fill("https://dify.ai.local/e/{}/x"))], b"ok")
    elif "implicit" in handler.path:
        _send(handler, 302, [("Location", f"https://ai.local/cb#access_token={secret()}&x=1")])
    else:
        _send(handler, 200, body=b"ok")
    return True


class _Down:
    """An upstream nothing listens on: its port stays bound, so nothing else can take it."""

    def __init__(self):
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]

    def stop(self):
        self.socket.close()


class Logs:
    """One run of Caddy: what it was asked, and what it wrote."""

    def __init__(self, sent, down=False, debug=False, cookie="session=ok"):
        app = _Down() if down else Upstream("app", _app)
        caddy = WholeFile(dict.fromkeys(containers(), app), debug=debug)
        if down:
            caddy.authentik.stop()
            caddy.authentik = _Down()
        else:
            caddy.authentik.stop()
            caddy.authentik = Upstream("authentik", _app)
        self.statuses = []
        with caddy:
            for host, path, headers in sent:
                headers = dict(headers)
                if cookie and "Cookie" not in headers:
                    headers["Cookie"] = cookie
                try:
                    self.statuses.append(caddy.request(host, path, headers)[0])
                except http.client.IncompleteRead:      # an answer cut off in the middle
                    self.statuses.append("cut")
            time.sleep(0.3)                                  # warnings come after the answer
            caddy.proc.terminate()
            caddy.proc.wait(10)
            self.access = caddy.access_log.read_text(encoding="utf-8")
            self.own = caddy.stderr_log.read_text(encoding="utf-8")
        app.stop()
        self.port = caddy.port

    def written_down(self):
        """The made-up secrets that are in a log, each with a line that has it."""
        found = {}
        for line in (self.access + self.own).splitlines():
            for match in re.findall(r"madeup\d*", line, re.I):
                found.setdefault(match, line[:600])
        return found

    def entries(self, text=None):
        return [json.loads(line) for line in (self.access if text is None else text).splitlines()
                if line.startswith("{")]

    def entry(self, path_start):
        [found] = [e for e in self.entries() if e["request"]["uri"].startswith(path_start)]
        return found


# `moved`, `implicit`, `refresh`, `located` and `answers` make the app put secrets in its
# answer's headers; `halfway` makes it die in mid-answer, which Caddy reports in its own log
# with the request
EXTRA = [
    ("ai.local", "/grafana/moved", {}), ("ai.local", "/grafana/implicit", {}),
    ("ai.local", "/grafana/refresh", {}), ("ai.local", "/grafana/located", {}),
    ("ai.local", "/grafana/answers", {}),
    ("ai.local", f"/grafana/halfway?token={secret()}", {"X-API-Key": secret(),
                                                        "Referer": f"https://dify.ai.local/mcp/server/{secret()}/mcp"}),
    ("dify.ai.local", f"/e/{secret()}/halfway", {"X-N8N-API-KEY": secret()}),
    ("dify.ai.local", f"/triggers/webhook/{secret()}?halfway=1", {}),
]


def _run(**options):
    sent = cases() + EXTRA
    logs = Logs(sent, **options)
    logs.sent = sent
    return logs


@pytest.fixture(scope="module")
def signed_in():
    return _run()


# ── nothing secret, in any of the four cases ────────────────────────────────

def _check(logs):
    # every request to a named site is in the access log
    logged = [s for s in logs.sent if s[0] != "unknown.invalid"]
    assert len(logs.entries()) == len(logged)
    assert logs.written_down() == {}


@needs_caddy
def test_answered_requests_leave_no_secret_in_any_log(signed_in):
    assert {200, 302, 404} <= set(signed_in.statuses)
    assert "aborting with incomplete response" in signed_in.own      # the warning was written, and checked
    _check(signed_in)


@needs_caddy
def test_refused_requests_leave_no_secret_in_any_log():
    logs = _run(cookie=None)
    refused = [e for e in logs.entries() if "/application/o/authorize/" in str(e["resp_headers"].get("Location"))]
    assert len(refused) > 50                # sign-in redirects, which repeat the URL asked for
    _check(logs)


@needs_caddy
def test_failed_requests_leave_no_secret_in_any_log():
    logs = _run(down=True)
    errors = [e for e in logs.entries(logs.own) if e.get("status") == 502]
    assert len(errors) > 50                 # each is repeated in Caddy's own log
    # with what is needed to find the fault
    assert all("connection refused" in e["msg"] and e["duration"] >= 0 and e["request"]["method"] == "GET"
               and e["request"]["host"] and e["request"]["uri"].startswith("/") for e in errors)
    _check(logs)


@needs_caddy
def test_with_debug_on_no_secret_is_in_any_log():
    logs = _run(debug=True)
    assert '"msg":"upstream roundtrip"' in logs.own
    _check(logs)


# ── what is still there ─────────────────────────────────────────────────────

@needs_caddy
def test_the_rest_of_a_request_is_logged_as_before():
    sent = [
        ("ai.local", "/grafana/d/abc?orgId=1&token=" + secret() + "&from=now-1h", {"X-API-Key": secret()}),
        ("ai.local", "/loadout/api/mcp/servers/fetch/test?x=a+b%20c", {"User-Agent": "probe/1.0"}),
        ("ai.local", "/n8n/rest/e/1?monkey=banana&decode=1&max=10", {}),
        ("ai.local", "/jupyter/api/contents/triggers/notes.ipynb", {"Referer": "https://ai.local/jupyter/lab?a=1"}),
        ("dify.ai.local", "/e/" + secret() + "/some/page?a=1", {}),
        ("dify.ai.local", "/triggers/webhook/" + secret() + "?a=1", {}),
        ("dify.ai.local", "/mcp/server/" + secret() + "/mcp", {}),
        # close to a credential's name or a nested address, and neither
        ("ai.local", "/loadout/x?pin=true&sidebar=1&keyword=a&side=b&url=http://example.com/a&at=12:30", {}),
        # an `@` in an address's path is not a user name
        ("ai.local", "/loadout/y?url=http://h/@scope/pkg", {}),
    ]
    logs = Logs(sent)
    assert logs.written_down() == {}

    first = logs.entry("/grafana/d/abc")
    assert first["request"]["uri"] == "/grafana/d/abc?orgId=1&token=REDACTED&from=now-1h"
    assert first["request"]["headers"]["X-Api-Key"] == ["REDACTED"]
    assert first["request"]["method"] == "GET" and first["request"]["host"] == f"ai.local:{logs.port}"
    assert first["request"]["client_ip"] == "127.0.0.1" == first["request"]["remote_ip"]
    assert first["status"] == 200 and first["size"] == 2 and first["duration"] > 0

    assert [e["request"]["uri"] for e in logs.entries()[1:]] == [
        "/loadout/api/mcp/servers/fetch/test?x=a+b%20c",
        "/n8n/rest/e/1?monkey=banana&decode=1&max=10",
        "/jupyter/api/contents/triggers/notes.ipynb",
        "/e/REDACTED/some/page?a=1",
        "/triggers/webhook/REDACTED?a=1",
        "/mcp/server/REDACTED/mcp",
        "/loadout/x?pin=true&sidebar=1&keyword=a&side=b&url=http://example.com/a&at=12:30",
        "/loadout/y?url=http://h/@scope/pkg",
    ]
    assert logs.entry("/loadout/api/")["request"]["headers"]["User-Agent"] == ["probe/1.0"]
    assert logs.entry("/jupyter/")["request"]["headers"]["Referer"] == ["https://ai.local/jupyter/lab?a=1"]


@needs_caddy
def test_every_site_logs_through_the_filter():
    """In Caddy's own reading of the file: a site added with a `log` block of its own fails."""
    logs = adapted()["logging"]["logs"]
    assert len(logs) > 2 and "default" in logs
    fields = {name: log["encoder"]["fields"] for name, log in logs.items()}
    assert all(f == fields["default"] for f in fields.values())
    assert "request>uri" in fields["default"] and "request>headers>X-Api-Key" in fields["default"]
