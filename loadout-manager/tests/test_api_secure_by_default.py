"""
FR-02: with enforcement on, everything is protected unless allowlisted; /ws is
covered; the first key can be bootstrapped from loopback; X-Authentik-* is only
believed from a trusted proxy; admin routes need the admin group (or a key); and
startup is loud while enforcement is off.

Client addresses are set through TestClient(client=(host, port)).
"""

import logging
import re
import threading

import pytest

from test_api_access import CADDY_IP, LAN_IP, _client, _make_key, access, enforce  # noqa: F401

LOOPBACK = "127.0.0.1"
ALICE = {"X-Authentik-Username": "alice"}
ADMIN = {**ALICE, "X-Authentik-Groups": "staff|authentik Admins"}


def _concrete(path):
    return re.sub(r"\{[^}]+\}", "x", path)


# ── default-deny ─────────────────────────────────────────────────────────────

# The GETs FR-02 listed as open even with enforcement on, plus others that
# return logs, config, traces, file contents or user data.
@pytest.mark.parametrize("path", [
    "/api/storage/summary", "/api/storage/list?path=/data", "/api/storage/detail",
    "/api/storage/preview?path=/data/x", "/api/storage/buckets",
    "/api/services/vllm/logs", "/api/services/vllm/logs/stream", "/api/services/vllm",
    "/api/network", "/api/stack/images",
    "/api/operations/alert-routing", "/api/operations/logs", "/api/operations/diagnostics",
    "/api/traces", "/api/models/local", "/api/mcp/servers", "/api/vectors/collections",
    "/api/voice/status", "/api/alerts/history", "/api/admin/users",
    "/schedule", "/docs", "/openapi.json", "/ws", "/does-not-exist",
    # Prometheus-backed history is read only by the Monitor page: not in the open set
    "/api/metrics/gpu/history", "/api/metrics/gpu/history?range=24h",
    "/api/metrics/system/history",
])
def test_default_deny_reads(lm, enforce, path):
    r = _client(lm, LAN_IP).get(path)
    assert r.status_code == 401, (path, r.status_code)


def test_every_route_is_protected_unless_allowlisted(lm, enforce):
    """Walk the real route table: no GET outside the allowlists is reachable."""
    a = enforce
    paths = lm.main.app.openapi()["paths"]
    checked_closed = checked_open = 0
    for path, ops in paths.items():
        if path == "/":
            continue
        for method in ops:
            m = method.upper()
            url = _concrete(path)
            r = _client(lm, LAN_IP).request(m, url, headers={"X-Requested-With": "t"})
            allowlisted = (url in a.OPEN_PATHS
                           or (m == "GET" and url in a.OPEN_READ_PATHS)
                           or (m == "POST" and url == a.BOOTSTRAP_PATH))
            if allowlisted:
                assert r.status_code != 401, (m, path)
                checked_open += 1
            else:
                assert r.status_code == 401, (m, path, r.status_code)
                checked_closed += 1
    assert checked_closed > 80 and checked_open >= 12


@pytest.mark.parametrize("path", [
    "/status", "/loadouts", "/health", "/metrics", "/api/setup/status", "/api/auth/status",
    "/api/metrics/gpu", "/api/metrics/system", "/api/metrics/containers",
    "/api/services", "/api/activity", "/api/training/status", "/",
])
def test_allowlisted_reads_stay_open(lm, enforce, path):
    assert _client(lm, LAN_IP).get(path).status_code != 401


def test_allowlist_does_not_leak_to_siblings(access):
    p = access.is_protected
    assert not p("GET", "/api/services") and p("GET", "/api/services/x")
    assert not p("GET", "/status") and p("GET", "/statusx") and p("GET", "/status/x")
    assert p("POST", "/status") and p("POST", "/health/x")
    assert not p("GET", "/status/") and p("GET", "/api/storage/summary/")
    assert p("DELETE", "/api/alerts/webhook/x")


def test_static_files_open_only_when_they_exist(access, tmp_path, monkeypatch):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>")
    (static / "assets" / "app.js").write_text("x")
    (tmp_path / "secret.txt").write_text("nope")
    monkeypatch.setattr(access, "STATIC_DIR", static)
    p = access.is_protected
    assert not p("GET", "/") and not p("GET", "/index.html")
    assert not p("GET", "/assets/app.js") and not p("HEAD", "/assets/app.js")
    assert p("GET", "/assets/missing.js")          # not a file: default-deny
    assert p("GET", "/assets/../../secret.txt")    # traversal
    assert p("GET", "/assets")                     # directory
    assert p("POST", "/assets/app.js")             # only reads
    assert p("GET", "/api/anything")
    # /api and /ws are never static, whatever the built UI contains
    (static / "api").mkdir()
    (static / "api" / "secrets").write_text("x")
    (static / "ws").write_text("x")
    assert p("GET", "/api/secrets") and p("GET", "/ws")


# ── /ws ──────────────────────────────────────────────────────────────────────

def test_ws_refuses_foreign_origin_even_with_enforcement_off(lm, access):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with _client(lm, LAN_IP).websocket_connect("/ws", headers={"Origin": "http://evil.example"}):
            pass


def test_ws_off_mode_still_open_for_allowed_and_non_browser_clients(lm, access):
    c = _client(lm, LAN_IP)
    with c.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "state"
    with c.websocket_connect("/ws", headers={"Origin": "https://ai.local"}) as ws:
        assert ws.receive_json()["type"] == "state"


def test_ws_foreign_origin_refused_even_with_valid_key(lm, enforce):
    from starlette.websockets import WebSocketDisconnect
    raw = _make_key(enforce)
    with pytest.raises(WebSocketDisconnect):
        with _client(lm, LAN_IP).websocket_connect(
                "/ws", headers={"X-API-Key": raw, "Origin": "http://evil.example"}):
            pass


# ── bootstrap ────────────────────────────────────────────────────────────────

def _bootstrap(lm, host, **kw):
    return _client(lm, host).post("/api/keys/bootstrap", params={"name": "first"}, **kw)


def test_bootstrap_from_loopback_with_no_keys(lm, enforce):
    r = _bootstrap(lm, LOOPBACK)
    assert r.status_code == 200, r.text
    key = r.json()["key"]
    assert key.startswith("nk_") and r.json()["name"] == "first"
    # the key it returned is a working admin credential
    h = {"X-API-Key": key}
    assert _client(lm, LAN_IP).get("/api/keys", headers=h).json()["count"] == 1
    assert _client(lm, LAN_IP).get("/api/secrets", headers=h).status_code != 401


def test_bootstrap_ipv6_loopback(lm, enforce):
    assert _bootstrap(lm, "::1").status_code == 200


def test_bootstrap_works_when_enforcement_is_off(lm, access):
    assert _bootstrap(lm, LOOPBACK).status_code == 200


def test_bootstrap_closes_after_the_first_key(lm, enforce):
    assert _bootstrap(lm, LOOPBACK).status_code == 200
    assert _bootstrap(lm, LOOPBACK).status_code == 409


def test_bootstrap_closed_while_an_admin_key_exists(lm, enforce):
    _make_key(enforce)
    assert _bootstrap(lm, LOOPBACK).status_code == 409


@pytest.mark.parametrize("host", [LAN_IP, CADDY_IP, "172.17.0.1", "testclient"])
def test_bootstrap_refused_off_loopback(lm, enforce, host):
    r = _bootstrap(lm, host)
    assert r.status_code == 403
    from api import keys
    assert keys.key_count() == 0


@pytest.mark.parametrize("header", ["X-Forwarded-For", "X-Real-IP", "Forwarded", "X-Forwarded-Host"])
def test_bootstrap_refused_when_relayed_by_a_proxy(lm, enforce, header):
    """A proxy on the same host would make every caller look like loopback."""
    r = _bootstrap(lm, LOOPBACK, headers={header: "192.168.1.50"})
    assert r.status_code == 403
    from api import keys
    assert keys.key_count() == 0


def test_bootstrap_validates_name_and_scope(lm, enforce):
    c = _client(lm, LOOPBACK)
    assert c.post("/api/keys/bootstrap", params={"name": "../x"}).status_code == 400
    assert c.post("/api/keys/bootstrap", params={"name": "ok", "scope": "a b"}).status_code == 400
    from api import keys
    assert keys.key_count() == 0


def test_bootstrap_race_creates_exactly_one_key(lm, access):
    from fastapi import HTTPException
    from api import keys
    results = []
    gate = threading.Barrier(8)

    def go(i):
        gate.wait()
        try:
            keys.create_key(f"k{i}", bootstrap=True)
            results.append("ok")
        except HTTPException as e:
            results.append(e.status_code)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 1 and results.count(409) == 7
    assert keys.key_count() == 1


def test_other_key_routes_still_need_credentials(lm, enforce):
    c = _client(lm, LOOPBACK)
    assert c.post("/api/keys/generate", params={"name": "x"}).status_code == 401
    assert c.get("/api/keys").status_code == 401


# ── X-Authentik-* trust ──────────────────────────────────────────────────────

def test_groups_header_ignored_from_untrusted_source(lm, enforce):
    # A LAN caller forging both headers is still unauthenticated.
    assert _client(lm, LAN_IP).get("/api/secrets", headers=ADMIN).status_code == 401


def test_untrusted_source_cannot_use_groups_with_a_key(lm, enforce):
    # A key is admin by itself; a forged groups header adds nothing and breaks nothing.
    raw = _make_key(enforce)
    r = _client(lm, LAN_IP).get("/api/secrets", headers={"X-API-Key": raw, "X-Authentik-Groups": "x"})
    assert r.status_code not in (401, 403)


# ── admin role ───────────────────────────────────────────────────────────────

ADMIN_ONLY = [
    ("GET", "/api/admin/status"), ("GET", "/api/admin/users"), ("POST", "/api/admin/users"),
    ("DELETE", "/api/admin/users/1"), ("GET", "/api/secrets"),
    # #161: destructive or host-changing routes that used to be open to any signed-in user
    ("POST", "/api/backup/restore/20260101-000000"), ("DELETE", "/api/backup/20260101-000000"),
    ("POST", "/api/stack/update"), ("POST", "/api/stack/rollback/vllm"),
    ("POST", "/api/setup/probe"), ("POST", "/api/setup/recommend"),
    ("POST", "/api/setup/generate-secrets"), ("POST", "/api/setup/network"),
    ("POST", "/api/setup/provision"), ("POST", "/api/setup/validate"),
    ("POST", "/api/setup/complete"), ("DELETE", "/api/setup/completion-flag"),
    # user roles (#288: moved from /api/auth/users to Admin > Users' API)
    ("POST", "/api/admin/users/1/promote"), ("POST", "/api/admin/users/1/demote"),
    ("POST", "/api/secrets/rotate-all"), ("POST", "/api/secrets/FOO/rotate"),
    ("DELETE", "/api/storage/file?path=/data/x"),
    ("DELETE", "/api/vectors/collections/x"),
    ("GET", "/api/keys"), ("POST", "/api/keys/generate?name=x"), ("DELETE", "/api/keys/x"),
    ("GET", "/api/config"), ("PATCH", "/api/config/LOADOUT_REQUIRE_AUTH"),
    # custom loadouts and the loadout assistant (#140): writes are admin; chat's tools
    # edit loadouts without confirmation, so it is gated like POST /loadouts
    ("POST", "/loadouts"), ("PUT", "/loadouts/mine"), ("DELETE", "/loadouts/mine"),
    ("PUT", "/api/assistant/config"), ("POST", "/api/assistant/test"),
    ("POST", "/api/assistant/chat"), ("POST", "/api/assistant/confirm"),
    ("POST", "/api/assistant/dismiss"),
    # saved configs (#249): which model the assistant uses, and its keys
    ("POST", "/api/assistant/configs"), ("PUT", "/api/assistant/configs/x"),
    ("DELETE", "/api/assistant/configs/x"), ("POST", "/api/assistant/configs/x/activate"),
    ("POST", "/api/assistant/configs/x/test"), ("POST", "/api/assistant/configs/test"),
]


@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_non_admin_forward_auth_user_is_refused(lm, enforce, method, path):
    r = _client(lm, CADDY_IP).request(method, path, headers=ALICE)
    assert r.status_code == 403, (method, path, r.status_code)
    # the UI knows this refusal by its start (ui/src/utils/apiErrors.js isAdminOnly)
    assert r.json()["detail"]["message"].startswith("Admin only:")


@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_admin_group_passes_the_gate(lm, enforce, method, path):
    r = _client(lm, CADDY_IP).request(method, path, headers=ADMIN)
    assert r.status_code not in (401, 403), (method, path, r.status_code)


@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_api_key_counts_as_admin(lm, enforce, method, path):
    raw = _make_key(enforce)
    r = _client(lm, LAN_IP).request(method, path, headers={"X-API-Key": raw})
    assert r.status_code not in (401, 403), (method, path, r.status_code)


def test_setup_status_stays_open_and_other_backup_stack_routes_stay_ordinary(lm, enforce):
    # The UI reads /api/setup/status before anyone has signed in.
    assert _client(lm, LAN_IP).get("/api/setup/status").status_code == 200
    c = _client(lm, CADDY_IP)
    for method, path in [("GET", "/api/backup/history"), ("GET", "/api/backup/config"),
                         ("GET", "/api/stack/images")]:
        assert c.request(method, path, headers=ALICE).status_code != 403, (method, path)


@pytest.mark.parametrize("method,path,expected", [
    ("POST", "/api/setup/probe", True), ("DELETE", "/api/setup/completion-flag", True),
    ("GET", "/api/setup/status", False), ("GET", "/api/setup/anything", False),
    ("POST", "/api/stack/update", True), ("POST", "/api/stack/update/", True),
    ("POST", "/api/stack/rollback/x", True), ("GET", "/api/stack/images", False),
    ("POST", "/api/backup/restore/x", True), ("DELETE", "/api/backup/x", True),
    ("DELETE", "/api/backup/x/", True),
    ("POST", "/api/backup/run", True), ("GET", "/api/backup/history", False),
    ("PATCH", "/api/backup/config", True), ("GET", "/api/backup/config", False),
    ("POST", "/api/operations/backup", True), ("POST", "/api/operations/restart-service", True),
    ("POST", "/api/operations/restart-service/", True), ("GET", "/api/operations/services", False),
    ("POST", "/api/operations/system-update", True),
    ("POST", "/api/models/local/register", True), ("GET", "/api/models/local", False),
    ("POST", "/api/mcp/test", True), ("POST", "/api/mcp/filesystem/test", True),
    ("GET", "/api/mcp/servers", False), ("GET", "/api/mcp/servers/filesystem/tools", False),
    ("POST", "/api/vectors/search", False), ("POST", "/api/voice/transcribe", False),
    ("POST", "/api/voice/synthesize", False), ("POST", "/api/alerts/webhook", False),
    ("POST", "/api/admin/users/1/promote", True), ("POST", "/api/admin/users/1/demote", True),
    ("DELETE", "/api/admin/users/1", True), ("GET", "/api/admin/users", True),
    ("GET", "/api/auth/status", False),
    # prefixes match whole path segments only
    ("POST", "/api/setupx", False), ("POST", "/api/stack/updates", False),
])
def test_requires_admin_policy(access, method, path, expected):
    assert access.requires_admin(method, path) is expected


def test_appliance_mode_gates_setup_writes_too(lm, access, monkeypatch):
    # main.py used to skip auth for every /api/setup path in appliance mode.
    monkeypatch.setenv("KOVATI_OS_MODE", "appliance")
    assert _client(lm, LAN_IP).get("/api/setup/status").status_code == 200
    assert _client(lm, LAN_IP).post("/api/setup/probe", headers=ADMIN).status_code == 401
    assert _client(lm, CADDY_IP).post("/api/setup/probe", headers=ALICE).status_code == 403
    assert _client(lm, CADDY_IP).post("/api/setup/probe", headers=ADMIN).status_code not in (401, 403)


def test_non_admin_keeps_ordinary_access(lm, enforce):
    c = _client(lm, CADDY_IP)
    assert c.post("/stop", headers=ADMIN).status_code == 200
    assert c.post("/stop", headers=ALICE).status_code == 403   # admin-only since #216
    assert c.get("/api/network", headers=ALICE).status_code != 403
    assert c.get("/api/storage/summary", headers=ALICE).status_code != 403
    # only DELETE /api/storage/file is admin-gated, not the rest of storage
    assert c.delete("/api/storage/file?path=/data/x", headers=ALICE).status_code == 403


def test_group_match_is_exact(lm, enforce):
    c = _client(lm, CADDY_IP)
    for groups in ("authentik Admins2", "Authentik Admins", "authentik Admins extra", "", "a,authentik Admins"):
        r = c.get("/api/secrets", headers={**ALICE, "X-Authentik-Groups": groups})
        assert r.status_code == 403, groups
    r = c.get("/api/secrets", headers={**ALICE, "X-Authentik-Groups": "authentik Admins"})
    assert r.status_code != 403


def test_custom_admin_group(lm, enforce, monkeypatch):
    monkeypatch.setenv("LOADOUT_ADMIN_GROUP", "kovati-ops")
    c = _client(lm, CADDY_IP)
    assert c.get("/api/secrets", headers={**ALICE, "X-Authentik-Groups": "authentik Admins"}).status_code == 403
    assert c.get("/api/secrets", headers={**ALICE, "X-Authentik-Groups": "x|kovati-ops"}).status_code != 403


def test_no_role_gating_when_enforcement_is_off(lm, access):
    # Off means off: nobody is authenticated, so nothing can be role-checked.
    assert _client(lm, LAN_IP).get("/api/keys").status_code == 200


def test_appliance_mode_enforces_admin_even_with_switch_off(lm, access, monkeypatch):
    monkeypatch.setenv("KOVATI_OS_MODE", "appliance")
    c = _client(lm, CADDY_IP)
    assert c.get("/api/keys", headers=ALICE).status_code == 403
    assert c.get("/api/keys", headers=ADMIN).status_code == 200
    assert _client(lm, LAN_IP).get("/api/keys", headers=ADMIN).status_code == 401


def test_appliance_mode_bootstrap_does_not_need_a_session(lm, access, monkeypatch):
    monkeypatch.setenv("KOVATI_OS_MODE", "appliance")
    assert _bootstrap(lm, LOOPBACK).status_code == 200


def test_settings_in_config_schema():
    from config import CONFIG_SCHEMA_MAP
    for key in ("LOADOUT_ADMIN_GROUP", "LOADOUT_ALLOWED_ORIGINS"):
        assert CONFIG_SCHEMA_MAP[key]["sensitive"] is False


# ── startup posture ──────────────────────────────────────────────────────────

def test_startup_warns_loudly_when_enforcement_is_off(access, caplog):
    caplog.set_level(logging.INFO, logger="api.access")
    access.log_startup_posture()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    text = "\n".join(r.getMessage() for r in warnings)
    assert "SECURITY WARNING" in text and "LOADOUT_REQUIRE_AUTH" in text and "docker.sock" in text


def test_startup_goes_on_when_counting_the_keys_fails(enforce, caplog, monkeypatch):
    def fail():
        raise PermissionError("api_keys.json")

    monkeypatch.setattr(enforce, "key_count", fail)
    caplog.set_level(logging.INFO, logger="api.access")
    enforce.log_startup_posture()
    assert "ENFORCED" in caplog.text and "Could not read the API key store" in caplog.text
    assert "No API keys exist" not in caplog.text       # unknown, not none


def test_startup_is_quiet_about_security_when_enforced_with_keys(enforce, caplog, monkeypatch):
    monkeypatch.setenv("ALERTMANAGER_WEBHOOK_TOKEN", "t" * 32)
    _make_key(enforce)
    caplog.set_level(logging.INFO, logger="api.access")
    enforce.log_startup_posture()
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("ENFORCED" in r.getMessage() and "1 API key" in r.getMessage() for r in caplog.records)


def test_startup_explains_bootstrap_when_enforced_with_no_keys(enforce, caplog):
    caplog.set_level(logging.INFO, logger="api.access")
    enforce.log_startup_posture()
    text = "\n".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert "/api/keys/bootstrap" in text and "No API keys" in text


def test_startup_hook_is_registered_and_warns(lm, access, caplog):
    import asyncio
    assert any(h.__name__ == "_log_security_posture"
               for h in lm.main.app.router.on_startup)
    caplog.set_level(logging.WARNING)
    asyncio.run(lm.main._log_security_posture())
    assert "SECURITY WARNING" in caplog.text


@pytest.mark.parametrize("method,path,expected", [
    ("POST", "/loadouts", True), ("PUT", "/loadouts/x", True), ("DELETE", "/loadouts/x", True),
    ("GET", "/loadouts", False), ("GET", "/loadouts/x", False),
    ("POST", "/loadoutsx", False),
    ("PUT", "/api/assistant/config", True), ("POST", "/api/assistant/chat", True),
    ("GET", "/api/assistant/config", False), ("GET", "/api/assistant/discover", False),
    ("POST", "/api/assistant/configs", True), ("DELETE", "/api/assistant/configs/x", True),
    ("POST", "/api/assistant/configs/x/activate", True), ("GET", "/api/assistant/configs", False),
    # activating and stopping are admin-only too (#216)
    ("POST", "/activate/x", True), ("POST", "/stop", True),
    # training, vLLM model download/activate and schedule writes too (#302)
    ("POST", "/api/training/start", True), ("POST", "/api/training/stop", True),
    ("POST", "/api/training/export", True), ("GET", "/api/training/status", False),
    ("POST", "/api/models/vllm/activate", True), ("POST", "/api/models/vllm/download", True),
    ("POST", "/api/models/vllm/download/", True),
    ("GET", "/api/models/vllm/download/status", False),
    ("POST", "/schedule", True), ("DELETE", "/schedule/x", True), ("GET", "/schedule", False),
])
def test_requires_admin_for_loadout_and_assistant_writes(access, method, path, expected):
    assert access.requires_admin(method, path) is expected


def test_signed_in_non_admin_can_still_read_loadouts_and_assistant_settings(lm, enforce):
    c = _client(lm, CADDY_IP)
    assert c.get("/api/assistant/config", headers=ALICE).status_code == 200
    assert c.get("/api/assistant/discover", headers=ALICE).status_code != 403
    assert c.get("/loadouts", headers=ALICE).status_code == 200
