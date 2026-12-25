"""
A failed secret rotation no longer puts the RotationError text in the response
(issue #356, follows #317 / #355). The text names containers, roles and files;
it goes to the log, and the client gets a fixed message: POST
/api/secrets/{key}/rotate keeps its 502, POST /api/secrets/rotate-all keeps
listing the key under ``failed``.
"""

import logging

import pytest

from conftest import ENV_SAMPLE

SECRET = "/srv/internal-host-9f3a/secret-path"


@pytest.fixture
def seeded(api):
    api.env_file.write_text(ENV_SAMPLE)
    # every database container exists and is running (as in test_secrets_api.py)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    return api


@pytest.fixture
def failing_rotation(seeded, monkeypatch):
    async def boom(key, env):
        raise seeded.secrets.RotationError(
            f"writing {SECRET}/docker/.env failed: compose project kovati-internal")
    monkeypatch.setattr(seeded.secrets, "_rotate_value", boom)
    return seeded


def test_rotate_error_is_fixed_and_logged(failing_rotation, caplog):
    api = failing_rotation
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        r = api.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate")
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_FAILED
    assert SECRET not in r.text and "kovati-internal" not in r.text
    assert SECRET in caplog.text and "MINIO_ROOT_PASSWORD" in caplog.text


def test_rotate_all_failure_detail_is_fixed_and_logged(failing_rotation, caplog):
    api = failing_rotation
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        r = api.client.post("/api/secrets/rotate-all")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "partial" and body["failed"]
    assert {f["detail"] for f in body["failed"]} == {api.secrets.ROTATION_FAILED}
    assert SECRET not in r.text and "kovati-internal" not in r.text
    assert SECRET in caplog.text


def test_env_write_failure_does_not_return_the_path(seeded, monkeypatch, caplog):
    """The real RotationError from a failed docker/.env write names ENV_FILE."""
    def unwritable(path, values):
        raise PermissionError(13, "Permission denied", f"{SECRET}/.env")
    monkeypatch.setattr(seeded.secrets, "set_env_values", unwritable)
    before = seeded.env_file.read_text()
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        r = seeded.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate")
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == seeded.secrets.ROTATION_ROLLED_BACK
    assert SECRET not in r.text and str(seeded.env_file) not in r.text
    assert str(seeded.env_file) in caplog.text
    assert seeded.env_file.read_text() == before
