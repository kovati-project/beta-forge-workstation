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
import subprocess
from pathlib import Path

import pytest

from test_db_gate import DOCKER, HEALTHY, UNHEALTHY, _says, _state_checks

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
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    api.env_file.write_text(ENV)
    return api


AUTH_CONTAINERS = {"redis": "authentik-redis", "authentik": "authentik",
                   "authentik-worker": "authentik-worker"}


def _containers(api, **states):
    """`docker compose ps` of services whose container is in the given state
    ("running", "restarting", "exited", "created"); the others have none.
    `docker container inspect` says the same of the Authentik ones."""
    states = {name.replace("_", "-"): state for name, state in states.items()}
    by_container = {c: states.get(s) for s, c in AUTH_CONTAINERS.items()}

    def rule(argv):
        if argv[:2] == ["docker", "compose"] and "ps" in argv:
            asked = {argv[i + 1] for i, a in enumerate(argv) if a == "--status"}
            return 0, ["c0ffee"] if states.get(argv[-1]) in asked else []
        if argv[:3] == ["docker", "container", "inspect"] and argv[-1] in by_container:
            state = by_container[argv[-1]]
            if state is None:
                return 1, ["Error: No such container"]
            return 0, ["true" if state in ("running", "restarting") else "false"]
    api.exec.rules.insert(0, rule)      # before the fixture's "every container runs"


def _up_d(service):
    return f"docker compose --env-file docker/.env -f docker/compose.auth.yml up -d --no-deps {service}"


def _no_start(service):
    return ("docker compose --env-file docker/.env -f docker/compose.auth.yml "
            f"up --no-start --no-deps --force-recreate {service}")


def _commands_of(detail):
    """The host commands a held back result ends with, in order."""
    return detail[detail.index("docker compose"):].split(" && ")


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


def test_a_consumer_that_cannot_be_looked_at_stays_in_the_hint_and_is_not_started(host):
    """Unlike one that does not exist: the inspect failed for another reason."""
    _containers(host, redis="running", authentik="exited", authentik_worker="running")
    host.exec.rules.insert(0, lambda a: (1, ["Cannot connect to the Docker daemon"])
                           if a[:3] == ["docker", "container", "inspect"]
                           and a[-1] == "authentik-worker" else None)
    _fail_redis(host)
    detail = _by_service(_rotate(host, "AUTHENTIK_REDIS_PASSWORD"))["authentik"]["detail"]
    assert _commands_of(detail) == [_up_d("redis"), _no_start("authentik"),
                                    _no_start("authentik-worker")]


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
    _containers(host, unsloth="exited")
    r = host.client.patch("/api/config/UNSLOTH_STUDIO_PASSWORD", json={"value": "unsloth-new"})
    assert r.status_code == 200, r.text
    assert _ups(host) == {}
    s = _by_service(r.json())["unsloth"]
    assert s["status"] == "not running"
    assert "old value" in s["detail"] and "logs" in s["detail"]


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
