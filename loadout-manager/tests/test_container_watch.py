"""
loadout_container_restarts_total / loadout_container_oom_killed on /metrics, and
the watch that reads them from Docker (api/container_watch.py). ContainerRestartLoop
and ContainerOOMKilled (configs/prometheus/alerts.yml) alert on them; promtool
covers the rules.

Docker is a fake. Not proven here: what a real Engine puts in RestartCount and
State.OOMKilled (host check; see the PR).
"""

import asyncio
import re
from types import SimpleNamespace

import pytest

import docker_fakes


class FakeContainer:
    def __init__(self, name, restarts, oom):
        self.name = name
        self.status = "running"
        self.attrs = {"RestartCount": restarts, "State": {"OOMKilled": oom}}


@pytest.fixture
def watch(lm, monkeypatch):
    from api import container_watch, runtime
    docker = SimpleNamespace(error=None, gone=set(), timeouts=[], closed=0, containers=[
        FakeContainer("vllm-4gpu", 4, False), FakeContainer("axolotl", 0, True),
        FakeContainer("grafana", 0, False)])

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

        def close():
            docker.closed += 1

        return SimpleNamespace(containers=SimpleNamespace(list=listed, get=get), close=close)

    monkeypatch.setattr(runtime, "docker", SimpleNamespace(from_env=from_env))
    now = [1000.0]
    monkeypatch.setattr(container_watch, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return SimpleNamespace(lm=lm, mod=container_watch, docker=docker, now=now)


def _metrics(watch):
    r = watch.lm.client.get("/metrics")
    assert r.status_code == 200, r.text
    return r.text


def _samples(text, name):
    """{container name: value} of one per-container family."""
    return {m.group(1): int(m.group(2))
            for m in re.finditer(rf'^{name}\{{name="([^"]*)"\}} (\d+)$', text, re.M)}


def test_nothing_read_yet(watch):
    text = _metrics(watch)
    assert "\nloadout_container_state_available 0\n" in text
    assert not _samples(text, "loadout_container_restarts_total")
    assert not _samples(text, "loadout_container_oom_killed")


def test_counts_and_flags_of_every_container(watch):
    watch.mod.check_once()
    text = _metrics(watch)
    assert "\nloadout_container_state_available 1\n" in text
    assert "# TYPE loadout_container_restarts_total counter\n" in text
    assert _samples(text, "loadout_container_restarts_total") == {
        "vllm-4gpu": 4, "axolotl": 0, "grafana": 0}
    assert _samples(text, "loadout_container_oom_killed") == {
        "vllm-4gpu": 0, "axolotl": 1, "grafana": 0}
    assert watch.docker.timeouts == [watch.mod.DOCKER_TIMEOUT_SECONDS]
    assert watch.docker.closed == 1


def test_scrape_does_not_ask_docker(watch):
    watch.mod.check_once()
    _metrics(watch)
    _metrics(watch)
    assert len(watch.docker.timeouts) == 1


def test_a_value_docker_did_not_give_has_no_series(watch):
    watch.docker.containers = [FakeContainer("odd", None, None)]
    watch.mod.check_once()
    text = _metrics(watch)
    assert not _samples(text, "loadout_container_restarts_total")
    assert not _samples(text, "loadout_container_oom_killed")


def test_container_removed_during_the_read_is_left_out(watch):
    watch.docker.gone = {"grafana"}
    watch.mod.check_once()
    assert set(watch.mod.states()) == {"vllm-4gpu", "axolotl"}


def test_failed_read_keeps_the_last_one_until_it_is_stale(watch):
    watch.mod.check_once()
    watch.docker.error = RuntimeError("daemon down")
    watch.now[0] += watch.mod.STALE_SECONDS
    watch.mod.check_once()
    assert watch.mod.states()["vllm-4gpu"] == {"restarts": 4, "oom_killed": False}

    watch.now[0] += 1
    assert watch.mod.states() is None
    text = _metrics(watch)
    assert "\nloadout_container_state_available 0\n" in text
    assert not _samples(text, "loadout_container_restarts_total")


def test_list_error_is_docker_unavailable(watch, monkeypatch):
    from api import runtime

    def broken(*_args):
        raise OSError("socket closed")

    monkeypatch.setattr(runtime, "list_inspected", broken)
    with pytest.raises(runtime.DockerUnavailable, match="socket closed"):
        runtime.restarts_and_oom(timeout=1)
    assert watch.docker.closed == 1


def test_watch_reads_at_once_and_survives_a_bad_pass(watch, monkeypatch, caplog):
    passes = []

    def check_once():
        passes.append(1)
        if len(passes) == 1:
            raise ValueError("unexpected")

    monkeypatch.setattr(watch.mod, "check_once", check_once)
    monkeypatch.setattr(watch.mod, "WATCH_INTERVAL_SECONDS", 0)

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
