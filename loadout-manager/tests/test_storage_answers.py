"""
What the storage routes answer when the backend is there: GET /storage/detail
for MinIO, Postgres, Qdrant and a directory, and the limits of /storage/preview.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest


@pytest.fixture
def storage(api, monkeypatch, tmp_path):
    from api import storage

    root = tmp_path / "disk" / "srv-data"
    (root / "datasets").mkdir(parents=True)
    monkeypatch.setattr(storage, "DATA_DIR", root)
    # The disk that holds the data, the root disk, and one with a longer path
    # that has nothing to do with it.
    mounts = ("/", str(root.parent), str(tmp_path / "another-disk-with-a-much-longer-name"))
    partitions = [{"device": f"/dev/sd{letter}", "mountpoint": mp, "fstype": "ext4",
                   "total_human": f"{letter} total", "used_human": f"{letter} used",
                   "free_human": f"{letter} free", "percent": 10.0}
                  for letter, mp in zip("abc", mounts)]
    monkeypatch.setattr(storage, "_get_partitions", lambda errors=None: partitions)
    monkeypatch.setattr(storage, "data_disk", dict(partitions[1]), raising=False)
    return storage


def _detail(api, type_, name):
    r = api.client.get("/api/storage/detail", params={"type": type_, "name": name})
    assert r.status_code == 200, r.text
    return r.json()


def test_bucket_detail_lists_the_largest_object_first(api, storage, monkeypatch):
    when = datetime(2026, 1, 2, tzinfo=timezone.utc)
    objects = [SimpleNamespace(object_name="small", size=10, last_modified=when),
               SimpleNamespace(object_name="big", size=2048, last_modified=None),
               SimpleNamespace(object_name="marker", size=None, last_modified=None)]
    monkeypatch.setattr(storage, "_minio", lambda: SimpleNamespace(
        list_objects=lambda name, recursive: iter(objects)))
    body = _detail(api, "minio", "models")
    assert [(i["name"], i["size_bytes"], i["size_human"]) for i in body["items"]] == [
        ("big", 2048, "2.0 KiB"), ("small", 10, "10.0 B"), ("marker", 0, "0.0 B")]
    assert body["meta"] == {"object_count": 3}
    assert body["hardware"] == storage.data_disk


def test_database_detail_lists_its_tables(api, storage, monkeypatch):
    cursor = SimpleNamespace(execute=lambda sql: None, close=lambda: None,
                             fetchall=lambda: [("events", 4096), ("empty", None)])
    monkeypatch.setattr(storage, "_have_psycopg2", True)
    monkeypatch.setattr(storage, "psycopg2", SimpleNamespace(connect=lambda **_kw: SimpleNamespace(
        cursor=lambda: cursor, close=lambda: None)), raising=False)
    body = _detail(api, "postgres", "langfuse")
    assert body["items"] == [{"name": "events", "size_human": "4.0 KiB", "size_bytes": 4096},
                             {"name": "empty", "size_human": "0.0 B", "size_bytes": 0}]
    assert body["meta"] == {"table_count": 2}
    assert body["hardware"] == storage.data_disk


def _qdrant(monkeypatch, storage, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(storage.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def test_collection_detail_passes_on_what_qdrant_says(api, storage, monkeypatch):
    info = {"status": "green", "points_count": 7, "segments_count": 2,
            "config": {"params": {"vectors": {"size": 1024}, "distance": "Cosine",
                                  "on_disk_payload": True}}}
    _qdrant(monkeypatch, storage, lambda request: httpx.Response(200, json={"result": info}))
    body = _detail(api, "qdrant", "docs")
    assert body["meta"] == {"status": "green", "points_count": 7, "segments_count": 2,
                            "vectors_config": {"size": 1024}, "distance": "Cosine",
                            "on_disk_payload": True}
    assert body["hardware"] == storage.data_disk


def test_a_failing_qdrant_is_not_shown_as_an_empty_collection(api, storage, monkeypatch):
    _qdrant(monkeypatch, storage, lambda request: httpx.Response(500, json={"status": "error"}))
    r = api.client.get("/api/storage/detail", params={"type": "qdrant", "name": "docs"})
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": "Qdrant unavailable"}}


def test_directory_detail_lists_the_largest_entry_first(api, storage):
    datasets = storage.DATA_DIR / "datasets"
    (datasets / "a-small").write_text("x")
    (datasets / "z-large").write_text("x" * 50)
    (datasets / "folder").mkdir()
    (datasets / "folder" / "f").write_text("x" * 10)
    items = _detail(api, "filesystem", "datasets")["items"]
    assert [(i["name"], i["size_bytes"]) for i in items] == [
        ("z-large", 50), ("folder", 10), ("a-small", 1)]


# ── GET /storage/preview: its limits ─────────────────────────────────────────

def _preview(api, storage, text, **params):
    (storage.DATA_DIR / "datasets" / "f.txt").write_text(text)
    r = api.client.get("/api/storage/preview", params={"path": "datasets/f.txt", **params})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("asked, given", [(199, 199), (200, 200), (201, 200), (5000, 200)])
def test_preview_returns_at_most_200_lines(api, storage, asked, given):
    body = _preview(api, storage, "line\n" * 300, n=asked)
    assert len(body["lines"]) == given and body["total_lines"] == 300


def test_one_line_longer_than_the_preview_limit_is_marked_as_cut(api, storage):
    body = _preview(api, storage, "x" * (storage.PREVIEW_MAX_BYTES + 1), n=1)
    assert body["truncated"] is True and body["total_lines"] is None
    assert len(body["lines"][0]) == storage.PREVIEW_MAX_BYTES
