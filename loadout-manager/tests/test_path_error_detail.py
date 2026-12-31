"""
Error details no longer name in-container or host paths (issue #364, follows
#317 / #355 / #362). Each route keeps its status code and returns a fixed
message; the path (or the upstream text that names one) goes to the log.
"""

import logging
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

from test_backup_api import _make_run
from test_models_api import models_api  # noqa: F401
from test_mutating_endpoints import am, GOOD_ROUTE  # noqa: F401

SECRET = "internal-host-9f3a"
SECRET_PATH = f"/srv/{SECRET}/secret-path"


def _check(r, status, caplog, detail=None, needle=SECRET):
    assert r.status_code == status, r.text
    if detail is not None:
        assert r.json()["detail"]["message"] == detail
    assert needle not in r.text and needle not in str(r.json().get("detail"))
    assert needle in caplog.text


# ── api/secrets.py: _require_env_file ───────────────────────────────────────

@pytest.mark.parametrize("path", ["/api/secrets/MINIO_ROOT_PASSWORD/rotate", "/api/secrets/rotate-all"])
def test_missing_env_file_does_not_name_the_path(api, monkeypatch, caplog, path):
    monkeypatch.setattr(api.secrets, "ENV_FILE", Path(SECRET_PATH) / ".env")
    with caplog.at_level(logging.WARNING, logger="api.secrets"):
        r = api.client.post(path)
    _check(r, 503, caplog, "The stack's .env file was not found; see the loadout-manager log")


# ── api/keys.py: bootstrap over an unreadable store ─────────────────────────

def test_unreadable_key_file_does_not_name_the_path(lm, monkeypatch, tmp_path, caplog):
    from api import keys
    path = tmp_path / SECRET / "api_keys.json"
    path.parent.mkdir()
    path.write_text("{ not json")
    monkeypatch.setattr(keys, "KEYS_FILE", str(path))
    with caplog.at_level(logging.WARNING, logger="api.keys"), pytest.raises(HTTPException) as e:
        keys.create_key("admin", bootstrap=True)
    assert e.value.status_code == 409
    assert "refusing to overwrite" in e.value.detail
    assert SECRET not in e.value.detail and str(path) not in e.value.detail
    assert str(path) in caplog.text
    assert path.read_text() == "{ not json"


# ── api/models.py: register onto an existing name ───────────────────────────

def test_register_existing_name_does_not_name_the_model_dir(models_api, monkeypatch, caplog):
    from test_models_api import _layout
    vllm_dir = models_api.root / "models" / SECRET
    monkeypatch.setattr(models_api.models, "VLLM_MODEL_DIR", vllm_dir)
    _layout(models_api.root)
    (vllm_dir / "taken").mkdir(parents=True)
    src = models_api.root / "checkpoints" / "unsloth" / "merged"
    with caplog.at_level(logging.INFO, logger="api.models"):
        r = models_api.client.post("/api/models/local/register",
                                   json={"path": str(src), "name": "taken"})
    _check(r, 409, caplog, "taken already exists in the vLLM model directory")


# ── api/operations.py: alert routing ────────────────────────────────────────

def _move_config(am, monkeypatch):
    missing = am.dir / SECRET / "alertmanager.yml"
    monkeypatch.setattr(am.operations, "ALERTMANAGER_CONFIG", str(missing))


def test_get_alert_routing_missing_config_does_not_name_the_path(am, monkeypatch, caplog):
    _move_config(am, monkeypatch)
    with caplog.at_level(logging.WARNING, logger="api.operations"):
        r = am.client.get("/api/operations/alert-routing")
    _check(r, 404, caplog, "AlertManager config not found; see the loadout-manager log")


def test_patch_alert_routing_missing_config_does_not_name_the_path(am, monkeypatch, caplog):
    _move_config(am, monkeypatch)
    with caplog.at_level(logging.WARNING, logger="api.operations"):
        r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    _check(r, 404, caplog, "AlertManager config not found; see the loadout-manager log")
    assert am.fake.calls == []


@pytest.mark.parametrize("method, body, which", [
    ("GET", None, "Alertmanager config"), ("PATCH", {"route": GOOD_ROUTE}, "current Alertmanager config")])
def test_alert_routing_without_permission_is_not_called_missing(am, monkeypatch, caplog, method, body, which):
    import builtins
    path, real = str(am.operations.ALERTMANAGER_CONFIG), builtins.open

    def denied(file, *a, **kw):
        if str(file) == path:
            raise PermissionError(13, "Permission denied", path)
        return real(file, *a, **kw)
    monkeypatch.setattr(builtins, "open", denied)
    monkeypatch.setattr(am.operations.os.path, "exists", lambda p: False)    # as for a folder one may not enter
    with caplog.at_level(logging.ERROR, logger="api.operations"):
        r = am.client.request(method, "/api/operations/alert-routing", json=body)
    assert r.status_code == 500, r.text
    assert r.json()["detail"]["message"] == (
        f"Failed to read the {which}: no permission to read the file or its folder; see the loadout-manager log")


def test_reload_rejection_text_is_logged_not_returned(am, caplog):
    am.fake.status = 400
    am.fake.body = f"failed to reload config: parsing YAML file /etc/{SECRET}/alertmanager.yml: bad"
    with caplog.at_level(logging.ERROR, logger="api.operations"):
        r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    _check(r, 502, caplog)
    detail = r.json()["detail"]["message"]
    assert "rejected the reload (HTTP 400)" in detail and "restored" in detail
    assert am.path.read_text() == am.original


def test_failed_restore_does_not_name_the_config_path(am, monkeypatch, caplog):
    import os
    am.fake.status = 500
    real = os.replace
    n = {"calls": 0}

    def flaky(src, dst):
        n["calls"] += 1
        if n["calls"] == 2:       # the restore
            raise OSError(28, "No space left on device")
        real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    with caplog.at_level(logging.ERROR, logger="api.operations"):
        r = am.client.patch("/api/operations/alert-routing", json={"route": GOOD_ROUTE})
    _check(r, 502, caplog, needle=str(am.path))
    assert "ALSO failed" in r.json()["detail"]["message"] and "No space left" in r.json()["detail"]["message"]


# ── api/storage.py ──────────────────────────────────────────────────────────

@pytest.fixture
def data(api, monkeypatch, tmp_path):
    from api import storage
    root = tmp_path / SECRET / "data"
    (root / "datasets" / "text").mkdir(parents=True)
    (root / "datasets" / "text" / "a.jsonl").write_text('{"x": 1}\n')
    monkeypatch.setattr(storage, "DATA_DIR", root)
    monkeypatch.setattr(storage.services_api, "docker_client", None)
    api.storage = storage
    api.root = root
    return api


def test_path_outside_data_does_not_name_data_dir(data):
    r = data.client.get("/api/storage/list", params={"path": "../.."})
    assert r.status_code == 400
    assert r.json()["detail"]["message"] == "Path is outside the data directory"
    assert SECRET not in r.text


def test_mounted_path_delete_names_the_container_not_the_host_path(data, monkeypatch, caplog):
    src = data.root / "datasets"
    monkeypatch.setattr(data.storage, "_running_mount_sources", lambda: [("trainer", src)])
    with caplog.at_level(logging.WARNING, logger="api.storage"):
        r = data.client.delete("/api/storage/file", params={"path": "datasets/text/a.jsonl"})
    _check(r, 409, caplog,
           "In use: the path is mounted into running container trainer. Stop it first.")
    assert (data.root / "datasets" / "text" / "a.jsonl").exists()


# ── api/backup.py ───────────────────────────────────────────────────────────

def test_restore_hint_does_not_name_the_backup_root(api):
    (api.backups / "20261001-020000").mkdir()
    r = api.client.post("/api/backup/restore/20261001-020000")
    assert r.status_code == 501 and "MANIFEST.txt" in r.json()["detail"]["message"]
    detail = r.json()["detail"]["message"]
    assert str(api.backups) not in detail and api.backups.as_posix() not in detail


def test_failed_backup_delete_output_is_logged_not_returned(api, caplog):
    _make_run(api, "20261001-020000")
    api.exec.on(lambda a: "rm" in a, rc=1,
                lines=[f"rm: can't remove '/srv/{SECRET}/20261001-020000': Read-only file system"])
    with caplog.at_level(logging.ERROR, logger="api.backup"):
        r = api.client.delete("/api/backup/20261001-020000")
    _check(r, 500, caplog,
           "Deleting backup 20261001-020000 failed; see the loadout-manager log")


# ── api/vectors.py ──────────────────────────────────────────────────────────

def test_qdrant_refusal_text_is_logged_not_returned(lm, monkeypatch, caplog):
    from api import vectors
    transport = httpx.MockTransport(lambda request: httpx.Response(
        500, text=f'{{"status": {{"error": "Service internal error: /qdrant/{SECRET}/storage"}}}}'))
    real = httpx.AsyncClient
    monkeypatch.setattr(vectors.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=transport, **k))
    with caplog.at_level(logging.ERROR, logger="api.vectors"):
        r = lm.client.delete("/api/vectors/collections/docs_v1")
    _check(r, 502, caplog, "Qdrant answered HTTP 500 (see the loadout-manager log); "
                           "the collection may or may not have been deleted")


# ── main.py: custom loadouts ────────────────────────────────────────────────

def _oserror(*_a, **_kw):
    raise OSError(f"[Errno 13] Permission denied: '{SECRET_PATH}/compose.yml'")


def test_unreadable_compose_files_do_not_name_the_path(lm, monkeypatch, caplog):
    monkeypatch.setattr(lm.main.custom_loadouts, "compose_catalog", _oserror)
    with caplog.at_level(logging.ERROR):
        r = lm.client.get("/loadouts/catalog")
    _check(r, 503, caplog, "Cannot read the managed compose files; see the loadout-manager log")


def test_failed_custom_loadout_save_does_not_name_the_path(lm, monkeypatch, caplog):
    monkeypatch.setattr(lm.main.custom_loadouts, "write", _oserror)
    with caplog.at_level(logging.ERROR):
        r = lm.client.post("/loadouts", json={"name": "my-new-loadout"})
    _check(r, 500, caplog, "Could not save custom loadouts; see the loadout-manager log")
