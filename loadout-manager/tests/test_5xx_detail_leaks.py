"""
5xx responses carry a fixed detail, never the raw exception (issue #303).

The exceptions from httpx / minio / psycopg2 name the internal URL or host
(``http://qdrant:6333/...``); the real error goes to the log instead.
"""

import logging
import types

import httpx

SECRET = "internal-host-9f3a:6333"


def _boom(*args, **kwargs):
    raise RuntimeError(f"cannot reach http://{SECRET}/collections/x")


def test_storage_detail_qdrant_503_is_fixed_and_logged(api, monkeypatch, caplog):
    from api import storage

    def handler(request):
        raise httpx.ConnectError(f"refused at http://{SECRET}")
    real = httpx.AsyncClient
    monkeypatch.setattr(storage.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    with caplog.at_level(logging.ERROR, logger="api.storage"):
        r = api.client.get("/api/storage/detail", params={"type": "qdrant", "name": "docs"})
    assert r.status_code == 503 and r.json()["detail"]["message"] == "Qdrant unavailable"
    assert SECRET not in r.text
    assert SECRET in caplog.text


def test_storage_detail_minio_500_is_fixed(api, monkeypatch):
    from api import storage
    monkeypatch.setattr(storage, "_minio",
                        lambda: types.SimpleNamespace(list_objects=_boom))
    r = api.client.get("/api/storage/detail", params={"type": "minio", "name": "b"})
    assert r.status_code == 500 and r.json()["detail"]["message"] == "MinIO request failed"
    assert SECRET not in r.text


def test_storage_detail_postgres_500_is_fixed(api, monkeypatch):
    from api import storage
    monkeypatch.setattr(storage, "_have_psycopg2", True)
    monkeypatch.setattr(storage, "psycopg2", types.SimpleNamespace(connect=_boom), raising=False)
    r = api.client.get("/api/storage/detail", params={"type": "postgres", "name": "db"})
    assert r.status_code == 500 and r.json()["detail"]["message"] == "Postgres request failed"
    assert SECRET not in r.text


def test_storage_buckets_500_is_fixed(api, monkeypatch):
    from api import storage
    monkeypatch.setattr(storage, "_minio",
                        lambda: types.SimpleNamespace(list_buckets=_boom))
    r = api.client.get("/api/storage/buckets")
    assert r.status_code == 500 and r.json()["detail"]["message"] == "MinIO request failed"
    assert SECRET not in r.text


def test_vector_search_502_is_fixed_and_logged(api, monkeypatch, caplog):
    from api import vectors

    def handler(request):
        raise httpx.ConnectError(f"refused at http://{SECRET}")
    real = httpx.AsyncClient
    monkeypatch.setattr(vectors.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    with caplog.at_level(logging.ERROR, logger="api.vectors"):
        r = api.client.post("/api/vectors/search", params={"collection": "docs", "limit": 1},
                            json=[0.1, 0.2])
    # An upstream failure is a 502, not a 500 (#289).
    assert r.status_code == 502 and r.json()["detail"]["message"] == "Qdrant unreachable"
    assert SECRET not in r.text
    assert SECRET in caplog.text
