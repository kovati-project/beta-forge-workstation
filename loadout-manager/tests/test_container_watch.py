"""
loadout_container_restarts_total / loadout_container_oom_events_total on
/metrics, and the watch that reads them from Docker (api/container_watch.py).
ContainerRestartLoop and ContainerOOMKilled (configs/prometheus/alerts.yml) alert
on them; promtool covers the rules.

Docker is a fake. Not proven here: what a real Engine puts in RestartCount, or
that it sends an ``oom`` event for a given kill (host check; see the PR).
"""

import asyncio
import re
import threading
from types import SimpleNamespace

import pytest

import docker_fakes


class FakeContainer:
    def __init__(self, name, restarts):
        self.name = name
        self.status = "running"
        self.attrs = {"RestartCount": restarts, "State": {}}


def oom(name, stamp):
    return {"Type": "container", "Action": "oom", "timeNano": stamp,
            "Actor": {"ID": "fake", "Attributes": {"name": name}}}


class FakeStream:
    """What client.events() returns: the events, then the end of the connection
    (``error`` raised, or, with ``hold``, silence until close())."""

    def __init__(self, events=(), error=None, hold=False, during=None):
        self.events, self.error, self.hold, self.during = list(events), error, hold, during
        self.closed = threading.Event()
        self.reading = threading.Event()

    def __iter__(self):
        yield from self.events
        if self.during:
            self.during()
        self.reading.set()
        if self.error:
            raise self.error
        if self.hold:
            assert self.closed.wait(10), "nobody closed the stream"

    def close(self):
        self.closed.set()


@pytest.fixture
def watch(lm, monkeypatch):
    from api import container_watch, runtime
    docker = SimpleNamespace(error=None, events_error=None, gone=set(), timeouts=[], closed=0,
                             streams=[], asked=[], containers=[
                                 FakeContainer("vllm-4gpu", 4), FakeContainer("axolotl", 0),
                                 FakeContainer("grafana", 0)])

    def from_env(timeout=None):
        docker.timeouts.append(timeout)
        if docker.error:
            raise docker.error

        def listed(all=False, sparse=False):
            return docker_fakes.listed(docker.containers, all, sparse)

        def get(cid):
            if cid in docker.gone:
                from docker.errors import NotFound
                raise NotFound("gone")
            return docker_fakes.by_id(docker.containers, cid)

        def events(since=None, decode=False, filters=None):
            docker.asked.append((since, decode, filters))
            if docker.events_error:
                raise docker.events_error
            return docker.streams.pop(0) if docker.streams else FakeStream()

        def close():
            docker.closed += 1

        return SimpleNamespace(containers=SimpleNamespace(list=listed, get=get),
                               events=events, close=close)

    monkeypatch.setattr(runtime, "docker", SimpleNamespace(from_env=from_env))
    now = [1000.0]
    wall = [1_700_000_000.5]
    monkeypatch.setattr(container_watch, "time",
                        SimpleNamespace(monotonic=lambda: now[0], time=lambda: wall[0]))
    return SimpleNamespace(lm=lm, mod=container_watch, docker=docker, now=now, wall=wall)


def _metrics(watch):
    r = watch.lm.client.get("/metrics")
    assert r.status_code == 200, r.text
    return r.text


def _samples(text, name):
    """{container name: value} of one per-container family."""
    return {m.group(1): int(m.group(2))
            for m in re.finditer(rf'^{name}\{{name="([^"]*)"\}} (\d+)$', text, re.M)}


def _read_events(watch, *events, **stream):
    watch.docker.streams.append(FakeStream(events, **stream))
    watch.mod.read_events(threading.Event())


# ── restart counts ───────────────────────────────────────────────────────────

def test_nothing_read_yet(watch):
    text = _metrics(watch)
    assert "\nloadout_container_state_available 0\n" in text
    assert "\nloadout_container_oom_events_available 0\n" in text
    assert not _samples(text, "loadout_container_restarts_total")
    assert not _samples(text, "loadout_container_oom_events_total")


def test_counts_of_every_container(watch):
    watch.mod.check_once()
    text = _metrics(watch)
    assert "\nloadout_container_state_available 1\n" in text
    assert "# TYPE loadout_container_restarts_total counter\n" in text
    assert _samples(text, "loadout_container_restarts_total") == {
        "vllm-4gpu": 4, "axolotl": 0, "grafana": 0}
    assert watch.docker.timeouts == [watch.mod.DOCKER_TIMEOUT_SECONDS]
    assert watch.docker.closed == 1


def test_scrape_does_not_ask_docker(watch):
    watch.mod.check_once()
    _metrics(watch)
    _metrics(watch)
    assert len(watch.docker.timeouts) == 1


def test_a_count_docker_did_not_give_has_no_restart_series(watch):
    watch.docker.containers = [FakeContainer("odd", None)]
    watch.mod.check_once()
    text = _metrics(watch)
    assert not _samples(text, "loadout_container_restarts_total")
    assert _samples(text, "loadout_container_oom_events_total") == {"odd": 0}


def test_container_removed_during_the_read_is_left_out(watch):
    watch.docker.gone = {"grafana"}
    watch.mod.check_once()
    assert set(watch.mod.restarts()) == {"vllm-4gpu", "axolotl"}


def test_failed_read_keeps_the_last_one_until_it_is_stale(watch):
    watch.mod.check_once()
    watch.docker.error = RuntimeError("daemon down")
    watch.now[0] += watch.mod.STALE_SECONDS
    watch.mod.check_once()
    assert watch.mod.restarts()["vllm-4gpu"] == 4

    watch.now[0] += 1
    assert watch.mod.restarts() is None
    text = _metrics(watch)
    assert "\nloadout_container_state_available 0\n" in text
    assert not _samples(text, "loadout_container_restarts_total")


def test_list_error_is_docker_unavailable(watch, monkeypatch):
    from api import runtime

    def broken(*_args):
        raise OSError("socket closed")

    monkeypatch.setattr(runtime, "list_inspected", broken)
    with pytest.raises(runtime.DockerUnavailable, match="socket closed"):
        runtime.restart_counts(timeout=1)
    assert watch.docker.closed == 1


# ── oom events ───────────────────────────────────────────────────────────────

def test_events_are_counted_per_container_and_zero_for_the_others(watch):
    watch.mod.check_once()
    _read_events(watch, oom("axolotl", 1), oom("axolotl", 2), oom("gone-since", 3))
    text = _metrics(watch)
    assert "# TYPE loadout_container_oom_events_total counter\n" in text
    assert _samples(text, "loadout_container_oom_events_total") == {
        "vllm-4gpu": 0, "axolotl": 2, "grafana": 0, "gone-since": 1}
    since, decode, filters = watch.docker.asked[0]
    assert (since, decode) == (None, True)
    assert filters == {"type": "container", "event": "oom"}


def test_count_outlives_the_restart_and_a_failed_container_read(watch):
    _read_events(watch, oom("vllm-4gpu", 1))
    watch.docker.containers = [FakeContainer("vllm-4gpu", 0)]     # recreated
    watch.mod.check_once()
    assert _samples(_metrics(watch), "loadout_container_oom_events_total") == {"vllm-4gpu": 1}
    watch.now[0] += watch.mod.STALE_SECONDS + 1
    assert _samples(_metrics(watch), "loadout_container_oom_events_total") == {"vllm-4gpu": 1}


def test_following_only_while_the_stream_is_open(watch):
    seen = []
    _read_events(watch, during=lambda: seen.append(_metrics(watch)))
    assert "\nloadout_container_oom_events_available 1\n" in seen[0]
    assert "\nloadout_container_oom_events_available 0\n" in _metrics(watch)
    assert watch.docker.closed == 1


def test_reconnect_replays_from_the_end_of_the_last_one_without_counting_twice(watch):
    _read_events(watch, oom("axolotl", 7))
    watch.wall[0] += 60
    _read_events(watch, oom("axolotl", 7), oom("axolotl", 8))
    assert watch.docker.asked[1][0] == 1_700_000_000
    assert watch.mod.oom_events() == {"axolotl": 2}


def test_event_without_a_name_is_ignored_and_one_without_a_time_counts(watch):
    _read_events(watch, {"Action": "oom"}, {"Actor": {"Attributes": {}}},
                 {"Actor": {"Attributes": {"name": "n8n"}}})
    assert watch.mod.oom_events() == {"n8n": 1}


def test_names_are_bounded_and_the_longest_quiet_one_goes(watch, monkeypatch):
    monkeypatch.setattr(watch.mod, "MAX_OOM_NAMES", 2)
    _read_events(watch, oom("a", 1), oom("b", 2), oom("a", 3), oom("c", 4))
    assert watch.mod.oom_events() == {"a": 2, "c": 1}


@pytest.mark.parametrize("where", ["client", "events"])
def test_no_stream_is_docker_unavailable(watch, where):
    from api import runtime
    setattr(watch.docker, "error" if where == "client" else "events_error", RuntimeError("no"))
    with pytest.raises(runtime.DockerUnavailable):
        watch.mod.read_events(threading.Event())
    assert not watch.mod.following_oom_events()
    assert watch.docker.closed == (0 if where == "client" else 1)


def test_stopped_while_connecting_does_not_read(watch):
    stream = FakeStream([oom("a", 1)])
    watch.docker.streams.append(stream)
    stop = threading.Event()
    stop.set()
    watch.mod.read_events(stop)
    assert watch.mod.oom_events() == {}
    assert stream.closed.is_set()


def test_events_are_followed_again_after_an_error(watch, monkeypatch, caplog):
    monkeypatch.setattr(watch.mod, "EVENT_RECONNECT_SECONDS", 0)
    stop = threading.Event()
    watch.docker.streams += [FakeStream([oom("a", 1)], error=ValueError("bad chunk")),
                             FakeStream([oom("a", 2)], during=stop.set)]
    watch.mod._follow(stop)
    assert watch.mod.oom_events() == {"a": 2}
    assert "container oom events not followed: ValueError: bad chunk" in caplog.text


# ── start and stop ───────────────────────────────────────────────────────────

def test_stop_closes_the_stream_and_ends_the_thread(watch):
    stream = FakeStream(hold=True)
    watch.docker.streams.append(stream)

    async def run():
        watch.mod.start()
        assert await asyncio.to_thread(stream.reading.wait, 10)
        assert watch.mod.following_oom_events()
        await watch.mod.stop()

    asyncio.run(run())
    watch.mod._thread.join(10)
    assert not watch.mod._thread.is_alive()
    assert stream.closed.is_set() and not watch.mod.following_oom_events()


def test_watch_reads_at_once_and_survives_a_bad_pass(watch, monkeypatch, caplog):
    passes = []

    def check_once():
        passes.append(1)
        if len(passes) == 1:
            raise ValueError("unexpected")

    monkeypatch.setattr(watch.mod, "check_once", check_once)
    monkeypatch.setattr(watch.mod, "WATCH_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(watch.mod, "_follow", lambda stop: None)

    async def run():
        watch.mod.start()
        for _ in range(1000):
            if len(passes) >= 2:
                break
            await asyncio.sleep(0.005)
        await watch.mod.stop()

    asyncio.run(run())
    assert len(passes) >= 2
    assert "container watch failed" in caplog.text


def test_watch_starts_and_stops_with_the_app(lm):
    for hooks, name in ((lm.main.app.router.on_startup, "_start_container_watch"),
                        (lm.main.app.router.on_shutdown, "_stop_container_watch")):
        assert any(h.__name__ == name for h in hooks)
