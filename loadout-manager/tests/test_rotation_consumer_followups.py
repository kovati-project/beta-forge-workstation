"""
Follow-ups to #531: which consumers a rotation or settings change recreates, and
how the new values get into docker/.env.

A stopped container keeps the environment it was created with, so it is
recreated without being started; a restarting one counts as running; a value with
`$` is written so that compose takes it as it is; and the readability check sees
every name compose takes.

docker and docker compose are FakeExec: these prove which commands are built, not
that a live docker accepts them. All values are made up.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from test_db_gate import DOCKER, UNHEALTHY, _says, _state_checks

ENV = ("LANGFUSE_NEXTAUTH_SECRET=nextauth-old\n"
       "AUTHENTIK_PG_PASSWORD=ak-pg-old\n"
       "AUTHENTIK_REDIS_PASSWORD=ak-redis-old\n"
       "UNSLOTH_STUDIO_PASSWORD=unsloth-old\n"
       "LABEL_STUDIO_PASSWORD=ls-old\n")
LIB = Path(__file__).resolve().parents[2] / "scripts" / "lib" / "env-file.sh"


@pytest.fixture
def host(api, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "0")
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"] and "Running" in a[-2],
                lines=["true"])
    api.env_file.write_text(ENV)
    return api


AUTH_CONTAINERS = {"redis": "authentik-redis", "authentik": "authentik",
                   "authentik-worker": "authentik-worker"}


def _containers(api, **states):
    """`docker compose ps` of services whose container is in the given state
    ("running", "restarting", "exited", "created"); the others have none.
    `docker container inspect` says the same of the Authentik ones and langfuse."""
    states = {name.replace("_", "-"): state for name, state in states.items()}
    by_container = {c: states.get(s) for s, c in {**AUTH_CONTAINERS, "langfuse": "langfuse"}.items()}

    def rule(argv):
        if argv[:2] == ["docker", "compose"] and "ps" in argv:
            asked = {argv[i + 1] for i, a in enumerate(argv) if a == "--status"}
            return 0, ["c0ffee"] if states.get(argv[-1]) in asked else []
        if argv[:3] == ["docker", "container", "inspect"] and argv[-1] in by_container:
            state = by_container[argv[-1]]
            if state is None:
                return 1, ["Error: No such container"]
            if "State.Status" in argv[-2]:
                return 0, [state]
            return 0, ["true" if state in ("running", "restarting") else "false"]
    api.exec.rules.insert(0, rule)      # before the fixture's "every container runs"


def _up_d(service):
    return f"docker compose --env-file docker/.env -f docker/compose.auth.yml up -d --no-deps {service}"


def _no_start(service):
    return ("docker compose --env-file docker/.env -f docker/compose.auth.yml "
            f"up --no-start --no-deps --force-recreate {service}")


def _commands_of(detail):
    """The `up` commands of a held back result, in order."""
    return [c for block in re.findall(r"`([^`]+)`", detail)
            for c in block.split(" && ") if " up " in c]


START_REDIS = "docker compose --env-file docker/.env -f docker/compose.auth.yml start redis"
REFUSED = "its consumers cannot work and a start or restart of them is refused"
START_NOTE = f"; after that, start authentik-redis (`{START_REDIS}`): until it runs, {REFUSED}"
UNPAUSE_REDIS = "docker compose --env-file docker/.env -f docker/compose.auth.yml unpause redis"
NEEDED_NOTE = (f"; authentik-redis has to be running: while it is stopped, {REFUSED}; if it is "
               f"still paused after that, unpause it with `{UNPAUSE_REDIS}`")
PAUSED_NOTE = (f"; after that, unpause authentik-redis (`{UNPAUSE_REDIS}`) if it is still paused: "
               f"until it runs, {REFUSED}")


def _redis_keeps(api, password="ak-redis-older"):
    def inspect(argv):
        if argv[:2] == ["docker", "inspect"] and "Config.Env" in argv[-2]:
            return 0, [json.dumps([f"REDISCLI_AUTH={password}"])]
    api.exec.rules.append(inspect)


def _ups(api):
    return {c[-1]: c for c in api.exec.calls if c[:2] == ["docker", "compose"] and "up" in c}


def _by_service(body):
    return {s["service"]: s for s in body["services"]}


def _rotate(api, key):
    r = api.client.post(f"/api/secrets/{key}/rotate")
    assert r.status_code == 200, r.text
    return r.json()


def _never_starts(api):
    for call in _ups(api).values():
        assert "--no-start" in call and "-d" not in call, call
    assert not [c for c in api.exec.calls if "start" in c or "restart" in c]


# ── stopped consumers ───────────────────────────────────────────────────────

@pytest.mark.parametrize("state", ["exited", "created"])
def test_a_stopped_consumer_is_recreated_and_left_stopped(host, state):
    _containers(host, langfuse=state)
    body = _rotate(host, "LANGFUSE_NEXTAUTH_SECRET")
    call = _ups(host)["langfuse"]
    assert call[call.index("up"):] == ["up", "--no-start", "--no-deps", "--force-recreate", "langfuse"]
    _never_starts(host)
    assert body["status"] == "rotated"
    s = _by_service(body)["langfuse"]
    assert s["status"] == "recreated" and "not started" in s["detail"]


def test_a_consumer_without_a_container_is_not_created(host):
    _containers(host)
    body = _rotate(host, "LANGFUSE_NEXTAUTH_SECRET")
    assert _ups(host) == {} and body["status"] == "rotated"
    assert body["services"] == [{"service": "langfuse", "status": "not running"}]


def test_no_database_is_waited_for_to_recreate_a_stopped_consumer(host):
    """Nothing starts, and the database already has the new password."""
    _containers(host, authentik="exited", authentik_worker="exited")
    _says(host.exec, "authentik-postgres", UNHEALTHY)
    _says(host.exec, "authentik-redis", UNHEALTHY)
    body = _rotate(host, "AUTHENTIK_PG_PASSWORD")
    assert set(_ups(host)) == {"authentik", "authentik-worker"}
    _never_starts(host)
    assert _state_checks(host.exec) == [] and body["status"] == "rotated"


def test_a_stopped_stack_gets_the_new_redis_password_redis_first(host):
    _containers(host, redis="exited", authentik="exited", authentik_worker="exited")
    body = _rotate(host, "AUTHENTIK_REDIS_PASSWORD")
    assert list(_ups(host)) == ["redis", "authentik", "authentik-worker"]
    _never_starts(host)
    assert body["status"] == "rotated"


def _fail_redis(api):
    api.exec.on(lambda a: "up" in a and a[-1] == "redis", rc=1, lines=["no space"])


def test_a_stopped_consumer_of_a_redis_that_was_not_recreated_is_held_back(host):
    """The worker was never created: following the hint must not create it, nor
    start the server the operator had stopped."""
    _containers(host, redis="running", authentik="exited")
    _fail_redis(host)
    body = _rotate(host, "AUTHENTIK_REDIS_PASSWORD")
    assert list(_ups(host)) == ["redis"] and body["status"] == "partial"
    s = _by_service(body)["authentik"]
    assert s["status"] == "held back"
    assert "authentik-redis" in s["detail"] and "stopped" in s["detail"]
    assert _commands_of(s["detail"]) == [_up_d("redis"), _no_start("authentik")]
    assert "authentik-worker" not in s["detail"] and "Operations" not in s["detail"]
    assert _by_service(body)["authentik-worker"] == {"service": "authentik-worker",
                                                     "status": "not running"}


@pytest.mark.parametrize("state", ["running", "restarting"])
def test_the_hint_of_a_stopped_consumer_recreates_what_runs_and_starts_nothing_else(host, state):
    _containers(host, redis="running", authentik="exited", authentik_worker=state)
    _fail_redis(host)
    detail = _by_service(_rotate(host, "AUTHENTIK_REDIS_PASSWORD"))["authentik"]["detail"]
    assert _commands_of(detail) == [_up_d("redis"), _no_start("authentik"),
                                    _up_d("authentik-worker")]


def _uninspectable(api, *containers):
    """`docker container inspect` fails for these, for another reason than that
    there is no such container."""
    api.exec.rules.insert(0, lambda a: (1, ["Cannot connect to the Docker daemon"])
                          if a[:3] == ["docker", "container", "inspect"] and a[-1] in containers
                          else None)


def _unchecked(container, service, why="could not be checked"):
    return (f"({container} {why}: run `{_up_d(service)}` for it if it is running, "
            f"`{_no_start(service)}` if it is stopped, neither if it has no container)")


def _unchecked_redis(why="could not be checked"):
    """A Redis that something deployed reads is wanted: created where it is missing."""
    return (f"(authentik-redis {why}: run `{_up_d('redis')}` for it if it is running, paused or "
            f"has no container, `{_no_start('redis')}` and then `{START_REDIS}` if it is stopped)")


def _in_progress(container, service, action):
    return _unchecked(container, service, f"had {action} in progress")


def test_a_consumer_that_cannot_be_looked_at_stays_in_the_hint_with_both_commands(host):
    """Unlike one that does not exist: the inspect failed for another reason."""
    _containers(host, redis="running", authentik="exited", authentik_worker="running")
    _uninspectable(host, "authentik-worker")
    _fail_redis(host)
    detail = _by_service(_rotate(host, "AUTHENTIK_REDIS_PASSWORD"))["authentik"]["detail"]
    worker = _unchecked("authentik-worker", "authentik-worker")
    assert detail.endswith(f"`{_up_d('redis')}`, then `{_no_start('authentik')}`, then {worker}")
    assert " && " not in detail       # no command line that would skip the step


def test_the_hint_takes_no_running_redis_down_when_nothing_can_be_inspected(host):
    _containers(host, redis="running", authentik="exited")
    _uninspectable(host, "authentik-redis", "authentik", "authentik-worker")
    _fail_redis(host)
    detail = _by_service(_rotate(host, "AUTHENTIK_REDIS_PASSWORD"))["authentik"]["detail"]
    steps = [_unchecked_redis(), _unchecked("authentik", "authentik"),
             _unchecked("authentik-worker", "authentik-worker")]
    assert detail.endswith(", then ".join(steps) + NEEDED_NOTE)


def test_a_redis_without_a_container_is_created_for_its_stopped_consumer(host):
    _containers(host, authentik="exited")
    host.exec.rules.insert(0, lambda a: (1, ["cannot connect"])
                           if "ps" in a and a[-1] == "redis" else None)
    detail = _by_service(_rotate(host, "AUTHENTIK_REDIS_PASSWORD"))["authentik"]["detail"]
    assert detail.endswith(
        f"recreate authentik-redis first and only then authentik on the host, in this order (a "
        f"stopped service stays stopped): `{_up_d('redis')} && {_no_start('authentik')}`; "
        f"authentik-redis has no container: its `up -d` creates and starts it")


@pytest.mark.parametrize("password", ["current", "old"])
def test_the_hint_of_a_busy_consumer_names_a_stopped_redis_whatever_its_password(
        host, busy, password):
    _containers(host, redis="exited", authentik="running", authentik_worker="running")
    _redis_keeps(host, "ak-redis-old" if password == "current" else "ak-redis-older")
    busy("a restart", "authentik")
    detail = _held_busy(host, "AUTHENTIK_PG_PASSWORD", "authentik", "a restart")
    assert detail.endswith(START_NOTE)
    assert (_no_start("redis") in detail) == (password == "old")


def test_a_redis_that_is_gone_after_its_recreate_failed_is_created(host):
    """The `up` removed the old one and failed: the consumers need one all the same."""
    states = {"redis": "running", "authentik": "running", "authentik_worker": "running"}
    _containers(host, **states)

    def fail(argv):
        if argv[:2] == ["docker", "compose"] and "up" in argv and argv[-1] == "redis":
            host.exec.rules.insert(0, lambda a: (1, ["Error: No such container"])
                                   if a[:3] == ["docker", "container", "inspect"]
                                   and a[-1] == "authentik-redis" else None)
            return 1, ["create failed"]
    host.exec.rules.insert(0, fail)
    by = _by_service(_rotate(host, "AUTHENTIK_REDIS_PASSWORD"))
    assert by["redis"]["status"] == "error"
    for name in ("authentik", "authentik-worker"):
        assert _commands_of(by[name]["detail"]) == [
            _up_d("redis"), _up_d("authentik"), _up_d("authentik-worker")]
        assert by[name]["detail"].endswith("its `up -d` creates and starts it")


# ── the hint for a service that stayed busy ─────────────────────────────────

LANGFUSE = "docker compose --env-file docker/.env -f docker/compose.storage.yml up "
LANGFUSE_UP = LANGFUSE + "-d --no-deps langfuse"
LANGFUSE_NO_START = LANGFUSE + "--no-start --no-deps --force-recreate langfuse"


def _busy(monkeypatch, api, action, *containers):
    from api import service_locks

    async def sleep(seconds):
        pass
    monkeypatch.setattr(service_locks, "_sleep", sleep)
    service_locks.claim(action, *containers)


def _held_busy(api, key, service, action):
    s = _by_service(_rotate(api, key))[service]
    assert s["status"] == "held back"
    assert f"{action} was still in progress" in s["detail"] and "Operations" not in s["detail"]
    assert not [c for c in api.exec.calls if "up" in c and c[-1] == service]
    return s["detail"]


@pytest.fixture
def busy(host, monkeypatch):
    from api import service_locks
    monkeypatch.setattr(service_locks, "_claims", {})       # released after the test
    return lambda action, *containers: _busy(monkeypatch, host, action, *containers)


@pytest.mark.parametrize("state", ["exited", "running"])
def test_a_service_being_stopped_is_not_to_be_started(host, busy, state):
    """Still running while the stop goes on, it is stopped when that has ended."""
    _containers(host, langfuse=state)
    busy("a stop", "langfuse")
    detail = _held_busy(host, "LANGFUSE_NEXTAUTH_SECRET", "langfuse", "a stop")
    assert detail.endswith(f"(a stopped service stays stopped): `{LANGFUSE_NO_START}`")
    assert LANGFUSE_UP not in detail


def test_a_busy_service_without_a_container_gets_no_command(host, busy):
    _containers(host)
    busy("a stop", "langfuse")
    detail = _held_busy(host, "LANGFUSE_NEXTAUTH_SECRET", "langfuse", "a stop")
    assert "docker compose" not in detail
    assert detail.endswith("nothing needs to be run: langfuse has no container")


# actions that may leave a container up, or replace it, under a claim
UNSETTLED = ["a start", "a restart", "an automatic restart", "a stack update", "a rollback",
             "a recreate after a settings change"]


@pytest.mark.parametrize("action", UNSETTLED)
def test_a_busy_service_that_runs_is_applied(host, busy, action):
    _containers(host, langfuse="running")
    busy(action, "langfuse")
    detail = _held_busy(host, "LANGFUSE_NEXTAUTH_SECRET", "langfuse", action)
    assert detail.endswith(f"recreate langfuse on the host (a stopped service stays stopped): "
                           f"`{LANGFUSE_UP}`")


@pytest.mark.parametrize("action", UNSETTLED)
@pytest.mark.parametrize("state", ["exited", "created", "paused", None])
def test_a_busy_service_not_seen_running_is_to_be_looked_at_first(host, busy, action, state):
    """It may be up, or be there again, when the action has ended: neither command
    is picked, and it is not left out."""
    _containers(host, **({"langfuse": state} if state else {}))
    busy(action, "langfuse")
    detail = _held_busy(host, "LANGFUSE_NEXTAUTH_SECRET", "langfuse", action)
    assert detail.endswith(f"(langfuse had {action} in progress: run `{LANGFUSE_UP}` for it if it is "
                           f"running, `{LANGFUSE_NO_START}` if it is stopped, neither if it has "
                           f"no container)")


@pytest.mark.parametrize("action", ["a stack update", "a rollback"])
def test_what_the_other_action_holds_with_a_busy_service_is_in_progress_too(host, busy, action):
    """The claim on the worker is the one on the server, and neither is ours."""
    _containers(host, redis="running", authentik="exited", authentik_worker="exited")
    _redis_keeps(host)
    busy(action, "authentik", "authentik-worker")
    detail = _held_busy(host, "AUTHENTIK_PG_PASSWORD", "authentik", action)
    assert detail.endswith(
        f"`{_up_d('redis')}`, then {_in_progress('authentik', 'authentik', action)}, then "
        f"{_in_progress('authentik-worker', 'authentik-worker', action)}")


@pytest.mark.parametrize("action", UNSETTLED)
@pytest.mark.parametrize("state", ["exited", "created", None])
def test_the_hint_of_a_stopped_consumer_does_not_decide_about_a_busy_one(host, busy, action, state):
    _containers(host, redis="running", authentik="exited",
                **({"authentik_worker": state} if state else {}))
    _redis_keeps(host)
    busy(action, "authentik-worker")
    detail = _by_service(_rotate(host, "AUTHENTIK_PG_PASSWORD"))["authentik"]["detail"]
    assert detail.endswith(
        f"`{_up_d('redis')}`, then `{_no_start('authentik')}`, then "
        f"{_in_progress('authentik-worker', 'authentik-worker', action)}")


@pytest.mark.parametrize("state,note", [
    ("running", ""), ("exited", START_NOTE), ("created", START_NOTE), ("paused", PAUSED_NOTE),
])
def test_the_hint_of_a_stopped_consumer_says_to_start_its_redis(host, state, note):
    """held back for the password only, nothing else says the Redis is down."""
    _containers(host, redis=state, authentik="exited")
    _redis_keeps(host)
    detail = _by_service(_rotate(host, "AUTHENTIK_PG_PASSWORD"))["authentik"]["detail"]
    command = {"running": _up_d("redis"), "paused": None}.get(state, _no_start("redis"))
    if command:
        assert detail.endswith(f"`{command} && {_no_start('authentik')}`{note}")
    else:
        assert "(authentik-redis is paused: run `" in detail
        assert detail.endswith(f"then `{_no_start('authentik')}`{note}")


@pytest.mark.parametrize("state,note", [("running", ""), ("exited", START_NOTE),
                                        ("paused", PAUSED_NOTE)])
def test_the_hint_of_a_busy_consumer_says_to_start_its_redis(host, busy, state, note):
    _containers(host, redis=state, authentik="running", authentik_worker="running")
    _redis_keeps(host)
    busy("a restart", "authentik")
    detail = _held_busy(host, "AUTHENTIK_PG_PASSWORD", "authentik", "a restart")
    assert detail.endswith(f"`{note}") if note else detail.endswith(f"{_up_d('authentik-worker')}`")
    assert (START_NOTE in detail, PAUSED_NOTE in detail) == (note == START_NOTE, note == PAUSED_NOTE)


def test_the_hint_of_a_busy_redis_that_is_stopped_says_to_start_it(host, busy):
    _containers(host, redis="exited")
    busy("a stop", "authentik-redis")
    detail = _held_busy(host, "AUTHENTIK_REDIS_PASSWORD", "redis", "a stop")
    assert detail.endswith(f"recreate redis on the host (a stopped service stays stopped): "
                           f"`{_no_start('redis')}`{START_NOTE}")


def test_a_paused_consumer_of_a_busy_service_is_not_set_going(host, busy):
    _containers(host, redis="running", authentik="running", authentik_worker="paused")
    _redis_keeps(host)
    busy("a stop", "authentik")
    detail = _held_busy(host, "AUTHENTIK_PG_PASSWORD", "authentik", "a stop")
    assert "(authentik-worker is paused: run `" in detail
    assert f"&& {_up_d('authentik-worker')}" not in detail


def test_the_hint_of_a_busy_consumer_of_a_stale_redis_starts_nothing_stopped(host, busy):
    _containers(host, redis="exited", authentik="exited", authentik_worker="running")
    _redis_keeps(host)
    busy("a stop", "authentik")
    detail = _held_busy(host, "AUTHENTIK_PG_PASSWORD", "authentik", "a stop")
    assert "recreate authentik-redis first and only then authentik and authentik-worker" in detail
    assert _commands_of(detail) == [_no_start("redis"), _no_start("authentik"),
                                    _up_d("authentik-worker")]


def test_a_stopped_consumer_of_a_redis_with_the_old_password_is_held_back(host):
    """A stopped Redis is not started by the hint either."""
    _containers(host, redis="exited", authentik="exited", authentik_worker="created")
    _redis_keeps(host)
    body = _rotate(host, "AUTHENTIK_PG_PASSWORD")
    assert _ups(host) == {} and body["status"] == "partial"
    for name in ("authentik", "authentik-worker"):
        s = _by_service(body)[name]
        assert s["status"] == "held back"
        assert _commands_of(s["detail"]) == [_no_start("redis"), _no_start("authentik"),
                                             _no_start("authentik-worker")]
        assert s["detail"].endswith(START_NOTE)


@pytest.mark.parametrize("rc,says", [(1, "exit 1"), (124, "timed out")])
def test_a_failed_recreate_of_a_stopped_consumer_is_reported(host, rc, says):
    _containers(host, langfuse="exited")
    host.exec.on(lambda a: "up" in a, rc=rc, lines=["no space"])
    body = _rotate(host, "LANGFUSE_NEXTAUTH_SECRET")
    s = _by_service(body)["langfuse"]
    assert body["status"] == "partial" and s["status"] == "error"
    assert says in s["detail"] and "old value" in s["detail"]


def test_a_failed_look_for_a_stopped_container_is_reported(host):
    host.exec.on(lambda a: "exited" in a, rc=1, lines=["cannot connect"])
    body = _rotate(host, "LANGFUSE_NEXTAUTH_SECRET")
    assert body["status"] == "partial" and _by_service(body)["langfuse"]["status"] == "error"
    assert _ups(host) == {}


def test_a_settings_change_recreates_a_stopped_service_without_starting_it(host):
    _containers(host, label_studio="exited")
    r = host.client.patch("/api/config/LABEL_STUDIO_PASSWORD", json={"value": "ls-new"})
    assert r.status_code == 200, r.text
    assert "label-studio" in _ups(host)
    _never_starts(host)


def test_a_stopped_batch_job_keeps_its_container_for_its_logs(host):
    _containers(host, axolotl="exited", unsloth="exited")
    r = host.client.patch("/api/config/HUGGINGFACE_TOKEN", json={"value": "hf_new"})
    assert r.status_code == 200, r.text
    s = _by_service(r.json())["axolotl"]
    assert s["status"] == "not running"
    assert "old value" in s["detail"] and "logs" in s["detail"]
    # unsloth serves Studio: no batch job, so it is recreated like any other service
    assert set(_ups(host)) == {"unsloth"} and "--no-start" in _ups(host)["unsloth"]
    _never_starts(host)


# ── restarting consumers ────────────────────────────────────────────────────

def test_a_crash_looping_consumer_is_recreated(host):
    _containers(host, langfuse="restarting")
    body = _rotate(host, "LANGFUSE_NEXTAUTH_SECRET")
    call = _ups(host)["langfuse"]
    assert "-d" in call and "--force-recreate" in call and "--no-start" not in call
    assert _by_service(body)["langfuse"]["status"] == "recreated"


# ── literal values ──────────────────────────────────────────────────────────

LITERALS = [
    "pa$word", "pa$$word", "${HOME}", "fake${", "a$1", "end$", "$", "a b$c", "a #b", "a$b #c",
    "back\\slash$x", "trail$x\\", "two$x\\\\", "a\\'$b", "it's$x", "it's #1", 'say "$x"',
    "it's \"$x\" \\$y\\", "a$x' # y", '"$x"', "'half$x", "plain", "it's",
]


def _shell_reads(path):
    bash = subprocess.Popen(
        ["bash", "-c", 'source "$1"; env_file_value "$2" GHCR_TOKEN', "-", str(LIB), str(path)],
        stdout=subprocess.PIPE, env={"PATH": os.environ["PATH"]})
    out, _ = bash.communicate(timeout=30)
    assert bash.returncode == 0
    return out.decode().removesuffix("\n")


@pytest.mark.parametrize("value", LITERALS)
def test_a_saved_setting_is_read_back_as_it_was_typed(api, value):
    from api import envfile
    api.env_file.write_text("A=1\nGHCR_TOKEN=old\nB=2\n")
    r = api.client.patch("/api/config/GHCR_TOKEN", json={"value": value})
    assert r.status_code == 200, r.text
    assert envfile.read_env(api.env_file) == {"A": "1", "GHCR_TOKEN": value, "B": "2"}
    assert envfile.reference_line(api.env_file, "GHCR_TOKEN") is None
    assert envfile.escape_line(api.env_file, "GHCR_TOKEN") is None
    # what needs double quotes (a `'`, a lone `\\` at the end) has escapes, which the
    # host scripts do not resolve
    if "'" not in value and value != "trail$x\\":
        assert _shell_reads(api.env_file) == value
    # and saving it again changes nothing
    before = api.env_file.read_bytes()
    assert api.client.patch("/api/config/GHCR_TOKEN", json={"value": value}).status_code == 200
    assert api.env_file.read_bytes() == before


@pytest.mark.parametrize("value,line", [
    ("plain-token_1", "plain-token_1"), ('"quoted"', '"quoted"'), ("pa$word", "'pa$word'"),
    ("'pa$word'", "'pa$word'"), ("  pa$word\t", "'pa$word'"), ("it's$x", '"it\'s\\$x"'),
])
def test_how_a_setting_is_written(api, value, line):
    api.env_file.write_text("GHCR_TOKEN=old\n")
    assert api.client.patch("/api/config/GHCR_TOKEN", json={"value": value}).status_code == 200
    assert api.env_file.read_text() == f"GHCR_TOKEN={line}\n"


@pytest.mark.parametrize("current", ["http://${HOST}:5173", '"http://$HOST"'])
def test_saving_a_reference_unchanged_keeps_it_a_reference(api, current):
    """The form is filled with the value as written; it is not made a literal."""
    from api import envfile
    api.env_file.write_text(f"LOADOUT_ALLOWED_ORIGINS={current}\n")
    shown = envfile.read_env(api.env_file)["LOADOUT_ALLOWED_ORIGINS"]
    r = api.client.patch("/api/config/LOADOUT_ALLOWED_ORIGINS", json={"value": shown})
    assert r.status_code == 200, r.text
    assert api.env_file.read_text() == f"LOADOUT_ALLOWED_ORIGINS={current}\n"


def test_the_settings_page_names_the_training_jobs_that_are_not_recreated(lm):
    from config import BATCH_SERVICES
    jsx = (Path(__file__).resolve().parents[2] / "ui" / "src" / "components"
           / "ConfigSection.jsx").read_text(encoding="utf-8")
    named = re.search(r"const TRAINING_JOBS = \[([^\]]*)\]", jsx).group(1)
    assert set(re.findall(r"'([^']+)'", named)) == BATCH_SERVICES


# ── names the readability check has to see ──────────────────────────────────

@pytest.mark.parametrize("name", ["A[0]", "1A", ".a", "-a", "[s]"])
@pytest.mark.parametrize("value", ['"fake-pw', "'fake-pw", "${", '"a${"', "fake-pw${a.b}"])
def test_a_line_compose_cannot_read_is_refused_under_any_name(tmp_path, name, value):
    from api import envfile
    path = tmp_path / ".env"
    content = f"K=old\n{name}={value}\n"
    path.write_text(content)
    with pytest.raises(envfile.EnvFileError) as e:
        envfile.set_env_values(path, {"K": "new"})
    assert "line 2" in str(e.value) and "fake-pw" not in str(e.value)
    assert path.read_text() == content
