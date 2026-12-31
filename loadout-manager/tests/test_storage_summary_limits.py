"""GET /api/storage/summary against a backend that hangs, drips its answer, dies or is
slow: each has its own time limit, what was read is shown and the rest says it was not
read, and the reading stops when nobody waits for it any more.

The limits are patched short. A backend that would never end an answer gives up after
GIVE_UP seconds, so a lost limit fails a test instead of hanging it."""

import asyncio
import socket
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

GIVE_UP = 3.0
_REAL_ASYNC_CLIENT = httpx.AsyncClient      # before any test patches it


@pytest.fixture
def storage(api, monkeypatch, tmp_path):
    """Qdrant and Postgres with nothing in them, no MinIO, an empty data directory."""
    from api import storage

    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "srv-data")
    monkeypatch.setattr(storage, "_minio", lambda: None)
    monkeypatch.setattr(storage, "_get_partitions", lambda errors=None: [])
    monkeypatch.setattr(storage, "_have_psycopg2", False)
    _qdrant(monkeypatch, storage, _fake_qdrant(0))
    return storage


def _summary(api):
    started = time.monotonic()
    r = api.client.get("/api/storage/summary")
    assert r.status_code == 200, r.text
    return r.json(), time.monotonic() - started


def _qdrant(monkeypatch, storage, handler):
    monkeypatch.setattr(storage.httpx, "AsyncClient", lambda *a, **k: _REAL_ASYNC_CLIENT(
        *a, **{**k, "transport": httpx.MockTransport(handler)}))


def _fake_qdrant(count, detail=None, asked=None):
    """``count`` collections; ``detail(n)`` is awaited before collection n is described."""
    async def handler(request):
        if request.url.path == "/collections":
            return httpx.Response(200, json={"result": {"collections": [
                {"name": f"c{n:03d}"} for n in range(count)]}})
        n = int(request.url.path.rsplit("/c", 1)[1])
        if asked is not None:
            asked.append(n)
        if detail:
            await detail(n)
        return httpx.Response(200, json={"result": {"points_count": n}})
    return handler


async def _hang(_n):
    await asyncio.sleep(GIVE_UP)


def _rows(body, source="qdrant"):
    return [(r["name"], r["points_count"], r.get("error")) for r in body["collections"][source]]


# ── Qdrant ───────────────────────────────────────────────────────────────────

def test_a_few_collections_are_asked_at_once_and_stay_in_order(api, storage, monkeypatch):
    running, peak = set(), []

    async def detail(n):
        running.add(n)
        peak.append(len(running))
        await asyncio.sleep(0.02 if n % 3 == 0 else 0.001)      # they end out of order
        running.remove(n)

    _qdrant(monkeypatch, storage, _fake_qdrant(40, detail))
    body, _ = _summary(api)
    assert _rows(body) == [(f"c{n:03d}", n, None) for n in range(40)]
    assert max(peak) == storage._QDRANT_AT_ONCE == 8


def test_a_qdrant_that_stopped_answering_is_not_asked_again(api, storage, monkeypatch):
    asked = []
    _qdrant(monkeypatch, storage, _fake_qdrant(105, _hang, asked))
    monkeypatch.setattr(storage, "_QDRANT_REQUEST_TIMEOUT", 0.2)
    body, took = _summary(api)
    sent = len(asked)
    assert 16 <= sent <= 23 and took < 2
    assert _rows(body) == (
        [(f"c{n:03d}", None, "Cannot read the collection's info") for n in range(sent)]
        + [(f"c{n:03d}", None, "Not read: Qdrant had stopped answering") for n in range(sent, 105)])
    assert "qdrant" not in body.get("errors", {})


def test_one_slow_collection_does_not_stop_the_others(api, storage, monkeypatch):
    async def detail(n):
        await asyncio.sleep(GIVE_UP if n == 0 else 0.01)

    _qdrant(monkeypatch, storage, _fake_qdrant(100, detail))
    monkeypatch.setattr(storage, "_QDRANT_REQUEST_TIMEOUT", 0.05)    # the others go on for 0.14 s
    body, _ = _summary(api)
    assert _rows(body) == [("c000", None, "Cannot read the collection's info")] + [
        (f"c{n:03d}", n, None) for n in range(1, 100)]


def test_slow_first_collections_do_not_cost_the_others(api, storage, monkeypatch):
    """A whole first round without an answer is not yet a Qdrant that has stopped."""
    async def detail(n):
        await asyncio.sleep(GIVE_UP if n < 8 else 0.001)

    _qdrant(monkeypatch, storage, _fake_qdrant(100, detail))
    monkeypatch.setattr(storage, "_QDRANT_REQUEST_TIMEOUT", 0.2)
    body, _ = _summary(api)
    assert _rows(body) == (
        [(f"c{n:03d}", None, "Cannot read the collection's info") for n in range(8)]
        + [(f"c{n:03d}", n, None) for n in range(8, 100)])


def test_one_refused_connection_does_not_end_the_asking(api, storage, monkeypatch):
    async def detail(n):
        if n == 0:
            raise httpx.ConnectError("refused")

    _qdrant(monkeypatch, storage, _fake_qdrant(100, detail))
    body, _ = _summary(api)
    assert _rows(body) == [("c000", None, "Cannot read the collection's info")] + [
        (f"c{n:03d}", n, None) for n in range(1, 100)]


def test_unanswered_requests_between_answers_do_not_add_up(api, storage, monkeypatch):
    async def detail(n):
        if n % 3 == 0:      # 35 of them in all, never two in a row
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    _qdrant(monkeypatch, storage, _fake_qdrant(105, detail))
    body, _ = _summary(api)
    assert _rows(body) == [
        (f"c{n:03d}", None, "Cannot read the collection's info") if n % 3 == 0
        else (f"c{n:03d}", n, None) for n in range(105)]


def test_dropped_connections_in_a_row_end_the_asking(api, storage, monkeypatch):
    """No timeout and no refused connection: each request just gets nothing."""
    asked = []

    async def dropped(_n):
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    _qdrant(monkeypatch, storage, _fake_qdrant(105, dropped, asked))
    body, _ = _summary(api)
    assert 16 <= len(asked) <= 23
    assert [r[2] for r in _rows(body)].count("Not read: Qdrant had stopped answering") == 105 - len(asked)


def test_a_qdrant_that_dies_midway_keeps_what_was_read(api, storage, monkeypatch):
    asked = []

    async def dies(n):
        if n >= 20:
            raise httpx.ConnectError("refused")

    _qdrant(monkeypatch, storage, _fake_qdrant(105, dies, asked))
    body, _ = _summary(api)
    rows = _rows(body)
    assert rows[:20] == [(f"c{n:03d}", n, None) for n in range(20)]
    assert 20 + 16 <= len(asked) <= 20 + 23
    assert rows[-1] == ("c104", None, "Not read: Qdrant had stopped answering")


def test_qdrant_has_a_total_time_limit(api, storage, monkeypatch):
    """One that answers, only too slowly for all of its collections."""
    async def slow(_n):
        await asyncio.sleep(0.1)

    _qdrant(monkeypatch, storage, _fake_qdrant(200, slow))
    monkeypatch.setattr(storage, "_QDRANT_SUMMARY_TIMEOUT", 0.35)
    body, took = _summary(api)
    rows = _rows(body)
    read = [r for r in rows if r[2] is None]
    assert read == [(f"c{n:03d}", n, None) for n in range(len(read))] and 8 <= len(read) < 40
    assert {r[1:] for r in rows[len(read):]} == {(None, "Not read: the time limit for Qdrant was reached")}
    assert took < 2


def test_a_qdrant_list_that_never_ends_is_given_up(api, storage, monkeypatch):
    async def handler(_request):
        await asyncio.sleep(GIVE_UP)
        return httpx.Response(200, json={"result": {"collections": []}})

    _qdrant(monkeypatch, storage, handler)
    monkeypatch.setattr(storage, "_QDRANT_REQUEST_TIMEOUT", 0.2)
    body, took = _summary(api)
    assert body["errors"] == {"qdrant": "Qdrant unavailable",
                              "minio": "MinIO unavailable", "postgres": "psycopg2 not installed"}
    assert took < 2


# ── MinIO: a real server, so that the client's own limits are in play ────────

STAMP = "2026-01-01T00:00:00.000Z"
BUCKETS = ("<ListAllMyBucketsResult><Buckets>%s</Buckets></ListAllMyBucketsResult>" % "".join(
    f"<Bucket><Name>{n}</Name><CreationDate>{STAMP}</CreationDate></Bucket>"
    for n in ("aaa", "bbb", "ccc")))


class DripMinio:
    """Three buckets. The answer to an object listing comes a byte at a time."""

    def __init__(self):
        self.listed, self.stop = [], threading.Event()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.endpoint = "127.0.0.1:%d" % self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn = self.server.accept()[0]
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        with conn:
            try:
                while request := conn.recv(65536):
                    path = request.split(b" ")[1].decode()
                    drip = False
                    if path == "/":
                        body = BUCKETS
                    elif "location" in path:
                        body = "<LocationConstraint>us-east-1</LocationConstraint>"
                    else:
                        self.listed.append(path.split("?")[0].strip("/"))
                        drip = True
                        body = "<ListBucketResult><IsTruncated>false</IsTruncated></ListBucketResult>"
                    answer = (f"HTTP/1.1 200 OK\r\nContent-Type: application/xml\r\n"
                              f"Content-Length: {len(body)}\r\n\r\n{body}").encode()
                    if not drip:
                        conn.sendall(answer)
                        continue
                    end = time.monotonic() + GIVE_UP
                    for i in range(len(answer)):
                        if self.stop.wait(0.05) or time.monotonic() > end:
                            return
                        conn.sendall(answer[i:i + 1])
            except OSError:
                pass        # the client gave up


@pytest.fixture
def drip(storage, monkeypatch):
    if storage.Minio is None:
        pytest.skip("minio is not installed")
    server = DripMinio()
    client = storage.Minio(server.endpoint, access_key="a", secret_key="not-a-real-one",
                           secure=False, http_client=storage._minio_http())
    monkeypatch.setattr(storage, "_minio", lambda: client)
    yield server
    server.stop.set()
    server.server.close()


def _buckets(body):
    return [(r["name"], r["object_count"], r["size_bytes"], r["size_human"], r.get("error"))
            for r in body["collections"]["minio"]]


def test_a_minio_answer_that_drips_in_is_cut(api, storage, drip, monkeypatch):
    monkeypatch.setattr(storage, "_MINIO_PAGE_TIMEOUT", 0.4)
    body, took = _summary(api)
    assert _buckets(body) == [
        ("aaa", None, None, "—", "MinIO did not answer in time; the bucket's objects are not all listed"),
        ("bbb", None, None, "—", "Not listed: MinIO had stopped answering"),
        ("ccc", None, None, "—", "Not listed: MinIO had stopped answering")]
    assert drip.listed == ["aaa"] and took < 2


def test_a_dripping_answer_does_not_outlast_the_summarys_limit(api, storage, drip, monkeypatch):
    monkeypatch.setattr(storage, "_MINIO_SUMMARY_TIMEOUT", 0.4)     # the page's limit is 40 s
    body, took = _summary(api)
    assert [r[4] for r in _buckets(body)] == [
        "The time limit for MinIO was reached; the bucket's objects are not all listed",
        "Not listed: the time limit for MinIO was reached",
        "Not listed: the time limit for MinIO was reached"]
    assert drip.listed == ["aaa"] and took < 2


# ── MinIO: a listing with no end ─────────────────────────────────────────────

class Endless:
    """Bucket ``big`` has objects for GIVE_UP seconds; ``next`` comes after it."""

    def __init__(self):
        self.yielded = 0

    def list_buckets(self):
        return [SimpleNamespace(name=n, creation_date=None) for n in ("big", "next")]

    def list_objects(self, name, recursive):
        end = time.monotonic() + GIVE_UP
        while time.monotonic() < end:
            time.sleep(0.01)
            self.yielded += 1
            yield SimpleNamespace(size=2, object_name=str(self.yielded))


def test_a_listing_that_takes_too_long_shows_what_it_counted(api, storage, monkeypatch):
    endless = Endless()
    monkeypatch.setattr(storage, "_minio", lambda: endless)
    monkeypatch.setattr(storage, "_MINIO_SUMMARY_TIMEOUT", 0.3)
    body, took = _summary(api)
    (big, after) = _buckets(body)
    assert 5 <= big[1] == endless.yielded and big[2] == 2 * big[1]
    assert big[4] == "The time limit for MinIO was reached; the bucket's objects are not all listed"
    assert after[1:3] == (None, None)
    assert after[4] == "Not listed: the time limit for MinIO was reached"
    assert took < 2


def test_a_listing_that_fails_partway_says_its_numbers_are_partial(api, storage, monkeypatch):
    def list_objects(name, recursive):
        if name == "partly":
            yield SimpleNamespace(size=2, object_name="a")
        raise RuntimeError("connection lost")

    monkeypatch.setattr(storage, "_minio", lambda: SimpleNamespace(
        list_buckets=lambda: [SimpleNamespace(name=n, creation_date=None)
                              for n in ("partly", "none")],
        list_objects=list_objects))
    body, _ = _summary(api)
    assert [(r[1], r[2], r[4]) for r in _buckets(body)] == [
        (1, 2, "Cannot list all of the bucket's objects; the counts are incomplete"),
        (None, None, "Cannot list the bucket's objects")]


def test_a_minio_read_no_limit_ends_is_left_behind(api, storage, monkeypatch):
    release = threading.Event()

    def stuck():
        release.wait(GIVE_UP)
        return []

    monkeypatch.setattr(storage, "_minio", lambda: SimpleNamespace(list_buckets=stuck))
    monkeypatch.setattr(storage, "_MINIO_SUMMARY_TIMEOUT", 0.2)
    monkeypatch.setattr(storage, "_SUMMARY_GRACE", 0.1)
    try:
        body, took = _summary(api)
    finally:
        release.set()
    assert body["errors"]["minio"] == "MinIO did not answer in time"
    assert body["collections"]["minio"] == []
    assert body["collections"]["filesystem"] and took < 2


# ── Postgres ─────────────────────────────────────────────────────────────────

def test_a_query_that_is_never_answered_is_given_up(api, storage, monkeypatch):
    ours, server = socket.socketpair()
    ours.settimeout(GIVE_UP)

    def execute(_sql):
        if not ours.recv(1):        # libpq's words for it
            raise OSError("server closed the connection unexpectedly")

    conn = SimpleNamespace(fileno=ours.fileno, close=lambda: None,
                           cursor=lambda: SimpleNamespace(execute=execute))
    monkeypatch.setattr(storage, "_have_psycopg2", True)
    monkeypatch.setattr(storage, "psycopg2", SimpleNamespace(connect=lambda **_k: conn),
                        raising=False)
    monkeypatch.setattr(storage, "_POSTGRES_SUMMARY_TIMEOUT", 0.3)
    with ours, server:
        body, took = _summary(api)
    assert body["errors"]["postgres"] == "Postgres did not answer in time"
    assert took < 2


# ── one reading, stopped when nobody waits for it ────────────────────────────

def _callers(api, leave_after):
    """One GET of the summary for each of ``leave_after``, all at once, through the app:
    a number is the seconds after which that caller closes its connection, None one who
    waits. Returns the status and body each was sent."""
    answers = [[] for _ in leave_after]

    async def call(sent, after):
        parts = [{"type": "http.request", "body": b"", "more_body": False}]

        async def receive():
            if parts:
                return parts.pop()
            await asyncio.sleep(GIVE_UP * 3 if after is None else after)
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                 "method": "GET", "scheme": "http", "path": "/api/storage/summary",
                 "raw_path": b"/api/storage/summary", "query_string": b"",
                 "headers": [(b"host", b"t")], "client": ("c", 1), "server": ("t", 80)}
        await api.client.app(scope, receive, send)

    async def run():
        await asyncio.gather(*(call(sent, after) for sent, after in zip(answers, leave_after)))
        await asyncio.sleep(0.3)        # for what goes on although it should not

    asyncio.run(run())
    return [(sent[0]["status"], b"".join(m.get("body", b"") for m in sent[1:])) for sent in answers]


def test_qdrant_is_not_asked_on_after_the_caller_left(api, storage, monkeypatch):
    asked = []

    async def slow(_n):
        await asyncio.sleep(0.05)

    _qdrant(monkeypatch, storage, _fake_qdrant(400, slow, asked))     # 2.5 s of it
    [(status, _)] = _callers(api, [0.15])
    assert status == 499
    assert 8 <= len(asked) < 60


def test_a_listing_stops_after_the_caller_left(api, storage, monkeypatch):
    endless = Endless()
    monkeypatch.setattr(storage, "_minio", lambda: endless)
    [(status, _)] = _callers(api, [0.2])
    at_return = endless.yielded
    time.sleep(0.2)
    assert status == 499
    assert 0 < at_return == endless.yielded < 60


def test_the_walk_of_the_data_directory_stops_after_the_caller_left(api, storage, monkeypatch):
    (storage.DATA_DIR / "models").mkdir(parents=True)
    walked = []

    def walk(path, onerror=None):
        for n in range(200):
            time.sleep(0.01)
            walked.append(n)
            yield str(path), [], []

    monkeypatch.setattr(storage.os, "walk", walk)
    [(status, _)] = _callers(api, [0.2])
    assert status == 499
    assert 0 < len(walked) < 60


def test_reloads_wait_for_the_reading_that_runs(api, storage, monkeypatch):
    """One caller of two leaving does not end it for the other."""
    asked = []

    async def slow(_n):
        await asyncio.sleep(0.05)

    _qdrant(monkeypatch, storage, _fake_qdrant(40, slow, asked))
    first, second, third = _callers(api, [0.1, None, None])
    assert first[0] == 499
    assert second[0] == third[0] == 200 and second[1] == third[1]
    assert sorted(asked) == list(range(40))


def test_a_summary_after_one_has_ended_is_read_anew(api, storage, monkeypatch):
    asked = []
    _qdrant(monkeypatch, storage, _fake_qdrant(3, asked=asked))

    async def twice():
        return await storage._shared_summary(), await storage._shared_summary()

    asyncio.run(twice())
    assert sorted(asked) == [0, 0, 1, 1, 2, 2]


def test_a_caller_arriving_as_the_last_one_leaves_gets_its_own_reading(api, storage, monkeypatch):
    _qdrant(monkeypatch, storage, _fake_qdrant(3))

    async def run():
        first = asyncio.ensure_future(storage._shared_summary())
        await asyncio.sleep(0)      # it waits for its reading
        first.cancel()
        second = asyncio.ensure_future(storage._shared_summary())
        await asyncio.wait((first, second))
        assert first.cancelled()
        return second.result()

    body = asyncio.run(run())
    assert _rows(body) == [(f"c{n:03d}", n, None) for n in range(3)]


def test_a_hanging_minio_holds_one_thread_however_often_it_is_asked(api, storage, monkeypatch):
    release, inside = threading.Event(), []

    def stuck():
        inside.append(threading.current_thread().name)
        release.wait(GIVE_UP)
        return []

    monkeypatch.setattr(storage, "_minio", lambda: SimpleNamespace(list_buckets=stuck))
    try:
        for _ in range(4):
            [(status, _)] = _callers(api, [0.05])
            assert status == 499
        assert len(inside) == 1
    finally:
        release.set()
    time.sleep(0.1)
    assert len(inside) == 1     # the reads nobody waits for were never run
