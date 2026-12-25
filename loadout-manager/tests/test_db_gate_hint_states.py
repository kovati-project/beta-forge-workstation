"""
The host commands for a held back service (db_gate.how_to_recreate) go by what
each container is, so that following them starts nothing that is stopped and
creates nothing (follow-up to #550, which did this for secrets.py's own hints).

docker and docker compose are FakeExec: these prove which commands are named, not
that a live docker does with them what the hint says. All values are made up.
"""

import json
from pathlib import Path

import pytest

from test_db_gate import (DOCKER, UNHEALTHY, _running, _says, _update, _ups, never_created,
                          stack)  # noqa: F401  (fixtures)
from test_operations_api import dk  # noqa: F401  (fixture)

OLD_PASSWORD = "fake-redis-running-pw"
NEW_PASSWORD = "fake-redis-env-pw"
ENV = (f"AUTHENTIK_REDIS_PASSWORD={NEW_PASSWORD}\n"
       f"AUTHENTIK_PG_PASSWORD=fake-ak-pg\n")


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "0")


def _up(service):
    return f"docker compose --env-file docker/.env -f docker/compose.auth.yml up -d --no-deps {service}"


def _no_start(service):
    return ("docker compose --env-file docker/.env -f docker/compose.auth.yml "
            f"up --no-start --no-deps --force-recreate {service}")


def _fake_host(api, **states):
    """`docker container inspect` of the status: "running" unless ``states`` (by
    compose service) says otherwise; None for no container; a tuple for a failed
    inspect. The Redis still has the old password."""
    containers = {"redis": "authentik-redis"}
    by_container = {containers.get(s.replace("_", "-"), s.replace("_", "-")): state
                    for s, state in states.items()}

    def rule(argv):
        if argv[:3] == ["docker", "container", "inspect"] and "State.Status" in argv[-2]:
            state = by_container.get(argv[-1], "running")
            if state is None:
                return 1, ["Error response from daemon: No such container: x"]
            return (state[0], [state[1]]) if isinstance(state, tuple) else (0, [state])
        if argv[:2] == ["docker", "inspect"] and "Config.Env" in argv[-2] \
                and argv[-1] == "authentik-redis":
            return 0, [json.dumps([f"REDISCLI_AUTH={OLD_PASSWORD}"])]
    api.exec.rules.insert(0, rule)


@pytest.fixture
def restarting(dk):
    """Operations > Restart of authentik, which is refused: its Redis is stale."""
    dk.env_file.write_text(ENV)
    for name in ("authentik", "authentik-worker", "authentik-redis"):
        dk.host.add(name, "running")
    return dk


def _refused(api, caplog):
    r = api.client.post("/api/operations/restart-service", json={"service": "authentik"})
    assert r.status_code == 409, r.text
    message = r.json()["detail"]["message"]
    assert "Operations" not in message and _ups(api.exec) == []
    for password in (OLD_PASSWORD, NEW_PASSWORD):
        assert password not in message and password not in caplog.text
    return message


def _hint(message):
    return message[message.index("Once that is fixed, ") + len("Once that is fixed, "):]


WHAT = "recreate authentik-redis first and only then authentik and authentik-worker"
HOW = "on the host, in this order (a stopped service stays stopped)"


@pytest.mark.parametrize("status", ["running", "restarting"])
def test_what_runs_is_applied_in_one_command_line(restarting, caplog, status):
    _fake_host(restarting, redis=status, authentik=status, authentik_worker=status)
    assert _hint(_refused(restarting, caplog)) == (
        f"{WHAT} {HOW}: `{_up('redis')} && {_up('authentik')} && {_up('authentik-worker')}`")


@pytest.mark.parametrize("status", ["exited", "created", "dead"])
def test_what_is_stopped_is_not_started(restarting, caplog, status):
    """The Redis too: a stopped one is recreated and stays stopped."""
    _fake_host(restarting, redis=status, authentik_worker=status)
    assert _hint(_refused(restarting, caplog)) == (
        f"{WHAT} {HOW}: `{_no_start('redis')} && {_up('authentik')} && "
        f"{_no_start('authentik-worker')}`")


def test_what_has_no_container_is_not_created(restarting, caplog):
    _fake_host(restarting, authentik_worker=None)
    assert _hint(_refused(restarting, caplog)) == (
        f"recreate authentik-redis first and only then authentik {HOW}: "
        f"`{_up('redis')} && {_up('authentik')}`")


def test_a_paused_container_is_left_to_the_operator(restarting, caplog):
    """`up -d` would set going again what was paused: neither command is picked,
    and each step is in backticks of its own, apart from the ", then"."""
    _fake_host(restarting, authentik_worker="paused")
    assert _hint(_refused(restarting, caplog)) == (
        f"{WHAT} {HOW}: `{_up('redis')}`, then `{_up('authentik')}`, then (authentik-worker "
        f"is paused: run `{_up('authentik-worker')}` to have it running again, or "
        f"`{_no_start('authentik-worker')}` to leave it stopped)")


@pytest.mark.parametrize("answer", [
    (1, "Cannot connect to the Docker daemon"),
    (124, "timed out after 600s; the docker operation may still complete"),
    "removing",
    "",
], ids=["daemon error", "timeout", "removing", "no status"])
def test_what_cannot_be_checked_gets_both_commands(restarting, caplog, answer):
    _fake_host(restarting, redis=answer, authentik_worker="exited")
    assert _hint(_refused(restarting, caplog)) == (
        f"{WHAT} {HOW}: (authentik-redis could not be checked: run `{_up('redis')}` for it if "
        f"it is running, `{_no_start('redis')}` if it is stopped, neither if it has no "
        f"container), then `{_up('authentik')}`, then `{_no_start('authentik-worker')}`")


def test_nothing_is_named_when_there_is_no_container_at_all(restarting, caplog):
    _fake_host(restarting, redis=None, authentik=None, authentik_worker=None)
    assert _hint(_refused(restarting, caplog)) == (
        "nothing needs to be run: authentik has no container")


def _busy(monkeypatch, action, container):
    from api import service_locks
    monkeypatch.setattr(service_locks, "_claims", {})       # released after the test
    service_locks.claim(action, container)


@pytest.mark.parametrize("status", ["running", "exited"])
def test_a_container_being_stopped_by_another_action_is_not_started(
        restarting, caplog, monkeypatch, status):
    _fake_host(restarting, authentik_worker=status)
    _busy(monkeypatch, "a stop", "authentik-worker")
    hint = _hint(_refused(restarting, caplog))
    assert hint.endswith(f"&& {_no_start('authentik-worker')}`")


@pytest.mark.parametrize("action", ["a start", "a restart", "an automatic restart"])
@pytest.mark.parametrize("status", ["exited", None])
def test_a_container_being_brought_up_is_to_be_looked_at_first(
        restarting, caplog, monkeypatch, action, status):
    _fake_host(restarting, authentik_worker=status)
    _busy(monkeypatch, action, "authentik-worker")
    hint = _hint(_refused(restarting, caplog))
    assert f"(authentik-worker had {action} in progress: run `" in hint
    assert f"`{_no_start('authentik-worker')}` if it is stopped" in hint


def test_the_action_that_is_held_back_does_not_count_as_in_progress(restarting, caplog):
    """The restart holds authentik while the hint is made; it is not going ahead."""
    _fake_host(restarting, authentik="exited")
    hint = _hint(_refused(restarting, caplog))
    assert "in progress" not in hint and _no_start("authentik") in hint


# ── the other paths that give the hint ──────────────────────────────────────

def test_update_stack(stack):
    stack.env_file.write_text(ENV)
    _running(stack, "authentik")
    _fake_host(stack, redis="exited", authentik_worker=None)
    error = next(l for l in _update(stack) if l.startswith("ERROR: authentik: not applied"))
    assert error.endswith(
        f"Once that is fixed, recreate authentik-redis first and only then authentik {HOW}: "
        f"`{_no_start('redis')} && {_up('authentik')}`; then run the update again.")
    assert _ups(stack.exec) == []


def test_tools_start_without_a_container_says_the_stopped_redis_is_needed(never_created):
    never_created.env_file.write_text(ENV)
    _fake_host(never_created, redis="exited", authentik=None, authentik_worker="exited")
    r = never_created.client.post("/api/services/authentik/start")
    assert r.status_code == 409, r.text
    assert _hint(r.json()["detail"]["message"]) == (
        "recreate authentik-redis first, then authentik-worker, and only then start authentik; "
        "on the host, in this order (a stopped service stays stopped; start authentik-redis "
        f"before you start authentik): `{_no_start('redis')} && {_no_start('authentik-worker')}`")
    assert _ups(never_created.exec) == []


@pytest.fixture
def rotating(api, monkeypatch):
    """A rotation of the database password, whose database is not healthy: the
    consumers run and are held back with no Redis to recreate first."""
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"] and "Running" in a[-2],
                lines=["true"])
    _says(api.exec, "authentik-postgres", UNHEALTHY)
    _running(api, "authentik", "authentik-worker")
    api.env_file.write_text("AUTHENTIK_PG_PASSWORD=fake-ak-pg\n")
    return api


@pytest.mark.parametrize("status, command", [
    ("running", _up("authentik")),
    ("exited", _no_start("authentik")),       # stopped since `compose ps`
])
def test_rotation_hint_without_a_redis_goes_by_the_state(rotating, status, command):
    rotating.exec.rules.insert(0, lambda a: (0, [status])
                               if "State.Status" in a[-2] and a[-1] == "authentik" else None)
    r = rotating.client.post("/api/secrets/AUTHENTIK_PG_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    by = {s["service"]: s for s in r.json()["services"]}
    assert by["authentik"]["status"] == "held back"
    assert by["authentik"]["detail"].endswith(
        f"once that is fixed, recreate authentik on the host (a stopped service stays stopped): "
        f"`{command}`")


def test_rollback(stack):
    from api import stack as stack_mod
    from test_stack_rollback import OLD, _key, _labels, _record, _runs
    stack.env_file.write_text(ENV)
    stack.record_path = Path(stack_mod.PREVIOUS_IMAGES_PATH)
    ref = "ghcr.io/goauthentik/server:fake"
    _record(stack, "authentik", image_id=OLD, ref=ref, key=_key("authentik"))
    _labels(stack, project=stack_mod._compose_project("compose.auth.yml"), service="authentik")
    _runs(stack, image_id=OLD, ref=ref)
    _fake_host(stack, redis="exited", authentik_worker=None)
    r = stack.client.post("/api/stack/rollback/authentik")
    assert r.status_code == 409, r.text
    assert _hint(r.json()["detail"]["message"]) == (
        "recreate authentik-redis first and only then roll back again; on the host (a stopped "
        "service stays stopped; start authentik-redis before you roll back again): "
        f"`{_no_start('redis')}`")
    assert _ups(stack.exec) == []
