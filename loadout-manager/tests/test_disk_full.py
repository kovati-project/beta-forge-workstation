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


# The key file has its own words: they can say that nothing was changed.
NO_KEY = "The API key file could not be written, so no key was created and nothing was changed. "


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
    message = NO_KEY + errors.DISK_FULL_ADVICE if url == "/api/keys" else errors.DISK_FULL_MESSAGE
    assert (r.status_code, r.json()) == (500, {"detail": {"message": message}})
    assert "disk is full" in r.text and "/data" not in r.text and str(tmp_path) not in r.text


@pytest.mark.parametrize("url, body, message", [
    ("/api/keys", {"name": "a"}, NO_KEY + "See the loadout-manager log."),
    ("/loadouts", SPEC, "Could not save custom loadouts; see the loadout-manager log"),
], ids=["API key", "loadout"])
def test_another_write_error_is_not_called_a_full_disk(client, monkeypatch, url, body, message):
    _fails(monkeypatch, errno.EIO)
    r = client.post(url, json=body)
    assert (r.status_code, r.json()) == (500, {"detail": {"message": message}})


@pytest.mark.parametrize("code, why", [
    (errno.ENOSPC, ". The disk is full; free some space and try again"),
    (errno.EDQUOT, ". The disk is full; free some space and try again"),
    (errno.EIO, "; see the loadout-manager log")], ids=["full", "over quota", "another error"])
def test_a_setting_that_cannot_be_saved_says_why(api, monkeypatch, code, why):
    _fails(monkeypatch, code)
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "x" * 40})
    assert (r.status_code, r.json()) == (500, {"detail": {"message": f"Failed to update docker/.env{why}"}})


# ── setup wizard: a message that already says what was not done gets the advice ──

def _setup_fails(api, monkeypatch, code, where):
    """Make the write behind one setup step fail with errno `code`."""
    def fail(*_a, **_k):
        raise OSError(code, os.strerror(code), "/data/loadout-manager/secret-name")
    if where == "env":            # docker/.env, written by envfile with an fsync
        monkeypatch.setattr(os, "fsync", fail)
    else:                         # the completion flag and the reset marker
        monkeypatch.setattr(api.setup.Path, "write_text", fail)
    monkeypatch.setattr(api.setup, "_wireguard_keypair", lambda: ("priv", "pub"))


SETUP_STEPS = [
    ("post", "/api/setup/generate-secrets", None, "env", "Secret generation failed"),
    ("post", "/api/setup/network", {"enable_caddy": True}, "env", "Network setup failed"),
    ("post", "/api/setup/complete", None, "flag", "Could not mark setup complete"),
    ("delete", "/api/setup/completion-flag", None, "flag", "Could not reset the setup flag"),
]
SETUP_IDS = ["secrets", "network", "complete", "reset"]


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT], ids=["full", "over quota"])
@pytest.mark.parametrize("method, url, body, where, message", SETUP_STEPS, ids=SETUP_IDS)
def test_a_setup_step_on_a_full_disk_says_so(api, monkeypatch, code, method, url, body,
                                             where, message):
    from api.errors import DISK_FULL_ADVICE
    _setup_fails(api, monkeypatch, code, where)
    kw = {"json": body} if body is not None else {}
    r = getattr(api.client, method)(url, **kw)
    assert (r.status_code, r.json()) == (500, {"detail": {
        "message": f"{message}. {DISK_FULL_ADVICE}"}})
    assert "/data" not in r.text and str(api.tmp) not in r.text and "No space" not in r.text


@pytest.mark.parametrize("method, url, body, where, message", SETUP_STEPS, ids=SETUP_IDS)
def test_another_setup_write_error_is_not_called_a_full_disk(api, monkeypatch, method, url,
                                                             body, where, message):
    _setup_fails(api, monkeypatch, errno.EIO, where)
    kw = {"json": body} if body is not None else {}
    r = getattr(api.client, method)(url, **kw)
    assert (r.status_code, r.json()) == (500, {"detail": {
        "message": f"{message}; see the loadout-manager log"}})
