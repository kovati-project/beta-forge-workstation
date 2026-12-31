"""
PATCH /api/config checks that an admin can still get in before saving
LOADOUT_ADMIN_GROUP or LOADOUT_TRUSTED_PROXIES while sign-in is on.

The check passes with an admin API key in the key file, or when the caller's own
Authentik sign-in still counts as admin with the value being saved.
"""

import pytest
from fastapi.testclient import TestClient

from test_sign_in_lockout import (  # noqa: F401 (lock is a fixture)
    ADMIN_HEADERS, CADDY_IP, LAN_IP, _entry, _patch, _store, lock)

GROUP, PROXIES = "LOADOUT_ADMIN_GROUP", "LOADOUT_TRUSTED_PROXIES"
ON = "LOADOUT_REQUIRE_AUTH=true\n"
KEY = {"X-API-Key": "nk_fake-key-for-tests"}


def _as_authentik_admin(lock, key, value, host=CADDY_IP, headers=ADMIN_HEADERS):
    return _patch(lock, key, value, host=host, headers=headers)


def _still_admin(lock, host=CADDY_IP, headers=ADMIN_HEADERS):
    client = TestClient(lock.client.app, client=(host, 50000))
    return client.get("/api/config", headers=headers).status_code == 200


def _refused(lock, key, value, host=CADDY_IP, headers=ADMIN_HEADERS):
    before = lock.env_file.read_bytes()
    r = _as_authentik_admin(lock, key, value, host, headers)
    assert r.status_code == 409, r.text
    assert lock.env_file.read_bytes() == before
    assert _still_admin(lock, host, headers)
    message = r.json()["detail"]["message"]
    assert message.startswith("The check that an admin can still get in did not pass")
    return message


def _saved(lock, key, value, host=CADDY_IP, headers=ADMIN_HEADERS):
    r = _as_authentik_admin(lock, key, value, host, headers)
    assert r.status_code == 200, r.text
    assert f"{key}={value}" in lock.env_file.read_text()


@pytest.mark.parametrize("on", [ON, "KOVATI_OS_MODE=appliance\n"], ids=["switch", "appliance"])
@pytest.mark.parametrize("key,value", [
    (GROUP, "operators"),
    (GROUP, "authentik admins"),                    # the match is exact
    (GROUP, "authentik Admins|users"),
    (PROXIES, "10.9.9.9/32"),
    (PROXIES, "172.29.250.1,10.0.0.0/8"),
    (PROXIES, "::/0"),                              # the other address family
    (PROXIES, ","), (PROXIES, " , "),               # names no network at all
])
def test_refused_without_an_admin_key(lock, on, key, value):
    lock.env_file.write_text(on)
    message = _refused(lock, key, value)
    assert "there is no admin API key" in message and "Expose > API Keys" in message


@pytest.mark.parametrize("key,value", [
    (GROUP, "authentik Admins"), (GROUP, "users"), (GROUP, "  users  "),
    (PROXIES, CADDY_IP), (PROXIES, f"{CADDY_IP}/32"), (PROXIES, "172.29.0.0/16"),
    (PROXIES, f"10.9.9.9/32, {CADDY_IP}"),
])
def test_a_value_that_keeps_the_caller_admin_is_saved(lock, key, value):
    lock.env_file.write_text(ON)
    _saved(lock, key, value)
    assert _still_admin(lock)


@pytest.mark.parametrize("key,value", [(GROUP, "'users'"), (GROUP, '"authentik Admins"'),
                                       (GROUP, "' users '")])
def test_the_value_is_checked_as_it_will_be_read(lock, key, value):
    lock.env_file.write_text(ON)
    assert _as_authentik_admin(lock, key, value).status_code == 200
    assert _still_admin(lock)


@pytest.mark.parametrize("key,custom,host,groups", [
    (GROUP, f"{GROUP}=operators\n", CADDY_IP, "operators"),
    (PROXIES, f"{PROXIES}=10.1.2.0/24\n", "10.1.2.3", "authentik Admins"),
])
def test_back_to_the_default_is_a_change(lock, key, custom, host, groups):
    lock.env_file.write_text(ON + custom)
    headers = {"X-Authentik-Username": "ana", "X-Authentik-Groups": groups}
    _refused(lock, key, "", host, headers)
    _store(lock, ci=_entry())
    _saved(lock, key, "", host, headers)


@pytest.mark.parametrize("key", [GROUP, PROXIES])
def test_back_to_the_default_that_keeps_the_caller_admin_is_saved(lock, key):
    lock.env_file.write_text(f"{ON}{key}=\n")
    _saved(lock, key, "")


def test_the_default_proxy_follows_the_address_of_caddy(lock):
    lock.env_file.write_text(f"{ON}CADDY_LOADOUT_IP=10.5.5.5\n{PROXIES}={CADDY_IP}\n")
    _refused(lock, PROXIES, "")


def test_the_other_of_the_two_is_the_saved_one(lock):
    lock.env_file.write_text(f"{ON}{GROUP}=users\n{PROXIES}=10.1.2.0/24\n")
    headers = {"X-Authentik-Username": "ana", "X-Authentik-Groups": "users"}
    _saved(lock, GROUP, "users", "10.1.2.3", headers)
    _saved(lock, PROXIES, "10.1.0.0/16", "10.1.2.3", headers)
    _refused(lock, PROXIES, CADDY_IP, "10.1.2.3", headers)
    _refused(lock, GROUP, "authentik Admins", "10.1.2.3", headers)


@pytest.mark.parametrize("key,value", [(GROUP, "operators"), (PROXIES, "10.9.9.9/32"),
                                       (PROXIES, ",")])
def test_an_admin_key_passes_the_check(lock, key, value):
    lock.env_file.write_text(ON)
    _store(lock, ci=_entry())
    _saved(lock, key, value)


@pytest.mark.parametrize("key,value", [(GROUP, "operators"), (PROXIES, "10.9.9.9/32")])
def test_a_change_made_with_an_admin_key_is_saved(lock, key, value):
    """An install without Authentik."""
    lock.env_file.write_text(ON)
    _store(lock, ci=_entry())
    _saved(lock, key, value, LAN_IP, KEY)


@pytest.mark.parametrize("key,value", [(GROUP, "operators"), (PROXIES, "10.9.9.9/32")])
def test_a_read_only_key_does_not_pass_the_check(lock, key, value):
    lock.env_file.write_text(ON)
    _store(lock, viewer=_entry(scope="read-only"))
    _refused(lock, key, value)


@pytest.mark.parametrize("key,value", [(GROUP, "operators"), (PROXIES, "10.9.9.9/32")])
def test_an_unreadable_key_file_is_not_taken_for_a_key(lock, key, value):
    lock.env_file.write_text(ON)
    lock.keys_path.write_text("{not json")
    message = _refused(lock, key, value)
    assert "the API key file cannot be read" in message
    assert "there is no admin API key" not in message


@pytest.mark.parametrize("key,value", [
    (GROUP, "operators"), (PROXIES, "10.9.9.9/32"), (PROXIES, ","),
])
def test_nothing_is_checked_while_sign_in_is_off(lock, key, value):
    _saved(lock, key, value, LAN_IP, {})


@pytest.mark.parametrize("key,value", [(GROUP, "operators"), (PROXIES, "10.9.9.9/32")])
def test_turning_sign_in_on_afterwards_checks_the_saved_value(lock, key, value):
    _saved(lock, key, value)
    r = _as_authentik_admin(lock, "LOADOUT_REQUIRE_AUTH", "true")
    assert r.status_code == 409, r.text


@pytest.mark.parametrize("key,value", [(GROUP, "operators"), (PROXIES, "10.9.9.9/32")])
def test_a_setting_the_environment_overrides_is_saved(lock, monkeypatch, key, value):
    monkeypatch.setenv(key, {GROUP: "users", PROXIES: CADDY_IP}[key])
    lock.env_file.write_text(ON)
    _saved(lock, key, value)


@pytest.mark.parametrize("key,value", [("LOADOUT_REQUIRE_AUTH", "false"),
                                       ("LOADOUT_ALLOWED_HOSTS", "box.example.test"),
                                       ("WANDB_API_KEY", "operators")])
def test_other_settings_are_not_checked(lock, key, value):
    lock.env_file.write_text(ON)
    _saved(lock, key, value)


@pytest.mark.parametrize("key,value", [(GROUP, "operators"), (PROXIES, "10.9.9.9/32")])
def test_no_key_can_be_revoked_between_the_check_and_the_write(lock, monkeypatch, key, value):
    from api import config as config_api
    held = []
    write = config_api.set_env_values

    def writing(*args, **kwargs):
        held.append(lock.keys._STORE_LOCK.locked())
        return write(*args, **kwargs)

    monkeypatch.setattr(config_api, "set_env_values", writing)
    lock.env_file.write_text(ON)
    _store(lock, ci=_entry())
    _saved(lock, key, value)
    assert held == [True]
    assert not lock.keys._STORE_LOCK.locked()


@pytest.mark.parametrize("value", [
    "users", " users ", "'authentik Admins'", '"a b"', "a b # c", "cost $5", "it's", "a\\b",
    "${NAME}", "$$", " # ", "",
])
def test_read_back_is_what_read_env_gives(main_module, tmp_path, value):
    from api import envfile
    path = tmp_path / ".env"
    envfile.set_env_values(path, {GROUP: envfile.literal(value)})
    assert envfile.read_back(value) == envfile.read_env(path)[GROUP]
