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
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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
    monkeypatch.setattr(storage, "_MINIO_CONNECT_TIMEOUT", 0.2, raising=False)
    # The list of buckets has a limit of its own: the long one would fail the join below.
    monkeypatch.setattr(storage, "_MINIO_FIRST_TIMEOUT", 0.2)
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


def test_the_read_limit_leaves_a_slow_listing_time(api, monkeypatch):
    """Connect as short as the module's others, read long enough for a cold disk."""
    from api import storage
    if storage.Minio is None:
        pytest.skip("minio is not installed")
    monkeypatch.setenv("MINIO_SECRET_KEY", "not-a-real-one")
    storage._minio_cache.clear()
    settings = storage._minio()._http.connection_pool_kw
    storage._minio_cache.clear()
    assert (settings["timeout"].connect_timeout, settings["timeout"].read_timeout) == (3.0, 30.0)
    assert settings["retries"].total is False


class _MinioLike(BaseHTTPRequestHandler):
    """Three buckets. An object listing waits for ``release``, at most ``delay`` s."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query, keep_blank_values=True)
        stamp = "2026-01-01T00:00:00.000Z"
        if url.path == "/":
            body = "<ListAllMyBucketsResult><Buckets>%s</Buckets></ListAllMyBucketsResult>" % "".join(
                f"<Bucket><Name>{n}</Name><CreationDate>{stamp}</CreationDate></Bucket>"
                for n in ("aaa", "bbb", "ccc"))
        elif "location" in query:
            body = "<LocationConstraint>us-east-1</LocationConstraint>"
        else:
            self.server.listed.append(url.path.strip("/"))
            self.server.release.wait(self.server.delay)
            body = (f"<ListBucketResult><Name>{url.path.strip('/')}</Name><IsTruncated>false</IsTruncated><Contents><Key>k</Key>"
                    f"<Size>5</Size><LastModified>{stamp}</LastModified></Contents></ListBucketResult>")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body.encode())
        except OSError:
            pass        # the client gave up


@pytest.fixture
def minio_like(api, monkeypatch):
    from api import storage
    if storage.Minio is None:
        pytest.skip("minio is not installed")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MinioLike)
    server.daemon_threads = True
    server.listed, server.release, server.delay = [], threading.Event(), 0.0
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    monkeypatch.setattr(storage, "MINIO_ENDPOINT", "127.0.0.1:%d" % server.server_address[1])
    monkeypatch.setenv("MINIO_SECRET_KEY", "not-a-real-one")
    storage._minio_cache.clear()
    try:
        yield storage, server
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
        storage._minio_cache.clear()


def test_a_listing_that_answers_late_but_in_time_is_counted(minio_like, monkeypatch):
    storage, server = minio_like
    server.delay = 0.4      # longer than the connect limit, shorter than the read limit
    monkeypatch.setattr(storage, "_MINIO_CONNECT_TIMEOUT", 0.2)
    monkeypatch.setattr(storage, "_MINIO_READ_TIMEOUT", 5.0)
    rows = storage._get_minio_collections([])
    assert [(r["name"], r["size_bytes"], r.get("error")) for r in rows] == [
        ("aaa", 5, None), ("bbb", 5, None), ("ccc", 5, None)]


def test_an_object_listing_does_not_have_the_short_limit(minio_like, monkeypatch):
    storage, server = minio_like
    server.delay = 0.6
    monkeypatch.setattr(storage, "_MINIO_FIRST_TIMEOUT", 0.3)
    monkeypatch.setattr(storage, "_MINIO_READ_TIMEOUT", 5.0)
    assert [r.get("error") for r in storage._get_minio_collections([])] == [None] * 3


def test_a_bucket_of_a_hanging_minio_is_given_up_soon(api, monkeypatch):
    """The detail page asks for the bucket's region first, not for the list of buckets."""
    from api import storage
    if storage.Minio is None:
        pytest.skip("minio is not installed")
    server = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(storage, "MINIO_ENDPOINT", "127.0.0.1:%d" % server.getsockname()[1])
    monkeypatch.setenv("MINIO_SECRET_KEY", "not-a-real-one")
    monkeypatch.setattr(storage, "_MINIO_FIRST_TIMEOUT", 0.2)
    storage._minio_cache.clear()
    started = time.monotonic()
    try:
        r = api.client.get("/api/storage/detail", params={"type": "minio", "name": "docs"})
        assert r.status_code == 503 and time.monotonic() - started < 10
    finally:
        server.close()
        storage._minio_cache.clear()


@pytest.mark.parametrize("route", ["summary", "buckets"])
def test_after_one_bucket_times_out_the_others_are_not_waited_for(api, minio_like, monkeypatch, route):
    storage, server = minio_like
    server.delay = 10.0     # never in time; the fixture releases the handler
    monkeypatch.setattr(storage, "_MINIO_READ_TIMEOUT", 0.3)
    if route == "summary":
        rows = storage._get_minio_collections([])
    else:
        rows = api.client.get("/api/storage/buckets").json()["buckets"]
    assert server.listed == ["aaa"]
    assert [(r["name"], r["error"]) for r in rows] == [
        ("aaa", "MinIO did not answer in time; the bucket's objects are not all listed"),
        ("bbb", "Not listed: MinIO had stopped answering"),
        ("ccc", "Not listed: MinIO had stopped answering")]
