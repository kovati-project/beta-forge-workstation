"""
Opt-in API enforcement (#102): LOADOUT_REQUIRE_AUTH and LOADOUT_TRUSTED_PROXIES.

Off (the default) nothing changes. On, writes and sensitive reads need a valid
API key, or the Authentik identity header from a trusted proxy address.

The client address is set through TestClient(client=(host, port)), which is
what request.client.host reports; real Caddy-to-container traffic is not
exercised here.
"""

import json

import pytest
from fastapi.testclient import TestClient

CADDY_IP = "172.29.250.254"    # Caddy's pinned address, the default trusted proxy
LAN_IP = "192.168.1.50"        # a browser or script hitting :8800 directly


@pytest.fixture
def access(lm, monkeypatch, tmp_path):
    from api import access as access_mod
    from api import keys as keys_mod
    monkeypatch.setattr(keys_mod, "KEYS_FILE", str(tmp_path / "api_keys.json"))
    monkeypatch.setattr(access_mod, "ENV_FILE", tmp_path / ".env")
    for var in ("LOADOUT_REQUIRE_AUTH", "LOADOUT_TRUSTED_PROXIES", "KOVATI_OS_MODE",
                "CADDY_LOADOUT_IP", "ALERTMANAGER_WEBHOOK_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    access_mod.keys_path = tmp_path / "api_keys.json"
    return access_mod


@pytest.fixture
def enforce(access, monkeypatch):
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    return access


def _client(lm, host):
    return TestClient(lm.main.app, client=(host, 50000))


def _make_key(access, name="ci"):
    """Create a key directly in the store (the generate endpoint is itself protected)."""
    from api import keys as keys_mod
    raw = f"{keys_mod.KEY_PREFIX}test-{name}-0123456789abcdef"
    store = keys_mod._load_keys()
    store[name] = {"hash": keys_mod._hash(raw), "prefix": raw[:10],
                   "created": "2026-01-01T00:00:00Z", "last_used": None}
    keys_mod._save_keys(store)
    return raw


def _last_used(access, name="ci"):
    return json.loads(access.keys_path.read_text())[name]["last_used"]


# ── switch off ───────────────────────────────────────────────────────────────

def test_off_by_default(access):
    assert access.require_auth_enabled() is False


def test_off_everything_as_before(lm, access):
    assert lm.client.post("/stop").status_code == 200
    r = lm.client.post("/api/keys/generate", params={"name": "a"})
    assert r.status_code == 200
    assert lm.client.get("/api/keys").status_code == 200
    assert lm.client.delete("/api/keys/a").status_code == 200
    assert _client(lm, LAN_IP).post("/stop").status_code == 200


def test_on_values_however_typed(access, monkeypatch):
    for value in ("true", "TRUE", "1", "yes", "on", " true \n"):
        monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", value)
        assert access.require_auth_enabled() is True, repr(value)


@pytest.mark.parametrize("value", ["false", "0", "no", "", "off"])
def test_off_values(access, monkeypatch, value):
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", value)
    assert access.require_auth_enabled() is False


# ── switch on: no credentials ────────────────────────────────────────────────

@pytest.mark.parametrize("method,path", [
    ("POST", "/stop"),
    ("POST", "/activate/anything"),
    ("POST", "/api/keys/generate?name=x"),
    ("DELETE", "/api/keys/x"),
    ("POST", "/api/setup/complete"),
    ("GET", "/api/keys"),
    ("GET", "/api/secrets"),
    ("GET", "/api/config"),
    ("GET", "/api/backup/list"),
    ("GET", "/api/admin/anything"),
    ("GET", "/api/alerts"),
    ("GET", "/api/alerts/history"),
    ("GET", "/api/alerts/channels"),
    ("GET", "/api/traces"),
    ("GET", "/api/traces?limit=5"),
])
def test_on_no_credentials_401(lm, enforce, method, path):
    r = _client(lm, LAN_IP).request(method, path)
    assert r.status_code == 401, (method, path, r.text)
    assert "detail" in r.json()
    assert r.headers.get("www-authenticate") == "Bearer"


def test_on_401_does_not_reach_the_handler(lm, enforce):
    _client(lm, LAN_IP).post("/stop")
    assert lm.docker.calls == []


# ── switch on: API keys ──────────────────────────────────────────────────────

@pytest.mark.parametrize("header", ["bearer", "x-api-key"])
def test_on_valid_key_passes_and_touches(lm, enforce, header):
    raw = _make_key(enforce)
    headers = ({"Authorization": f"Bearer {raw}"} if header == "bearer"
               else {"X-API-Key": raw})
    assert _last_used(enforce) is None
    r = _client(lm, LAN_IP).post("/stop", headers=headers)
    assert r.status_code == 200, r.text
    assert _last_used(enforce) is not None
    assert _client(lm, LAN_IP).get("/api/keys", headers=headers).status_code == 200


def test_on_invalid_key_401(lm, enforce):
    _make_key(enforce)
    c = _client(lm, LAN_IP)
    assert c.post("/stop", headers={"X-API-Key": "nk_wrong"}).status_code == 401
    assert c.post("/stop", headers={"Authorization": "Bearer nk_wrong"}).status_code == 401
    assert c.post("/stop", headers={"Authorization": "Basic nk_wrong"}).status_code == 401
    assert _last_used(enforce) is None


def test_on_deleted_key_401(lm, enforce):
    raw = _make_key(enforce)
    _make_key(enforce, "other")      # the last admin key is kept (test_keep_admin_key.py)
    c = _client(lm, LAN_IP)
    h = {"X-API-Key": raw}
    assert c.delete("/api/keys/ci", headers=h).status_code == 200
    assert c.post("/stop", headers=h).status_code == 401


# ── switch on: forward-auth identity ─────────────────────────────────────────

def test_on_identity_from_trusted_proxy_passes(lm, enforce):
    c = _client(lm, CADDY_IP)
    h = {"X-Authentik-Username": "alice"}
    # /stop is admin-only (#216): a signed-in user outside the admin group is refused
    assert c.post("/stop", headers=h).status_code == 403
    assert c.post("/stop", headers={**h, "X-Authentik-Groups": "authentik Admins"}).status_code == 200
    assert c.get("/api/network", headers=h).status_code != 401
    # /api/keys is admin-only (FR-02): a signed-in user outside the admin group
    assert c.get("/api/keys", headers=h).status_code == 403
    assert c.get("/api/keys", headers={**h, "X-Authentik-Groups": "authentik Admins"}).status_code == 200


def test_on_identity_from_untrusted_source_ignored(lm, enforce):
    c = _client(lm, LAN_IP)
    h = {"X-Authentik-Username": "alice"}
    assert c.post("/stop", headers=h).status_code == 401
    assert c.get("/api/keys", headers=h).status_code == 401


def test_on_trusted_proxy_without_identity_401(lm, enforce):
    assert _client(lm, CADDY_IP).post("/stop").status_code == 401


def test_on_non_ip_client_is_untrusted(lm, enforce):
    # TestClient's default host is "testclient", which is not an address.
    assert lm.client.post("/stop", headers={"X-Authentik-Username": "alice"}).status_code == 401
    # nor is a peer with no address at all
    from starlette.requests import HTTPConnection
    scope = {"type": "http", "headers": [(b"x-authentik-username", b"alice")], "client": None}
    assert enforce.authenticate(HTTPConnection(scope)) is None


def test_on_custom_trusted_proxies(lm, enforce, monkeypatch):
    # a range written with host bits set (10.9.0.1/24) means the whole range
    monkeypatch.setenv("LOADOUT_TRUSTED_PROXIES", "10.9.0.1/24, not-a-cidr, fd00::/8")
    h = {"X-Authentik-Username": "alice", "X-Authentik-Groups": "authentik Admins"}
    assert _client(lm, "10.9.0.7").post("/stop", headers=h).status_code == 200
    assert _client(lm, "fd00::5").post("/stop", headers=h).status_code == 200
    assert _client(lm, CADDY_IP).post("/stop", headers=h).status_code == 401


# ── switch on: open routes ───────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/status", "/loadouts", "/health", "/api/setup/status", "/"])
def test_on_read_only_gets_open(lm, enforce, path):
    assert _client(lm, LAN_IP).get(path).status_code == 200


def test_on_websocket_needs_credentials(lm, enforce):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with _client(lm, LAN_IP).websocket_connect("/ws"):
            pass
    assert e.value.code == 1008
    raw = _make_key(enforce)
    with _client(lm, LAN_IP).websocket_connect("/ws", headers={"X-API-Key": raw}) as ws:
        assert "active_profile" in json.dumps(ws.receive_json())
    with _client(lm, CADDY_IP).websocket_connect(
            "/ws", headers={"X-Authentik-Username": "alice"}) as ws:
        assert ws.receive_json()["type"] == "state"


def test_on_monitoring_endpoints_open(lm, enforce):
    c = _client(lm, LAN_IP)
    # Neither route exists on every branch; what matters is that auth never blocks them.
    assert c.get("/metrics").status_code != 401
    assert c.post("/api/alerts/webhook", json={"alerts": []}).status_code != 401


def test_on_cors_preflight_open(lm, enforce):
    r = _client(lm, LAN_IP).options("/stop", headers={
        "Origin": "http://example", "Access-Control-Request-Method": "POST"})
    assert r.status_code != 401


# ── settings plumbing ────────────────────────────────────────────────────────

def test_switch_read_from_env_file(lm, access):
    access.ENV_FILE.write_text("LOADOUT_REQUIRE_AUTH=true\nLOADOUT_TRUSTED_PROXIES=10.1.0.0/16\n")
    assert access.require_auth_enabled() is True
    h = {"X-Authentik-Username": "alice", "X-Authentik-Groups": "authentik Admins"}
    assert _client(lm, LAN_IP).post("/stop").status_code == 401
    assert _client(lm, "10.1.2.3").post("/stop", headers=h).status_code == 200


def test_process_env_overrides_env_file(lm, access, monkeypatch):
    access.ENV_FILE.write_text("LOADOUT_REQUIRE_AUTH=true\n")
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "false")
    assert _client(lm, LAN_IP).post("/stop").status_code == 200


def test_settings_listed_in_config_schema():
    from config import CONFIG_SCHEMA_MAP
    for key in ("LOADOUT_REQUIRE_AUTH", "LOADOUT_TRUSTED_PROXIES"):
        assert CONFIG_SCHEMA_MAP[key]["category"] == "System"
        assert CONFIG_SCHEMA_MAP[key]["sensitive"] is False


def test_is_protected_policy(access):
    p = access.is_protected
    for m in ("POST", "PUT", "PATCH", "DELETE"):
        assert p(m, "/anything")
    assert not p("GET", "/status")
    assert not p("HEAD", "/loadouts")
    assert p("GET", "/api/secrets/x") and p("HEAD", "/api/config")
    assert p("GET", "/api/traces") and p("HEAD", "/api/traces")
    assert not p("GET", "/api/metrics/gpu")
    assert p("GET", "/api/metrics/gpu/history") and p("HEAD", "/api/metrics/system/history")
    assert not p("POST", "/api/alerts/webhook")
    assert not p("GET", "/metrics")
    assert not p("OPTIONS", "/stop")


# ── appliance mode ───────────────────────────────────────────────────────────

def test_appliance_mode_trusts_identity_only_from_proxy_even_when_off(lm, access, monkeypatch):
    # FR-02: this used to accept X-Authentik-Username from any source.
    monkeypatch.setenv("KOVATI_OS_MODE", "appliance")
    h = {"X-Authentik-Username": "a"}
    c = _client(lm, LAN_IP)
    assert c.get("/status").status_code == 401
    assert c.get("/status", headers=h).status_code == 401
    assert _client(lm, CADDY_IP).get("/status", headers=h).status_code == 200


def test_appliance_mode_uses_trust_model_when_on(lm, enforce, monkeypatch):
    monkeypatch.setenv("KOVATI_OS_MODE", "appliance")
    raw = _make_key(enforce)
    h = {"X-Authentik-Username": "a"}
    assert _client(lm, LAN_IP).get("/status", headers=h).status_code == 401
    assert _client(lm, CADDY_IP).get("/status", headers=h).status_code == 200
    assert _client(lm, LAN_IP).get("/status", headers={"X-API-Key": raw}).status_code == 200
    assert _client(lm, LAN_IP).post("/stop", headers={"X-API-Key": raw}).status_code == 200


# ── mutating operator routes are admin-only (#216, #302, #328, #353) ────────────────

MUTATING = [
    ("POST", "/activate/anything"),
    ("POST", "/stop"),
    ("POST", "/api/services/vllm/start"),
    ("POST", "/api/services/vllm/stop"),
    ("POST", "/api/backup/run"),
    ("POST", "/api/training/start"),
    ("POST", "/api/training/stop"),
    ("POST", "/api/training/export"),
    ("POST", "/api/models/vllm/activate"),
    ("POST", "/api/models/vllm/download"),
    ("POST", "/schedule"),
    ("DELETE", "/schedule/x"),
    ("POST", "/api/operations/backup"),
    ("POST", "/api/operations/restart-service"),
    # config writes (#328): Alertmanager routing, a notification to every channel,
    # and three stubs (501 or no-op today) gated before they do anything
    ("PATCH", "/api/operations/alert-routing"),
    ("POST", "/api/alerts/channels/test"),
    ("PATCH", "/api/backup/config"),
    ("PATCH", "/api/network"),
    ("POST", "/api/models/load-lora"),
    # #353: the system-update stub (501), registering a local model into the vLLM
    # model dir, and the MCP probes (both forms)
    ("POST", "/api/operations/system-update"),
    ("POST", "/api/models/local/register"),
    ("POST", "/api/mcp/test?name=filesystem"),
    ("POST", "/api/mcp/filesystem/test"),
]
_USER = {"X-Authentik-Username": "alice"}
_ADMIN = {**_USER, "X-Authentik-Groups": "authentik Admins"}


@pytest.mark.parametrize("method,path", MUTATING)
def test_mutating_routes_need_admin_when_enforced(lm, enforce, method, path):
    c = _client(lm, CADDY_IP)
    r = c.request(method, path, headers=_USER)
    assert r.status_code == 403, (path, r.text)
    assert lm.docker.calls == []
    # admin passes the access check (the handler may still answer 404/500 for the fake name)
    assert c.request(method, path, headers=_ADMIN).status_code != 403


@pytest.mark.parametrize("method,path", MUTATING)
def test_mutating_routes_admin_key_allowed(lm, enforce, method, path):
    raw = _make_key(enforce)
    c = _client(lm, LAN_IP)
    assert c.request(method, path, headers={"X-API-Key": raw}).status_code != 403


@pytest.mark.parametrize("method,path", MUTATING)
def test_mutating_routes_unchanged_when_enforcement_off(lm, access, method, path):
    r = _client(lm, LAN_IP).request(method, path)
    assert r.status_code not in (401, 403)


def test_requires_admin_mutating_policy(access):
    for m, p in MUTATING:
        assert access.requires_admin(m, p.split("?")[0]), (m, p)
    assert access.requires_admin("POST", "/stop/")
    # reads and lookalikes stay ordinary
    assert not access.requires_admin("GET", "/api/services")
    assert not access.requires_admin("GET", "/api/services/vllm/logs")
    assert not access.requires_admin("POST", "/api/services/vllm/restart-hint")
    assert not access.requires_admin("GET", "/api/backup/list")
    assert not access.requires_admin("GET", "/schedule")
    assert not access.requires_admin("GET", "/api/training/status")
    assert not access.requires_admin("GET", "/api/models/vllm/download/status")
    assert not access.requires_admin("GET", "/api/models/vllm/local")
    assert not access.requires_admin("GET", "/api/operations/services")
    assert not access.requires_admin("GET", "/api/operations/alert-routing")
    assert not access.requires_admin("GET", "/api/alerts/channels")
    assert not access.requires_admin("GET", "/api/backup/config")
    assert not access.requires_admin("GET", "/api/network")
    assert not access.requires_admin("PATCH", "/api/networks")
    assert not access.requires_admin("GET", "/api/models/local")
    assert not access.requires_admin("GET", "/api/mcp/servers")
    assert not access.requires_admin("GET", "/api/mcp/servers/filesystem/tools")
    assert not access.requires_admin("POST", "/api/mcpx/test")
    # non-admin writes that stay ordinary on purpose (see docs/security-api-access.md)
    assert not access.requires_admin("POST", "/api/vectors/search")
    assert not access.requires_admin("POST", "/api/voice/transcribe")
    assert not access.requires_admin("POST", "/api/voice/synthesize")
