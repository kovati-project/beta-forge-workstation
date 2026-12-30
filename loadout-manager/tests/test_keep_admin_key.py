"""
While sign-in is on, DELETE /api/keys/{name} refuses to revoke the last admin
key, and POST /api/keys/bootstrap makes an admin key whenever there is none.

Before: the last admin key could be revoked, and with a read-only key left
bootstrap answered that keys already exist, so no admin key could be made
without editing files on the host.

A caller Authentik (through the trusted proxy) says is an admin may revoke it:
such a caller can make a new key.
"""

import asyncio
import json
import threading

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

CADDY_IP = "172.29.250.254"    # Caddy's pinned address, the default trusted proxy
LAN_IP = "192.168.1.50"
LOOPBACK = "127.0.0.1"
AUTHENTIK_ADMIN = {"X-Authentik-Username": "ana", "X-Authentik-Groups": "authentik Admins"}
ADMIN, VIEWER = "nk_fake-admin-key", "nk_fake-viewer-key"


@pytest.fixture
def keep(api, monkeypatch, tmp_path):
    """The api harness with api/access.py reading the same docker/.env, sign-in on."""
    from api import access as access_mod
    from api import keys as keys_mod
    monkeypatch.setattr(access_mod, "ENV_FILE", api.env_file)
    keys_path = tmp_path / "api_keys.json"
    monkeypatch.setattr(keys_mod, "KEYS_FILE", str(keys_path))
    for var in ("LOADOUT_REQUIRE_AUTH", "LOADOUT_TRUSTED_PROXIES", "KOVATI_OS_MODE",
                "LOADOUT_ADMIN_GROUP", "CADDY_LOADOUT_IP"):
        monkeypatch.delenv(var, raising=False)
    api.access, api.keys, api.keys_path = access_mod, keys_mod, keys_path
    api.env_file.write_text("LOADOUT_REQUIRE_AUTH=true\n")
    return api


def _entry(raw, **extra):
    from api import keys as keys_mod
    return {"hash": keys_mod._hash(raw), "prefix": raw[:10], "created": "2026-01-01T00:00:00Z",
            "last_used": None, **extra}


def _store(keep, **entries):
    keep.keys_path.write_text(json.dumps(entries))


def _names(keep):
    return set(json.loads(keep.keys_path.read_text()))


def _call(keep, method, url, host=LAN_IP, key=None, headers=None):
    client = TestClient(keep.client.app, client=(host, 50000))
    headers = dict(headers or {}, **({"X-API-Key": key} if key else {}))
    return client.request(method, url, headers=headers)


def _bootstrap(keep, query="name=new", host=LOOPBACK, **kw):
    return _call(keep, "POST", f"/api/keys/bootstrap?{query}", host=host, **kw)


def _message(response, status=409):
    assert response.status_code == status, response.text
    return response.json()["detail"]["message"]


# ── revoking ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("env_line", ["LOADOUT_REQUIRE_AUTH=true\n", "KOVATI_OS_MODE=appliance\n"])
@pytest.mark.parametrize("others", [{}, {"viewer": {"scope": "read-only"}},
                                    {"typo": {"scope": "Admin"}}],
                         ids=["only-key", "read-only-left", "unknown-scope-left"])
def test_the_last_admin_key_is_not_revoked(keep, env_line, others):
    keep.env_file.write_text(env_line)
    _store(keep, ci=_entry(ADMIN),
           **{name: _entry(f"nk_fake-{name}", **extra) for name, extra in others.items()})
    before = keep.keys_path.read_bytes()
    message = _message(_call(keep, "DELETE", "/api/keys/ci", key=ADMIN))
    assert message.startswith("Revoking the last admin API key is refused while sign-in is on")
    assert "create another admin key first" in message and "'authentik Admins'" in message
    stored = json.loads(keep.keys_path.read_text())
    assert set(stored) == set(json.loads(before))
    assert _call(keep, "GET", "/api/keys", key=ADMIN).status_code == 200


@pytest.mark.parametrize("scope", [{}, {"scope": "admin"}], ids=["no-scope", "admin"])
def test_an_admin_key_is_revoked_while_another_is_left(keep, scope):
    _store(keep, old=_entry(ADMIN), new=_entry("nk_fake-new", **scope))
    assert _call(keep, "DELETE", "/api/keys/old", key=ADMIN).status_code == 200
    assert _names(keep) == {"new"}
    assert _call(keep, "DELETE", "/api/keys/new", key="nk_fake-new").status_code == 409


def test_a_read_only_key_is_always_revoked(keep):
    _store(keep, ci=_entry(ADMIN), viewer=_entry(VIEWER, scope="read-only"))
    assert _call(keep, "DELETE", "/api/keys/viewer", key=ADMIN).status_code == 200
    # also with no admin key at all, however that came about
    _store(keep, viewer=_entry(VIEWER, scope="read-only"), hand_made={"scope": "admin"})
    for name in ("viewer", "hand_made"):
        assert asyncio.run(keep.keys.delete_api_key(name))["status"] == "deleted"


def test_an_unknown_name_is_still_404(keep):
    _store(keep, ci=_entry(ADMIN))
    assert _call(keep, "DELETE", "/api/keys/nope", key=ADMIN).status_code == 404


@pytest.mark.parametrize("env_line,override", [
    ("LOADOUT_REQUIRE_AUTH=false\n", None), ("", None),
    ("LOADOUT_REQUIRE_AUTH=true\n", "false"),
], ids=["off", "unset", "environment-off"])
def test_with_sign_in_off_the_last_admin_key_is_revoked(keep, monkeypatch, env_line, override):
    keep.env_file.write_text(env_line)
    if override:
        monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", override)
    _store(keep, ci=_entry(ADMIN))
    assert _call(keep, "DELETE", "/api/keys/ci").status_code == 200
    assert _names(keep) == set()


def test_an_authentik_admin_revokes_it_and_can_make_a_new_one(keep):
    _store(keep, ci=_entry(ADMIN), viewer=_entry(VIEWER, scope="read-only"))
    via_authentik = {"host": CADDY_IP, "headers": AUTHENTIK_ADMIN}
    assert _call(keep, "DELETE", "/api/keys/ci", **via_authentik).status_code == 200
    assert _names(keep) == {"viewer"}
    assert _call(keep, "POST", "/api/keys/generate?name=next", **via_authentik).status_code == 200


@pytest.mark.parametrize("host,headers", [
    (LAN_IP, AUTHENTIK_ADMIN),                                   # headers not believed
    (CADDY_IP, {"X-Authentik-Username": "bo", "X-Authentik-Groups": "users"}),
], ids=["untrusted-source", "not-an-admin"])
def test_other_identity_headers_do_not_lift_the_refusal(keep, host, headers):
    _store(keep, ci=_entry(ADMIN))
    r = _call(keep, "DELETE", "/api/keys/ci", host=host, key=ADMIN, headers=headers)
    assert r.status_code == 409, r.text
    assert _names(keep) == {"ci"}


def test_sign_in_is_read_while_the_key_store_is_held(keep, monkeypatch):
    # so that it cannot be turned on between this check and the removal
    held = []
    enforced = keep.access.signs_in_as_admin

    def asked(request):
        held.append(keep.keys._STORE_LOCK.locked())
        return enforced(request)

    monkeypatch.setattr(keep.access, "signs_in_as_admin", asked)
    _store(keep, ci=_entry(ADMIN))
    assert _call(keep, "DELETE", "/api/keys/ci", key=ADMIN).status_code == 409
    assert held == [True]
    assert not keep.keys._STORE_LOCK.locked()


# ── bootstrap ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("left", [
    {"viewer": {"scope": "read-only"}}, {"old": {"scope": "all-inference"}},
    {"typo": {"scope": "Admin"}},
], ids=["read-only", "retired-scope", "unknown-scope"])
def test_bootstrap_makes_an_admin_key_when_none_is_left(keep, left):
    _store(keep, **{name: _entry(f"nk_fake-{name}", **extra) for name, extra in left.items()})
    r = _bootstrap(keep)
    assert r.status_code == 200, r.text
    assert r.json()["access"] == "admin"
    assert _names(keep) == {*left, "new"}                     # the others stay
    assert _call(keep, "GET", "/api/keys", key=r.json()["key"]).status_code == 200
    _message(_bootstrap(keep, "name=more"))


@pytest.mark.parametrize("entry", [
    _entry(ADMIN), _entry(ADMIN, scope="admin"),
    {"key": "nk_stored-as-it-was", "created": "2025-01-01T00:00:00Z"},
], ids=["no-scope", "admin", "not-yet-hashed"])
def test_bootstrap_stays_closed_while_there_is_an_admin_key(keep, entry):
    _store(keep, ci=entry)
    message = _message(_bootstrap(keep))
    assert "An admin API key already exists" in message
    assert "https://ai.local/loadout/" in message
    assert _names(keep) == {"ci"}


def test_beside_other_keys_bootstrap_makes_an_admin_key_only(keep):
    assert _bootstrap(keep, "name=first&scope=read-only").status_code == 200     # as before
    message = _message(_bootstrap(keep, "name=second&scope=read-only"))
    assert "leave scope out" in message
    assert _names(keep) == {"first"}
    assert _bootstrap(keep, "name=second&scope=admin").status_code == 200


def test_bootstrap_does_not_replace_a_key_of_the_same_name(keep):
    _store(keep, admin=_entry(VIEWER, scope="read-only"))
    before = keep.keys_path.read_bytes()
    assert "already exists" in _message(_bootstrap(keep, "name=admin"))
    assert keep.keys_path.read_bytes() == before


@pytest.mark.parametrize("host,headers", [
    (LAN_IP, {}), (CADDY_IP, AUTHENTIK_ADMIN), (LOOPBACK, {"X-Forwarded-For": LAN_IP}),
], ids=["lan", "proxy", "relayed"])
def test_bootstrap_is_still_for_loopback_only(keep, host, headers):
    _store(keep, viewer=_entry(VIEWER, scope="read-only"))
    assert _bootstrap(keep, host=host, headers=headers).status_code == 403
    assert _names(keep) == {"viewer"}


def test_a_damaged_key_file_is_refused_as_before(keep):
    _store(keep, viewer=_entry(VIEWER, scope="read-only"), broken="not an entry")
    before = keep.keys_path.read_bytes()
    assert "API keys already exist" in _message(_bootstrap(keep))
    assert keep.keys_path.read_bytes() == before


def test_racing_bootstraps_beside_a_read_only_key_make_one_admin_key(keep):
    _store(keep, viewer=_entry(VIEWER, scope="read-only"))
    results = []
    gate = threading.Barrier(8)

    def go(i):
        gate.wait()
        try:
            keep.keys.create_key(f"k{i}", bootstrap=True)
            results.append("ok")
        except HTTPException as e:
            results.append(e.status_code)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results, key=str) == [409] * 7 + ["ok"]
    assert len(_names(keep)) == 2
