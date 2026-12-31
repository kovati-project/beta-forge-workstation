"""
Live connections follow changes to access settings and keys (api/live.py).

The app is driven through raw ASGI: the test says who the peer is and when it leaves,
and every wait has a limit. api.live looks every LOOK seconds here; "stays open" is
asserted after several looks have judged the connection, not after a fixed time.
"""

import asyncio
import gc
import json
import threading

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from test_api_access import CADDY_IP, LAN_IP, _make_key, access  # noqa: F401 (fixture)

LOOK = 0.02
LIMIT = 20      # only a broken build gets this far
ADMINS = {"X-Authentik-Username": "alice", "X-Authentik-Groups": "authentik Admins"}


class Looks:
    """Counts the judgements api.live asks for."""

    def __init__(self):
        self.count = 0

    async def more(self, n=10):
        want = self.count + n
        await _until(lambda: self.count >= want)


async def _until(true):
    for _ in range(int(LIMIT / 0.005)):
        if true():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("waited in vain")


@pytest.fixture
def looks(access, monkeypatch):
    from api import live
    monkeypatch.setattr(live, "LOOK_SECONDS", LOOK)
    counted, judge = Looks(), access.would_refuse

    def would_refuse(*args):
        counted.count += 1
        return judge(*args)

    monkeypatch.setattr(access, "would_refuse", would_refuse)
    return counted


def _settings(access, *lines):
    access.ENV_FILE.write_text("".join(line + "\n" for line in ("UNRELATED=1",) + lines))


ON = "LOADOUT_REQUIRE_AUTH=true"
OFF = "LOADOUT_REQUIRE_AUTH=false"


class Peer:
    """One connection to ``app``: a /ws socket, or an HTTP request."""

    def __init__(self, app, path, *, method="GET", headers=None, ip=LAN_IP, host="localhost"):
        self.socket = path == "/ws"
        headers = {"host": host, **(headers or {})}
        scope = {"type": "websocket" if self.socket else "http", "asgi": {"version": "3.0"},
                 "http_version": "1.1", "method": method, "scheme": "ws" if self.socket else "http",
                 "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
                 "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
                 "client": (ip, 50000), "server": ("testserver", 80), "subprotocols": []}
        if self.socket:
            del scope["method"]
        self.sent = []          # every message the app sent
        self.left = asyncio.Event()
        self.close_hangs = False
        self.takes_no_data = False      # from the next part of an answer on
        self.stalled = False
        self._opened = False
        self.task = asyncio.ensure_future(app(scope, self._receive, self._send))

    async def _receive(self):
        if not self._opened:
            self._opened = True
            if self.socket:
                return {"type": "websocket.connect"}
            return {"type": "http.request", "body": b"", "more_body": False}
        await self.left.wait()
        if self.socket:
            return {"type": "websocket.disconnect", "code": 1000}
        return {"type": "http.disconnect"}

    async def _send(self, message):
        self.sent.append(message)
        if message["type"] == "websocket.close":
            if self.close_hangs:
                await asyncio.sleep(LIMIT)
            self.left.set()     # the peer answers a close
        if self.takes_no_data and message.get("body"):
            self.stalled = True
            await self.left.wait()      # as uvicorn: a send waits until the client has gone

    # -- socket
    def events(self):
        return [json.loads(m["text"]) for m in self.sent if m["type"] == "websocket.send"]

    def close_code(self):
        return next((m["code"] for m in self.sent if m["type"] == "websocket.close"), None)

    async def open(self):
        """Accepted and sent the first state event."""
        await _until(lambda: self.events() or self.close_code())
        assert self.close_code() is None
        return self

    async def closed(self):
        await asyncio.wait_for(self.task, LIMIT)
        return self.close_code()

    # -- http
    def status(self):
        return next((m["status"] for m in self.sent if m["type"] == "http.response.start"), None)

    def body(self):
        return b"".join(m.get("body", b"") for m in self.sent
                        if m["type"] == "http.response.body").decode()

    async def says(self, text):
        await _until(lambda: text in self.body())

    async def ended(self):
        """The app finished the answer by itself; its whole body."""
        await asyncio.wait_for(asyncio.shield(self.task), LIMIT)
        assert self.sent[-1]["type"] == "http.response.body"
        assert not self.sent[-1].get("more_body")
        return self.body()

    async def leave(self):
        self.left.set()
        await asyncio.wait_for(self.task, LIMIT)


async def _ws(app, **kw):
    return await Peer(app, "/ws", **kw).open()


def _key(name):
    return {"X-API-Key": name}


async def _revoke(app, name, with_key):
    request = Peer(app, f"/api/keys/{name}", method="DELETE", headers=_key(with_key))
    await request.ended()
    assert request.status() == 200, request.body()


def _closed_event():
    from api import live
    return f"data: {live.CLOSED_LINE}\n\n"


# ── /ws ──────────────────────────────────────────────────────────────────────

def test_socket_follows_its_own_key_only(lm, access, looks):
    _settings(access, ON)
    old, kept = _make_key(access, "old"), _make_key(access, "kept")

    async def run():
        app = lm.main.app
        one, two = await _ws(app, headers=_key(old)), await _ws(app, headers=_key(kept))
        await looks.more()
        assert one.close_code() is two.close_code() is None
        await _revoke(app, "old", kept)
        assert await one.closed() == 1008
        assert len(lm.main._ws_clients) == 2        # ``two`` and the fixture's fake
        await lm.main.broadcast_state()
        assert len(one.events()) == 1 and len(two.events()) == 2
        await looks.more()
        assert two.close_code() is None
        await two.leave()

    asyncio.run(run())


@pytest.mark.parametrize("switch", [ON, "KOVATI_OS_MODE=appliance"])
def test_sockets_follow_the_sign_in_switch(lm, access, looks, switch):
    _settings(access, OFF)
    key = _make_key(access)

    async def run():
        app = lm.main.app
        nobody = await _ws(app)
        with_key = await _ws(app, headers=_key(key))
        signed_in = await _ws(app, ip=CADDY_IP, headers={"X-Authentik-Username": "alice"})
        claimed = await _ws(app, headers=ADMINS)     # not from the proxy: says nothing
        await looks.more()
        _settings(access, switch)
        assert await nobody.closed() == 1008
        assert await claimed.closed() == 1008
        await looks.more()
        assert with_key.close_code() is signed_in.close_code() is None
        await with_key.leave()
        await signed_in.leave()

    asyncio.run(run())


@pytest.mark.parametrize("setting, value, connect", [
    ("LOADOUT_ALLOWED_HOSTS", "box.example.org", {"host": "box.example.org"}),
    ("LOADOUT_ALLOWED_ORIGINS", "http://front.example.org",
     {"headers": {"Origin": "http://front.example.org"}}),
])
def test_socket_follows_the_allowed_names(lm, access, looks, setting, value, connect):
    _settings(access, f"{setting}={value}")

    async def run():
        ws = await _ws(lm.main.app, **connect)
        await looks.more()
        assert ws.close_code() is None
        _settings(access)
        assert await ws.closed() == 1008

    asyncio.run(run())


def test_allowed_connections_survive_reloads_of_the_settings(lm, access, looks):
    _settings(access, ON)
    key = _make_key(access)

    async def run():
        app = lm.main.app
        sockets = [await _ws(app, headers=_key(key)),
                   await _ws(app, ip=CADDY_IP, headers=ADMINS)]
        for n in range(3):
            _settings(access, ON, f"ANOTHER={n}")
            await looks.more()
        _make_key(access, "another")
        await looks.more()
        assert [ws.close_code() for ws in sockets] == [None, None]
        await lm.main.broadcast_state()
        for ws in sockets:
            assert len(ws.events()) == 2
            await ws.leave()

    asyncio.run(run())


def test_a_key_made_just_before_connecting_is_not_judged_by_an_older_look(lm, access, looks,
                                                                           monkeypatch):
    from api import live
    monkeypatch.setattr(live, "LOOK_SECONDS", 0.5)
    _settings(access, ON)
    key = _make_key(access)

    async def run():
        app = lm.main.app
        first = await _ws(app, headers=_key(key))
        await looks.more(1)                 # a look has just been taken
        new = await _ws(app, headers=_key(_make_key(access, "new")))
        await looks.more(3)
        assert new.close_code() is None
        await first.leave()
        await new.leave()

    asyncio.run(run())


def test_nothing_drops_the_open_page_while_no_sign_in_is_required(lm, access, looks):
    _settings(access, OFF)

    async def run():
        ws = await _ws(lm.main.app, headers={"Origin": "http://localhost"})
        for content in (b"LOADOUT_REQUIRE_AUTH=false\nX=2\n", b"\xff\xfe not text", b""):
            access.ENV_FILE.write_bytes(content)
            await looks.more()
        access.keys_path.write_text("{ half a file")
        await looks.more()
        access.ENV_FILE.unlink()
        await looks.more()
        assert ws.close_code() is None
        await ws.leave()

    asyncio.run(run())


def _store_on_disk(access, *names):
    """Keys that were there before the manager started: the file only, nothing read."""
    from api import keys
    raw = {name: f"{keys.KEY_PREFIX}on-disk-{name}" for name in names}
    access.keys_path.write_text(json.dumps(
        {name: {"hash": keys._hash(k), "prefix": k[:10]} for name, k in raw.items()}))
    return raw


def test_unreadable_key_file_closes_nothing_until_it_can_be_read_again(lm, access, looks,
                                                                       monkeypatch):
    from api import live
    _settings(access, OFF)
    keys_ = _store_on_disk(access, "old", "kept")
    _settings(access, ON)

    async def run():
        app = lm.main.app
        # nothing has been read but by the handshakes when the file breaks
        monkeypatch.setattr(live, "LOOK_SECONDS", 0.3)
        one = await _ws(app, headers=_key(keys_["old"]))
        two = await _ws(app, headers=_key(keys_["kept"]))
        whole = access.keys_path.read_text()
        access.keys_path.write_text(whole[:20])
        monkeypatch.setattr(live, "LOOK_SECONDS", LOOK)
        await looks.more()
        assert one.close_code() is two.close_code() is None
        refused = Peer(app, "/ws", headers=_key(keys_["old"]))     # a new one is not let in
        assert await refused.closed() == 1008
        store = json.loads(whole)
        del store["old"]
        access.keys_path.write_text(json.dumps(store))
        assert await one.closed() == 1008
        await looks.more()
        assert two.close_code() is None
        await two.leave()

    asyncio.run(run())


def test_sockets_follow_the_sign_in_switch_while_the_key_file_cannot_be_read(lm, access, looks):
    from api import keys
    _settings(access, OFF)
    key = _make_key(access)
    assert keys.key_count() == 1        # the file has been read since the key was made

    async def run():
        app = lm.main.app
        nobody, with_key = await _ws(app), await _ws(app, headers=_key(key))
        access.keys_path.write_text("{ half a file")
        _settings(access, ON)
        assert await nobody.closed() == 1008
        await looks.more()
        assert with_key.close_code() is None
        await with_key.leave()

    asyncio.run(run())


def test_unreadable_env_file_closes_nothing_and_key_changes_still_count(lm, access, looks):
    _settings(access, ON)
    old, kept = _make_key(access, "old"), _make_key(access, "kept")

    async def run():
        app = lm.main.app
        one, two = await _ws(app, headers=_key(old)), await _ws(app, headers=_key(kept))
        access.ENV_FILE.write_bytes(b"\xff\xfe not text")
        await looks.more()
        refused = Peer(app, "/ws", headers=_key(old))       # a new one is not let in
        assert await refused.closed() == 1008
        assert one.close_code() is two.close_code() is None
        from api import keys
        store = keys._load_keys()       # DELETE is answered 503 now; the file is edited by hand
        del store["old"]
        keys._save_keys(store)
        assert await one.closed() == 1008
        _settings(access, ON)
        await looks.more()
        assert two.close_code() is None
        await two.leave()

    asyncio.run(run())


def test_a_look_records_no_use_of_a_key(lm, access, looks, monkeypatch):
    from api import keys
    monkeypatch.setattr(keys, "TOUCH_INTERVAL_SECONDS", 0.0)
    _settings(access, ON)
    key = _make_key(access)

    async def run():
        ws = await _ws(lm.main.app, headers=_key(key))
        store = keys._load_keys()
        assert store["ci"]["last_used"]         # the handshake is a use
        store["ci"]["last_used"] = None
        keys._save_keys(store)
        await looks.more()
        assert keys._load_keys()["ci"]["last_used"] is None
        await ws.leave()

    asyncio.run(run())


def test_one_look_serves_every_connection(lm, access, monkeypatch):
    from starlette.requests import HTTPConnection

    from api import keys, live
    _settings(access, ON)
    raw = [_make_key(access, f"k{n}") for n in range(20)]
    reads = {"settings": 0, "keys": 0}
    env_values, open_store = access._env_file_values, keys._open_store

    def counted(name, read):
        def wrapper():
            reads[name] += 1
            return read()
        return wrapper

    monkeypatch.setattr(access, "_env_file_values", counted("settings", env_values))
    monkeypatch.setattr(keys, "_open_store", counted("keys", open_store))
    monkeypatch.setattr(live, "LOOK_SECONDS", 60)
    monkeypatch.setattr(live, "_look", None)
    for key in raw:
        connection = HTTPConnection({"type": "websocket", "path": "/ws", "client": (LAN_IP, 1),
                                     "headers": [(b"host", b"localhost"),
                                                 (b"x-api-key", key.encode())]})
        assert not live._refused(connection)
    assert reads == {"settings": 1, "keys": 1}


def test_a_look_that_fails_is_tried_again(lm, access, looks, monkeypatch):
    _settings(access, ON)
    old, kept = _make_key(access, "old"), _make_key(access, "kept")
    judge, failures = access.would_refuse, [OSError("once"), OSError("twice")]

    def would_refuse(*args):
        if failures:
            raise failures.pop()
        return judge(*args)

    async def run():
        ws = await _ws(lm.main.app, headers=_key(old))
        monkeypatch.setattr(access, "would_refuse", would_refuse)
        await looks.more()
        assert not failures and ws.close_code() is None
        await _revoke(lm.main.app, "old", kept)
        assert await ws.closed() == 1008

    asyncio.run(run())


def test_nothing_is_looked_at_once_the_connection_is_gone(lm, access, looks):
    from api import backup
    from api.jobs import Job
    _settings(access, OFF)
    job = Job()

    async def run():
        backup._job = job
        ws = await _ws(lm.main.app)
        stream = Peer(lm.main.app, "/api/backup/job/stream")
        left = Peer(lm.main.app, "/api/backup/job/stream")      # leaves while the run goes on
        job.add("one")
        await stream.says("one")
        await left.says("one")
        await looks.more()
        await ws.leave()
        await left.leave()
        job.finish("success", "✓ done")
        await stream.ended()
        before = looks.count
        await asyncio.sleep(LOOK * 10)
        assert looks.count == before

    asyncio.run(run())


def test_socket_that_is_being_closed_is_sent_no_event(lm, access, looks):
    _settings(access, OFF)

    async def run():
        ws = await _ws(lm.main.app)
        ws.close_hangs = True
        _settings(access, ON)
        await _until(lambda: ws.close_code())
        assert ws.close_code() == 1008 and not ws.task.done()
        await lm.main.broadcast_state()
        assert len(ws.events()) == 1
        assert len(lm.main._ws_clients) == 1        # dropped: only the fixture's fake is left
        ws.task.cancel()

    asyncio.run(run())


# ── event streams ────────────────────────────────────────────────────────────

JOB_STREAMS = [("backup", "_job", "GET", "/api/backup/job/stream"),
               ("stack", "_job", "GET", "/api/stack/update/job/stream"),
               ("setup", "_provision_job", "POST", "/api/setup/provision")]


@pytest.mark.parametrize("module, attribute, method, path", JOB_STREAMS)
def test_the_run_goes_on_after_its_stream_is_ended(lm, access, looks, monkeypatch,
                                                   module, attribute, method, path):
    import importlib

    from api.jobs import Job, launch
    _settings(access, ON)
    old, kept = _make_key(access, "old"), _make_key(access, "kept")
    job = Job()
    monkeypatch.setattr(importlib.import_module(f"api.{module}"), attribute, job)

    async def run():
        app, go_on = lm.main.app, asyncio.Event()

        async def work(running):
            running.add("started")
            await go_on.wait()
            running.finish("success", "✓ done")

        task = launch(job, work)
        stream = Peer(app, path, method=method, headers=_key(old))
        await stream.says("data: started\n\n")
        await looks.more()
        assert not stream.task.done()
        await _revoke(app, "old", kept)
        assert await stream.ended() == "data: started\n\n" + _closed_event()
        assert job.running and not task.done()
        follower = Peer(app, path, method=method, headers=_key(kept))
        await follower.says("data: started\n\n")
        go_on.set()
        assert await follower.ended() == "data: started\n\ndata: ✓ done\n\n"
        await asyncio.wait_for(task, LIMIT)
        assert job.status == "success"

    asyncio.run(run())


def test_a_stream_that_is_still_allowed_runs_to_its_result(lm, access, looks):
    from api import backup
    from api.jobs import Job
    _settings(access, ON)
    key, job = _make_key(access), Job()

    async def run():
        backup._job = job
        stream = Peer(lm.main.app, "/api/backup/job/stream", headers=_key(key))
        job.add("one")
        await stream.says("one")
        _settings(access, ON, "ANOTHER=1")
        await looks.more()
        access.keys_path.write_text("{ half a file")
        await looks.more()
        job.finish("success", "✓ done")
        assert await stream.ended() == "data: one\n\ndata: ✓ done\n\n"

    asyncio.run(run())


def test_admin_stream_follows_the_admin_group(lm, access, looks, monkeypatch):
    from api import setup
    from api.jobs import Job
    _settings(access, ON)
    job = Job()
    monkeypatch.setattr(setup, "_provision_job", job)

    async def run():
        app = lm.main.app
        stream = Peer(app, "/api/setup/provision", method="POST", ip=CADDY_IP, headers=ADMINS)
        ws = await _ws(app, ip=CADDY_IP, headers=ADMINS)
        job.add("one")
        await stream.says("one")
        await looks.more()
        assert not stream.task.done()
        _settings(access, ON, "LOADOUT_ADMIN_GROUP=operators")
        assert (await stream.ended()).endswith(_closed_event())
        await looks.more()
        assert ws.close_code() is None      # the socket needs a sign-in, no admin
        await ws.leave()

    asyncio.run(run())


def _streaming_app(route):
    from api import live
    app = FastAPI()
    app.post("/api/thing")(route)
    app.add_middleware(live.EventStreams)
    return app


def test_a_streamed_action_is_not_cancelled_and_no_result_is_made_up(access, looks):
    from api import progress
    _settings(access, OFF)

    async def run():
        go_on, done = asyncio.Event(), []

        async def action(report):
            report("waiting")
            await go_on.wait()
            done.append(True)
            return {"ok": True}

        async def route(request: Request):
            return await progress.respond(request, action)

        stream = Peer(_streaming_app(route), "/api/thing", method="POST",
                      headers={"Accept": "text/event-stream"})
        await stream.says("waiting")
        _settings(access, ON)
        assert await stream.ended() == "data: waiting\n\n" + _closed_event()
        assert not done
        go_on.set()
        await _until(lambda: done)

    asyncio.run(run())


def test_an_answer_that_is_no_event_stream_is_left_alone(access, looks):
    _settings(access, OFF)

    async def run():
        go_on = asyncio.Event()

        async def parts():
            yield "first,"
            await go_on.wait()
            yield "last"

        async def route():
            return StreamingResponse(parts(), media_type="text/csv")

        download = Peer(_streaming_app(route), "/api/thing", method="POST")
        await download.says("first,")
        _settings(access, ON)
        await asyncio.sleep(LOOK * 10)
        go_on.set()
        assert await download.ended() == "first,last"

    asyncio.run(run())


def test_a_finished_stream_gets_nothing_added(access, looks):
    """Work after the last part (a background task) while the request would by now
    be refused."""
    from starlette.background import BackgroundTask
    _settings(access, OFF)

    async def run():
        finished = []

        async def later():
            await asyncio.sleep(LOOK * 10)
            finished.append(True)

        async def route():
            _settings(access, ON)
            return StreamingResponse(iter(["data: all\n\n"]), media_type="text/event-stream",
                                     background=BackgroundTask(later))

        stream = Peer(_streaming_app(route), "/api/thing", method="POST")
        assert await stream.ended() == "data: all\n\n"
        assert finished == [True] and looks.count == 0
        assert [m.get("more_body", False) for m in stream.sent[1:]] == [True, False]

    asyncio.run(run())


class QuietLog:
    """A docker log stream of a container that says nothing until it is closed."""

    def __init__(self):
        self.closed = threading.Event()

    def __iter__(self):
        return self

    def __next__(self):
        self.closed.wait(LIMIT)
        raise StopIteration

    def close(self):
        self.closed.set()


class BusyLog(QuietLog):
    """One that never stops talking."""

    def __next__(self):
        if self.closed.wait(0.005):
            raise StopIteration
        return b"2026-01-01T00:00:00.000000001Z line\n"


def _container_with(monkeypatch, log):
    from api import services

    class Container:
        attrs = {"Config": {}}

        def logs(self, **_kw):
            return log

    monkeypatch.setattr(services, "_get_container", lambda name: Container())
    return log


def test_an_ended_log_stream_closes_dockers_and_gives_its_slot_back(lm, access, looks,
                                                                   monkeypatch):
    from api import services
    _settings(access, ON)
    old, kept = _make_key(access, "old"), _make_key(access, "kept")
    log = _container_with(monkeypatch, QuietLog())

    async def run():
        stream = Peer(lm.main.app, "/api/services/vllm-a/logs/stream", headers=_key(old))
        await _until(lambda: services._open_log_streams == 1 and stream.status())
        await _revoke(lm.main.app, "old", kept)
        assert await stream.ended() == _closed_event()
        assert log.closed.is_set()
        await _until(lambda: services._open_log_streams == 0)

    asyncio.run(run())


def test_a_log_stream_nobody_reads_gives_its_slot_back_when_it_is_ended(lm, access, looks,
                                                                       monkeypatch):
    """The end comes while a send waits: the slot is free then, not only once the
    garbage collector has found the stream."""
    from api import services
    _settings(access, ON)
    old, kept = _make_key(access, "old"), _make_key(access, "kept")
    log = _container_with(monkeypatch, BusyLog())

    async def run():
        stream = Peer(lm.main.app, "/api/services/vllm-a/logs/stream", headers=_key(old))
        await stream.says("line")
        stream.takes_no_data = True
        await _until(lambda: stream.stalled)
        assert services._open_log_streams == 1
        await _revoke(lm.main.app, "old", kept)
        await _until(lambda: log.closed.is_set() and services._open_log_streams == 0)
        await stream.leave()

    gc.disable()
    try:
        asyncio.run(run())
    finally:
        gc.enable()
        log.close()


@pytest.mark.parametrize("line", ["LOADOUT_TRUSTED_PROXIES=172.29.250.254/32,nonsense",
                                  "CADDY_LOADOUT_IP=nonsense"])
def test_looks_do_not_report_a_bad_proxy_setting_each_time(lm, access, looks, caplog, line):
    _settings(access, ON, line)

    def reports():
        return sum("Ignoring invalid" in r.getMessage() for r in caplog.records)

    async def run():
        app = lm.main.app
        ws = await _ws(app, ip=CADDY_IP, headers=ADMINS)
        caplog.clear()
        await looks.more()
        assert ws.close_code() is None and reports() <= 1
        await ws.leave()
        counted = []
        for _ in range(2):      # a request reports it every time, as before
            caplog.clear()
            await Peer(app, "/api/keys", ip=CADDY_IP, headers=ADMINS).ended()
            counted.append(reports())
        assert counted[0] == counted[1] > 0

    asyncio.run(run())
