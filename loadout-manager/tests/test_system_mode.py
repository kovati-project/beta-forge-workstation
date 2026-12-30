"""
KOVATI_OS_MODE (#284): read from the environment, else docker/.env, reported in
GET /status as `system_mode`, and validated by PATCH /api/config.

Before: it was read only from os.getenv (compose.loadout.yml does not pass it),
so setting it on the Settings page did nothing, /status did not report it and
the UI could never show appliance mode.
"""

import pytest
from fastapi.testclient import TestClient

CADDY_IP = "172.29.250.254"    # Caddy's pinned address, the default trusted proxy
LAN_IP = "192.168.1.50"


@pytest.fixture
def mode(api, monkeypatch, tmp_path):
    """The api harness with api/access.py reading the same docker/.env."""
    from api import access as access_mod
    from api import keys as keys_mod
    monkeypatch.setattr(access_mod, "ENV_FILE", api.env_file)
    monkeypatch.setattr(keys_mod, "KEYS_FILE", str(tmp_path / "api_keys.json"))
    for var in ("LOADOUT_REQUIRE_AUTH", "LOADOUT_TRUSTED_PROXIES", "KOVATI_OS_MODE",
                "CADDY_LOADOUT_IP"):
        monkeypatch.delenv(var, raising=False)
    api.access = access_mod
    return api


def _client(api, host):
    return TestClient(api.client.app, client=(host, 50000))


def _admin_key():
    """PATCH refuses appliance mode while no admin could get in (test_sign_in_lockout.py)."""
    from api import keys as keys_mod
    keys_mod.create_key("admin")


def test_status_reports_workstation_by_default(mode):
    assert mode.client.get("/status").json()["system_mode"] == "workstation"


def test_mode_is_read_from_docker_env(mode):
    mode.env_file.write_text("KOVATI_OS_MODE=appliance\n")
    assert mode.access.system_mode() == "appliance"
    assert mode.access.appliance_mode() is True
    # Appliance mode enforces auth: the trusted proxy's identity header gets through.
    r = _client(mode, CADDY_IP).get("/status", headers={"X-Authentik-Username": "a"})
    assert r.status_code == 200
    assert r.json()["system_mode"] == "appliance"


def test_environment_wins_over_docker_env(mode, monkeypatch):
    mode.env_file.write_text("KOVATI_OS_MODE=appliance\n")
    monkeypatch.setenv("KOVATI_OS_MODE", "workstation")
    assert mode.access.system_mode() == "workstation"
    assert mode.client.get("/status").json()["system_mode"] == "workstation"


@pytest.mark.parametrize("raw", ["Appliance", '"appliance"', " appliance "])
def test_value_is_normalised(mode, raw):
    mode.env_file.write_text(f"KOVATI_OS_MODE={raw}\n")
    assert mode.access.system_mode() == "appliance"


def test_unknown_value_counts_as_workstation(mode):
    mode.env_file.write_text("KOVATI_OS_MODE=kiosk\n")
    assert mode.access.system_mode() == "workstation"
    assert mode.access.appliance_mode() is False
    assert mode.client.get("/status").json()["system_mode"] == "workstation"


def test_network_reports_the_same_mode(mode):
    mode.env_file.write_text("KOVATI_OS_MODE=appliance\n")
    r = _client(mode, CADDY_IP).get("/api/network", headers={"X-Authentik-Username": "a"})
    assert r.status_code == 200
    assert r.json()["mode"] == "appliance"


def test_setting_it_on_the_settings_page_applies_without_a_restart(mode):
    mode.env_file.write_text("KOVATI_OS_MODE=workstation\n")
    _admin_key()
    r = mode.client.patch("/api/config/KOVATI_OS_MODE", json={"value": "appliance"})
    assert r.status_code == 200
    assert "KOVATI_OS_MODE=appliance" in mode.env_file.read_text()
    # Now enforced: an anonymous LAN caller is refused, the proxy's user sees appliance.
    assert _client(mode, LAN_IP).get("/status").status_code == 401
    r = _client(mode, CADDY_IP).get("/status", headers={"X-Authentik-Username": "a"})
    assert r.json()["system_mode"] == "appliance"


@pytest.mark.parametrize("bad", ["kiosk", "Appliance", "appliance ", "true"])
def test_patch_refuses_values_other_than_the_two_modes(mode, bad):
    mode.env_file.write_text("KOVATI_OS_MODE=workstation\n")
    r = mode.client.patch("/api/config/KOVATI_OS_MODE", json={"value": bad})
    assert r.status_code == 400
    assert "workstation, appliance" in r.json()["detail"]["message"]
    assert mode.env_file.read_text() == "KOVATI_OS_MODE=workstation\n"


def test_patch_accepts_both_modes_and_empty(mode):
    _admin_key()
    for value in ("appliance", "workstation", ""):
        mode.env_file.write_text("KOVATI_OS_MODE=workstation\n")
        r = mode.client.patch("/api/config/KOVATI_OS_MODE", json={"value": value})
        assert r.status_code == 200, (value, r.text)
