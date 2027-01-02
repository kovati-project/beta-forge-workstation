"""
Values with control characters, and values docker/.env reads differently from
what was sent, on the routes that write settings.
"""

import pytest

from test_sign_in_lockout import LAN_IP, lock  # noqa: F401 (lock is a fixture)

from fastapi.testclient import TestClient

KEY = "WANDB_API_KEY"


def _client(lock):
    return TestClient(lock.client.app, client=(LAN_IP, 50000))


def _save(lock, value, key=KEY):
    return _client(lock).patch(f"/api/config/{key}", json={"value": value})


def _stored(lock, key=KEY):
    return lock.access.read_env(lock.env_file).get(key)


@pytest.mark.parametrize("value,kind", [
    ("se\ncret", "a line break"), ("se\rcret", "a line break"), ("secret\n", "a line break"),
    ("se\x00cret", "a NUL character"), ("se\x1bcret", "an escape character"),
    ("secret\x0c", "a control character (U+000C)"), ("se\x7fcret", "a control character (U+007F)"),
    ("secret\x85", "a control character (U+0085)"), ("se\x1ccret", "a control character (U+001C)"),
])
def test_a_control_character_is_refused(lock, value, kind):
    before = lock.env_file.read_bytes()
    r = _save(lock, value)
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["message"] == f"{KEY}: the value has {kind}. Nothing was saved."
    assert lock.env_file.read_bytes() == before


@pytest.mark.parametrize("key", ["LOADOUT_TRUSTED_PROXIES", "KOVATI_OS_MODE", "LOADOUT_REQUIRE_AUTH"])
def test_the_kind_is_named_before_any_check_that_quotes_the_value(lock, key):
    r = _save(lock, "se\x1bcret", key)
    assert r.status_code == 400
    assert r.json()["detail"]["message"] == f"{key}: the value has an escape character. Nothing was saved."


@pytest.mark.parametrize("value", [
    '"se\\ncret"', '"se\\rcret"', '"se\\acret"', '"se\\bcret"', '"se\\fcret"', '"se\\vcret"',
    '"se\\0cret"',
])
def test_an_escape_that_reads_as_a_control_character_is_refused(lock, value):
    before = lock.env_file.read_bytes()
    r = _save(lock, value)
    assert r.status_code == 400, r.text
    message = r.json()["detail"]["message"]
    assert message.startswith(f"{KEY}: between double quotes") and "cret" not in message
    assert lock.env_file.read_bytes() == before


@pytest.mark.parametrize("value", [
    "se\tcret", "se\u2028cret", "C:\\new\\backup", "se\\ncret", "'se\\ncret'", '"se\\tcret"',
    '"se\\\\ncret"', 'se\\n$cret', "se'\\n $cret", "grüße ☃",
])
def test_a_value_without_one_is_saved(lock, value):
    r = _save(lock, value)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("value,stored", [
    ("'secret'", "secret"), ('"secret"', "secret"), ("  secret  ", "secret"), ('"a" b', "a"),
    ("secret\t", "secret"), ("' secret '", " secret "), (' "secret" ', "secret"),
    ('"secret"#x', "secret"), ("''", ""), ("   ", ""), (" se cret $x ", "se cret $x"),
])
def test_a_value_read_differently_is_saved_and_said(lock, value, stored):
    r = _save(lock, value)
    assert r.status_code == 200, r.text
    assert _stored(lock) == stored
    note = r.json()["note"]
    assert note == (f"{KEY} was saved, but not exactly as typed: quotes or spaces around a "
                    "value, and anything after a closing quote, are not kept.")


@pytest.mark.parametrize("value", [
    "secret", "se cret", "se'cr\"et", "a#b", "secret #not-a-comment", "$cret", "se\tcret", "",
])
def test_a_value_read_as_sent_has_no_note(lock, value):
    r = _save(lock, value)
    assert r.status_code == 200, r.text
    assert _stored(lock) == value
    assert "note" not in r.json()


def test_a_reference_sent_back_unchanged_has_no_note(lock):
    lock.env_file.write_text('LOADOUT_REQUIRE_AUTH=false\nOTHER=x\nWANDB_API_KEY=" ${OTHER} "\n')
    r = _save(lock, " ${OTHER} ")
    assert r.status_code == 200 and "note" not in r.json()


def test_the_note_is_in_the_answer_for_a_saved_but_not_applied_value(lock, monkeypatch):
    async def failing(services):
        return [{"service": services[0], "status": "error", "detail": "no"}]

    from api import config as config_mod
    monkeypatch.setattr(config_mod, "_recreate_services", failing)
    key = next(k for _, k, _, _, affects in config_mod.CONFIG_SCHEMA if affects)
    r = _save(lock, "'value'", key)
    assert r.status_code == 502, r.text
    message = r.json()["detail"]["message"]
    assert message.startswith(f"{key} was saved") and message.endswith("are not kept.")


# ── the other route that takes text for docker/.env ──────────────────────────

def _network(lock, lan_ip):
    return _client(lock).post("/api/setup/network", json={"lan_ip": lan_ip, "enable_caddy": True})


@pytest.mark.parametrize("zone,kind", [
    ("a\x00b", "a NUL character"), ("a\x1bb", "an escape character"), ("a\nb", "a line break"),
])
def test_a_control_character_in_the_lan_address_is_refused(lock, zone, kind):
    before = lock.env_file.read_bytes()
    r = _network(lock, f"fe80::1%{zone}")
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["message"] == f"lan_ip: the value has {kind}. Nothing was saved."
    assert lock.env_file.read_bytes() == before


@pytest.mark.parametrize("lan_ip", ["10.0.0.5", "fe80::1%eth0", "FE80::1"])
def test_a_lan_address_has_no_note(lock, lan_ip):
    r = _network(lock, lan_ip)
    assert r.status_code == 200, r.text
    assert "note" not in r.json()


@pytest.mark.parametrize("lan_ip", ["  10.0.0.5  ", "10.0.0.5\n"])
def test_spaces_around_the_lan_address_are_said(lock, lan_ip):
    r = _network(lock, lan_ip)
    assert r.status_code == 200, r.text
    assert r.json()["note"] == "lan_ip was saved without the spaces around it."
    assert "KOVATI_OS_LAN_IP=10.0.0.5\n" in lock.env_file.read_text()
