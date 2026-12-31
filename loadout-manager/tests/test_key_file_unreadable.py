"""
A key file that cannot be read is answered as such, not as a wrong key; a key
file that cannot be written is said, with nothing changed.
"""

import errno
import logging
import os
import re
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from test_sign_in_lockout import ADMIN_HEADERS, CADDY_IP, LAN_IP, _entry, _store, lock  # noqa: F401

RAW = "nk_fake-key-for-tests"
KEY = {"X-API-Key": RAW}
WRITE = {"X-Requested-With": "t"}


def _client(lock, ip=LAN_IP):
    return TestClient(lock.client.app, client=(ip, 50000), raise_server_exceptions=False)


def _message(response):
    return response.json()["detail"]["message"]


@pytest.fixture
def keys(lock, monkeypatch, tmp_path):
    """Sign-in on, one admin key, in a folder of its own."""
    folder = tmp_path / "store"
    folder.mkdir()
    lock.keys_path = folder / "api_keys.json"
    monkeypatch.setattr(lock.keys, "KEYS_FILE", str(lock.keys_path))
    lock.env_file.write_text("LOADOUT_REQUIRE_AUTH=true\n")
    _store(lock, admin=_entry())
    return lock


def _garbled(path, monkeypatch, lock):
    path.write_text('{"admin": {"hash"')


def _not_an_object(path, monkeypatch, lock):
    path.write_text("[1]")


def _a_folder(path, monkeypatch, lock):
    path.unlink()
    path.mkdir()


def _a_link_loop(path, monkeypatch, lock):
    path.unlink()
    path.symlink_to(path.name)


def _no_permission(path, monkeypatch, lock):
    def denied(_):
        raise PermissionError(errno.EACCES, "Permission denied")
    monkeypatch.setattr(lock.keys, "_read_store_file", denied)
    monkeypatch.setattr(lock.keys, "_store_cache", lock.keys.FileCache())


UNREADABLE = [_garbled, _not_an_object, _a_folder, _a_link_loop, _no_permission]


# ── a key that cannot be checked ─────────────────────────────────────────────

@pytest.mark.parametrize("damage", UNREADABLE)
def test_a_key_is_answered_503_and_lets_nobody_in(keys, monkeypatch, caplog, damage):
    damage(keys.keys_path, monkeypatch, keys)
    client = _client(keys)
    with caplog.at_level(logging.WARNING):
        for headers in (KEY, {"Authorization": f"Bearer {RAW}"}, {"X-API-Key": "nk_never-made"}):
            r = client.get("/api/config", headers=headers)
            assert r.status_code == 503, r.text
            assert _message(r) == keys.access.KEYS_UNAVAILABLE_MESSAGE
            assert str(keys.keys_path.parent) not in r.text and "api_keys" not in r.text
        r = client.post("/api/keys/generate?name=x", headers=KEY)
        assert r.status_code == 503, r.text
    assert str(keys.keys_path) in caplog.text


@pytest.mark.parametrize("damage", UNREADABLE)
def test_without_a_key_of_ours_the_answer_is_as_before(keys, monkeypatch, damage):
    damage(keys.keys_path, monkeypatch, keys)
    client = _client(keys)
    for headers in ({}, {"Authorization": "Bearer not-one-of-these"}, {"X-API-Key": "other"}):
        r = client.get("/api/config", headers=headers)
        assert r.status_code == 401, r.text
        assert _message(r).startswith("Authentication required")


def test_an_authentik_sign_in_still_counts(keys, monkeypatch):
    _garbled(keys.keys_path, monkeypatch, keys)
    both = {**ADMIN_HEADERS, **KEY}
    assert _client(keys, CADDY_IP).get("/api/config", headers=both).status_code == 200
    # the same headers from anywhere else are no sign-in
    assert _client(keys).get("/api/config", headers=both).status_code == 503


def test_open_routes_and_sign_in_off_do_not_look_at_the_key(keys, monkeypatch):
    _garbled(keys.keys_path, monkeypatch, keys)
    client = _client(keys)
    for path in ("/health", "/metrics", "/status"):
        assert client.get(path, headers=KEY).status_code == 200, path
    keys.env_file.write_text("LOADOUT_REQUIRE_AUTH=false\n")
    assert client.get("/api/config", headers=KEY).status_code == 200


def test_appliance_mode_reads_are_answered_the_same(keys, monkeypatch):
    _garbled(keys.keys_path, monkeypatch, keys)
    keys.env_file.write_text("KOVATI_OS_MODE=appliance\n")
    client = _client(keys)
    assert client.get("/status", headers=KEY).status_code == 503
    assert client.get("/status").status_code == 401
    assert client.get("/metrics", headers=KEY).status_code == 200


def test_the_live_connection_is_refused(keys, monkeypatch, caplog):
    _garbled(keys.keys_path, monkeypatch, keys)
    with caplog.at_level(logging.WARNING), pytest.raises(WebSocketDisconnect) as refused:
        with _client(keys).websocket_connect("/ws", headers=KEY):
            pass
    assert refused.value.code == 1008
    assert "the API key cannot be checked" in caplog.text


@pytest.mark.parametrize("content", [None, ""], ids=["missing", "empty"])
def test_no_keys_yet_is_still_401(keys, content):
    keys.keys_path.unlink()
    if content is not None:
        keys.keys_path.write_text(content)
    assert _client(keys).get("/api/config", headers=KEY).status_code == 401


def test_one_bad_entry_is_as_before(keys):
    _store(keys, admin=_entry(), broken="not an entry")
    client = _client(keys)
    assert client.get("/api/config", headers=KEY).status_code == 200
    assert client.get("/api/config", headers={"X-API-Key": "nk_never-made"}).status_code == 401


# ── a key file that cannot be written ────────────────────────────────────────

def _read_only(monkeypatch, lock):
    def refuse(*args, **kwargs):
        raise OSError(errno.EROFS, "Read-only file system", str(lock.keys_path))
    monkeypatch.setattr(tempfile, "mkstemp", refuse)


def _disk_full(monkeypatch, lock):
    def full(fd, data):
        os.close(fd)
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(lock.keys.state_files, "_write_synced", full)


def _no_rename(monkeypatch, lock):
    def refuse(*args):
        raise OSError(errno.EBUSY, "Device or resource busy")
    monkeypatch.setattr(os, "replace", refuse)


FAULTS = [_read_only, _disk_full, _no_rename]
CHANGES = [
    ("POST", "/api/keys/generate?name=new", None, "no key was created"),
    ("POST", "/api/keys", {"name": "new", "scope": "read-only"}, "no key was created"),
    ("DELETE", "/api/keys/other", None, "the key was not revoked"),
    ("POST", "/api/keys/other/touch", None, "the time was not recorded"),
]


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("method,path,body,outcome", CHANGES)
def test_a_change_that_cannot_be_written(keys, monkeypatch, fault, method, path, body, outcome):
    _store(keys, admin=_entry(), other=_entry("nk_other-key-for-tests"))
    client = _client(keys)
    # the last_used of the signing key, so that the request below writes nothing for it
    assert client.get("/api/keys", headers=KEY).status_code == 200
    before = keys.keys_path.read_bytes()
    with monkeypatch.context() as broken:
        fault(broken, keys)
        r = client.request(method, path, json=body, headers=KEY)
    assert r.status_code == 500, r.text
    why = ("The disk is full; free some space and try again" if fault is _disk_full
           else "See the loadout-manager log.")
    assert _message(r) == (f"The API key file could not be written, so {outcome} and nothing was "
                           f"changed. {why}")
    assert keys.keys_path.read_bytes() == before
    assert os.listdir(keys.keys_path.parent) == ["api_keys.json"]
    assert [k["name"] for k in client.get("/api/keys", headers=KEY).json()["keys"]] == ["admin", "other"]
    assert client.get("/api/keys", headers={"X-API-Key": "nk_other-key-for-tests"}).status_code == 200


@pytest.mark.parametrize("fault", FAULTS)
def test_a_first_key_that_cannot_be_written(keys, monkeypatch, fault):
    keys.keys_path.unlink()
    loopback = TestClient(keys.client.app, client=("127.0.0.1", 1), base_url="http://localhost",
                          raise_server_exceptions=False)
    fault(monkeypatch, keys)
    r = loopback.post("/api/keys/bootstrap?name=a")
    assert r.status_code == 500, r.text
    assert "no key was created and nothing was changed" in _message(r)
    assert not keys.keys_path.exists()


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root ignores modes")
def test_a_read_only_folder(keys, caplog):
    client = _client(keys)
    folder = keys.keys_path.parent
    folder.chmod(0o500)
    try:
        with caplog.at_level(logging.WARNING):
            r = client.delete("/api/keys/admin", headers={**KEY, **WRITE})
            assert r.status_code == 409, r.text         # the last admin key, as before
            r = client.post("/api/keys/generate?name=new", headers=KEY)
            assert r.status_code == 500, r.text
            assert "no key was created" in _message(r)
            # the key still signs in; only its last use cannot be recorded
            assert client.get("/api/keys", headers=KEY).status_code == 200
    finally:
        folder.chmod(0o700)
    assert str(keys.keys_path) in caplog.text


# ── validate-phase06.sh tells the access check's 503 from a route's own ──────

def test_validate_phase06_knows_the_access_503(keys, lm, monkeypatch, tmp_path):
    script = Path(__file__).parents[2] / "scripts" / "validate-phase06.sh"
    env_text, key_text = re.search(r"^ACCESS_503='(.+)'$", script.read_text(), re.M).group(1).split("|")
    client = _client(keys)
    keys.env_file.write_text("KOVATI_OS_MODE=appliance\n")
    _garbled(keys.keys_path, monkeypatch, keys)
    no_keys = client.get("/status", headers=KEY)        # one of the paths it asks
    keys.env_file.write_bytes(b"\xff\n")
    # not one of them: those are open reads, which this 503 does not refuse today
    no_env = client.get("/api/config")

    assert (no_keys.status_code, no_env.status_code) == (503, 503)
    assert _message(no_keys) == keys.access.KEYS_UNAVAILABLE_MESSAGE and key_text in no_keys.text
    assert _message(no_env) == keys.access.UNAVAILABLE_MESSAGE and env_text in no_env.text

    keys.env_file.write_text("LOADOUT_REQUIRE_AUTH=false\n")
    broken = tmp_path / "profiles.yaml"
    broken.write_text("profiles: [")
    monkeypatch.setattr(lm.main, "CONFIG_PATH", broken)
    own = client.get("/loadouts")
    assert own.status_code == 503, own.text
    assert env_text not in own.text and key_text not in own.text
