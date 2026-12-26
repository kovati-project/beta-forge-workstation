"""
A container that keeps dying under its restart policy is never "exited": Docker
shows it as "restarting" between tries and "running" during each one. Until now a
start answered 200 "starting" for it, and /api/services showed it as restarting
or, between two crashes, as running. A start now fails with the end of the log,
and the list says "crash_loop".

Docker is faked. What this can NOT prove: that the real Engine zeroes
RestartCount on a manual start and reports the states modelled here.
"""

from datetime import datetime, timedelta, timezone

import pytest

from test_service_gates_and_storage_delete import FakeContainer, start, svc  # noqa: F401

NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _setup(svc, monkeypatch):
    with svc.mod._ENV_FILE.open("a") as f:
        f.write("MINIO_ROOT_PASSWORD=x\n")
    monkeypatch.setattr(svc.mod, "datetime", _FrozenDatetime)


def box(status, restarts=None, up=None, health=None, name="minio", **state):
    """A container in `status`, up for `up` seconds (a day when not said)."""
    c = FakeContainer(name, status)
    started = NOW - (timedelta(days=1) if up is None else timedelta(seconds=up))
    c.attrs["State"] = {"StartedAt": started.isoformat().replace("+00:00", "Z"), **state}
    if health:
        c.attrs["State"]["Health"] = {"Status": health}
    if restarts is not None:
        c.attrs["RestartCount"] = restarts
    return c


# ── GET /api/services and /api/services/{name} ───────────────────────────────

@pytest.mark.parametrize("container,status,detail", [
    (dict(status="restarting", restarts=5, ExitCode=1),
     "crash_loop", "restarted 5 times, last exit code 1"),
    # a clean exit is a loop too when it keeps happening
    (dict(status="restarting", restarts=5, ExitCode=0),
     "crash_loop", "restarted 5 times, last exit code 0"),
    (dict(status="restarting", restarts=5, ExitCode=137, OOMKilled=True),
     "crash_loop", "restarted 5 times, out of memory"),
    (dict(status="restarting", restarts=3), "crash_loop", "restarted 3 times"),
    # not yet a loop
    (dict(status="restarting", restarts=2, ExitCode=1), "restarting", None),
    (dict(status="restarting"), "restarting", None),
    # between two crashes it runs
    (dict(status="running", restarts=5, up=2), "crash_loop", "restarted 5 times"),
    (dict(status="running", restarts=5, up=59), "crash_loop", "restarted 5 times"),
    (dict(status="running", restarts=5, up=2, health="starting"),
     "crash_loop", "restarted 5 times"),
    # a slow crash: a model load can run for minutes before it dies
    (dict(status="running", restarts=5, up=600, health="starting"),
     "crash_loop", "restarted 5 times"),
    (dict(status="running", restarts=5, health="unhealthy"),
     "crash_loop", "restarted 5 times"),
    (dict(status="running", restarts=2, up=600, health="starting"), "running", None),
    (dict(status="running", restarts=0, health="unhealthy"), "running", None),
    # it stayed up, or its healthcheck passes: restarts of the past
    (dict(status="running", restarts=5, up=60), "running", None),
    (dict(status="running", restarts=5, up=2, health="healthy"), "running", None),
    (dict(status="running", restarts=0, up=2), "running", None),
    (dict(status="running", restarts=2, up=2), "running", None),
    # stopped by hand, or a restart policy that gave up: not looping now
    (dict(status="exited", restarts=5, ExitCode=137), "stopped", None),
], ids=["exit-1", "exit-0", "oom", "no-exit-code", "twice", "no-count", "between-crashes",
        "settle-boundary", "health-starting", "slow-load", "unhealthy",
        "slow-load-twice", "unhealthy-never-restarted", "settled", "healthy",
        "never-restarted", "two-restarts-running", "stopped"])
def test_the_list_and_the_detail_say_crash_loop(svc, container, status, detail):
    svc.install(box(**container))

    listed = svc.api.client.get("/api/services").json()["minio"]
    one = svc.api.client.get("/api/services/minio").json()

    assert (listed["status"], listed["status_detail"]) == (status, detail)
    assert (one["status"], one["status_detail"]) == (status, detail)


def test_a_restarting_container_is_inspected_on_every_poll(svc):
    """The image of a container seen once is remembered and it is not inspected
    again (test_services_poll_calls.py). That must not hide a restart count."""
    loop = box("restarting", restarts=1)
    client = svc.install(loop)
    gets = []
    real = client.get
    client.get = lambda cid: (gets.append(cid), real(cid))[1]
    first = svc.api.client.get("/api/services").json()["minio"]
    loop.attrs["RestartCount"] = 4

    second = svc.api.client.get("/api/services").json()["minio"]

    assert (first["status"], second["status"]) == ("restarting", "crash_loop")
    assert gets == [loop.id, loop.id]


def test_a_crash_looping_service_is_not_probed(svc, monkeypatch):
    """Running for a moment between two crashes: the probe's verdict would replace
    the reason."""
    from api import service_probe
    monkeypatch.setattr(service_probe, "probed", lambda name: True)
    monkeypatch.setattr(service_probe, "verdict", lambda name: "no model")
    svc.install(box("running", restarts=4, up=1, name="piper"))

    listed = svc.api.client.get("/api/services").json()["piper-tts"]

    assert (listed["status"], listed["status_detail"]) == ("crash_loop", "restarted 4 times")


# ── POST /api/services/{name}/start ──────────────────────────────────────────

class Started(FakeContainer):
    """Is `then` with `restarts` by the time it is looked at after the start. As
    with Docker, a start does nothing to a container that runs or is restarting,
    and otherwise zeroes its restart count."""

    def __init__(self, before="exited", then="running", restarts=0, old_restarts=0,
                 name="minio", **state):
        super().__init__(name, before)
        self.attrs["RestartCount"] = old_restarts
        self._then = (then, restarts, state)

    def start(self):
        self.started += 1
        if self.status not in ("running", "restarting"):
            self.status = "running"
            self.attrs["RestartCount"] = 0

    def reload(self):
        if not self.started:        # looked at before the start: as it was
            return
        then, restarts, state = self._then
        self.status = then
        self.attrs["RestartCount"] = restarts
        self.attrs["State"].update(state)


def _message(response):
    assert response.status_code == 500, response.text
    return response.json()["detail"]["message"]


def test_a_start_that_ends_in_a_restart_loop_fails_with_the_log(svc):
    svc.install(Started(then="restarting", restarts=2, ExitCode=3))

    message = _message(start(svc.api, "minio"))

    assert message.startswith("minio crashed right after starting and Docker is restarting it "
                              "(last exit code 3).")
    assert "logs of minio" in message


def test_a_crash_between_two_tries_fails_the_start_too(svc):
    """Running again when looked at: only the restart count tells."""
    svc.install(Started(then="running", restarts=1, ExitCode=0, old_restarts=1))

    message = _message(start(svc.api, "minio"))

    assert "crashed right after starting" in message and "logs of minio" in message
    assert "exit code" not in message           # Docker has zeroed it


def test_starting_a_container_that_is_already_looping_fails(svc):
    loop = Started(before="restarting", then="restarting", restarts=9, old_restarts=9, ExitCode=1)
    svc.install(loop)

    assert "crashed right after starting" in _message(start(svc.api, "minio"))


@pytest.mark.parametrize("states", [
    dict(old_restarts=7),                                       # an old loop, now fixed
    dict(before="running", restarts=4, old_restarts=4),         # already up: nothing was started
    dict(before="restarting", restarts=1, old_restarts=1),      # it recovers
], ids=["fixed", "already-running", "recovers"])
def test_old_restarts_do_not_fail_a_start(svc, states):
    svc.install(Started(**states))

    r = start(svc.api, "minio")

    assert r.status_code == 200, r.text
    assert r.json() == {"status": "starting", "service": "minio"}


def test_a_container_that_recovered_during_the_wait_is_starting(svc):
    """Restarting when it was looked up, running by the time of the start (the
    wait for its database can take minutes), with the restarts made meanwhile."""
    class Recovered(Started):
        def reload(self):
            self.status = "running"
            self.attrs["RestartCount"] = 4
    box = Recovered(before="restarting", old_restarts=1)
    svc.install(box)

    r = start(svc.api, "minio")

    assert r.status_code == 200, r.text
    assert box.started == 1


def test_another_restart_of_a_looping_container_fails_the_start(svc):
    svc.install(Started(before="restarting", then="running", restarts=2, old_restarts=1))

    assert "crashed right after starting" in _message(start(svc.api, "minio"))


@pytest.mark.parametrize("then", ["exited", "restarting"])
def test_the_crash_log_is_redacted_as_the_log_page_is(svc, then):
    """Prometheus quotes URLs whose path is a secret: not a docker/.env value, so
    only the redaction GET /logs uses hides it. All values are fake."""
    box = Started(then=then, restarts=1, name="prometheus")
    box.logs = lambda **kw: b"url=https://mimir.example.com/push/tok-9f3a err=x\n"
    svc.install(box)

    message = _message(start(svc.api, "prometheus"))

    assert "tok-9f3a" not in message
    assert "https://mimir.example.com/" in message and "err=x" in message


def test_the_crash_log_is_redacted(svc, monkeypatch):
    monkeypatch.setattr(svc.mod.secrets_api, "redact_log",
                        lambda text: text.replace("logs of", "[redacted]"))
    svc.install(Started(then="restarting", restarts=1))

    message = _message(start(svc.api, "minio"))

    assert "[redacted] minio" in message and "logs of" not in message


def test_an_unreadable_log_still_reports_the_crash(svc):
    loop = Started(then="restarting", restarts=1)

    def broken(**kw):
        raise OSError("mount /srv/private-7c1e denied")
    loop.logs = broken
    svc.install(loop)

    message = _message(start(svc.api, "minio"))

    assert message == "minio crashed right after starting and Docker is restarting it."


def test_a_batch_job_is_not_checked(svc, monkeypatch):
    monkeypatch.setattr(svc.mod, "BATCH_SERVICES", {"minio"})
    svc.install(Started(then="restarting", restarts=3))

    assert start(svc.api, "minio").status_code == 200


# ── never created: compose creates it, then the same check ───────────────────

def _create_on_up(svc, container):
    client = svc.install()

    def up(argv):
        if "up" not in argv:
            return None
        container.started = 1       # compose has started it
        client._c.append(container)
        return 0, []
    svc.api.exec.rules.append(up)


def test_a_new_container_that_loops_fails_the_start(svc):
    _create_on_up(svc, Started(before="running", then="restarting", restarts=2, ExitCode=1))

    message = _message(start(svc.api, "minio"))

    assert "crashed right after starting" in message and "logs of minio" in message


def test_a_new_container_that_crashed_once_fails_the_start(svc):
    """compose has started it by the time it is first looked at, so it is not one
    that was running before."""
    _create_on_up(svc, Started(before="running", then="running", restarts=1))

    assert "crashed right after starting" in _message(start(svc.api, "minio"))


def test_a_new_container_that_stays_up_is_starting(svc):
    _create_on_up(svc, Started(before="running", then="running"))

    r = start(svc.api, "minio")

    assert r.status_code == 200, r.text


def test_a_new_batch_job_is_not_checked(svc, monkeypatch):
    monkeypatch.setattr(svc.mod, "BATCH_SERVICES", {"minio"})
    _create_on_up(svc, Started(before="running", then="exited"))

    assert start(svc.api, "minio").status_code == 200


def test_a_check_that_cannot_be_made_does_not_fail_what_compose_started(svc, caplog):
    new = Started(before="running")

    def gone():
        raise OSError("socket closed")
    new.reload = gone
    _create_on_up(svc, new)

    r = start(svc.api, "minio")

    assert r.status_code == 200, r.text
    assert "Cannot check minio after its start" in caplog.text
