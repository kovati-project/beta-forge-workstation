"""
FR-03: browser writes need an allowed Origin and X-Requested-With; CORS lists
explicit origins instead of "*" with credentials.

curl-style callers (no Origin, no Cookie) must keep working: scripts/*.sh,
Alertmanager and the runbooks POST to :8800 without any browser headers.
"""

import re
from pathlib import Path

import pytest

from test_api_access import CADDY_IP, LAN_IP, _client, _make_key, access, enforce  # noqa: F401

XRW = {"X-Requested-With": "kovati-ui"}
EVIL = "http://evil.example"

WRITES = [
    ("POST", "/stop"), ("POST", "/activate/anything"), ("POST", "/api/keys/generate?name=x"),
    ("DELETE", "/api/keys/x"), ("POST", "/api/secrets/rotate-all"),
    ("DELETE", "/api/storage/file?path=/data/x"), ("POST", "/schedule"),
]


@pytest.fixture
def web(lm, access):
    return _client(lm, LAN_IP)


# ── cross-site requests are refused, side effects never happen ───────────────

@pytest.mark.parametrize("method,path", WRITES)
@pytest.mark.parametrize("origin", [EVIL, "null", "https://ai.local.evil.example",
                                    "http://localhost:3000", "http://ai.local:8801", "http://[x"])
def test_foreign_origin_write_is_403(lm, web, method, path, origin):
    r = web.request(method, path, headers={"Origin": origin, **XRW})
    assert r.status_code == 403, (method, path, origin)
    assert "origin" in r.json()["detail"]["message"].lower()
    assert lm.docker.calls == []


def test_simple_cross_site_form_post_cannot_stop_the_stack(lm, web):
    """The FR-03 attack: a form post from another site, no custom header."""
    r = web.post("/stop", headers={"Origin": EVIL, "Content-Type": "application/x-www-form-urlencoded"},
                 content="a=b")
    assert r.status_code == 403
    assert lm.docker.calls == []
    assert lm.state["active_profile"] is None


def test_csrf_check_runs_whether_or_not_auth_is_enforced(lm, enforce):
    # 403 (not 401): the origin is judged before credentials are looked at
    assert _client(lm, LAN_IP).post("/stop", headers={"Origin": EVIL, **XRW}).status_code == 403
    raw = _make_key(enforce)
    r = _client(lm, LAN_IP).post("/stop", headers={"Origin": EVIL, "X-API-Key": raw})
    assert r.status_code == 403


def test_reads_are_not_origin_checked(lm, web):
    assert web.get("/status", headers={"Origin": EVIL}).status_code == 200


# ── the UI keeps working ─────────────────────────────────────────────────────

@pytest.mark.parametrize("origin", [
    "https://ai.local", "http://ai.local", "http://localhost", "http://localhost:8800",
    "https://localhost", "http://127.0.0.1:8800", "HTTPS://AI.LOCAL/",
])
def test_ui_origins_with_header_pass(lm, web, origin):
    assert web.post("/stop", headers={"Origin": origin, **XRW}).status_code == 200


def test_workstation_host_origin_is_allowed(lm, web, monkeypatch):
    monkeypatch.setenv("WORKSTATION_HOST", "10.10.10.2")
    assert web.post("/stop", headers={"Origin": "http://10.10.10.2:8800", **XRW}).status_code == 200
    assert web.post("/stop", headers={"Origin": "http://10.10.10.9:8800", **XRW}).status_code == 403


def test_workstation_host_read_from_env_file(lm, web, access):
    access.ENV_FILE.write_text("WORKSTATION_HOST=box.lan\n")
    assert web.post("/stop", headers={"Origin": "https://box.lan", **XRW}).status_code == 200


def test_extra_allowed_origins(lm, web, monkeypatch):
    monkeypatch.setenv("LOADOUT_ALLOWED_ORIGINS",
                       "http://localhost:5173, https://ops.example/ , *, HTTP://Dev.Example:8443")
    for o in ("http://localhost:5173", "https://ops.example", "http://dev.example:8443"):
        assert web.post("/stop", headers={"Origin": o, **XRW}).status_code == 200, o
    # a "*" entry is ignored rather than turning the check off
    assert web.post("/stop", headers={"Origin": EVIL, **XRW}).status_code == 403
    from api.access import allowed_origins
    assert "*" not in allowed_origins()     # the list CORS is built from


def test_ui_on_the_lan_ip_not_listed_anywhere(lm, access):
    """The box is browsed at its LAN IP, which need not be WORKSTATION_HOST."""
    c = _client(lm, LAN_IP)
    h = {"Origin": "http://192.168.1.102:8800", "Host": "192.168.1.102:8800", **XRW}
    assert c.post("/stop", headers=h).status_code == 200
    h = {"Origin": "https://192.168.1.102", "Host": "192.168.1.102", **XRW}
    assert c.post("/stop", headers=h).status_code == 200


def test_ip_origin_must_match_the_host_header(lm, web):
    h = {"Origin": "http://192.168.1.102:8800", "Host": "10.0.0.5:8800", **XRW}
    assert web.post("/stop", headers=h).status_code == 403


def test_dns_rebinding_hostname_origin_does_not_match_host(lm, web):
    """A rebound page has Origin == Host == its own hostname; hostnames are
    only trusted from the configured list."""
    h = {"Origin": "http://evil.example:8800", "Host": "evil.example:8800", **XRW}
    assert web.post("/stop", headers=h).status_code == 403


def test_browser_write_without_header_is_403(lm, web):
    r = web.post("/stop", headers={"Origin": "https://ai.local"})
    assert r.status_code == 403
    assert "X-Requested-With" in r.json()["detail"]["message"]
    assert lm.docker.calls == []


def test_cookie_request_without_header_is_403(lm, web):
    r = web.post("/stop", headers={"Cookie": "authentik_session=abc"})
    assert r.status_code == 403
    assert web.post("/stop", headers={"Cookie": "authentik_session=abc", **XRW}).status_code == 200


def test_api_key_header_stands_in_for_the_custom_header(lm, access):
    raw = _make_key(access)
    c = _client(lm, LAN_IP)
    for h in ({"X-API-Key": raw}, {"Authorization": f"Bearer {raw}"}):
        assert c.post("/stop", headers={"Origin": "https://ai.local", **h}).status_code == 200


def test_basic_auth_does_not_count(lm, web):
    # browsers replay Basic credentials on their own, so they prove nothing
    h = {"Origin": "https://ai.local", "Authorization": "Basic dTpw"}
    assert web.post("/stop", headers=h).status_code == 403


def test_forward_auth_ui_through_caddy(lm, enforce):
    h = {"Origin": "https://ai.local", **XRW, "X-Authentik-Username": "alice",
         "X-Authentik-Groups": "authentik Admins"}
    assert _client(lm, CADDY_IP).post("/stop", headers=h).status_code == 200


# ── non-browser callers are untouched ────────────────────────────────────────

@pytest.mark.parametrize("method,path", [("POST", "/stop"), ("POST", "/activate/anything"),
                                         ("DELETE", "/api/keys/x"), ("POST", "/schedule")])
def test_curl_without_browser_headers_still_works(lm, web, method, path):
    r = web.request(method, path)
    assert r.status_code != 403, (method, path)


def test_alertmanager_webhook_is_exempt(lm, web):
    r = web.post("/api/alerts/webhook", json={"alerts": []}, headers={"Origin": EVIL})
    assert r.status_code != 403


# ── CORS ─────────────────────────────────────────────────────────────────────

def test_cors_is_not_wildcard_with_credentials(lm, web):
    r = web.options("/stop", headers={"Origin": EVIL, "Access-Control-Request-Method": "POST",
                                      "Access-Control-Request-Headers": "x-requested-with"})
    assert "access-control-allow-origin" not in r.headers
    r = web.get("/status", headers={"Origin": EVIL})
    assert "access-control-allow-origin" not in r.headers


def test_cors_preflight_for_allowed_origin(lm, web):
    r = web.options("/stop", headers={"Origin": "https://ai.local",
                                      "Access-Control-Request-Method": "POST",
                                      "Access-Control-Request-Headers": "x-requested-with"})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "https://ai.local"
    assert r.headers["access-control-allow-credentials"] == "true"
    assert "x-requested-with" in r.headers["access-control-allow-headers"].lower()


def test_cors_response_header_echoes_only_the_allowed_origin(lm, web):
    r = web.get("/status", headers={"Origin": "http://localhost:8800"})
    assert r.headers["access-control-allow-origin"] == "http://localhost:8800"


def test_cors_config_has_no_wildcard(lm):
    from starlette.middleware.cors import CORSMiddleware
    mw = next(m for m in lm.main.app.user_middleware if m.cls is CORSMiddleware)
    origins = mw.kwargs["allow_origins"]
    assert "*" not in origins and "https://ai.local" in origins and "http://localhost:8800" in origins
    assert "*" not in mw.kwargs["allow_headers"] and "*" not in mw.kwargs["allow_methods"]


def test_policy_helpers(access, monkeypatch):
    monkeypatch.setenv("WORKSTATION_HOST", "10.10.10.2")
    origins = access.allowed_origins()
    for o in ("https://ai.local", "http://localhost", "http://localhost:8800",
              "http://10.10.10.2:8800", "http://127.0.0.1:8800"):
        assert o in origins
    assert "*" not in origins
    assert not any(re.search(r":(3000|3001|5678|9090)$", o) for o in origins)
    assert not access.origin_allowed("null") and not access.origin_allowed("")
    assert not access.origin_allowed("file://")
    # an IPv6 WORKSTATION_HOST is bracketed once, whether typed with brackets or not
    for typed in ("FD00::5", "[fd00::5]"):
        monkeypatch.setenv("WORKSTATION_HOST", typed)
        assert "http://[fd00::5]:8800" in access.allowed_origins(), typed
    monkeypatch.setenv("WORKSTATION_HOST", "Box.Example.org")
    assert access.origin_allowed("https://box.example.org")


# ── UI source ────────────────────────────────────────────────────────────────

UI = Path(__file__).resolve().parents[2] / "ui"


def test_ui_installs_the_csrf_header_before_anything_else():
    main = (UI / "src" / "main.jsx").read_text()
    imports = [l for l in main.splitlines() if l.startswith("import ")]
    assert imports[0].startswith("import './utils/http'")
    http = (UI / "src" / "utils" / "http.js").read_text()
    assert "X-Requested-With" in http and "window.fetch" in http
    # the backend and the UI agree on the header name
    from api.access import CSRF_HEADER
    assert CSRF_HEADER == "x-requested-with"
