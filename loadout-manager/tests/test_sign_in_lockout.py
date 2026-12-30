"""
PATCH /api/config refuses to turn sign-in on when no admin could get in
afterwards, for LOADOUT_REQUIRE_AUTH and for KOVATI_OS_MODE=appliance.

Before: the value was saved whatever keys existed, and with none the next
request was 401 for everyone, so it could only be undone on the host.

A way in is an API key with admin access that the key file holds, or a caller
Authentik (through the trusted proxy) already says is an admin.
"""

import json

import pytest
from fastapi.testclient import TestClient

CADDY_IP = "172.29.250.254"    # Caddy's pinned address, the default trusted proxy
LAN_IP = "192.168.1.50"
ADMIN_HEADERS = {"X-Authentik-Username": "ana", "X-Authentik-Groups": "users|authentik Admins"}

# Every way to turn sign-in on from the API.
TURNS_ON = [("LOADOUT_REQUIRE_AUTH", "true"), ("KOVATI_OS_MODE", "appliance")]


@pytest.fixture
def lock(api, monkeypatch, tmp_path):
    """The api harness with api/access.py reading the same docker/.env, sign-in off."""
    from api import access as access_mod
    from api import keys as keys_mod
    monkeypatch.setattr(access_mod, "ENV_FILE", api.env_file)
    keys_path = tmp_path / "api_keys.json"
    monkeypatch.setattr(keys_mod, "KEYS_FILE", str(keys_path))
    for var in ("LOADOUT_REQUIRE_AUTH", "LOADOUT_TRUSTED_PROXIES", "KOVATI_OS_MODE",
                "LOADOUT_ADMIN_GROUP", "CADDY_LOADOUT_IP", "LOADOUT_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    api.access, api.keys, api.keys_path = access_mod, keys_mod, keys_path
    api.env_file.write_text("LOADOUT_REQUIRE_AUTH=false\nOTHER=keep\n")
    return api


def _patch(lock, key, value, host=LAN_IP, headers=None):
    client = TestClient(lock.client.app, client=(host, 50000))
    return client.patch(f"/api/config/{key}", json={"value": value}, headers=headers or {})


def _anonymous_status(lock):
    return TestClient(lock.client.app, client=(LAN_IP, 50000)).get("/api/config").status_code


def _store(lock, **entries):
    lock.keys_path.write_text(json.dumps(entries))


def _entry(raw="nk_fake-key-for-tests", **extra):
    from api import keys as keys_mod
    return {"hash": keys_mod._hash(raw), "prefix": raw[:10], "created": "2026-01-01T00:00:00Z",
            "last_used": None, **extra}


def _refused(lock, response, before):
    assert response.status_code == 409, response.text
    assert lock.env_file.read_bytes() == before
    assert _anonymous_status(lock) == 200          # sign-in is still off
    return response.json()["detail"]["message"]


@pytest.mark.parametrize("key,value", TURNS_ON)
def test_refused_without_any_key(lock, key, value):
    before = lock.env_file.read_bytes()
    message = _refused(lock, _patch(lock, key, value), before)
    assert message.startswith("Turning sign-in on is refused")
    assert "there is no admin API key" in message
    assert "Expose > API Keys" in message and "https://ai.local/loadout/" in message
    assert "'authentik Admins'" in message


@pytest.mark.parametrize("value", ["1", "yes", "on", "TRUE", " true "])
def test_every_spelling_of_on_is_refused(lock, value):
    before = lock.env_file.read_bytes()
    _refused(lock, _patch(lock, "LOADOUT_REQUIRE_AUTH", value), before)


@pytest.mark.parametrize("key,value", TURNS_ON)
@pytest.mark.parametrize("entry", [{}, {"scope": None}, {"scope": "admin"}],
                         ids=["no-scope", "null-scope", "admin"])
def test_an_admin_key_is_a_way_in(lock, key, value, entry):
    _store(lock, ci=_entry(**entry))
    assert _patch(lock, key, value).status_code == 200
    assert f"{key}={value}" in lock.env_file.read_text()
    assert _anonymous_status(lock) == 401
    r = TestClient(lock.client.app, client=(LAN_IP, 50000)).get(
        "/api/config", headers={"X-API-Key": "nk_fake-key-for-tests"})
    assert r.status_code == 200


def test_a_key_from_before_keys_were_hashed_is_a_way_in(lock):
    _store(lock, old={"key": "nk_stored-as-it-was", "created": "2025-01-01T00:00:00Z"})
    assert _patch(lock, "LOADOUT_REQUIRE_AUTH", "true").status_code == 200


@pytest.mark.parametrize("entries", [
    {"viewer": {"scope": "read-only"}},
    {"old": {"scope": "all-inference"}, "older": {"scope": "vllm-pair-a"}},
    {"typo": {"scope": "Admin"}},
], ids=["read-only", "retired-scopes", "unknown-scope"])
def test_keys_without_admin_access_are_not_a_way_in(lock, entries):
    _store(lock, **{name: _entry(**extra) for name, extra in entries.items()})
    before = lock.env_file.read_bytes()
    _refused(lock, _patch(lock, "LOADOUT_REQUIRE_AUTH", "true"), before)


def test_an_admin_entry_that_no_key_can_match_is_not_a_way_in(lock):
    _store(lock, hand_made={"scope": "admin"}, empty={"hash": "", "scope": "admin"})
    before = lock.env_file.read_bytes()
    _refused(lock, _patch(lock, "LOADOUT_REQUIRE_AUTH", "true"), before)


def test_loadout_api_key_alone_is_not_a_way_in(lock, monkeypatch):
    # The host scripts send it; the API accepts only the keys its key file holds.
    monkeypatch.setenv("LOADOUT_API_KEY", "nk_fake-key-for-tests")
    lock.env_file.write_text("LOADOUT_API_KEY=nk_fake-key-for-tests\n")
    before = lock.env_file.read_bytes()
    _refused(lock, _patch(lock, "LOADOUT_REQUIRE_AUTH", "true"), before)


@pytest.mark.parametrize("key,value", TURNS_ON)
def test_an_authentik_admin_is_a_way_in(lock, key, value):
    assert _patch(lock, key, value, host=CADDY_IP, headers=ADMIN_HEADERS).status_code == 200
    assert f"{key}={value}" in lock.env_file.read_text()


@pytest.mark.parametrize("host,headers", [
    (LAN_IP, ADMIN_HEADERS),                                    # not from the trusted proxy
    (CADDY_IP, {"X-Authentik-Username": "bo", "X-Authentik-Groups": "users"}),   # not an admin
    (CADDY_IP, {"X-Authentik-Groups": "authentik Admins"}),     # nobody signed in
    (CADDY_IP, {}),
], ids=["untrusted-source", "not-in-the-group", "no-user", "no-headers"])
def test_other_callers_are_not_a_way_in(lock, host, headers):
    before = lock.env_file.read_bytes()
    _refused(lock, _patch(lock, "LOADOUT_REQUIRE_AUTH", "true", host=host, headers=headers), before)


def test_the_saved_admin_group_and_proxy_are_the_ones_that_count(lock):
    lock.env_file.write_text("LOADOUT_ADMIN_GROUP=operators\n"
                             "LOADOUT_TRUSTED_PROXIES=10.1.2.0/24\n")
    before = lock.env_file.read_bytes()
    _refused(lock, _patch(lock, "LOADOUT_REQUIRE_AUTH", "true", host="10.1.2.3",
                          headers=ADMIN_HEADERS), before)
    message = _refused(lock, _patch(lock, "LOADOUT_REQUIRE_AUTH", "true"), before)
    assert "'operators'" in message
    headers = {"X-Authentik-Username": "ana", "X-Authentik-Groups": "operators"}
    assert _patch(lock, "LOADOUT_REQUIRE_AUTH", "true", host="10.1.2.3",
                  headers=headers).status_code == 200


@pytest.mark.parametrize("damage", ["not-json", "not-an-object", "folder"])
def test_an_unreadable_key_file_is_not_taken_for_a_key(lock, damage):
    if damage == "folder":
        lock.keys_path.mkdir()
    else:
        lock.keys_path.write_text("{not json" if damage == "not-json" else "[1]")
    before = lock.env_file.read_bytes()
    message = _refused(lock, _patch(lock, "LOADOUT_REQUIRE_AUTH", "true"), before)
    assert "the API key file cannot be read" in message
    assert "there is no admin API key" not in message
    # The other way in does not need the key file.
    assert _patch(lock, "LOADOUT_REQUIRE_AUTH", "true", host=CADDY_IP,
                  headers=ADMIN_HEADERS).status_code == 200


def test_a_usable_admin_key_in_a_damaged_file_is_a_way_in(lock):
    _store(lock, ci=_entry(), broken="not an entry")
    before = lock.keys_path.read_bytes()
    assert _patch(lock, "LOADOUT_REQUIRE_AUTH", "true").status_code == 200
    assert lock.keys_path.read_bytes() == before


@pytest.mark.parametrize("key,value", [
    ("LOADOUT_REQUIRE_AUTH", "false"), ("LOADOUT_REQUIRE_AUTH", ""),
    ("KOVATI_OS_MODE", "workstation"), ("KOVATI_OS_MODE", ""),
    ("WANDB_API_KEY", "true"), ("GHCR_USER", "appliance"),
])
def test_changes_that_leave_sign_in_off_need_no_key(lock, key, value):
    assert _patch(lock, key, value).status_code == 200


@pytest.mark.parametrize("key,value,override", [
    ("LOADOUT_REQUIRE_AUTH", "true", "false"), ("KOVATI_OS_MODE", "appliance", "workstation"),
])
def test_a_setting_the_environment_overrides_is_saved_as_before(lock, monkeypatch, key, value,
                                                                override):
    monkeypatch.setenv(key, override)
    assert _patch(lock, key, value).status_code == 200
    assert f"{key}={value}" in lock.env_file.read_text()
    assert _anonymous_status(lock) == 200


def test_what_counts_as_turning_sign_in_on(lock, monkeypatch):
    turns_on = lock.access.would_turn_sign_in_on
    assert turns_on("LOADOUT_REQUIRE_AUTH", "true") and turns_on("KOVATI_OS_MODE", "appliance")
    assert not turns_on("LOADOUT_REQUIRE_AUTH", "appliance")
    assert not turns_on("LOADOUT_ADMIN_GROUP", "true")
    for on in ("LOADOUT_REQUIRE_AUTH=true\n", "KOVATI_OS_MODE=appliance\n"):
        lock.env_file.write_text(on)
        # already on: saving it again, or the other one, turns nothing on
        assert not turns_on("LOADOUT_REQUIRE_AUTH", "true")
        assert not turns_on("KOVATI_OS_MODE", "appliance")


@pytest.mark.parametrize("key,value", TURNS_ON)
def test_no_key_can_be_revoked_between_the_check_and_the_write(lock, monkeypatch, key, value):
    from api import config as config_api
    held = []
    write = config_api.set_env_values

    def writing(*args, **kwargs):
        held.append(lock.keys._STORE_LOCK.locked())
        return write(*args, **kwargs)

    monkeypatch.setattr(config_api, "set_env_values", writing)
    _store(lock, ci=_entry())
    assert _patch(lock, key, value).status_code == 200
    assert held == [True]
    assert not lock.keys._STORE_LOCK.locked()


def test_the_lock_is_released_after_a_refusal(lock):
    assert _patch(lock, "LOADOUT_REQUIRE_AUTH", "true").status_code == 409
    assert not lock.keys._STORE_LOCK.locked()


@pytest.mark.parametrize("key,value", [("KOVATI_OS_MODE", "workstation"), ("KOVATI_OS_MODE", "")])
def test_an_admin_can_set_the_mode_back_in_appliance_mode(lock, key, value):
    # What the Settings page offers an admin there; the server decides who is one.
    lock.env_file.write_text("KOVATI_OS_MODE=appliance\n")
    _store(lock, viewer=_entry("nk_fake-viewer", scope="read-only"))
    user = {"X-Authentik-Username": "bo", "X-Authentik-Groups": "users"}
    assert _patch(lock, key, value, host=CADDY_IP, headers=user).status_code == 403
    assert _patch(lock, key, value,
                  headers={"X-API-Key": "nk_fake-viewer"}).status_code == 403
    assert _patch(lock, key, value).status_code == 401
    assert lock.env_file.read_text() == "KOVATI_OS_MODE=appliance\n"
    assert _patch(lock, key, value, host=CADDY_IP, headers=ADMIN_HEADERS).status_code == 200
    assert lock.access.appliance_mode() is False
