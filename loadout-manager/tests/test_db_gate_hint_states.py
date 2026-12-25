"""
The host commands for a held back service (db_gate.how_to_recreate) go by what
each container is, so that following them starts nothing that is stopped and
creates nothing (follow-up to #550, which did this for secrets.py's own hints).

docker and docker compose are FakeExec: these prove which commands are named, not
that a live docker does with them what the hint says. All values are made up.
"""

import ast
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


REFUSED = "a start or restart of them is refused"
START_REDIS = "docker compose --env-file docker/.env -f docker/compose.auth.yml start redis"


def _start_redis(refused=REFUSED):
    return (f"; after that, start authentik-redis (`{START_REDIS}`): until it runs, its consumers "
            f"cannot work and {refused}")


def _redis_needed(refused=REFUSED):
    return (f"; authentik-redis has to be running: while it is stopped, its consumers cannot "
            f"work and {refused}")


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
        f"{_no_start('authentik-worker')}`{_start_redis()}")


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
        f"is paused: run `{_up('authentik-worker')}` to have it running again, which helps only "
        f"if compose recreates the container, or `{_no_start('authentik-worker')}` to leave it "
        f"stopped)")


def test_a_paused_redis_is_said_to_be_needed(restarting, caplog):
    """Leaving it stopped, one of the choices, keeps everything held back."""
    _fake_host(restarting, redis="paused")
    hint = _hint(_refused(restarting, caplog))
    assert (f"(authentik-redis is paused: run `{_up('redis')}` to have it running again, which "
            f"helps only if compose recreates the container, or `{_no_start('redis')}` and then "
            f"`{START_REDIS}`)") in hint
    assert hint.endswith(
        f"`{_up('authentik-worker')}`; after that, unpause authentik-redis (`{UNPAUSE_REDIS}`) "
        f"if it is still paused: until it runs, its consumers cannot work and {REFUSED}")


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
        f"it is running, paused or has no container, `{_no_start('redis')}` and then `{START_REDIS}` if "
        f"it is stopped), then `{_up('authentik')}`, then `{_no_start('authentik-worker')}`"
        f"{_redis_needed()}; if it is still paused after that, unpause it with `{UNPAUSE_REDIS}`")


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


REPLACING = ["a stack update", "a rollback", "a recreate after a settings change"]


@pytest.mark.parametrize("action", REPLACING)
@pytest.mark.parametrize("status", ["exited", "created", None])
def test_a_container_another_action_is_replacing_is_not_taken_for_stopped(
        restarting, caplog, monkeypatch, action, status):
    """Between compose's stop, remove and create it looks stopped or gone:
    `up --no-start --force-recreate` would stop what that action then brought up,
    and leaving it out would keep its old password."""
    _fake_host(restarting, authentik_worker=status)
    _busy(monkeypatch, action, "authentik-worker")
    assert _hint(_refused(restarting, caplog)).endswith(
        f"then (authentik-worker had {action} in progress: run `{_up('authentik-worker')}` for it "
        f"if it is running, `{_no_start('authentik-worker')}` if it is stopped, neither if it has "
        f"no container)")


@pytest.mark.parametrize("action", REPLACING)
def test_a_container_that_runs_is_applied_whatever_is_in_progress(
        restarting, caplog, monkeypatch, action):
    _fake_host(restarting)
    _busy(monkeypatch, action, "authentik-worker")
    assert _hint(_refused(restarting, caplog)).endswith(f"&& {_up('authentik-worker')}`")


_CLAIMING = {"claim", "claim_when_free", "held", "run"}


def _claim_names(source):
    """The names ``source`` claims containers under (service_locks.py). Fails on a
    claim whose name cannot be read from the source, and on a claiming function
    that is passed on without being called."""
    tree = ast.parse(source)
    modules, functions, constants = set(), set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name == "service_locks":
                    modules.add(a.asname or a.name)
                elif (node.module or "").endswith("service_locks") and a.name in _CLAIMING:
                    functions.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names
                           if a.name.split(".")[-1] == "service_locks")
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            constants.update({t.id: node.value.value for t in node.targets
                              if isinstance(t, ast.Name)})

    def claiming(node):
        if isinstance(node, ast.Name):
            return node.id in functions
        return (isinstance(node, ast.Attribute) and node.attr in _CLAIMING
                and dotted(node.value) in modules)

    def dotted(node):
        if isinstance(node, ast.Attribute):
            return f"{dotted(node.value)}.{node.attr}"
        return node.id if isinstance(node, ast.Name) else None

    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and claiming(n.func)]
    called = {id(n.func) for n in calls}
    for node in ast.walk(tree):
        assert not claiming(node) or id(node) in called, f"line {node.lineno}: passed on"
    names = set()
    for call in calls:
        action = call.args[0] if call.args else next(
            k.value for k in call.keywords if k.arg == "action")
        if isinstance(action, ast.Name) and action.id in constants:
            names.add(constants[action.id])
        else:
            assert isinstance(action, ast.Constant), f"line {call.lineno}: name not readable"
            names.add(action.value)
    return names


@pytest.mark.parametrize("source", [
    "from . import service_locks\nservice_locks.claim('a purge', 'x')",
    "from . import service_locks as locks\nlocks.held('a purge', 'x')",
    "from .service_locks import claim\nclaim('a purge', 'x')",
    "from .service_locks import claim_when_free as wait\nwait(action='a purge', container='x')",
    "from . import service_locks\nPURGE = 'a purge'\ndef f():\n    service_locks.run(PURGE, 'x', w)",
    "import api.service_locks\napi.service_locks.claim('a purge', 'x')",
    "import api.service_locks as locks\nlocks.claim('a purge', 'x')",
], ids=["single quotes", "module alias", "bare import", "keyword", "constant",
        "dotted import", "dotted import alias"])
def test_the_claim_names_are_read_however_they_are_written(source):
    assert _claim_names(source) == {"a purge"}


@pytest.mark.parametrize("source", [
    "from . import service_locks\ndef f(action):\n    service_locks.claim(action, 'x')",
    "from . import service_locks\nservice_locks.claim(f'a {x}', 'x')",
    "from . import service_locks\nclaim = functools.partial(service_locks.claim, 'a purge')",
], ids=["a variable", "an f-string", "passed on"])
def test_a_claim_name_that_cannot_be_read_fails(source):
    with pytest.raises(AssertionError):
        _claim_names(source)


def test_every_name_a_container_is_claimed_under_is_known(lm):
    """A new action has to be sorted into what db_gate takes it to do."""
    from api import db_gate
    root = Path(db_gate.__file__).parents[1]
    files = [*root.glob("*.py"), *root.glob("api/*.py")]
    names = set()
    for path in files:
        if path.name != "service_locks.py":      # it passes on the name it is given
            names |= _claim_names(path.read_text(encoding="utf-8"))
    assert names == {"a stop", *db_gate._UNSETTLED}


def test_the_action_that_is_held_back_does_not_count_as_in_progress(restarting, caplog):
    """The restart holds authentik while the hint is made; it is not going ahead."""
    _fake_host(restarting, authentik="exited")
    hint = _hint(_refused(restarting, caplog))
    assert "in progress" not in hint and _no_start("authentik") in hint


# ── a needed Redis without a container, or stopped with the current password ──

CREATED = "; authentik-redis has no container: its `up -d` creates and starts it"


def _redis_is(api, state, password="old", **consumers):
    """The Redis container in ``state`` (None: no container) for every look at it:
    its status, its health and, where there is one, its environment."""
    _fake_host(api, redis=state, **consumers)
    value = OLD_PASSWORD if password == "old" else NEW_PASSWORD

    def rule(argv):
        if argv[:2] != ["docker", "inspect"] or argv[-1] != "authentik-redis":
            return None
        if state is None:
            return 1, ["Error: No such object"]
        if "Config.Env" in argv[-2]:
            return 0, [json.dumps([f"REDISCLI_AUTH={value}"])]
        return 0, [f"healthy {'true' if state == 'running' else 'false'} false t"]
    api.exec.rules.insert(0, rule)


@pytest.mark.parametrize("worker, command", [
    ("running", _up("authentik-worker")),
    ("exited", _no_start("authentik-worker")),
])
def test_a_redis_that_is_needed_and_has_no_container_is_created(restarting, caplog, worker,
                                                               command):
    """Without a container it has no old password, so it is not in ``first``."""
    _redis_is(restarting, None, authentik_worker=worker)
    r = restarting.client.post("/api/operations/restart-service", json={"service": "authentik"})
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["message"].endswith(
        f"; authentik-redis has no container, `{_up('redis')}` creates and starts it")


def test_rotation_creates_a_missing_redis_for_consumers_that_run(rotating):
    """The hint of a rotation, without a Redis in ``first``: `why` has the command."""
    rotating.env_file.write_text(ENV)
    _redis_is(rotating, None)
    r = rotating.client.post("/api/secrets/AUTHENTIK_PG_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    detail = next(s for s in r.json()["services"] if s["service"] == "authentik")["detail"]
    assert f"authentik-redis has no container, `{_up('redis')}` creates and starts it" in detail
    assert detail.endswith(f"`{_up('redis')} && {_up('authentik')}`")     # said once


async def _hint_for(api, monkeypatch, service, first, **states):
    from api import db_gate
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    _fake_host(api, **states)
    looked = await db_gate.with_states(DOCKER, "compose.auth.yml", service, first)
    return db_gate.how_to_recreate(DOCKER, "compose.auth.yml", service, looked)


@pytest.mark.anyio
@pytest.mark.parametrize("first", [["authentik-redis"], []], ids=["old password", "not in first"])
async def test_a_missing_redis_is_an_explicit_step(api, monkeypatch, first):
    hint = await _hint_for(api, monkeypatch, "authentik", first, redis=None,
                           authentik="exited", authentik_worker=None)
    assert hint == (f"recreate authentik-redis first and only then authentik {HOW}: "
                    f"`{_up('redis')} && {_no_start('authentik')}`{CREATED}")


@pytest.mark.anyio
@pytest.mark.parametrize("first", [["authentik-redis"], []], ids=["old password", "not in first"])
async def test_no_redis_is_created_for_what_was_never_deployed(api, monkeypatch, first):
    hint = await _hint_for(api, monkeypatch, "authentik", first, redis=None, authentik=None,
                           authentik_worker=None)
    assert hint == "nothing needs to be run: authentik has no container"


@pytest.mark.anyio
async def test_a_missing_redis_is_created_for_another_that_reads_it(api, monkeypatch):
    """``service`` is the Redis itself: its readers are what need it."""
    hint = await _hint_for(api, monkeypatch, "redis", [], redis=None, authentik="exited",
                           authentik_worker=None)
    assert hint == (f"recreate authentik-redis on the host (a stopped service stays stopped): "
                    f"`{_up('redis')}`{CREATED}")


# ── a needed Redis that is stopped with the password of docker/.env ──────────

STOPPED_WHY = f"; authentik-redis is stopped, start it with `{START_REDIS}`"
UNPAUSE_REDIS = ("docker compose --env-file docker/.env -f docker/compose.auth.yml "
                 "unpause redis")


def _any_state(why):
    """The remedy for a Redis whose state cannot be told."""
    return (f"; authentik-redis {why}: `{_up('redis')}` starts or creates it, and leaves one "
            f"that runs as it should; if it is paused after that, `{UNPAUSE_REDIS}`")


@pytest.mark.anyio
@pytest.mark.parametrize("first", [[], ["authentik-redis"]], ids=["not in first", "old password"])
async def test_every_needed_redis_that_is_stopped_is_to_be_started(api, monkeypatch, first):
    hint = await _hint_for(api, monkeypatch, "authentik", first, redis="exited")
    assert hint.endswith(_start_redis())
    assert hint.count(START_REDIS) == 1
    # with its password current it is only started, not recreated
    assert (_no_start("redis") in hint) == bool(first)


def test_a_refusal_for_a_stopped_redis_gives_the_start_command(restarting):
    """Nothing is recreated for its password, so `why` is all there is."""
    _redis_is(restarting, "exited", password="current")
    r = restarting.client.post("/api/operations/restart-service", json={"service": "authentik"})
    assert r.status_code == 409, r.text
    message = r.json()["detail"]["message"]
    assert "because it depends on authentik-redis, not running and healthy" in message
    assert message.endswith(STOPPED_WHY)


def _refused_for_redis(api, state, health):
    """A Redis with the current password that does not get healthy, so that `why`
    is all the refusal says. ``health``: what the look at its health answers."""
    _fake_host(api, redis=state)
    api.exec.rules.insert(0, lambda a: health if a[:2] == ["docker", "inspect"]
                          and "State.Health" in a[-2] and a[-1] == "authentik-redis" else None)
    api.exec.rules.insert(0, lambda a: (0, ['["REDISCLI_AUTH=fake-redis-env-pw"]'])
                          if "Config.Env" in a[-2] else None)
    r = api.client.post("/api/operations/restart-service", json={"service": "authentik"})
    assert r.status_code == 409, r.text
    return r.json()["detail"]["message"]


CHECK_LOGS = "(check: docker logs authentik-redis)"


@pytest.mark.parametrize("state", ["running", "restarting"])
def test_a_refusal_for_an_unhealthy_redis_that_runs_gives_no_command(restarting, state):
    assert _refused_for_redis(restarting, state, (0, [UNHEALTHY])).endswith(CHECK_LOGS)


def test_a_refusal_for_a_paused_redis_says_to_unpause_it(restarting):
    assert _refused_for_redis(restarting, "paused", (0, [UNHEALTHY])).endswith(
        f"{CHECK_LOGS}; authentik-redis is paused, set it going with `{UNPAUSE_REDIS}`")


@pytest.mark.parametrize("state", [(1, "Cannot connect to the Docker daemon"), "removing"],
                         ids=["inspect error", "removing"])
def test_a_refusal_for_a_redis_that_cannot_be_checked_gives_the_commands(restarting, state):
    health = (state[0], [state[1]]) if isinstance(state, tuple) else (0, [UNHEALTHY])
    assert _refused_for_redis(restarting, state, health).endswith(
        CHECK_LOGS + _any_state("could not be checked"))


@pytest.mark.parametrize("action", ["a start", "a restart", "an automatic restart",
                                    *["a stack update", "a rollback",
                                      "a recreate after a settings change"]])
def test_a_refusal_for_a_redis_another_action_has_gives_the_commands(
        restarting, monkeypatch, action):
    _busy(monkeypatch, action, "authentik-redis")
    assert _refused_for_redis(restarting, "exited", (0, [UNHEALTHY])).endswith(
        CHECK_LOGS + _any_state(f"had {action} in progress"))


@pytest.mark.anyio
@pytest.mark.parametrize("state, note", [
    ("paused", f"; after that, unpause authentik-redis (`{UNPAUSE_REDIS}`): until it runs, its "
               f"consumers cannot work and {REFUSED}"),
    ("removing", _any_state("could not be checked")
                 + f". Until it runs, its consumers cannot work and {REFUSED}"),
])
async def test_the_note_for_a_redis_without_a_step_names_the_command(api, monkeypatch, state,
                                                                     note):
    """Its password is current: nothing else in the hint says what to run for it."""
    hint = await _hint_for(api, monkeypatch, "authentik", [], redis=state)
    assert hint.endswith(f"`{_up('authentik')}`{note}")


@pytest.mark.anyio
async def test_the_note_for_a_redis_another_action_has_names_the_commands(api, monkeypatch):
    _busy(monkeypatch, "a restart", "authentik-redis")
    hint = await _hint_for(api, monkeypatch, "authentik", [], redis="exited")
    assert hint.endswith(_any_state("had a restart in progress")
                         + f". Until it runs, its consumers cannot work and {REFUSED}")


@pytest.mark.anyio
async def test_a_stopped_redis_is_named_when_the_service_has_no_container(api, monkeypatch):
    """Nothing to run for it, but what else reads that Redis is deployed."""
    hint = await _hint_for(api, monkeypatch, "authentik", [], redis="exited", authentik=None)
    assert hint == (f"nothing needs to be run: authentik has no container; start authentik-redis "
                    f"(`{START_REDIS}`): until it runs, its consumers cannot work and {REFUSED}")


def test_a_refused_tools_start_does_not_send_to_start_all(never_created):
    """start-all.sh also starts what was stopped; `why` has the command."""
    never_created.env_file.write_text(ENV)
    _redis_is(never_created, "exited", password="current", authentik=None)
    r = never_created.client.post("/api/services/authentik/start")
    assert r.status_code == 409, r.text
    message = r.json()["detail"]["message"]
    assert message.endswith(f"{STOPPED_WHY}. Start that first.")
    assert "start-all" not in message


def test_update_and_tools_start_give_it_too(stack):
    stack.env_file.write_text(ENV)
    _running(stack, "authentik")
    _redis_is(stack, "exited", password="current")
    error = next(l for l in _update(stack) if l.startswith("ERROR: authentik: not applied"))
    assert f"{STOPPED_WHY}. Run the update again once that is fixed." in error


def test_a_rotation_says_it_once(rotating):
    """`why` has the command, so the hint after it does not repeat it."""
    rotating.env_file.write_text(ENV)
    _redis_is(rotating, "exited", password="current")
    r = rotating.client.post("/api/secrets/AUTHENTIK_PG_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    detail = next(s for s in r.json()["services"] if s["service"] == "authentik")["detail"]
    assert STOPPED_WHY in detail and detail.count(START_REDIS) == 1
    assert detail.endswith(f"`{_up('authentik')}`")


# ── the other paths that give the hint ──────────────────────────────────────

@pytest.mark.parametrize("worker", [None, "exited"])
def test_update_stack(stack, worker):
    """The update holds the worker too, with the claim of the service: that is not
    another action in progress on it."""
    stack.env_file.write_text(ENV)
    _running(stack, "authentik")
    _fake_host(stack, redis="exited", authentik_worker=worker)
    error = next(l for l in _update(stack) if l.startswith("ERROR: authentik: not applied"))
    named = "authentik" if worker is None else "authentik and authentik-worker"
    commands = f"{_no_start('redis')} && {_up('authentik')}"
    if worker:
        commands += f" && {_no_start('authentik-worker')}"
    assert error.endswith(
        f"Once that is fixed, recreate authentik-redis first and only then {named} {HOW}: "
        f"`{commands}`{_start_redis()}; then run the update again.")
    assert _ups(stack.exec) == []


def test_tools_start_without_a_container_says_the_stopped_redis_is_needed(never_created):
    never_created.env_file.write_text(ENV)
    _fake_host(never_created, redis="exited", authentik=None, authentik_worker="exited")
    r = never_created.client.post("/api/services/authentik/start")
    assert r.status_code == 409, r.text
    assert _hint(r.json()["detail"]["message"]) == (
        "recreate authentik-redis first, then authentik-worker, and only then start authentik; "
        f"{HOW}: `{_no_start('redis')} && {_no_start('authentik-worker')}`"
        f"{_start_redis('you cannot start authentik')}")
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


def test_rotation_says_to_start_the_stopped_redis(rotating):
    rotating.env_file.write_text(ENV)
    _fake_host(rotating, redis="exited")
    r = rotating.client.post("/api/secrets/AUTHENTIK_PG_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    by = {s["service"]: s for s in r.json()["services"]}
    for name in ("authentik", "authentik-worker"):
        assert by[name]["status"] == "held back"
        assert by[name]["detail"].endswith(
            f"`{_no_start('redis')} && {_up('authentik')} && {_up('authentik-worker')}`"
            f"{_start_redis()}")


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
        f"service stays stopped): `{_no_start('redis')}`"
        f"{_start_redis('you cannot roll back again')}")
    assert _ups(stack.exec) == []
