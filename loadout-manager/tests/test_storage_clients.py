"""
#285: the Storage page's database clients.

* psycopg2 is a runtime requirement: without it the image reported no Postgres
  databases and /storage/detail?type=postgres was always 503.
* The MinIO client follows the current credential: it used to be built once at
  import, so after rotating MINIO_ROOT_PASSWORD every call failed (and the
  failure was swallowed: buckets showed empty) until a restart.
* /storage/detail?type=qdrant validates the collection name before it goes into
  Qdrant's URL path, like api/vectors.py does.
"""

import socket
import threading
from pathlib import Path

import pytest

LM_DIR = Path(__file__).resolve().parents[1]


def test_psycopg2_is_a_runtime_requirement():
    reqs = (LM_DIR / "requirements.txt").read_text().lower().splitlines()
    assert any(line.split(">")[0].split("=")[0].strip() in ("psycopg2", "psycopg2-binary")
               for line in reqs if not line.startswith("#"))


class FakeMinio:
    made = []

    def __init__(self, endpoint, access_key, secret_key, secure, http_client):
        self.secret_key = secret_key
        FakeMinio.made.append(self)


@pytest.fixture
def storage(api, monkeypatch):
    from api import storage
    FakeMinio.made = []
    monkeypatch.setattr(storage, "Minio", FakeMinio)
    storage._minio_cache.clear()
    return storage


def test_minio_client_follows_a_rotated_password(storage, monkeypatch):
    monkeypatch.setenv("MINIO_SECRET_KEY", "old-password")
    first = storage._minio()
    assert first.secret_key == "old-password"
    assert storage._minio() is first            # reused while unchanged

    monkeypatch.setenv("MINIO_SECRET_KEY", "new-password")
    second = storage._minio()
    assert second is not first
    assert second.secret_key == "new-password"
    assert len(FakeMinio.made) == 2


def test_minio_missing_library_means_no_client(storage, monkeypatch):
    monkeypatch.setattr(storage, "Minio", None)
    assert storage._minio() is None


@pytest.mark.parametrize("name", ["../points", "a/b", "x?y=1", "..", "a b", "%2e%2e"])
def test_qdrant_detail_refuses_names_that_are_not_collection_names(api, name):
    r = api.client.get("/api/storage/detail", params={"type": "qdrant", "name": name})
    assert r.status_code == 400
    assert "collection name" in r.json()["detail"]["message"]


def test_a_hanging_minio_is_given_up_after_one_short_try(api, monkeypatch):
    """The real client against a server that accepts and never answers: one
    connection, the module's timeout, and the usual "MinIO unavailable"."""
    from api import storage
    if storage.Minio is None:
        pytest.skip("minio is not installed")
    server = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(storage, "MINIO_ENDPOINT", "127.0.0.1:%d" % server.getsockname()[1])
    monkeypatch.setenv("MINIO_SECRET_KEY", "not-a-real-one")
    monkeypatch.setattr(storage, "_MINIO_TIMEOUT", 0.2, raising=False)
    storage._minio_cache.clear()
    outcome = []

    def ask():
        try:
            storage._list_buckets(storage._minio())
        except Exception as e:
            outcome.append(e)

    worker = threading.Thread(target=ask, daemon=True)
    try:
        worker.start()
        worker.join(10)         # without a timeout of ours: five minutes a try
        assert not worker.is_alive(), "still waiting for MinIO"
        assert [str(e) for e in outcome] == ["MinIO unavailable"]
        server.settimeout(0.5)
        server.accept()[0].close()      # the one try
        with pytest.raises(TimeoutError):
            server.accept()             # and no retry
    finally:
        server.close()
        storage._minio_cache.clear()
