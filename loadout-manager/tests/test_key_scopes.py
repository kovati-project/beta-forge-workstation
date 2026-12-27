"""
API key scopes are enforced (FR-02 follow-up, owner decision on #160).

An ``admin`` key, and every legacy key without a scope, is a full operator
credential. ``read-only`` (and any stored label retired by #214) may only read:
it is refused on every write and on every
admin route, with a 403 that says why. Enforcement also holds in appliance mode.
"""

import pytest

from test_api_access import CADDY_IP, LAN_IP, _client, _make_key, access, enforce  # noqa: F401
from test_api_secure_by_default import ADMIN_ONLY

RETIRED_SCOPES = ["all-inference", "vllm-4gpu", "vllm-embed", "vllm-pair-a"]
READ_ONLY_SCOPES = ["read-only", *RETIRED_SCOPES]


def _scoped_key(access, name, scope):
    """A key with ``scope`` in the store (the generate endpoint is itself admin-only)."""
    from api import keys as keys_mod
    raw = _make_key(access, name)
    store = keys_mod._load_keys()
    store[name]["scope"] = scope
    keys_mod._save_keys(store)
    return {"X-API-Key": raw}


@pytest.mark.parametrize("scope", READ_ONLY_SCOPES)
def test_read_only_key_can_read(lm, enforce, scope):
    h = _scoped_key(enforce, "ro", scope)
    c = _client(lm, LAN_IP)
    for path in ("/api/network", "/api/storage/summary", "/schedule", "/api/services/vllm"):
        assert c.get(path, headers=h).status_code not in (401, 403), path
    assert c.head("/api/network", headers=h).status_code not in (401, 403)


@pytest.mark.parametrize("scope", READ_ONLY_SCOPES)
@pytest.mark.parametrize("method,path", [
    ("POST", "/stop"), ("POST", "/activate/anything"), ("DELETE", "/schedule/x"),
    ("POST", "/api/services/vllm/stop"), ("POST", "/api/stack/update"),
    ("POST", "/api/operations/restart-service"), ("POST", "/api/backup/run"),
    ("PATCH", "/api/backup/config"), ("POST", "/api/keys/generate?name=x"),
])
def test_read_only_key_cannot_write(lm, enforce, scope, method, path):
    h = _scoped_key(enforce, "ro", scope)
    r = _client(lm, LAN_IP).request(method, path, headers=h)
    assert r.status_code == 403, (scope, method, path, r.status_code)
    assert "read-only" in r.json()["detail"]["message"] or "Admin only" in r.json()["detail"]["message"]


def test_read_only_key_cannot_use_the_writes_open_to_every_user(lm, enforce):
    """These need no admin role, so only the read-only check stands in the way."""
    h = _scoped_key(enforce, "ro", "read-only")
    c = _client(lm, LAN_IP)
    for path in ("/api/vectors/search", "/api/voice/synthesize", "/api/voice/transcribe"):
        r = c.post(path, headers=h, json={})
        assert r.status_code == 403, (path, r.status_code)
        assert "read-only" in r.json()["detail"]["message"], path


@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_read_only_key_is_refused_on_every_admin_route(lm, enforce, method, path):
    """Including admin GETs: /api/secrets and /api/keys must not be readable."""
    h = _scoped_key(enforce, "ro", "read-only")
    r = _client(lm, LAN_IP).request(method, path, headers=h)
    assert r.status_code == 403, (method, path, r.status_code)


@pytest.mark.parametrize("scope", [None, "admin"])
@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_admin_and_legacy_unscoped_keys_keep_full_access(lm, enforce, scope, method, path):
    h = _scoped_key(enforce, "full", scope)
    r = _client(lm, LAN_IP).request(method, path, headers=h)
    assert r.status_code not in (401, 403), (scope, method, path, r.status_code)


def test_key_stored_before_scopes_existed_still_works(lm, enforce):
    """_make_key writes the pre-scope entry shape (no 'scope' field at all)."""
    raw = _make_key(enforce)
    c = _client(lm, LAN_IP)
    assert c.post("/stop", headers={"X-API-Key": raw}).status_code == 200
    assert c.get("/api/keys", headers={"X-API-Key": raw}).status_code == 200


def test_unknown_stored_scope_fails_closed(lm, enforce):
    h = _scoped_key(enforce, "odd", "hand-edited")
    c = _client(lm, LAN_IP)
    assert c.post("/stop", headers=h).status_code == 403
    assert c.get("/api/network", headers=h).status_code == 200


def test_read_only_key_via_bearer_header(lm, enforce):
    raw = _scoped_key(enforce, "ro", "all-inference")["X-API-Key"]
    r = _client(lm, LAN_IP).post("/stop", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 403


def test_read_only_key_cannot_use_a_forged_admin_header(lm, enforce):
    """A key is its own identity: X-Authentik-* from an untrusted source adds nothing."""
    h = {**_scoped_key(enforce, "ro", "read-only"), "X-Authentik-Username": "root",
         "X-Authentik-Groups": "authentik Admins"}
    assert _client(lm, LAN_IP).post("/stop", headers=h).status_code == 403


def test_forward_auth_user_is_unaffected_by_scopes(lm, enforce):
    c = _client(lm, CADDY_IP)
    assert c.post("/stop", headers={"X-Authentik-Username": "alice",
                                  "X-Authentik-Groups": "authentik Admins"}).status_code == 200


def test_read_only_key_can_open_ws(lm, enforce):
    h = _scoped_key(enforce, "ro", "read-only")
    with _client(lm, LAN_IP).websocket_connect("/ws", headers=h):
        pass


def test_scope_enforced_in_appliance_mode_too(lm, access, monkeypatch):
    monkeypatch.setenv("KOVATI_OS_MODE", "appliance")
    h = _scoped_key(access, "ro", "read-only")
    c = _client(lm, LAN_IP)
    assert c.post("/stop", headers=h).status_code == 403
    assert c.get("/api/network", headers=h).status_code != 403
    assert c.get("/api/keys", headers=h).status_code == 403
    full = _scoped_key(access, "full", "admin")
    assert c.get("/api/keys", headers=full).status_code == 200


def test_list_shows_effective_access(lm, enforce):
    full = _scoped_key(enforce, "full", None)
    _scoped_key(enforce, "ro", "vllm-embed")
    keys = {k["name"]: k for k in _client(lm, LAN_IP).get("/api/keys", headers=full).json()["keys"]}
    assert keys["full"]["access"] == "admin" and keys["ro"]["access"] == "read-only"
    assert keys["ro"]["scope"] == "read-only"


def test_generated_read_only_key_is_read_only_end_to_end(lm, enforce):
    """Create through the API as an admin, then use the returned secret."""
    admin = _scoped_key(enforce, "full", "admin")
    c = _client(lm, LAN_IP)
    r = c.post("/api/keys", json={"name": "viewer", "scope": "read-only"}, headers=admin)
    assert r.status_code == 200 and r.json()["access"] == "read-only"
    ro = {"X-API-Key": r.json()["key"]}
    assert c.get("/api/network", headers=ro).status_code == 200
    assert c.post("/stop", headers=ro).status_code == 403
    assert c.post("/api/keys", json={"name": "escalate", "scope": "admin"}, headers=ro).status_code == 403
