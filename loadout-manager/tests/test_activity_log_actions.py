"""
Deleting a storage item, a vector collection or a backup, and restarting a
service, each leave one line in the activity feed: what was done, or that it
failed. GET /api/activity needs no credentials, so a line carries no host path,
no secret and no exception or command output (#364, #409).
"""

import json

import httpx
import pytest

from test_backup_api import _make_run
from test_no_fabricated_data import dk  # noqa: F401
from test_service_gates_and_storage_delete import data  # noqa: F401

PASSWORD = "pw-Zq81-unmistakable"
SECRET_URL = "http://qdrant-internal.example:6333"


def _events():
    """(type, detail) of every event written during this test, oldest first."""
    from api import activity
    path = activity.ACTIVITY_LOG_PATH
    if not path.exists():
        return []
    return [(e["type"], e["detail"])
            for e in map(json.loads, path.read_text(encoding="utf-8").splitlines())]


def _no_leak(events, *words):
    text = json.dumps(events)
    for word in words:
        assert str(word) not in text, (word, events)


# ── DELETE /api/storage/file ────────────────────────────────────────────────

def test_deleting_a_file_is_logged_relative_to_the_data_dir(api, data):
    r = api.client.delete("/api/storage/file",
                          params={"path": str(data.root / "datasets/text/a.jsonl")})
    assert r.status_code == 200, r.text
    assert _events() == [("storage", "deleted file datasets/text/a.jsonl")]
    _no_leak(_events(), data.root.as_posix(), str(data.root))


def test_deleting_a_folder_is_logged(api, data):
    assert api.client.delete("/api/storage/file",
                             params={"path": "datasets/images"}).status_code == 200
    assert _events() == [("storage", "deleted folder datasets/images")]


def test_a_failed_storage_delete_is_logged_without_the_error(api, data, monkeypatch):
    def refuse(path, *a, **kw):
        raise PermissionError(f"[Errno 13] Permission denied: '{path}' {PASSWORD}")

    monkeypatch.setattr(data.storage.shutil, "rmtree", refuse)
    r = api.client.delete("/api/storage/file", params={"path": "datasets/images"})
    assert r.status_code == 500
    assert _events() == [("storage", "delete of folder datasets/images failed")]
    _no_leak(_events(), PASSWORD, "Errno", "Permission", str(data.root))


def test_a_refused_storage_delete_is_not_logged(api, data):
    assert api.client.delete("/api/storage/file",
                             params={"path": "models/vllm/qwen"}).status_code == 403
    assert api.client.delete("/api/storage/file",
                             params={"path": "datasets/none"}).status_code == 404
    assert _events() == []


# ── DELETE /api/vectors/collections/{name} ──────────────────────────────────

class _Resp:
    def __init__(self, status, body=None, text=""):
        self.status_code = status
        self._body = body
        self.text = text

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


def _qdrant(monkeypatch, answer):
    from api import vectors

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def delete(self, url, **kw):
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr(vectors.httpx, "AsyncClient", Client)


def test_deleting_a_collection_is_logged(api, monkeypatch):
    _qdrant(monkeypatch, _Resp(200, {"result": True}))
    assert api.client.delete("/api/vectors/collections/docs").status_code == 200
    assert _events() == [("vector", "deleted collection docs")]


@pytest.mark.parametrize("answer, status, detail", [
    (httpx.ConnectError(f"connection refused to {SECRET_URL} {PASSWORD}"), 503,
     "delete of collection docs failed: Qdrant unavailable"),
    (_Resp(500, text=f"/qdrant/storage/collections/docs: {PASSWORD}"), 502,
     "delete of collection docs failed: Qdrant refused it (HTTP 500)"),
    (_Resp(200, None, text=PASSWORD), 502,
     "delete of collection docs may have failed: Qdrant returned an invalid response"),
])
def test_a_failed_collection_delete_is_logged_without_qdrants_text(
        api, monkeypatch, answer, status, detail):
    _qdrant(monkeypatch, answer)
    assert api.client.delete("/api/vectors/collections/docs").status_code == status
    assert _events() == [("vector", detail)]
    _no_leak(_events(), PASSWORD, "qdrant-internal", "6333", "/qdrant/storage")


def test_a_collection_that_is_not_there_is_not_logged(api, monkeypatch):
    _qdrant(monkeypatch, _Resp(200, {"result": False}))
    assert api.client.delete("/api/vectors/collections/docs").status_code == 404
    assert _events() == []


# ── DELETE /api/backup/{id} ─────────────────────────────────────────────────

def test_deleting_a_backup_is_logged(api):
    _make_run(api, "20261001-020000")
    assert api.client.delete("/api/backup/20261001-020000").status_code == 200
    assert _events() == [("backup", "deleted backup 20261001-020000")]


def test_a_failed_backup_delete_is_logged_without_the_helpers_output(api):
    _make_run(api, "20261001-020000")
    api.exec.on(lambda a: "rm" in a, rc=1,
                lines=[f"rm: can't remove '{api.backups}/x': Read-only file system {PASSWORD}"])
    assert api.client.delete("/api/backup/20261001-020000").status_code == 500
    assert _events() == [("backup", "delete of backup 20261001-020000 failed (exit 1)")]
    _no_leak(_events(), PASSWORD, "Read-only", api.backups.as_posix())


def test_a_refused_backup_delete_is_not_logged(api):
    assert api.client.delete("/api/backup/20261001-020000").status_code == 404
    assert _events() == []


# ── POST /api/operations/restart-service ────────────────────────────────────

def _restart(api, name):
    return api.client.post("/api/operations/restart-service", json={"service": name})


def test_a_restart_is_logged(dk):
    dk.host.add("grafana", "running")
    assert _restart(dk, "grafana").status_code == 200
    assert _events() == [("service", "grafana recreated (was running)")]


def test_a_failed_restart_is_logged_without_compose_output(dk):
    dk.env_file.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\n")
    dk.exec.on(lambda a: "up" in a, rc=1, lines=[f"Error response from daemon: {PASSWORD}"])
    dk.host.add("grafana", "running")
    assert _restart(dk, "grafana").status_code == 502
    assert _events() == [("service", "recreating grafana failed (exit 1)")]
    _no_leak(_events(), PASSWORD, "daemon")


def test_a_restart_that_leaves_the_service_down_is_logged(dk):
    container = dk.host.add("grafana", "running")
    dk.exec.on(lambda a: "up" in a, rc=0, effect=lambda a: setattr(container, "status", "exited"))
    assert _restart(dk, "grafana").status_code == 502
    assert _events() == [("service", "grafana was recreated but is exited")]


def test_a_refused_restart_is_not_logged(dk):
    assert _restart(dk, "grafana").status_code == 409      # no container on this host
    assert _restart(dk, "no-such-service").status_code == 404
    assert _events() == []
