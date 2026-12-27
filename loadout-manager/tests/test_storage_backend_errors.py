"""api/storage.py when MinIO, Postgres or Qdrant are missing or failing: the
status the UI gets, and that neither credentials nor internal addresses are in
the response."""

import logging
from types import SimpleNamespace

import pytest

SECRET = "pg-pass-4be1 at internal-db-9f3a:5432"


def _boom(*_a, **_kw):
    raise OSError(SECRET)


class _DownMinio:
    list_buckets = list_objects = staticmethod(_boom)


@pytest.fixture
def storage(api, monkeypatch, tmp_path):
    from api import storage

    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "srv-data")
    monkeypatch.setattr(storage, "_minio", lambda: _DownMinio())
    monkeypatch.setattr(storage, "_have_psycopg2", True)
    monkeypatch.setattr(storage, "psycopg2", SimpleNamespace(connect=_boom), raising=False)
    monkeypatch.setattr(storage.httpx, "AsyncClient", _boom)
    return storage


def _detail(api, type_, name="x"):
    return api.client.get("/api/storage/detail", params={"type": type_, "name": name})


# The fixture's backends raise OSError: unreachable, so 503. Other errors are
# 500 (test_5xx_detail_leaks.py).
@pytest.mark.parametrize("type_, status, message", [
    ("minio", 503, "MinIO unavailable"),
    ("postgres", 503, "Postgres unavailable"),
    ("qdrant", 503, "Qdrant unavailable"),
])
def test_backend_failure_is_a_fixed_message_and_logged(api, storage, caplog, type_, status, message):
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        r = _detail(api, type_)
    assert r.status_code == status, r.text
    assert r.json() == {"detail": {"message": message}}
    assert SECRET in caplog.text


@pytest.mark.parametrize("type_, patch, message", [
    ("minio", {"_minio": lambda: None}, "MinIO unavailable"),
    ("postgres", {"_have_psycopg2": False}, "psycopg2 not installed"),
])
def test_missing_client_is_503(api, storage, monkeypatch, type_, patch, message):
    for name, value in patch.items():
        monkeypatch.setattr(storage, name, value)
    r = _detail(api, type_)
    assert r.status_code == 503
    assert r.json()["detail"]["message"] == message


def test_unknown_detail_type_is_400(api, storage):
    r = _detail(api, "redis")
    assert r.status_code == 400
    assert r.json()["detail"]["message"] == "Unknown type: redis"


def test_bucket_list_with_minio_unreachable_is_a_fixed_503(api, storage):
    r = api.client.get("/api/storage/buckets")
    assert r.status_code == 503 and SECRET not in r.text
    assert r.json()["detail"]["message"] == "MinIO unavailable"


def test_bucket_list_without_minio_is_503_not_empty(api, storage, monkeypatch):
    monkeypatch.setattr(storage, "_minio", lambda: None)
    r = api.client.get("/api/storage/buckets")
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": "MinIO unavailable"}}


def test_summary_still_answers_with_every_backend_down(api, storage, caplog):
    with caplog.at_level(logging.WARNING, logger="api.storage"):
        r = api.client.get("/api/storage/summary")
    assert r.status_code == 200, r.text
    body = r.json()
    found = body["collections"]
    assert found["minio"] == found["qdrant"] == found["postgres"] == []
    # ...and says they could not be asked, instead of "none found"
    assert {k: body["errors"].get(k) for k in ("minio", "qdrant", "postgres")} == {
        "minio": "MinIO unavailable", "qdrant": "Qdrant unavailable",
        "postgres": "Postgres unavailable"}
    assert "filesystem" not in body["errors"]
    assert SECRET not in r.text
    assert SECRET in caplog.text


# What the client libraries really raise for a server that is not there: neither
# is an OSError.

def _raising(error):
    def call(*_a, **_kw):
        raise error
    return call


def test_an_unreachable_minio_server_is_503_on_every_route(api, storage, monkeypatch):
    import urllib3

    refused = _raising(urllib3.exceptions.MaxRetryError(None, "/", SECRET))
    monkeypatch.setattr(storage, "_minio", lambda: SimpleNamespace(
        list_buckets=refused, list_objects=refused))
    for r in (api.client.get("/api/storage/buckets"), _detail(api, "minio")):
        assert r.status_code == 503, r.text
        assert r.json() == {"detail": {"message": "MinIO unavailable"}}
    summary = api.client.get("/api/storage/summary").json()
    assert summary["errors"]["minio"] == "MinIO unavailable"


def test_a_postgres_that_refuses_connections_is_503(api, storage, monkeypatch):
    psycopg2 = pytest.importorskip("psycopg2")
    monkeypatch.setattr(storage, "psycopg2", SimpleNamespace(
        connect=_raising(psycopg2.OperationalError(SECRET))))
    r = _detail(api, "postgres")
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": {"message": "Postgres unavailable"}}
    summary = api.client.get("/api/storage/summary").json()
    assert summary["errors"]["postgres"] == "Postgres unavailable"
