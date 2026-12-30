"""api/storage.py no longer turns a failure into "nothing there".

A backend of GET /storage/summary that cannot be read leaves its list empty and
is named in ``errors`` (fixed text; the cause goes to the log). One item that
cannot be read (a bucket, a Qdrant collection, a directory's size) is a row with
an ``error`` field. A missing directory or no MinIO client are explicit states,
not errors hidden as zeros. A successful answer has the same shape as before.
"""

import datetime as dt
import logging
import os
from types import SimpleNamespace

import httpx
import pytest

SECRET = "internal-host-9f3a:9000"
_REAL_ASYNC_CLIENT = httpx.AsyncClient     # before any test patches it


def _boom(*_a, **_kw):
    raise RuntimeError(f"unexpected failure at {SECRET}")


def _down(*_a, **_kw):
    raise ConnectionRefusedError(f"refused at {SECRET}")


class Bucket(SimpleNamespace):
    pass


def _bucket(name):
    return Bucket(name=name, creation_date=dt.datetime(2026, 1, 1))


class FakeMinio:
    """Two buckets: ``good`` lists, ``bad`` raises."""

    def __init__(self, list_buckets=None):
        if list_buckets:
            self.list_buckets = list_buckets

    def list_buckets(self):
        return [_bucket("good"), _bucket("bad")]

    def list_objects(self, name, recursive=False):
        if name == "bad":
            raise RuntimeError(f"AccessDenied at {SECRET}")
        return [SimpleNamespace(size=10, object_name="a"), SimpleNamespace(size=5, object_name="b")]


def _qdrant(handler):
    return lambda *a, **k: _REAL_ASYNC_CLIENT(*a, transport=httpx.MockTransport(handler), **k)


def _qdrant_ok(request):
    if request.url.path == "/collections":
        return httpx.Response(200, json={"result": {"collections": [{"name": "docs"}]}})
    return httpx.Response(200, json={"result": {"points_count": 7, "config": {"params": {}}}})


@pytest.fixture
def storage(api, monkeypatch, tmp_path):
    """Everything answering: MinIO with one bad bucket, Qdrant, no Postgres
    (psycopg2 present, connect works), a data directory."""
    from api import storage

    root = tmp_path / "srv-data"
    (root / "models").mkdir(parents=True)
    (root / "models" / "m.bin").write_bytes(b"x" * 100)
    monkeypatch.setattr(storage, "DATA_DIR", root)
    monkeypatch.setattr(storage, "_minio", lambda: FakeMinio())
    monkeypatch.setattr(storage.httpx, "AsyncClient", _qdrant(_qdrant_ok))

    class Cur:
        def execute(self, *_a):
            pass

        def fetchall(self):
            return [("app", 2048)]

        def close(self):
            pass

    conn = SimpleNamespace(cursor=lambda: Cur(), close=lambda: None)
    monkeypatch.setattr(storage, "_have_psycopg2", True)
    monkeypatch.setattr(storage, "psycopg2", SimpleNamespace(connect=lambda **_k: conn),
                        raising=False)
    monkeypatch.setattr(storage, "_get_partitions", lambda errors=None: [])
    return storage


def _summary(api):
    r = api.client.get("/api/storage/summary")
    assert r.status_code == 200, r.text
    return r.json()


# ── summary: the success shape ───────────────────────────────────────────────

def test_summary_without_failures_has_no_errors_key(api, storage, monkeypatch):
    monkeypatch.setattr(storage, "_minio", lambda: SimpleNamespace(
        list_buckets=lambda: [_bucket("good")], list_objects=FakeMinio().list_objects))
    body = _summary(api)
    assert set(body) == {"partitions", "collections"}
    assert body["collections"]["minio"][0]["size_bytes"] == 15
    assert "error" not in body["collections"]["minio"][0]
    assert body["collections"]["qdrant"][0]["points_count"] == 7
    assert body["collections"]["postgres"][0]["name"] == "app"
    models = next(r for r in body["collections"]["filesystem"] if r["name"] == "models")
    assert models["size_bytes"] == 100 and "error" not in models


# ── per-item errors ──────────────────────────────────────────────────────────

def test_one_unlistable_bucket_is_a_row_with_an_error(api, storage, caplog):
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        body = _summary(api)
    rows = {r["name"]: r for r in body["collections"]["minio"]}
    assert "error" not in rows["good"] and rows["good"]["object_count"] == 2
    assert rows["bad"]["error"] == "Cannot list the bucket's objects"
    assert "minio" not in body.get("errors", {})
    assert SECRET not in str(body) and SECRET in caplog.text


def test_one_unreadable_qdrant_collection_is_a_row_with_an_error(api, storage, monkeypatch,
                                                                  caplog):
    def handler(request):
        if request.url.path == "/collections":
            return httpx.Response(200, json={"result": {"collections": [{"name": "docs"}]}})
        return httpx.Response(500, json={"status": {"error": SECRET}})
    monkeypatch.setattr(storage.httpx, "AsyncClient", _qdrant(handler))
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        body = _summary(api)
    [row] = body["collections"]["qdrant"]
    assert row["name"] == "docs"
    assert row["error"] == "Cannot read the collection's info"
    assert "qdrant" not in body.get("errors", {})
    assert "docs" in caplog.text


@pytest.mark.skipif(os.name == "nt", reason="chmod 000 does not deny reading on Windows")
def test_unreadable_subdirectory_gives_a_partial_size_with_an_error(api, storage, caplog):
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root reads everything")
    locked = storage.DATA_DIR / "models" / "locked"
    locked.mkdir()
    (locked / "f").write_bytes(b"y" * 50)
    locked.chmod(0)
    try:
        with caplog.at_level(logging.WARNING, logger="api.storage"):
            body = _summary(api)
        models = next(r for r in body["collections"]["filesystem"] if r["name"] == "models")
        assert models["size_bytes"] == 100
        assert models["error"] == "Cannot read the whole directory; the size is incomplete"
        assert "incomplete" in caplog.text
    finally:
        locked.chmod(0o755)


def test_dir_size_reports_failures_and_ignores_vanished_files(storage, monkeypatch, tmp_path):
    d = tmp_path / "d"
    (d / "sub").mkdir(parents=True)
    (d / "a").write_bytes(b"a" * 3)
    (d / "sub" / "b").write_bytes(b"b" * 4)
    assert storage._dir_size(d) == (7, None)

    real_stat = os.stat

    def flaky(path, *a, **k):
        if str(path).endswith("a"):
            raise FileNotFoundError(path)        # removed during the walk: not an error
        if str(path).endswith("b"):
            raise PermissionError(path)
        return real_stat(path, *a, **k)
    monkeypatch.setattr(storage.os, "stat", flaky)
    assert storage._dir_size(d) == (0, storage._DIR_SIZE_ERROR)


def test_missing_data_directory_is_empty_not_an_error(api, storage):
    body = _summary(api)
    rows = {r["name"]: r for r in body["collections"]["filesystem"]}
    assert rows["datasets"]["size_bytes"] == 0 and "error" not in rows["datasets"]
    assert "filesystem" not in body.get("errors", {})


# ── per-source errors ────────────────────────────────────────────────────────

def test_no_minio_client_is_named_not_an_empty_list(api, storage, monkeypatch):
    monkeypatch.setattr(storage, "_minio", lambda: None)
    body = _summary(api)
    assert body["collections"]["minio"] == []
    assert body["errors"] == {"minio": "MinIO unavailable"}


@pytest.mark.parametrize("fails, message", [
    (_down, "MinIO unavailable"),
    (_boom, "MinIO request failed"),
])
def test_minio_bucket_list_failure_is_named(api, storage, monkeypatch, caplog, fails, message):
    monkeypatch.setattr(storage, "_minio", lambda: FakeMinio(list_buckets=fails))
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        body = _summary(api)
    assert body["collections"]["minio"] == []
    assert body["errors"]["minio"] == message
    assert SECRET not in str(body) and SECRET in caplog.text


def test_qdrant_error_status_is_named(api, storage, monkeypatch):
    monkeypatch.setattr(storage.httpx, "AsyncClient",
                        _qdrant(lambda request: httpx.Response(503, text="starting")))
    body = _summary(api)
    assert body["collections"]["qdrant"] == []
    assert body["errors"]["qdrant"] == "Qdrant unavailable"


def test_qdrant_bad_answer_is_named(api, storage, monkeypatch):
    monkeypatch.setattr(storage.httpx, "AsyncClient",
                        _qdrant(lambda request: httpx.Response(200, text="not json")))
    body = _summary(api)
    assert body["errors"]["qdrant"] == "Qdrant returned an invalid response"


@pytest.mark.parametrize("connect, message", [
    (_down, "Postgres unavailable"),
    (_boom, "Postgres request failed"),
])
def test_postgres_failure_is_named(api, storage, monkeypatch, caplog, connect, message):
    monkeypatch.setattr(storage, "psycopg2", SimpleNamespace(connect=connect), raising=False)
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        body = _summary(api)
    assert body["collections"]["postgres"] == []
    assert body["errors"]["postgres"] == message
    assert SECRET not in str(body) and SECRET in caplog.text


@pytest.mark.parametrize("url", [
    "/api/storage/summary",
    "/api/storage/detail?type=postgres&name=app",
])
@pytest.mark.parametrize("failing", ["cursor", "execute", "fetchall", None])
def test_postgres_connection_is_closed(api, storage, monkeypatch, url, failing):
    closed = []

    def step(name, result=None):
        def run(*_a):
            if name == failing:
                _boom()
            return result
        return run

    cur = SimpleNamespace(execute=step("execute"), fetchall=step("fetchall", []),
                          close=lambda: None)
    conn = SimpleNamespace(cursor=step("cursor", cur), close=lambda: closed.append(True))
    monkeypatch.setattr(storage, "psycopg2", SimpleNamespace(connect=lambda **_k: conn),
                        raising=False)
    api.client.get(url)
    assert closed == [True]


def test_no_psycopg2_is_named(api, storage, monkeypatch):
    monkeypatch.setattr(storage, "_have_psycopg2", False)
    assert _summary(api)["errors"]["postgres"] == "psycopg2 not installed"


def test_a_collector_bug_is_named_and_logged(api, storage, monkeypatch, caplog):
    monkeypatch.setattr(storage, "_get_filesystem_collections", _boom)
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        body = _summary(api)
    assert body["collections"]["filesystem"] == []
    assert body["errors"]["filesystem"] == "Cannot read this source; see the loadout-manager log"
    assert SECRET not in str(body) and SECRET in caplog.text


# ── partitions ───────────────────────────────────────────────────────────────

def test_unreadable_mount_is_left_out_and_counted(api, monkeypatch, tmp_path, caplog):
    from api import storage
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    Part = SimpleNamespace

    def usage(mp):
        if mp == str(bad):
            raise OSError(f"stale handle at {SECRET}")
        return SimpleNamespace(total=100, used=40, free=60, percent=40.0)
    fake = SimpleNamespace(
        disk_partitions=lambda all=False: [Part(device="/dev/a", mountpoint=str(good), fstype="ext4"),
                                           Part(device="/dev/b", mountpoint=str(bad), fstype="nfs4")],
        disk_usage=usage)
    monkeypatch.setattr(storage, "psutil", fake, raising=False)
    monkeypatch.setattr(storage, "_have_psutil", True)
    errors = {}
    with caplog.at_level(logging.WARNING, logger="api.storage"):
        parts = storage._get_partitions(errors)
    assert [p["device"] for p in parts] == ["/dev/a"]
    assert errors == {"partitions": "Cannot read the usage of 1 mount(s); see the loadout-manager log"}
    assert SECRET in caplog.text
    assert storage._get_partitions() == parts          # without errors: as before


def test_no_psutil_and_no_data_dir_is_named(api, monkeypatch, tmp_path):
    from api import storage
    monkeypatch.setattr(storage, "_have_psutil", False)
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "missing")
    errors = {}
    assert storage._get_partitions(errors) == []
    assert errors == {"partitions": "Cannot read the data directory's disk usage"}


# ── detail and bucket list ───────────────────────────────────────────────────

def test_filesystem_detail_marks_an_unreadable_subdirectory(api, storage, monkeypatch):
    (storage.DATA_DIR / "models" / "sub").mkdir()
    monkeypatch.setattr(storage, "_dir_size", lambda p: (0, storage._DIR_SIZE_ERROR))
    r = api.client.get("/api/storage/detail", params={"type": "filesystem", "name": "models"})
    assert r.status_code == 200, r.text
    items = {i["name"]: i for i in r.json()["items"]}
    assert items["sub"]["error"] == storage._DIR_SIZE_ERROR
    assert "error" not in items["m.bin"]


def test_bucket_list_marks_an_unlistable_bucket(api, storage):
    r = api.client.get("/api/storage/buckets")
    assert r.status_code == 200, r.text
    rows = {b["name"]: b for b in r.json()["buckets"]}
    assert rows["good"]["size"] == 15 and "error" not in rows["good"]
    assert rows["bad"]["error"] == "Cannot list the bucket's objects"


def test_qdrant_detail_unknown_collection_is_404(api, storage, monkeypatch):
    monkeypatch.setattr(storage.httpx, "AsyncClient", _qdrant(
        lambda request: httpx.Response(404, json={"status": {"error": "Not found"}})))
    r = api.client.get("/api/storage/detail", params={"type": "qdrant", "name": "nope"})
    assert r.status_code == 404
    assert r.json()["detail"]["message"] == "Collection not found: nope"


def test_qdrant_detail_bad_answer_is_502(api, storage, monkeypatch):
    monkeypatch.setattr(storage.httpx, "AsyncClient", _qdrant(
        lambda request: httpx.Response(200, text="not json")))
    r = api.client.get("/api/storage/detail", params={"type": "qdrant", "name": "docs"})
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == "Qdrant returned an invalid response"


def test_minio_detail_missing_bucket_is_404(api, storage, monkeypatch):
    class NoSuchBucket(Exception):
        code = "NoSuchBucket"
    monkeypatch.setattr(storage, "S3Error", NoSuchBucket)

    def list_objects(*_a, **_k):
        raise NoSuchBucket("The specified bucket does not exist")
    monkeypatch.setattr(storage, "_minio", lambda: SimpleNamespace(list_objects=list_objects))
    r = api.client.get("/api/storage/detail", params={"type": "minio", "name": "gone"})
    assert r.status_code == 404
    assert r.json()["detail"]["message"] == "Bucket not found: gone"
