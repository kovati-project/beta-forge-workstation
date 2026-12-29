"""
#153: GET /api/services/{name}/logs runs the Docker call off the event loop,
caps n, and can return a text/plain attachment.
#136: /api/storage/summary partitions are real, deduplicated block devices.
"""

import threading
from pathlib import Path
from collections import namedtuple
from types import SimpleNamespace

import pytest

Part = namedtuple("Part", "device mountpoint fstype opts")


class LogContainer:
    name = "vllm-a"
    id = "a" * 64
    status = "running"
    attrs = {"Mounts": []}

    def __init__(self):
        self.calls = []
        self.thread = None

    def logs(self, tail=200, timestamps=False, **kw):
        self.calls.append(tail)
        self.thread = threading.current_thread()
        return b"2026-01-01T00:00:00Z one\n2026-01-01T00:00:01Z two\n"


@pytest.fixture
def logs_api(api, monkeypatch):
    from api import services

    c = LogContainer()
    monkeypatch.setattr(services, "_get_container", lambda name: c)
    return SimpleNamespace(client=api.client, container=c, services=services)


def test_logs_runs_in_a_worker_thread(logs_api):
    r = logs_api.client.get("/api/services/vllm-a/logs", params={"n": 5})
    assert r.status_code == 200
    assert r.json()["logs"] == ["2026-01-01T00:00:00Z one", "2026-01-01T00:00:01Z two"]
    assert logs_api.container.calls == [5]
    assert logs_api.container.thread is not threading.main_thread()


def test_logs_n_at_the_cap_is_accepted(logs_api):
    r = logs_api.client.get("/api/services/vllm-a/logs", params={"n": 20000})
    assert r.status_code == 200
    assert logs_api.container.calls == [20000]


@pytest.mark.parametrize("n", [20001, 100000, 10**9, 0, -1])
def test_logs_n_out_of_range_is_400_and_never_reaches_docker(logs_api, n):
    r = logs_api.client.get("/api/services/vllm-a/logs", params={"n": n})
    assert r.status_code == 400
    assert "20000" in r.json()["detail"]["message"]
    assert logs_api.container.calls == []


def test_ui_max_log_option_matches_the_backend_cap(logs_api):
    """ServiceCard's "Max" export option must not exceed what the API accepts."""
    import re
    jsx = (Path(__file__).resolve().parents[2] / "ui/src/components/ServiceCard.jsx").read_text()
    m = re.search(r"value:\s*(\d+),\s*label:\s*'Max \((\d+)\)'", jsx)
    assert m, "Max option not found in ServiceCard.jsx"
    assert int(m.group(1)) == int(m.group(2)) == logs_api.services.MAX_LOG_LINES


def test_logs_download_is_a_plain_text_attachment(logs_api):
    r = logs_api.client.get("/api/services/vllm-a/logs", params={"n": 10, "download": 1})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert r.headers["content-disposition"] == 'attachment; filename="vllm-a.log"'
    assert r.text == "2026-01-01T00:00:00Z one\n2026-01-01T00:00:01Z two\n"


# ── storage summary ─────────────────────────────────────────────────────────

@pytest.fixture
def partitions(api, monkeypatch, tmp_path):
    from api import storage

    real_dir = tmp_path / "mnt-real"
    real_dir.mkdir()
    mps = tmp_path / "nvidia-cuda-mps-control"
    mps.write_text("x")
    data_mount = tmp_path / "mnt-bind"
    data_mount.mkdir()
    snap = tmp_path / "snap-core"
    snap.mkdir()
    share = tmp_path / "nas-share"
    share.mkdir()
    listing = [
        Part("/dev/nvme0n1p2", str(real_dir), "ext4", "rw"),
        Part("/dev/nvme0n1p2", str(data_mount), "ext4", "rw"),      # bind of same device
        Part("/dev/nvme0n1p2", str(mps), "ext4", "ro"),             # bind-mounted file
        Part("overlay", "/", "overlay", "rw"),
        Part("tmpfs", "/dev", "tmpfs", "rw"),
        Part("proc", "/proc", "proc", "rw"),
        Part("sysfs", "/sys", "sysfs", "rw"),
        Part("nsfs", "/run/netns/x", "nsfs", "rw"),
        Part("/dev/sdb1", str(tmp_path), "xfs", "rw"),
        Part("/dev/mapper/x", "/also-a-device-but-pseudo", "tmpfs", "rw"),
        Part("/dev/loop3", str(snap), "squashfs", "ro"),             # a snap package
        Part("nas:/export", str(share), "nfs4", "rw"),               # no block device here
    ]
    fake = SimpleNamespace(
        disk_partitions=lambda all=False: listing,
        disk_usage=lambda mp: SimpleNamespace(total=100, used=40, free=60, percent=40.0),
    )
    monkeypatch.setattr(storage, "psutil", fake, raising=False)
    monkeypatch.setattr(storage, "_have_psutil", True)
    return SimpleNamespace(storage=storage, real_dir=real_dir)


def test_partitions_drop_pseudo_filesystems_files_and_duplicates(partitions):
    parts = partitions.storage._get_partitions()
    assert [(p["device"], p["fstype"]) for p in parts] == [
        ("/dev/nvme0n1p2", "ext4"), ("/dev/sdb1", "xfs")]
    assert parts[0]["mountpoint"] == str(partitions.real_dir)    # first mount of a device wins
    assert not any("nvidia-cuda-mps-control" in p["mountpoint"] for p in parts)


def test_summary_endpoint_returns_only_real_partitions(api, partitions):
    r = api.client.get("/api/storage/summary")
    assert r.status_code == 200
    assert {p["device"] for p in r.json()["partitions"]} == {"/dev/nvme0n1p2", "/dev/sdb1"}


@pytest.mark.parametrize("have_psutil", [True, False])
def test_partition_figures_count_reserved_blocks_as_used(partitions, monkeypatch, have_psutil):
    storage, gib = partitions.storage, 1024 ** 3
    # as ext4 reports it: 85 used, 5 of the other 15 reserved for root
    usage = SimpleNamespace(total=100 * gib, used=85 * gib, free=10 * gib, percent=89.5)
    monkeypatch.setattr(storage.psutil, "disk_usage", lambda path: usage)
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda path: usage)
    monkeypatch.setattr(storage, "_have_psutil", have_psutil)
    part = storage._get_partitions()[0]
    assert (part["used"], part["free"], part["percent"]) == (90 * gib, 10 * gib, 90.0)
    assert part["used_human"] == "90.0 GiB"


def _wait_streams_drained(timeout=5.0):
    """A stream's slot comes back when its reader thread returns, which is
    shortly after the request ends, not at the same instant."""
    import time
    from api import services
    deadline = time.monotonic() + timeout
    while services._open_log_streams and time.monotonic() < deadline:
        time.sleep(0.02)
    assert services._open_log_streams == 0, "log stream slots leaked"


@pytest.fixture(autouse=True)
def _no_leaked_stream_slots(api):
    yield
    _wait_streams_drained()


# ── #158: /logs/stream must not block the event loop ─────────────────────────

class SlowStream:
    """Fake docker log stream: sleeps between chunks, records close()."""

    def __init__(self, n=50, delay=0.2):
        self.n, self.delay, self.i = n, delay, 0
        self.closed = threading.Event()

    def __iter__(self):
        return self

    def __next__(self):
        import time
        if self.closed.is_set() or self.i >= self.n:
            raise StopIteration
        time.sleep(self.delay)
        self.i += 1
        return f"2026-01-01T00:00:0{self.i % 10}Z line {self.i}\n".encode()

    def close(self):
        self.closed.set()


class StreamContainer(LogContainer):
    def __init__(self, stream):
        super().__init__()
        self.stream = stream

    def logs(self, tail=200, timestamps=False, stream=False, **kw):
        return self.stream if stream else super().logs(tail=tail)


# Bounds a wait that only runs out on a broken build. Generous, so that a loaded
# runner does not reach it.
HANG = 30


async def _drive_stream(app, on_first_chunk):
    """Run GET /logs/stream through raw ASGI so the test controls disconnect.

    Calls ``on_first_chunk()`` (async) after the first body chunk, then sends
    http.disconnect.  Returns once the app returns.
    """
    import asyncio

    got_chunk = asyncio.Event()
    disconnect = asyncio.Event()
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "GET", "scheme": "http", "path": "/api/services/vllm-a/logs/stream",
             "raw_path": b"/api/services/vllm-a/logs/stream", "query_string": b"",
             "headers": [(b"host", b"t")], "client": ("c", 1), "server": ("t", 80)}
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(msg):
        if msg["type"] == "http.response.body" and msg.get("body"):
            got_chunk.set()

    task = asyncio.ensure_future(app(scope, receive, send))
    await asyncio.wait_for(got_chunk.wait(), HANG)
    result = await on_first_chunk()
    disconnect.set()
    await asyncio.wait_for(task, HANG)
    return result


class HeldStream(SlowStream):
    """Its second read lasts until the test lets it go: Docker with nothing to say."""

    def __init__(self):
        super().__init__(n=3, delay=0)
        self.reading = threading.Event()
        self.release = threading.Event()
        self.released = None        # False: nobody could let it go in time
        self.returned = threading.Event()   # ``released`` is set

    def __next__(self):
        if self.i == 1 and self.released is None:
            self.reading.set()
            # A broken build blocks the loop here until this gives up. Shorter
            # than HANG, so it fails on the test's assert, not on an outer wait.
            self.released = self.release.wait(HANG / 2)
            self.returned.set()
        return super().__next__()


def test_stream_logs_does_not_block_other_requests(api, monkeypatch):
    import asyncio
    import httpx
    from api import services

    stream = HeldStream()
    monkeypatch.setattr(services, "_get_container",
                        lambda name: StreamContainer(stream))
    app = api.client.app

    async def other_request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://t") as c:
            # the stream is in its held read
            assert await asyncio.to_thread(stream.reading.wait, HANG)
            r = await c.get("/api/services/vllm-a/logs")     # itself a threaded Docker call
            stream.release.set()                   # answered while it was
            return r.status_code

    assert asyncio.run(_drive_stream(app, other_request)) == 200
    # the app does not wait for the pool thread on disconnect, so the test does
    assert stream.returned.wait(HANG)
    assert stream.released is True, "the event loop was blocked by the log stream's read"


def test_stream_logs_disconnect_closes_docker_stream(api, monkeypatch):
    import asyncio
    from api import services

    stream = SlowStream(n=1000, delay=0.05)
    monkeypatch.setattr(services, "_get_container",
                        lambda name: StreamContainer(stream))

    async def noop():
        return None

    asyncio.run(_drive_stream(api.client.app, noop))
    assert stream.closed.is_set()
    assert stream.i < 1000


# ── bounded pool for log streams ─────────────────────────────────────────────

class BlockingStream(SlowStream):
    """Idle container: __next__ blocks until close() (what a real quiet
    `docker logs -f` read does). Records the reader's thread name."""

    def __init__(self):
        super().__init__(n=10**9, delay=0)
        self.threads = []

    def __next__(self):
        self.threads.append(threading.current_thread().name)
        self.closed.wait(30)
        raise StopIteration


def test_stream_reads_run_in_the_dedicated_pool(api, monkeypatch):
    import asyncio
    from api import services

    stream = SlowStream(n=3, delay=0.01)
    names = []
    orig_next = SlowStream.__next__

    def spy(self):
        names.append(threading.current_thread().name)
        return orig_next(self)

    monkeypatch.setattr(SlowStream, "__next__", spy)
    monkeypatch.setattr(services, "_get_container", lambda name: StreamContainer(stream))

    async def noop():
        return None

    asyncio.run(_drive_stream(api.client.app, noop))
    assert names and all(n.startswith("log-stream") for n in names), names
    _wait_streams_drained()


def test_stream_slot_is_given_back_when_the_blocked_read_returns(api, monkeypatch):
    """Idle container, client disconnects: close() releases the reader thread and
    only then does the slot come back."""
    import asyncio
    from api import services

    # A client that connects to an idle container receives no body chunk, so
    # drive the app by hand and count slots around the disconnect.
    stream = BlockingStream()
    monkeypatch.setattr(services, "_get_container", lambda name: StreamContainer(stream))

    async def run():
        disconnect = asyncio.Event()
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                 "method": "GET", "scheme": "http", "path": "/api/services/vllm-a/logs/stream",
                 "raw_path": b"/api/services/vllm-a/logs/stream", "query_string": b"",
                 "headers": [(b"host", b"t")], "client": ("c", 1), "server": ("t", 80)}
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            return None

        task = asyncio.ensure_future(api.client.app(scope, receive, send))
        for _ in range(100):
            if services._open_log_streams == 1 and stream.threads:
                break
            await asyncio.sleep(0.05)
        assert services._open_log_streams == 1 and stream.threads
        disconnect.set()
        await asyncio.wait_for(task, 10)
        for _ in range(100):
            if services._open_log_streams == 0:
                break
            await asyncio.sleep(0.05)

    asyncio.run(run())
    assert stream.closed.is_set()
    assert services._open_log_streams == 0


def test_stream_beyond_the_cap_is_429_and_does_not_leak_a_slot(api, monkeypatch):
    from api import services

    monkeypatch.setattr(services, "_get_container", lambda name: StreamContainer(SlowStream(n=1)))
    held = [services._acquire_log_stream() for _ in range(services.MAX_LOG_STREAMS)]
    try:
        assert all(held)
        r = api.client.get("/api/services/vllm-a/logs/stream")
        assert r.status_code == 429
        assert str(services.MAX_LOG_STREAMS) in r.json()["detail"]["message"]
        assert services._open_log_streams == services.MAX_LOG_STREAMS   # untouched by the refusal
        assert not services._acquire_log_stream()                       # the cap holds
    finally:
        for _ in held:
            services._release_log_stream()


def test_finished_stream_releases_its_slot(api, monkeypatch):
    from api import services

    monkeypatch.setattr(services, "_get_container",
                        lambda name: StreamContainer(SlowStream(n=2, delay=0)))
    with api.client.stream("GET", "/api/services/vllm-a/logs/stream") as r:
        assert r.status_code == 200
        body = "".join(r.iter_text())
    assert body.count("data: ") == 2
    _wait_streams_drained()


# ── ?tail= on the stream: opt-in replay depth ────────────────────────────────

class RecordingContainer(LogContainer):
    """Records the keyword arguments of the streaming logs() call."""

    def __init__(self):
        super().__init__()
        self.stream_kwargs = None

    def logs(self, **kw):
        if kw.get("stream"):
            self.stream_kwargs = kw
            return SlowStream(n=1, delay=0)
        return super().logs(tail=kw.get("tail", 200))


def _stream_with(api, monkeypatch, query=""):
    from api import services
    c = RecordingContainer()
    monkeypatch.setattr(services, "_get_container", lambda name: c)
    with api.client.stream("GET", f"/api/services/vllm-a/logs/stream{query}") as r:
        status = r.status_code
        body = "".join(r.iter_text()) if status == 200 else r.read().decode()
    _wait_streams_drained()
    return status, body, c


def test_stream_without_tail_passes_no_tail_to_docker(api, monkeypatch):
    status, body, c = _stream_with(api, monkeypatch)
    assert status == 200 and "data: " in body
    assert "tail" not in c.stream_kwargs                     # docker's default: the whole log
    assert c.stream_kwargs["follow"] is True and c.stream_kwargs["timestamps"] is True


@pytest.mark.parametrize("value", [0, 1, 100, 20000])
def test_stream_tail_is_passed_through(api, monkeypatch, value):
    status, _, c = _stream_with(api, monkeypatch, f"?tail={value}")
    assert status == 200
    assert c.stream_kwargs["tail"] == value and c.stream_kwargs["follow"] is True


@pytest.mark.parametrize("value", ["-1", "20001", "999999999"])
def test_stream_tail_out_of_range_is_400_and_opens_nothing(api, monkeypatch, value):
    from api import services
    status, body, c = _stream_with(api, monkeypatch, f"?tail={value}")
    assert status == 400 and "between 0 and 20000" in body
    assert c.stream_kwargs is None
    assert services._open_log_streams == 0


def test_stream_tail_must_be_an_integer(api, monkeypatch):
    status, _, c = _stream_with(api, monkeypatch, "?tail=lots")
    assert status == 422 and c.stream_kwargs is None

