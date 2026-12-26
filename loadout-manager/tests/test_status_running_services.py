"""GET /status asks what runs through the Docker SDK, not a `docker ps` process.

It is asked only while a service of the active loadout is left out, but then on
every poll of every open tab. The answers are the same as before: what the
report says while Docker is down, slow or restarting is covered in
test_loadout_opt_out.py; here, what reaches Docker.
"""

import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from api import runtime
from docker_fakes import sparse_entry

# taken before the `lm` fixture answers it from FakeDocker
REAL_RUNNING_NAMES = runtime.running_names

LEFT_OUT = {"service": "label-studio", "reason": "left out"}


class Daemon:
    """A Docker daemon behind docker.from_env(). A client only works with the
    daemon it connected to: after a restart its connections are dead."""

    def __init__(self, *running):
        self.containers = [SimpleNamespace(name=n, status="running") for n in running]
        self.up, self.generation = True, 0
        self.list_error = None
        self.close_error = None
        self.gate = None                # a Barrier every list waits at
        self.clients, self.lists, self.inspected = [], [], []

    def restart(self):
        self.up, self.generation = True, self.generation + 1

    def from_env(self, **options):
        if not self.up:
            raise ConnectionRefusedError("Cannot connect to the Docker daemon")
        client = SimpleNamespace(options=options, closed=False)
        generation = self.generation

        def check():
            if client.closed or not self.up or generation != self.generation:
                raise ConnectionResetError("Connection aborted")

        def list_(**kwargs):
            check()
            if self.gate is not None:
                self.gate.wait()
            self.lists.append(kwargs)
            if self.list_error is not None:
                raise self.list_error
            wanted = (kwargs.get("filters") or {}).get("status")
            return [sparse_entry(c) for c in self.containers
                    if (c.status == wanted if wanted else kwargs.get("all") or c.status == "running")]

        def close():
            client.closed = True
            if self.close_error is not None:
                raise self.close_error

        client.containers = SimpleNamespace(list=list_, get=self.inspected.append)
        client.close = close
        self.clients.append(client)
        return client


@pytest.fixture
def daemon(lm, monkeypatch):
    d = Daemon("kohya")
    monkeypatch.setattr(runtime.docker, "from_env", d.from_env)
    monkeypatch.setattr(runtime, "running_names", REAL_RUNNING_NAMES)
    lm.make_active("training-lora-image")
    lm.state["skipped_services"] = [dict(LEFT_OUT)]
    return d


def reported(h):
    r = h.client.get("/status")
    assert r.status_code == 200, r.text
    return [e["service"] for e in r.json()["skipped_services"]]


def test_one_list_of_the_running_containers_and_no_process(lm, daemon):
    daemon.containers += [SimpleNamespace(name="label-studio", status="restarting"),
                          SimpleNamespace(name="grafana", status="running")]

    assert runtime.running_names(timeout=5) == {"kohya", "grafana"}
    assert reported(lm) == ["label-studio"]

    assert daemon.lists == [{"sparse": True, "filters": {"status": "running"}}] * 2
    assert daemon.inspected == []
    assert [c.options for c in daemon.clients] == [{"timeout": 5}] * 2
    assert all(c.closed for c in daemon.clients)
    assert not [c for c in lm.docker.calls if c.cmd[0] == "docker"]


def test_a_restarted_daemon_is_read_at_the_next_poll(lm, daemon):
    assert reported(lm) == ["label-studio"]

    daemon.restart()
    daemon.containers.append(SimpleNamespace(name="label-studio", status="running"))

    assert reported(lm) == []
    assert lm.main._skipped_ps_failed_at is None


@pytest.mark.parametrize("fault", ["down", "slow"])
def test_docker_down_or_too_slow_keeps_the_report_and_is_asked_again_later(
        lm, daemon, monkeypatch, fault):
    daemon.containers.append(SimpleNamespace(name="label-studio", status="running"))
    if fault == "down":
        daemon.up = False
    else:
        daemon.list_error = TimeoutError("Read timed out. (read timeout=5)")
    clock = [1000.0]

    with monkeypatch.context() as m:     # the clock is time's own, so restored early
        m.setattr(lm.main.time, "monotonic", lambda: clock[0])
        assert lm.main._running_for_skipped() is None
        daemon.restart()
        daemon.list_error = None
        asked = len(daemon.lists)

        assert lm.main._running_for_skipped() is None         # not yet
        assert len(daemon.lists) == asked

        clock[0] += lm.main.SKIPPED_PS_RETRY_S
        assert lm.main._running_for_skipped() == {"kohya", "label-studio"}

    assert all(c.closed for c in daemon.clients)


@pytest.mark.parametrize("fault", ["down", "slow"])
def test_status_answers_with_what_was_recorded_when_docker_cannot_say(lm, daemon, fault):
    if fault == "down":
        daemon.up = False
    else:
        daemon.list_error = TimeoutError("Read timed out. (read timeout=5)")

    assert reported(lm) == ["label-studio"]


def test_a_client_that_will_not_close_does_not_lose_the_answer(daemon):
    daemon.close_error = OSError("already gone")

    assert runtime.running_names(timeout=5) == {"kohya"}


def test_requests_at_the_same_time_do_not_share_a_client(lm, daemon):
    n = 8
    # every list waits for the others: they are all under way at once. The limit
    # only ends a deadlock, should they ever be made to take turns.
    daemon.gate = threading.Barrier(n, timeout=60)

    with ThreadPoolExecutor(n) as pool:
        answers = list(pool.map(lambda _: lm.main._running_for_skipped(), range(n)))

    assert answers == [{"kohya"}] * n
    assert len(daemon.clients) == n and all(c.closed for c in daemon.clients)


def test_reconcile_adopts_nothing_when_docker_ps_times_out(lm):
    # start-up reconcile is the one place that still runs `docker ps`
    lm.docker.rules.append(lambda c: subprocess.TimeoutExpired("docker ps", 15))

    lm.main.reconcile_state()

    assert [c.cmd[:2] for c in lm.docker.calls] == [["docker", "ps"]]
    assert lm.state["active_profile"] is None
