"""
A Redis that still has another password than docker/.env (rotated, but the Redis
not recreated) holds back what depends on it on every path that gates on a
database, not only in a rotation (follow-up to #534, #517 and #538): Operations
restart, Update stack, rollback and a Tools start. Each names the Redis and says
to recreate it first.

docker and docker compose are FakeExec: these prove which commands are built and
in what order, not that a live docker accepts them. All values are made up.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_db_gate import (DOCKER, HEALTHY, STARTING, STOPPED, UNHEALTHY, _fake_sleep, _running,
                          _says, _update, _ups, never_created, stack)  # noqa: F401  (fixtures)
from test_db_wait_progress import STREAM, _streamed
from test_operations_api import dk  # noqa: F401  (fixture)
from test_stack_rollback import OLD, _key, _labels, _record, _runs

OLD_PASSWORD = "fake-redis-running-pw"
NEW_PASSWORD = "fake-redis-env-pw"
ENV = (f"AUTHENTIK_REDIS_PASSWORD={NEW_PASSWORD}\n"
       f"DIFY_REDIS_PASSWORD={NEW_PASSWORD}\n")
STALE = "which it depends on, still has another password than docker/.env"


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "0")


def _redis_has(api, password, container="authentik-redis"):
    """`docker inspect` of the container's environment; ``password`` is a value or
    a function returning it."""
    def rule(argv):
        if argv[:2] == ["docker", "inspect"] and "Config.Env" in argv[-2] and argv[-1] == container:
            value = password() if callable(password) else password
            return 0, [json.dumps(["PATH=/usr/bin", f"REDISCLI_AUTH={value}"])]
    api.exec.rules.append(rule)


def _stale_until_recreated(api, container, service):
    """The Redis has the old password until an `up` of ``service``."""
    _redis_has(api, lambda: NEW_PASSWORD if service in _ups(api.exec) else OLD_PASSWORD, container)


def _command(service, compose_file="compose.auth.yml"):
    return f"docker compose --env-file docker/.env -f docker/{compose_file} up -d --no-deps {service}"


def _no_password(api, caplog, *texts):
    """Neither password in an answer, a log line or the argv of a command."""
    argv = " ".join(word for call in api.exec.calls for word in call)
    for text in (*texts, caplog.text, argv):
        assert OLD_PASSWORD not in text and NEW_PASSWORD not in text


def _overlapping_waits(monkeypatch):
    """A fake pause that yields, so that two waits run side by side as they do for
    real (_fake_sleep runs one to its end before the other starts)."""
    from api import db_gate

    async def sleep(_seconds):
        await asyncio.sleep(0)
    monkeypatch.setattr(db_gate, "_sleep", sleep)


def _refused(response):
    assert response.status_code == 409, response.text
    return response.json()["detail"]["message"]


# ── Operations > Restart ─────────────────────────────────────────────────────

@pytest.fixture
def restarting(dk):
    dk.env_file.write_text(ENV)
    for name in ("authentik", "authentik-worker", "authentik-redis", "dify-api", "dify-redis"):
        dk.host.add(name, "running")
    return dk


def _restart(api, service, headers=None):
    return api.client.post("/api/operations/restart-service", json={"service": service},
                           headers=headers)


@pytest.mark.parametrize("service, redis, redis_service, compose_file", [
    ("authentik", "authentik-redis", "redis", "compose.auth.yml"),
    ("authentik-worker", "authentik-redis", "redis", "compose.auth.yml"),
    ("dify-api", "dify-redis", "dify-redis", "compose.agentic.yml"),
])
def test_restart_of_a_consumer_of_a_stale_redis_is_refused(
        restarting, caplog, service, redis, redis_service, compose_file):
    _redis_has(restarting, OLD_PASSWORD, redis)
    message = _refused(_restart(restarting, service))
    assert f"{service} was not recreated, because {redis}, {STALE}" in message
    assert f"recreate {redis} first and only then {service}" in message
    assert (f"{_command(redis_service, compose_file)} && "
            f"{_command(service, compose_file)}") in message
    assert _ups(restarting.exec) == []
    _no_password(restarting, caplog, message)


def test_following_the_hint_works(restarting):
    """The Redis itself is not held back, and once it has the new password the
    consumer is recreated."""
    _stale_until_recreated(restarting, "authentik-redis", "redis")
    assert _restart(restarting, "authentik").status_code == 409
    assert _restart(restarting, "redis").status_code == 200
    assert _restart(restarting, "authentik").status_code == 200
    assert _ups(restarting.exec) == ["redis", "authentik"]


def test_a_password_changed_during_the_database_wait_is_seen(restarting, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "40")
    _fake_sleep(monkeypatch)
    _says(restarting.exec, "authentik-postgres", STARTING, HEALTHY)

    def redis_password():
        postgres_looks = [c for c in restarting.exec.calls if c[-1] == "authentik-postgres"]
        return NEW_PASSWORD if len(postgres_looks) < 2 else OLD_PASSWORD
    _redis_has(restarting, redis_password)
    lines, result = _streamed(_restart(restarting, "authentik", STREAM))
    assert result["status"] == 409 and STALE in result["detail"]["message"]
    assert not any("is healthy; recreating" in line for line in lines)
    assert _ups(restarting.exec) == []


def test_a_redis_with_the_password_of_the_env_file_is_restarted(restarting):
    _redis_has(restarting, NEW_PASSWORD)
    assert _restart(restarting, "authentik").status_code == 200
    assert _ups(restarting.exec) == ["authentik"]


@pytest.mark.parametrize("service, expected", [
    ("authentik", ("authentik-postgres", "authentik-redis")),
    ("dify-api", ("dify-db", "dify-redis")),
])
def test_every_progress_line_names_all_current_waits(restarting, monkeypatch, service, expected):
    """The page shows only the latest line, so one line has to name both."""
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "40")
    _overlapping_waits(monkeypatch)
    for container in expected:
        _says(restarting.exec, container, UNHEALTHY)
    lines, result = _streamed(_restart(restarting, service, STREAM))
    assert result["status"] == 409
    # all but the first, sent before the second wait had begun, and the last, sent
    # when the first wait had ended
    assert len(lines) > 3
    for line in lines[1:-1]:
        assert all(f"for {c} to be healthy" in line for c in expected), lines
    assert sum(f"for {c} to be healthy" in lines[-1] for c in expected) == 1


def test_the_line_drops_a_wait_that_has_ended(restarting, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "40")
    _overlapping_waits(monkeypatch)
    _says(restarting.exec, "authentik-postgres", STARTING, HEALTHY)
    _says(restarting.exec, "authentik-redis", STARTING, STARTING, HEALTHY)
    lines, result = _streamed(_restart(restarting, "authentik", STREAM))
    assert result["status"] == 200
    assert "authentik-postgres" in lines[1] and "authentik-redis" in lines[1]
    assert lines[2] == "Waiting for authentik-redis to be healthy (up to 40 s)…"
    assert lines[3:] == ["What authentik depends on is healthy; recreating it…"]


# ── Update stack ─────────────────────────────────────────────────────────────

def test_update_holds_back_the_consumers_of_a_redis_it_could_not_recreate(stack, caplog):
    stack.env_file.write_text(ENV)
    _running(stack, "authentik", "authentik-worker", "redis")
    _redis_has(stack, OLD_PASSWORD)
    stack.exec.on(lambda a: "up" in a and a[-1] == "redis", rc=1, lines=["no space"])
    lines = _update(stack)
    assert _ups(stack.exec) == ["redis"]
    error = next(l for l in lines if l.startswith("ERROR: authentik: not applied"))
    assert f"because authentik-redis, {STALE}" in error
    assert f"{_command('redis')} && {_command('authentik')}" in error
    assert error.endswith("then run the update again.")
    assert any(l.startswith("Skipped authentik-worker") for l in lines), lines
    assert "authentik: held back, authentik-redis not recreated with the password" in lines[-1]
    _no_password(stack, caplog, "\n".join(lines))


def test_update_recreates_redis_before_what_reads_it(stack):
    """A new password reaches the Redis in the same run, so nothing is held back."""
    stack.env_file.write_text(ENV)
    _running(stack, "authentik", "authentik-worker", "redis")
    _stale_until_recreated(stack, "authentik-redis", "redis")
    lines = _update(stack)
    assert lines[-1] == "Update complete", lines
    assert _ups(stack.exec) == ["redis", "authentik", "authentik-worker"]


def test_update_leaves_the_consumers_of_a_stale_stopped_redis(stack):
    stack.env_file.write_text(ENV)
    _running(stack, "authentik")
    _says(stack.exec, "authentik-redis", STOPPED)
    _redis_has(stack, OLD_PASSWORD)
    lines = _update(stack)
    assert _ups(stack.exec) == []
    assert any("recreate authentik-redis first and only then authentik" in l for l in lines), lines


# ── Rollback ─────────────────────────────────────────────────────────────────

def test_rollback_with_a_stale_redis_changes_nothing(stack, caplog):
    from api import stack as stack_mod
    stack.env_file.write_text(ENV)
    stack.record_path = Path(stack_mod.PREVIOUS_IMAGES_PATH)
    ref = "ghcr.io/goauthentik/server:fake"
    _record(stack, "authentik", image_id=OLD, ref=ref, key=_key("authentik"))
    _labels(stack, project=stack_mod._compose_project("compose.auth.yml"), service="authentik")
    _runs(stack, image_id=OLD, ref=ref)
    _redis_has(stack, OLD_PASSWORD)
    message = _refused(stack.client.post("/api/stack/rollback/authentik"))
    assert f"authentik was not rolled back, because authentik-redis, {STALE}" in message
    assert "recreate authentik-redis first and only then roll back again" in message
    assert f"in this order: redis; or on the host: {_command('redis')})" in message
    assert _ups(stack.exec) == []
    assert not [c for c in stack.exec.calls if c[:2] == ["docker", "tag"]]
    _no_password(stack, caplog, message)


# ── Tools start ──────────────────────────────────────────────────────────────

def test_first_start_with_a_stale_redis_is_refused(never_created, caplog):
    never_created.env_file.write_text(ENV)
    _redis_has(never_created, OLD_PASSWORD)
    message = _refused(never_created.client.post("/api/services/authentik/start"))
    assert f"Cannot start authentik, because authentik-redis, {STALE}" in message
    assert "recreate authentik-redis first and only then start authentik" in message
    assert "start-all.sh" not in message
    assert _ups(never_created.exec) == []
    _no_password(never_created, caplog, message)


def test_start_of_an_existing_container_with_a_stale_redis_is_refused(never_created, monkeypatch):
    from api import services
    started = []
    container = SimpleNamespace(status="exited", start=lambda: started.append(True),
                                reload=lambda: None)
    monkeypatch.setattr(services, "_sdk_find", lambda name: container)
    never_created.env_file.write_text(ENV)
    _redis_has(never_created, OLD_PASSWORD)
    message = _refused(never_created.client.post("/api/services/authentik/start"))
    assert "recreate authentik-redis first and only then authentik" in message
    assert f"{_command('redis')} && {_command('authentik')}" in message
    assert not started
