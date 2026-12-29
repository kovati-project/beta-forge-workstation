"""A write refused for lack of space says so, without a path, instead of an
internal server error."""

import errno
import os

import pytest
from fastapi.testclient import TestClient

SPEC = {"name": "mine", "description": "d", "services": ["comfyui"], "vram_required_gb": 1}


@pytest.fixture
def client(lm, monkeypatch, tmp_path):
    from api import keys
    monkeypatch.setattr(keys, "KEYS_FILE", str(tmp_path / "api_keys.json"))
    return TestClient(lm.client.app, raise_server_exceptions=False)


def _fails(monkeypatch, code):
    def fsync(fd):      # where delayed allocation reports it
        raise OSError(code, os.strerror(code), "/data/loadout-manager/secret-name")
    monkeypatch.setattr(os, "fsync", fsync)


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT])
@pytest.mark.parametrize("url, body", [
    ("/api/keys", {"name": "a"}),
    ("/loadouts", SPEC),
    ("/api/assistant/configs", {"name": "a"}),
], ids=["API key", "loadout", "assistant config"])
def test_a_save_on_a_full_disk_says_so(client, monkeypatch, tmp_path, code, url, body):
    from api import errors
    _fails(monkeypatch, code)
    r = client.post(url, json=body)
    assert (r.status_code, r.json()) == (500, {"detail": {"message": errors.DISK_FULL_MESSAGE}})
    assert "disk is full" in r.text and "/data" not in r.text and str(tmp_path) not in r.text


@pytest.mark.parametrize("url, body, message", [
    ("/api/keys", {"name": "a"}, "Internal server error; see the loadout-manager log"),
    ("/loadouts", SPEC, "Could not save custom loadouts; see the loadout-manager log"),
], ids=["API key", "loadout"])
def test_another_write_error_is_not_called_a_full_disk(client, monkeypatch, url, body, message):
    _fails(monkeypatch, errno.EIO)
    r = client.post(url, json=body)
    assert (r.status_code, r.json()) == (500, {"detail": {"message": message}})
