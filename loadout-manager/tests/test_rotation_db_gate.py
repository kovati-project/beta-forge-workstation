"""
Secret rotation, config PATCH and a Tools start go through the same database
gate as the stack update (api/db_gate.py): nothing is recreated or started while
a database or Redis it depends on is not running and healthy, and the answer
says what was left out.

docker, docker compose and psql are FakeExec: these prove which commands are
built and in what order, not that a live docker accepts them. All values are
made up.
"""

import json
from unittest.mock import MagicMock

import pytest
import yaml

from test_db_gate import (DOCKER, HEALTHY, STARTING, STOPPED, UNHEALTHY, _fake_sleep, _is_state,
                          _says, _state_checks, _ups)

ENV = ("AUTHENTIK_PG_PASSWORD=ak-pg-old\n"
       "AUTHENTIK_REDIS_PASSWORD=ak-redis-old\n"
       "JUPYTER_TOKEN=jupyter-old\n")
AUTHENTIK = ("redis", "authentik", "authentik-worker")


@pytest.fixture
def host(api, monkeypatch):
    """Every database container exists and runs; no wait unless a test sets one."""
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "0")
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"] and "Running" in a[-2],
                lines=["true"])
    api.env_file.write_text(ENV)
    return api


def _running(api, *services):
    api.exec.on(lambda a: "ps" in a and a[-1] in services, lines=["c0ffee"])


def _up_at(api, service):
    return next(i for i, c in enumerate(api.exec.calls) if "up" in c and c[-1] == service)


def _commands(*services):
    return " && ".join(_command(s) for s in services)


def _by_service(body):
    return {s["service"]: s for s in body["services"]}


def _rotate(api, key):
    r = api.client.post(f"/api/secrets/{key}/rotate")
    assert r.status_code == 200, r.text
    return r.json()


def _alters(api):
    return [p.input for a, p in api.exec.procs if "psql" in a]


# ── rotation ────────────────────────────────────────────────────────────────

def test_authentik_waits_for_the_redis_that_was_just_recreated(host, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "4")
    slept = _fake_sleep(monkeypatch)
    _running(host, *AUTHENTIK)
    _says(host.exec, "authentik-redis", STARTING, HEALTHY)
    body = _rotate(host, "AUTHENTIK_REDIS_PASSWORD")
    assert body["status"] == "rotated" and slept == [2]
    check = next(i for i, c in enumerate(host.exec.calls) if _is_state(c, "authentik-redis"))
    assert _up_at(host, "redis") < check < _up_at(host, "authentik") < _up_at(host, "authentik-worker")


def test_authentik_is_held_back_while_its_redis_is_unhealthy(host, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "4")
    slept = _fake_sleep(monkeypatch)
    _running(host, *AUTHENTIK)
    _says(host.exec, "authentik-redis", UNHEALTHY)
    body = _rotate(host, "AUTHENTIK_REDIS_PASSWORD")
    assert _ups(host.exec) == ["redis"]
    assert body["status"] == "partial"
    services = _by_service(body)
    assert services["redis"]["status"] == "recreated"
    for name in ("authentik", "authentik-worker"):
        assert services[name]["status"] == "held back"
        detail = services[name]["detail"]
        assert "authentik-redis" in detail and "old value" in detail
        assert detail.endswith(f"compose.auth.yml up -d --no-deps {name}`")
    assert "ak-redis-old" not in host.env_file.read_text()
    assert slept == [2, 2]      # waited for once, not once per service


@pytest.mark.parametrize("answer", [UNHEALTHY, STOPPED, None],
                         ids=["unhealthy", "stopped", "no container"])
def test_a_database_password_is_saved_but_its_consumers_held_back(host, answer):
    _running(host, "authentik", "authentik-worker")
    _says(host.exec, "authentik-postgres", answer)
    body = _rotate(host, "AUTHENTIK_PG_PASSWORD")
    assert body["status"] == "partial" and _ups(host.exec) == []
    assert [s["status"] for s in body["services"]] == ["held back", "held back"]
    # the role and docker/.env still agree
    new = host.secrets.read_env(host.env_file)["AUTHENTIK_PG_PASSWORD"]
    assert new != "ak-pg-old" and len(_alters(host)) == 1 and f"PASSWORD '{new}';" in _alters(host)[0]
    assert new not in str(body)
    assert [d["container"] for d in body["recreate_by_hand"]] == ["authentik-postgres"]


def test_nothing_is_recreated_when_the_redis_recreate_fails(host):
    """A healthy Redis that was not recreated still has the old password."""
    _running(host, *AUTHENTIK)
    host.exec.on(lambda a: "up" in a and a[-1] == "redis", rc=1, lines=["no space"])
    body = _rotate(host, "AUTHENTIK_REDIS_PASSWORD")
    assert _ups(host.exec) == ["redis"] and body["status"] == "partial"
    services = _by_service(body)
    assert services["redis"]["status"] == "error"
    assert services["authentik"]["status"] == "held back"
    assert "authentik-redis, which it depends on, was not recreated" in services["authentik"]["detail"]


# ── a Redis left with the old password ──────────────────────────────────────

def _redis_has(api, password, container="authentik-redis"):
    """`docker inspect` of the container's environment; ``password`` is a value or
    a function returning it."""
    def rule(argv):
        if argv[:2] == ["docker", "inspect"] and "Config.Env" in argv[-2] and argv[-1] == container:
            value = password() if callable(password) else password
            return 0, [json.dumps(["PATH=/usr/bin", f"REDISCLI_AUTH={value}"])]
    api.exec.rules.append(rule)


def _command(service):
    return f"docker compose --env-file docker/.env -f docker/compose.auth.yml up -d --no-deps {service}"


def test_the_hint_says_to_recreate_the_redis_first(host):
    _running(host, *AUTHENTIK)
    host.exec.on(lambda a: "up" in a and a[-1] == "redis", rc=1, lines=["no space"])
    services = _by_service(_rotate(host, "AUTHENTIK_REDIS_PASSWORD"))
    for name in ("authentik", "authentik-worker"):
        detail = services[name]["detail"]
        assert "recreate authentik-redis first and only then authentik and authentik-worker" in detail
        assert _commands("redis", "authentik", "authentik-worker") in detail


def test_a_failed_redis_recreate_is_still_seen_by_the_next_rotation(host, caplog):
    _running(host, *AUTHENTIK)
    _redis_has(host, "ak-redis-old")
    host.exec.on(lambda a: "up" in a and a[-1] == "redis", rc=1, lines=["no space"])
    _rotate(host, "AUTHENTIK_REDIS_PASSWORD")
    host.exec.calls.clear()

    body = _rotate(host, "AUTHENTIK_PG_PASSWORD")
    assert body["status"] == "partial" and _ups(host.exec) == []
    for name in ("authentik", "authentik-worker"):
        s = _by_service(body)[name]
        assert s["status"] == "held back"
        assert "authentik-redis, which it depends on, still has another password" in s["detail"]
        assert _commands("redis", "authentik", "authentik-worker") in s["detail"]
    new = host.secrets.read_env(host.env_file)["AUTHENTIK_REDIS_PASSWORD"]
    for secret in ("ak-redis-old", new):
        assert secret not in str(body) and secret not in caplog.text


def test_a_redis_with_the_password_of_the_env_file_holds_nothing_back(host):
    _running(host, *AUTHENTIK)
    _redis_has(host, lambda: host.secrets.read_env(host.env_file)["AUTHENTIK_REDIS_PASSWORD"])
    assert _rotate(host, "AUTHENTIK_REDIS_PASSWORD")["status"] == "rotated"
    assert _rotate(host, "AUTHENTIK_PG_PASSWORD")["status"] == "rotated"


def test_a_stale_and_stopped_redis_is_to_be_recreated_first(host):
    _running(host, "authentik")
    _says(host.exec, "authentik-redis", STOPPED)
    _redis_has(host, "ak-redis-old")
    s = _by_service(_rotate(host, "AUTHENTIK_REDIS_PASSWORD"))["authentik"]
    assert s["status"] == "held back"
    assert f"{_command('redis')} && {_command('authentik')}" in s["detail"]


def test_a_stale_redis_and_an_unhealthy_database_are_both_named(host):
    _running(host, "authentik")
    _says(host.exec, "authentik-postgres", UNHEALTHY)
    _redis_has(host, "ak-redis-other")
    detail = _by_service(_rotate(host, "AUTHENTIK_PG_PASSWORD"))["authentik"]["detail"]
    assert "authentik-redis, which" in detail and "docker logs authentik-postgres" in detail


@pytest.mark.parametrize("value", ["${OTHER}", '"fake\\apw"'])
def test_a_redis_password_only_compose_resolves_is_not_compared(host, value):
    host.env_file.write_text(f"AUTHENTIK_PG_PASSWORD=ak-pg-old\nAUTHENTIK_REDIS_PASSWORD={value}\n")
    _running(host, "authentik")
    _redis_has(host, "fake-resolved")
    assert _rotate(host, "AUTHENTIK_PG_PASSWORD")["status"] == "rotated"


def test_every_waited_for_redis_has_its_password_compared(api):
    from api import db_gate
    assert set(db_gate.REDIS_PASSWORD_KEYS) == {
        db_gate.container_of(DOCKER, f, s) for f, s in db_gate.WAIT_ONLY}
    for f, s in db_gate.WAIT_ONLY:
        key = db_gate.REDIS_PASSWORD_KEYS[db_gate.container_of(DOCKER, f, s)]
        env = yaml.safe_load((DOCKER / f).read_text())["services"][s]["environment"]
        assert any(e.startswith(f"REDISCLI_AUTH=${{{key}") for e in env)


def test_a_stopped_consumer_is_not_recreated_and_waits_for_nothing(host):
    body = _rotate(host, "AUTHENTIK_REDIS_PASSWORD")
    assert body["status"] == "rotated" and _state_checks(host.exec) == []
    assert {s["status"] for s in body["services"]} == {"not running"}


def test_rotate_all_recreates_redis_before_what_reads_it(host):
    _running(host, *AUTHENTIK)
    r = host.client.post("/api/secrets/rotate-all")
    assert r.status_code == 200 and r.json()["status"] == "rotated", r.text
    assert _up_at(host, "redis") < _up_at(host, "authentik")


def test_rotate_all_says_what_was_applied_and_what_held_back(host):
    host.env_file.write_text(ENV + "MINIO_ROOT_PASSWORD=minio-old\n")
    _running(host, "minio", "authentik")
    _says(host.exec, "authentik-postgres", UNHEALTHY)
    body = host.client.post("/api/secrets/rotate-all").json()
    assert body["status"] == "partial" and body["failed"] == []
    services = _by_service(body)
    assert services["minio"]["status"] == "recreated"
    assert services["authentik"]["status"] == "held back"
    assert _ups(host.exec) == ["minio"]


# ── PATCH /api/config/{key} ─────────────────────────────────────────────────

@pytest.fixture
def affects_langfuse(host, lm, monkeypatch):
    """No setting of the real schema affects a service with a database; one might."""
    from api import config as config_api
    monkeypatch.setitem(config_api.CONFIG_SCHEMA_MAP["JUPYTER_TOKEN"], "affects",
                        ["langfuse", "jupyterlab"])
    _running(host, "langfuse", "jupyterlab")
    return host


def test_config_patch_holds_back_and_says_what_was_applied(affects_langfuse):
    host = affects_langfuse
    _says(host.exec, "postgres", UNHEALTHY)
    r = host.client.patch("/api/config/JUPYTER_TOKEN", json={"value": "jupyter-new"})
    assert r.status_code == 502
    message = r.json()["detail"]["message"]
    assert "saved to docker/.env but not applied: langfuse: not recreated" in message
    assert "depends on postgres" in message and message.endswith("Applied to: jupyterlab")
    assert "jupyter-new" not in r.text
    assert _ups(host.exec) == ["jupyterlab"]
    assert "JUPYTER_TOKEN=jupyter-new" in host.env_file.read_text()


def test_config_patch_applies_once_the_database_is_healthy(affects_langfuse, monkeypatch):
    host = affects_langfuse
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "4")
    _fake_sleep(monkeypatch)
    _says(host.exec, "postgres", STARTING, HEALTHY)
    r = host.client.patch("/api/config/JUPYTER_TOKEN", json={"value": "jupyter-new"})
    assert r.status_code == 200, r.text
    assert _ups(host.exec) == ["langfuse", "jupyterlab"]


# ── POST /api/services/{name}/start ─────────────────────────────────────────

@pytest.fixture
def tools(host, monkeypatch):
    """A container that exists, in the status the test gives it."""
    from api import services
    monkeypatch.setattr(services, "docker_client", object())
    monkeypatch.setattr(services, "_COMPOSE_DIR", DOCKER)
    monkeypatch.setattr(services, "_missing_secrets", lambda name: [])

    def container(status):
        c = MagicMock(status=status)
        c.start.side_effect = lambda: setattr(c, "status", "running")
        monkeypatch.setattr(services, "_sdk_find", lambda name: c)

        async def no_pause(seconds):
            pass
        monkeypatch.setattr(services.asyncio, "sleep", no_pause)
        return c
    host.container = container
    return host


@pytest.mark.parametrize("status", ["exited", "created", "restarting"])
@pytest.mark.parametrize("answer", [UNHEALTHY, STOPPED], ids=["unhealthy", "stopped"])
def test_start_of_an_existing_container_is_refused_without_its_database(tools, status, answer):
    c = tools.container(status)
    _says(tools.exec, "authentik-postgres", answer)
    r = tools.client.post("/api/services/authentik/start")
    assert r.status_code == 409
    message = r.json()["detail"]["message"]
    assert "Cannot start authentik" in message and "authentik-postgres" in message
    assert not c.start.called and _ups(tools.exec) == []


def test_start_of_an_existing_container_with_healthy_databases(tools):
    c = tools.container("exited")
    r = tools.client.post("/api/services/authentik/start")
    assert r.status_code == 200, r.text
    assert c.start.called
    assert [a[-1] for a in _state_checks(tools.exec)] == ["authentik-postgres", "authentik-redis"]


@pytest.mark.parametrize("name, status", [("authentik", "running"), ("postgres", "exited")])
def test_start_waits_for_nothing_when_running_or_itself_a_database(tools, name, status):
    c = tools.container(status)
    r = tools.client.post(f"/api/services/{name}/start")
    assert r.status_code == 200, r.text
    assert c.start.called and _state_checks(tools.exec) == []
