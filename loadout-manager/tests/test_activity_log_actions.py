"""
Deleting a storage item, a vector collection or a backup, and restarting a
service, each leave one line in the activity feed: what was done, that it
failed, or that it may have failed when the outcome is not known. A line
carries no host path, no secret and no exception or command output (#364,
#409). Delete lines use fixed wording without item names; a restart line
names the service.
"""

import json
import os

import httpx
import pytest

from test_backup_api import _make_run
from test_no_fabricated_data import dk  # noqa: F401
from test_service_gates_and_storage_delete import data  # noqa: F401

PASSWORD = "pw-Zq81-unmistakable"
SECRET_URL = "http://qdrant-internal.example:6333"
# Distinctive item names: none of them may reach the feed.
FOLDER = "quokka-folder-7731"
FILE = "zebra-notes-7731.jsonl"
COLLECTION = "quokka-collection-7731"
RUN = "20261001-020000"


def _events():
    """(type, detail) of every event written during this test, oldest first."""
    from api import activity
    path = activity.ACTIVITY_LOG_PATH
    if not path.exists():
        return []
    return [(e["type"], e["detail"])
            for e in map(json.loads, path.read_text(encoding="utf-8").splitlines())]


def _no_leak(*words):
    text = json.dumps(_events())
    for word in words:
        assert str(word) not in text, (word, text)


# ── DELETE /api/storage/file ────────────────────────────────────────────────

@pytest.fixture
def item(data):
    """datasets/<FOLDER>/x.../y.../<FILE>: a deep path, none of which
    may be written out."""
    folder = data.root / "datasets" / FOLDER / ("x" * 60) / ("y" * 60)
    folder.mkdir(parents=True)
    (folder / FILE).write_text("{}\n")
    data.folder = data.root / "datasets" / FOLDER
    data.file = folder / FILE
    return data


def _delete(api, path):
    return api.client.delete("/api/storage/file", params={"path": str(path)})


def test_deleting_a_file_names_only_the_area(api, item):
    assert _delete(api, item.file).status_code == 200      # the absolute form the UI sends
    assert _events() == [("storage", "deleted a file under datasets")]
    _no_leak(FILE, FOLDER, "xxxx", item.root.as_posix(), str(item.root))


def test_deleting_a_folder_names_only_the_area(api, item):
    assert _delete(api, f"datasets/{FOLDER}").status_code == 200
    assert _events() == [("storage", "deleted a folder under datasets")]
    _no_leak(FOLDER, FILE)


def test_deleting_a_link_says_link(api, item):
    link = item.root / "outputs" / FOLDER
    try:
        os.symlink(item.folder, link, target_is_directory=True)
    except OSError:
        pytest.skip("no symlinks here")
    assert _delete(api, f"outputs/{FOLDER}").status_code == 200
    assert _events() == [("storage", "deleted a link under outputs")]
    assert item.folder.exists()
    _no_leak(FOLDER)


def test_a_failed_folder_delete_says_part_may_be_gone(api, item, monkeypatch):
    def refuse(path, *a, **kw):
        raise PermissionError(f"[Errno 13] Permission denied: '{path}' {PASSWORD}")

    monkeypatch.setattr(item.storage.shutil, "rmtree", refuse)
    assert _delete(api, f"datasets/{FOLDER}").status_code == 500
    assert _events() == [("storage", "delete of a folder under datasets failed; "
                                     "part of it may be gone")]
    _no_leak(PASSWORD, "Errno", "Permission", FOLDER, str(item.root), item.root.as_posix())


def test_a_failed_file_delete_with_a_deep_path_says_failed(api, item, monkeypatch):
    def refuse(self, *a, **kw):
        raise PermissionError(f"[Errno 13] Permission denied: '{self}' {PASSWORD}")

    monkeypatch.setattr(type(item.file), "unlink", refuse)
    assert _delete(api, item.file).status_code == 500
    assert _events() == [("storage", "delete of a file under datasets failed")]
    _no_leak(PASSWORD, "Errno", FILE, FOLDER, str(item.root), item.root.as_posix())


def test_a_refused_storage_delete_is_not_logged(api, item):
    assert _delete(api, "models/vllm/qwen").status_code == 403
    assert _delete(api, f"datasets/{FOLDER}-none").status_code == 404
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


def _delete_collection(api):
    return api.client.delete(f"/api/vectors/collections/{COLLECTION}")


def test_deleting_a_collection_is_logged_without_its_name(api, monkeypatch):
    _qdrant(monkeypatch, _Resp(200, {"result": True}))
    assert _delete_collection(api).status_code == 200
    assert _events() == [("vector", "deleted a collection")]
    _no_leak(COLLECTION)


@pytest.mark.parametrize("answer, status, detail", [
    # Never connected: nothing was sent, so nothing was deleted.
    (httpx.ConnectError(f"connection refused to {SECRET_URL} {PASSWORD}"), 503,
     "delete of a collection failed: Qdrant unavailable"),
    (httpx.ConnectTimeout(f"connect to {SECRET_URL} timed out {PASSWORD}"), 503,
     "delete of a collection failed: Qdrant unavailable"),
    # Sent, and then no answer: Qdrant may have deleted it.
    (httpx.ReadTimeout(f"read from {SECRET_URL} timed out {PASSWORD}"), 503,
     "delete of a collection may have failed: no answer from Qdrant"),
    (httpx.RemoteProtocolError(f"{SECRET_URL} closed the connection {PASSWORD}"), 503,
     "delete of a collection may have failed: no answer from Qdrant"),
    (_Resp(400, text=f"/qdrant/storage/collections/{COLLECTION}: {PASSWORD}"), 502,
     "delete of a collection failed: Qdrant refused it (HTTP 400)"),
    # Qdrant's own time limit or an internal error: the delete may still happen.
    (_Resp(408, text=f"/qdrant/storage/collections/{COLLECTION}: {PASSWORD}"), 502,
     "delete of a collection may have failed: Qdrant answered HTTP 408"),
    (_Resp(500, text=f"/qdrant/storage/collections/{COLLECTION}: {PASSWORD}"), 502,
     "delete of a collection may have failed: Qdrant answered HTTP 500"),
    (_Resp(200, None, text=PASSWORD), 502,
     "delete of a collection may have failed: Qdrant returned an invalid response"),
])
def test_a_failed_collection_delete_says_what_is_known(api, monkeypatch, answer, status, detail):
    _qdrant(monkeypatch, answer)
    assert _delete_collection(api).status_code == status
    assert _events() == [("vector", detail)]
    _no_leak(PASSWORD, "qdrant-internal", "6333", "/qdrant/storage", COLLECTION)


def test_a_collection_that_is_not_there_is_not_logged(api, monkeypatch):
    _qdrant(monkeypatch, _Resp(200, {"result": False}))
    assert _delete_collection(api).status_code == 404
    assert _events() == []


# ── DELETE /api/backup/{id} ─────────────────────────────────────────────────

def test_deleting_a_backup_is_logged_without_its_id(api):
    _make_run(api, RUN)
    assert api.client.delete(f"/api/backup/{RUN}").status_code == 200
    assert _events() == [("backup", "deleted a backup")]
    _no_leak(RUN, "20261001", "020000")


def test_a_failed_backup_delete_says_part_may_be_gone(api):
    _make_run(api, RUN)
    api.exec.on(lambda a: "rm" in a, rc=1,
                lines=[f"rm: can't remove '{api.backups}/x': Read-only file system {PASSWORD}"])
    assert api.client.delete(f"/api/backup/{RUN}").status_code == 500
    assert _events() == [("backup", "delete of a backup failed (exit 1); part of it may be gone")]
    _no_leak(PASSWORD, "Read-only", api.backups.as_posix(), RUN, "20261001")


def test_a_backup_delete_that_docker_could_not_run_says_failed_only(api):
    _make_run(api, RUN)
    api.exec.on(lambda a: "rm" in a, rc=125,
                lines=[f"docker: Error response from daemon: {api.backups} {PASSWORD}"])
    assert api.client.delete(f"/api/backup/{RUN}").status_code == 500
    assert _events() == [("backup", "delete of a backup failed (exit 125)")]
    _no_leak(PASSWORD, "daemon", api.backups.as_posix(), RUN)


def test_a_backup_delete_without_docker_is_logged(api, monkeypatch):
    from api import backup
    _make_run(api, RUN)

    async def no_docker(*a, **kw):
        raise FileNotFoundError(f"[Errno 2] No such file or directory: 'docker' {PASSWORD}")

    monkeypatch.setattr(backup.secrets_api, "start_process", no_docker)
    try:
        status = api.client.delete(f"/api/backup/{RUN}").status_code
    except OSError:
        status = 500                    # the test client re-raises what the app did not handle
    assert status == 500
    assert _events() == [("backup", "delete of a backup failed: docker could not be started")]
    _no_leak(PASSWORD, "Errno", RUN)


def test_a_refused_backup_delete_is_not_logged(api):
    assert api.client.delete(f"/api/backup/{RUN}").status_code == 404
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
    dk.exec.on(lambda a: "up" in a, rc=1,
               lines=[f"Error response from daemon: {dk.tmp} {PASSWORD}"])
    dk.host.add("grafana", "running")
    assert _restart(dk, "grafana").status_code == 502
    assert _events() == [("service", "recreating grafana failed (exit 1)")]
    _no_leak(PASSWORD, "daemon", str(dk.tmp), dk.tmp.as_posix())


def test_a_restart_that_timed_out_may_still_complete(dk):
    dk.exec.on(lambda a: "up" in a, rc=124,
               lines=[f"timed out after 180s; {dk.tmp} {PASSWORD}"])
    dk.host.add("grafana", "running")
    assert _restart(dk, "grafana").status_code == 502
    assert _events() == [("service", "recreating grafana timed out and may still complete")]
    _no_leak(PASSWORD, "180s", "failed", str(dk.tmp), dk.tmp.as_posix())


def test_a_restart_that_leaves_the_service_down_is_logged(dk):
    container = dk.host.add("grafana", "running")
    dk.exec.on(lambda a: "up" in a, rc=0, lines=[f"Container grafana Started {dk.tmp} {PASSWORD}"],
               effect=lambda a: setattr(container, "status", "exited"))
    assert _restart(dk, "grafana").status_code == 502
    assert _events() == [("service", "grafana was recreated but is exited")]
    _no_leak(PASSWORD, "Started", str(dk.tmp), dk.tmp.as_posix())


def test_a_refused_restart_is_not_logged(dk):
    assert _restart(dk, "grafana").status_code == 409      # no container on this host
    assert _restart(dk, "no-such-service").status_code == 404
    assert _events() == []
