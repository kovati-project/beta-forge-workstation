"""
One lifecycle action at a time per service (api/service_locks.py), and what the
API allows per class of service.

The requests run concurrently on one event loop (httpx.ASGITransport). The
"Docker" call of the action under test is parked on an Event, so the second
request arrives while the first is known to be in the middle of it. Nothing
talks to Docker: the SDK client is a fake and every subprocess is FakeExec.
"""

import asyncio
import re
import threading
from pathlib import Path

import pytest

from test_no_fabricated_data import FakeDockerHost, dk  # noqa: F401  (dk is a fixture)
from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401

pytestmark = pytest.mark.anyio

LM_DIR = Path(__file__).resolve().parents[1]


class Blocking(FakeContainer):
    """A container whose start/stop blocks its worker thread until released."""

    def __init__(self, name, status="running", error=None):
        super().__init__(name, status)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.error = error

    def _block(self):
        self.entered.set()
        assert self.release.wait(10), "the test never released the fake Docker call"
        if self.error:
            raise self.error

    def start(self):
        self._block()
        super().start()

    def stop(self, timeout=10):
        self._block()
        super().stop(timeout)


async def until(predicate, what="condition"):
    for _ in range(500):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


# Bounded: without the claim a second request reaches the parked fake and would
# wait for a release that only comes after it has answered.
def post(client, name, action):
    return asyncio.wait_for(client.post(f"/api/services/{name}/{action}"), 5)


def message(response):
    return response.json()["detail"]["message"]


@pytest.fixture(autouse=True)
def no_claim_is_left_behind():
    yield
    from api import service_locks
    left = dict(service_locks._claims)
    service_locks._claims.clear()
    assert not left, f"claims not released: {left}"


@pytest.fixture
def parked(monkeypatch):
    """A container that is always released at teardown, so a failing test does
    not leave a thread blocked."""
    made = []

    def make(name, status="running", error=None):
        c = Blocking(name, status, error)
        made.append(c)
        return c
    yield make
    for c in made:
        c.release.set()


# ── start / stop against each other ─────────────────────────────────────────

@pytest.mark.parametrize("first,second,status", [
    ("start", "start", "exited"), ("start", "stop", "exited"),
    ("stop", "start", "running"), ("stop", "stop", "running"),
])
async def test_second_action_on_a_busy_service_is_409(svc, async_client, parked,
                                                       first, second, status):
    c = parked("n8n", status)
    svc.install(c)
    async with async_client as client:
        one = asyncio.ensure_future(post(client, "n8n", first))
        await until(c.entered.is_set, "the first action")
        two = await post(client, "n8n", second)
        assert two.status_code == 409, two.text
        assert message(two) == (f"n8n is busy: a {first} is in progress. "
                                f"Try again when it has finished.")
        assert two.json()["detail"]["code"] == "busy"
        c.release.set()
        assert (await one).status_code == 200
        # released on success, and before the answer is sent
        assert (await post(client, "n8n", second)).status_code == 200


async def test_another_service_is_not_blocked(svc, async_client, parked):
    c = parked("n8n")
    svc.install(c, FakeContainer("minio"))
    async with async_client as client:
        one = asyncio.ensure_future(post(client, "n8n", "stop"))
        await until(c.entered.is_set)
        assert (await post(client, "minio", "stop")).status_code == 200
        c.release.set()
        await one


async def test_the_refusal_names_the_service_as_it_was_asked_for(svc, async_client, parked):
    c = parked("piper")                                 # SERVICE_MAP: piper-tts -> piper
    svc.install(c)
    async with async_client as client:
        one = asyncio.ensure_future(post(client, "piper-tts", "stop"))
        await until(c.entered.is_set)
        two = await post(client, "piper-tts", "stop")
        assert message(two).startswith("piper-tts is busy: ")
        c.release.set()
        await one


async def test_an_error_releases_the_service(svc, async_client, parked):
    c = parked("n8n", "running", error=RuntimeError("boom"))
    svc.install(c)
    async with async_client as client:
        one = asyncio.ensure_future(post(client, "n8n", "stop"))
        await until(c.entered.is_set)
        assert (await post(client, "n8n", "start")).status_code == 409
        c.release.set()
        assert (await one).status_code == 500
        c.error = None
        assert (await post(client, "n8n", "stop")).status_code == 200


async def test_an_error_that_is_not_an_http_error_releases_the_service(svc):
    from api import service_locks

    async def work():
        raise KeyError("x")

    with pytest.raises(KeyError):
        await service_locks.run("a stop", "n8n", work)
    assert service_locks.current("n8n") is None


async def test_a_cancelled_request_keeps_the_service_until_the_docker_call_ends(svc, parked):
    """Cancelling the request cannot stop the docker SDK call in its thread, so
    the service stays claimed until that returns, and is released then."""
    from api import services, service_locks
    c = parked("n8n")
    svc.install(c)
    request = asyncio.ensure_future(services.stop_service("n8n"))
    await until(c.entered.is_set)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert service_locks.current("n8n") == "a stop"
    c.release.set()
    await until(lambda: service_locks.current("n8n") is None, "the release")
    assert c.stopped == 1


async def test_cancelling_the_action_itself_releases_the_service():
    from api import service_locks
    forever = asyncio.Event()
    finished = []
    request = asyncio.ensure_future(service_locks.run(
        "a start", "n8n", forever.wait, done=lambda: finished.append(True)))
    await until(lambda: service_locks.current("n8n") is not None)
    for task in list(service_locks._DETACHED):
        task.cancel()                                   # as at shutdown
    with pytest.raises(asyncio.CancelledError):
        await request
    assert service_locks.current("n8n") is None and finished == [True]


async def test_a_refused_claim_still_calls_done():
    from api import service_locks
    from fastapi import HTTPException
    release = service_locks.claim("a stop", "n8n")
    finished = []

    async def work():
        raise AssertionError("must not run")

    with pytest.raises(HTTPException):
        await service_locks.run("a start", "n8n", work, done=lambda: finished.append(True))
    assert finished == [True]
    release()


async def test_a_release_cannot_free_someone_elses_claim():
    from api import service_locks
    first = service_locks.claim("a stop", "n8n")
    first()
    second = service_locks.claim("a start", "n8n")
    first()
    assert service_locks.current("n8n") == "a start"
    second()


async def test_several_services_are_claimed_together_or_not_at_all():
    from api import service_locks
    from fastapi import HTTPException
    release = service_locks.claim("a stop", "authentik-worker")
    with pytest.raises(HTTPException) as refused:
        service_locks.claim("a rollback", "authentik", "authentik-worker")
    assert refused.value.detail["message"].startswith("authentik-worker is busy: a stop")
    assert service_locks.current("authentik") is None
    release()


async def test_gpu_service_keeps_switches_out_until_the_docker_call_ends(svc, lm, parked):
    """The maintenance claim must last as long as the call, not the request."""
    from api import services
    lm.make_active("inference-pair-b")
    name = next(s for s in lm.profiles["inference-pair-b"]["services"] if s == "vllm-pair-b")
    c = parked(name)
    svc.install(c)
    request = asyncio.ensure_future(services.stop_service(name))
    await until(c.entered.is_set)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert lm.main._claim_switch() is False
    c.release.set()
    await until(lambda: not lm.main._maintenance, "the maintenance release")


async def test_busy_gpu_service_does_not_leak_its_maintenance_claim(svc, lm, async_client, parked):
    lm.make_active("inference-pair-b")
    c = parked("vllm-pair-b")
    svc.install(c)
    async with async_client as client:
        one = asyncio.ensure_future(post(client, "vllm-pair-b", "stop"))
        await until(c.entered.is_set)
        two = await post(client, "vllm-pair-b", "stop")
        assert two.status_code == 409 and "is busy" in message(two)
        assert lm.main._maintenance == ["stopping vllm-pair-b"]
        c.release.set()
        await one
    assert lm.main._maintenance == []


async def test_first_start_by_compose_holds_the_service(svc, api, async_client, monkeypatch):
    from api import services
    svc.install()                                       # no container yet
    entered, release = asyncio.Event(), asyncio.Event()

    async def compose(*a, **k):
        entered.set()
        await release.wait()
        return 0, ""
    monkeypatch.setattr(services, "_compose", compose)
    async with async_client as client:
        one = asyncio.ensure_future(post(client, "n8n", "start"))
        await until(entered.is_set)
        two = await post(client, "n8n", "start")
        assert two.status_code == 409 and "a start is in progress" in message(two)
        release.set()
        assert (await one).status_code == 200


async def test_start_holds_the_service_while_it_waits_for_the_database(
        svc, async_client, monkeypatch):
    """#531: a stopped container waits for its database before `docker start`."""
    from api import db_gate, service_locks
    c = FakeContainer("n8n", "exited")
    svc.install(c)
    waiting, release = asyncio.Event(), asyncio.Event()

    async def unhealthy(*a, **k):
        waiting.set()
        await release.wait()
        return db_gate.Held(db_gate.why_held(["postgres"]), [], ["postgres"])
    monkeypatch.setattr(db_gate, "held_back", unhealthy)
    async with async_client as client:
        one = asyncio.ensure_future(post(client, "n8n", "start"))
        await asyncio.wait_for(waiting.wait(), 5)
        two = await post(client, "n8n", "stop")
        assert two.status_code == 409 and "a start is in progress" in message(two)
        release.set()
        first = await one
    assert first.status_code == 409 and "depends on postgres" in message(first)
    assert c.started == 0 and service_locks.current("n8n") is None


# ── Operations > Restart against the Tools page ──────────────────────────────

def restart(client, service):
    return asyncio.wait_for(
        client.post("/api/operations/restart-service", json={"service": service}), 5)


async def test_operations_restart_is_409_while_tools_stops_the_service(
        svc, dk, async_client, parked):
    c = parked("n8n")
    svc.install(c)
    dk.host.add("n8n", "running")
    async with async_client as client:
        stop = asyncio.ensure_future(post(client, "n8n", "stop"))
        await until(c.entered.is_set)
        r = await restart(client, "n8n")
        assert r.status_code == 409, r.text
        assert message(r).startswith("n8n is busy: a stop is in progress")
        assert dk.exec.calls == []
        c.release.set()
        assert (await stop).status_code == 200
        assert (await restart(client, "n8n")).status_code == 200


@pytest.mark.parametrize("name,service", [("n8n", "n8n"), ("piper-tts", "piper")])
async def test_tools_is_409_while_operations_restarts_the_service(
        svc, dk, async_client, monkeypatch, name, service):
    from api import operations
    c = FakeContainer(service, "running")
    svc.install(c)
    dk.host.add(service, "running")
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(entry, previous, report=None):
        entered.set()
        await release.wait()
        return {"status": "restarted"}
    monkeypatch.setattr(operations, "_recreate_and_verify", slow)
    async with async_client as client:
        first = asyncio.ensure_future(restart(client, service))
        await until(entered.is_set)
        for action in ("start", "stop"):
            r = await post(client, name, action)
            assert r.status_code == 409, r.text
            assert message(r).startswith(f"{name} is busy: a restart is in progress")
        assert (await restart(client, service)).status_code == 409
        release.set()
        assert (await first).status_code == 200
    assert (c.started, c.stopped) == (0, 0)


async def test_a_failed_restart_releases_the_service(dk, async_client):
    dk.host.add("n8n", "running")
    dk.exec.on(lambda a: "up" in a, rc=1, lines=["no"])
    async with async_client as client:
        assert (await restart(client, "n8n")).status_code == 502
        assert (await restart(client, "n8n")).status_code == 502      # not 409


# ── stack update, rollback, recreate, whisper watch ──────────────────────────

async def test_stack_update_leaves_a_busy_service_alone_and_says_so(api):
    from api import service_locks, stack
    release = service_locks.claim("a stop", "n8n")
    lines, error = await stack._apply_service("n8n", "compose.agentic.yml")
    assert lines == ["ERROR: n8n: not applied, a stop is in progress on it. "
                     "Run the update again when it has finished."]
    assert error == "n8n: held back, busy"
    assert api.exec.calls == []
    release()


async def test_stack_update_holds_the_service_it_applies(api, async_client, svc):
    from api import service_locks, stack
    held = []

    def see(argv):
        held.append((("up" in argv), service_locks.current("n8n")))
    api.exec.on(lambda a: "ps" in a, lines=["c0ffee"], effect=see)
    api.exec.on(lambda a: "up" in a, effect=see)
    await stack._apply_service("n8n", "compose.agentic.yml")
    assert held == [(False, "a stack update"), (True, "a stack update")]


async def test_a_cancelled_stack_update_releases_the_service(api, monkeypatch):
    from api import db_gate, service_locks, stack
    waiting = asyncio.Event()

    async def never(*a, **k):
        waiting.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(db_gate, "held_back", never)
    api.exec.on(lambda a: "ps" in a, lines=["c0ffee"])
    progress = stack._apply_reporting("n8n", "compose.agentic.yml", {})
    reading = asyncio.ensure_future(progress.__anext__())
    await until(waiting.is_set)
    assert service_locks.current("n8n") == "a stack update"
    reading.cancel()                                    # the client went away
    with pytest.raises(asyncio.CancelledError):
        await reading
    await progress.aclose()
    assert service_locks.current("n8n") is None


async def test_rollback_of_a_busy_service_or_companion_is_409(api, monkeypatch):
    from api import service_locks, stack
    from fastapi import HTTPException
    monkeypatch.setattr(stack, "_load_previous", lambda: {
        "compose.auth.yml:authentik": {"image_id": "sha256:1", "image_ref": "ak:1"}})
    for busy in ("authentik", "authentik-worker"):
        release = service_locks.claim("a restart", busy)
        with pytest.raises(HTTPException) as refused:
            await stack.rollback_service("authentik")
        assert refused.value.status_code == 409
        assert refused.value.detail["message"].startswith(f"{busy} is busy: a restart")
        assert api.exec.calls == []
        assert not stack._stack_lock.locked() and not api.secrets._main()._maintenance
        release()


@pytest.mark.parametrize("compose_file,service,container", [
    ("compose.storage.yml", "minio", "minio"),
    ("compose.auth.yml", "redis", "authentik-redis"),
])
async def test_recreate_after_a_change_waits_for_the_service(api, monkeypatch, compose_file,
                                                             service, container):
    from api import service_locks
    release = service_locks.claim("a stop", container)
    slept, held = [], []

    async def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 3:
            release()
    monkeypatch.setattr(service_locks, "_sleep", sleep)
    api.exec.on(lambda a: "ps" in a or "up" in a, lines=["c0ffee"],
                effect=lambda argv: held.append(service_locks.current(container)))
    result = await api.secrets.recreate_consumers([(compose_file, service, None)])
    assert result == [{"service": service, "status": "recreated"}]
    assert len(slept) == 3
    # claimed for the "is it running" check and the `up`
    assert held == ["a recreate after a settings change"] * 2


async def test_recreate_holds_the_service_while_it_waits_for_the_database(api, monkeypatch):
    from api import db_gate, service_locks
    waiting, release = asyncio.Event(), asyncio.Event()
    held = []

    async def slow(containers, report=None, **_kw):
        if containers:
            held.append(service_locks.current("langfuse"))
            waiting.set()
            await release.wait()
        return [True] * len(containers)
    monkeypatch.setattr(db_gate, "wait_healthy", slow)
    api.exec.on(lambda a: "ps" in a, lines=["c0ffee"])
    task = asyncio.ensure_future(
        api.secrets.recreate_consumers([("compose.storage.yml", "langfuse", None)]))
    await asyncio.wait_for(waiting.wait(), 5)
    with pytest.raises(Exception) as refused:
        service_locks.claim("a stop", "langfuse")
    assert refused.value.status_code == 409
    release.set()
    assert (await asyncio.wait_for(task, 5))[0]["status"] == "recreated"
    assert held == ["a recreate after a settings change"]


async def test_recreate_after_a_change_holds_back_a_service_that_stays_busy(api, monkeypatch):
    """And what reads its password from a Redis that was not recreated."""
    from api import service_locks
    release = service_locks.claim("a start", "authentik-redis")

    async def sleep(seconds):
        pass
    monkeypatch.setattr(service_locks, "_sleep", sleep)
    api.exec.on(lambda a: "ps" in a, lines=["c0ffee"])
    results = await api.secrets.recreate_consumers([
        ("compose.auth.yml", "authentik", None), ("compose.auth.yml", "redis", None)])
    by = {r["service"]: r for r in results}
    assert by["redis"]["status"] == by["authentik"]["status"] == api.secrets.HELD_BACK
    assert by["redis"]["detail"].startswith("not recreated, a start was still in progress on it")
    assert "authentik-redis, which it depends on, was not recreated" in by["authentik"]["detail"]
    assert "recreate authentik-redis first and only then authentik" in by["authentik"]["detail"]
    assert not [c for c in api.exec.calls if "up" in c]
    assert service_locks.current("authentik-redis") == "a start"
    release()


async def test_a_busy_consumer_of_a_stale_redis_is_told_to_recreate_redis_first(api, monkeypatch):
    """#534's order also in the message for a service that stayed busy."""
    from api import db_gate, service_locks
    release = service_locks.claim("a stop", "authentik")

    async def sleep(seconds):
        pass

    async def old_password(container):
        return container == "authentik-redis"
    monkeypatch.setattr(service_locks, "_sleep", sleep)
    monkeypatch.setattr(db_gate, "has_old_password", old_password)
    (result,) = await api.secrets.recreate_consumers([("compose.auth.yml", "authentik", None)])
    assert result["status"] == api.secrets.HELD_BACK
    assert "a stop was still in progress on it" in result["detail"]
    assert "recreate authentik-redis first and only then authentik" in result["detail"]
    release()


def test_every_recreate_consumer_is_claimed_under_its_container(lm):
    """The name recreate_consumers claims is the one start, stop and restart claim."""
    from api import db_gate
    from config import COMPOSE_FILES, COMPOSE_SERVICE_NAME, MANAGED_SECRETS, SERVICE_MAP
    docker = LM_DIR.parent / "docker"
    by_compose = {(COMPOSE_FILES[n], COMPOSE_SERVICE_NAME.get(n, c)): c
                  for n, c in SERVICE_MAP.items()}
    for spec in MANAGED_SECRETS.values():
        for compose_file, service in spec["recreate"]:
            assert db_gate.container_of(docker, compose_file, service) == \
                by_compose[(compose_file, service)], (compose_file, service)


def test_one_server_process():
    """The claims (like the switch slot and the stack lock) live in one process."""
    cmd = re.search(r"^CMD (.*)$", (LM_DIR / "Dockerfile").read_text(), re.M).group(1)
    assert "uvicorn" in cmd and "--workers" not in cmd
    compose = (LM_DIR.parent / "docker" / "compose.loadout.yml").read_text()
    assert "WEB_CONCURRENCY" not in compose and "--workers" not in compose


# ── what the API allows per class of service ────────────────────────────────

SYSTEM = ["authentik", "postgres", "redis", "caddy", "open-webui", "prometheus", "grafana"]


@pytest.mark.parametrize("name", SYSTEM)
async def test_system_service_is_not_stopped(svc, async_client, name):
    from config import SERVICE_MAP
    c = FakeContainer(SERVICE_MAP[name])
    svc.install(c)
    async with async_client as client:
        r = await post(client, name, "stop")
    assert r.status_code == 409, r.text
    assert "system service" in message(r)
    assert c.stopped == 0


async def test_system_service_can_still_be_started_and_restarted(svc, dk, async_client):
    c = FakeContainer("prometheus", "exited")
    svc.install(c)
    dk.host.add("prometheus", "running")
    async with async_client as client:
        assert (await post(client, "prometheus", "start")).status_code == 200
        assert (await restart(client, "prometheus")).status_code == 200
    assert c.started == 1


@pytest.mark.parametrize("service", ["dify-web", "dify-db", "node-exporter", "alertmanager",
                                     "authentik-worker", "authentik-postgres"])
@pytest.mark.parametrize("status", ["exited", "created", "paused"])
async def test_restart_does_not_start_a_log_only_service(dk, async_client, service, status):
    dk.host.add(service, status)
    async with async_client as client:
        r = await restart(client, service)
    assert r.status_code == 409, r.text
    assert f"is {status} and is not started from here" in message(r)
    assert dk.exec.calls == []


@pytest.mark.parametrize("status", ["running", "restarting"])
async def test_restart_of_a_log_only_service_that_is_up_is_allowed(dk, async_client, status):
    dk.host.add("node-exporter", status)

    def up(argv):
        dk.host.containers["node-exporter"].status = "running"
    dk.exec.on(lambda a: "up" in a, effect=up)
    async with async_client as client:
        r = await restart(client, "node-exporter")
    assert r.status_code == 200, r.text
