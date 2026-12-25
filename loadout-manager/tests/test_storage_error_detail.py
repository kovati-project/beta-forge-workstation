"""
storage.py's 500s (and the mount-check 503) no longer put raw exception text in
responses (issue #317, follows #308 / #316 / #319). The text named host paths
and the Docker daemon; it now goes to the log, and the client gets a fixed
message.
"""

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

SECRET = "/srv/internal-host-9f3a/secret-path"


def _boom(*_a, **_kw):
    raise OSError(f"[Errno 5] I/O error: '{SECRET}'")


@pytest.fixture
def data(api, monkeypatch, tmp_path):
    from api import storage

    root = tmp_path / "srv-data"
    (root / "datasets" / "text").mkdir(parents=True)
    (root / "datasets" / "text" / "a.jsonl").write_text('{"x": 1}\n')
    monkeypatch.setattr(storage, "DATA_DIR", root)
    # an empty host: without a client, DELETE is refused (#440)
    monkeypatch.setattr(storage.services_api, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=lambda: [])))
    return root


def _check(r, caplog, status, detail):
    assert r.status_code == status
    assert r.json()["detail"]["message"] == detail
    assert SECRET not in r.text
    assert "Errno" not in r.text
    assert SECRET in caplog.text


def test_list_error_is_fixed_and_logged(api, data, monkeypatch, caplog):
    monkeypatch.setattr(Path, "iterdir", _boom)
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        r = api.client.get("/api/storage/list", params={"path": "datasets"})
    _check(r, caplog, 500, "Cannot list the directory")


def test_preview_error_is_fixed_and_logged(api, data, monkeypatch, caplog):
    import builtins
    monkeypatch.setattr(builtins, "open", _boom)
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        r = api.client.get("/api/storage/preview", params={"path": "datasets/text/a.jsonl"})
    _check(r, caplog, 500, "Cannot read the file")


def test_filesystem_detail_error_is_fixed_and_logged(api, data, monkeypatch, caplog):
    monkeypatch.setattr(Path, "iterdir", _boom)
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        r = api.client.get("/api/storage/detail", params={"type": "filesystem", "name": "datasets"})
    _check(r, caplog, 500, "Cannot read the storage directory")


def test_delete_error_is_fixed_and_logged(api, data, monkeypatch, caplog):
    monkeypatch.setattr(Path, "unlink", _boom)
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        r = api.client.delete("/api/storage/file", params={"path": "datasets/text/a.jsonl"})
    _check(r, caplog, 500, "Cannot delete the file")
    assert (data / "datasets" / "text" / "a.jsonl").exists()


def test_mount_check_error_is_fixed_and_logged(api, data, monkeypatch, caplog):
    from api import storage

    class Broken:
        class containers:
            @staticmethod
            def list():
                raise RuntimeError(f"Error while fetching server API version: unix://{SECRET}")

    monkeypatch.setattr(storage.services_api, "docker_client", Broken)
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        r = api.client.delete("/api/storage/file", params={"path": "datasets/text/a.jsonl"})
    assert r.status_code == 503
    assert r.json()["detail"]["message"] == "Cannot check running containers' mounts, refusing to delete"
    assert SECRET not in r.text
    assert SECRET in caplog.text
    assert (data / "datasets" / "text" / "a.jsonl").exists()
