"""
The API's `up` paths follow scripts/lib/databases.sh (follow-up to #507): a
database container is never recreated, a database or Redis gets its healthcheck
before what depends on it is applied, and what depends on an unhealthy one is
left as it is and named in the answer.

The API runs `up` with --no-deps, so compose itself waits for nothing. docker and
docker compose are FakeExec: these prove which commands are built, not that a live
docker accepts them.
"""

import asyncio
import logging
import re
from pathlib import Path

import pytest

from test_operations_api import dk  # noqa: F401  (fixture)

DOCKER = Path(__file__).resolve().parents[2] / "docker"

HEALTHY = "healthy true false 2026-12-25T00:00:00Z"
UNHEALTHY = "unhealthy true false 2026-12-25T00:00:00Z"
STARTING = "starting true false 2026-12-25T00:00:00Z"
NO_HEALTHCHECK = "none true false 2026-12-25T00:00:00Z"
STOPPED = "healthy false false 2026-12-25T00:00:00Z"   # keeps its last health


def _is_state(argv, container=None):
    return argv[:2] == ["docker", "inspect"] and "State.Health" in argv[-2] \
        and (container is None or argv[-1] == container)


def _says(exec_, container, *answers):
    """`docker inspect` of the container's state answers these, the last one for
    good. None is a failed inspect (no such container)."""
    left = list(answers)

    def rule(argv):
        if _is_state(argv, container):
            answer = left.pop(0) if len(left) > 1 else left[0]
            return (1, ["Error: No such object"]) if answer is None else (0, [answer])
    exec_.rules.append(rule)


def _state_checks(exec_, container=None):
    return [c for c in exec_.calls if _is_state(c, container)]


def _ups(exec_):
    """The compose service each `up` names last."""
    return [c[-1] for c in exec_.calls if c[:2] == ["docker", "compose"] and "up" in c]


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "0")


@pytest.fixture
def stack(api, monkeypatch):
    from api import stack as stack_mod
    monkeypatch.setattr(stack_mod, "docker_client", object())
    monkeypatch.setattr(stack_mod, "PREVIOUS_IMAGES_PATH", str(api.tmp / "previous.json"))
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    api.env_file.write_text("X=1\n")
    return api


def _running(api, *services):
    api.exec.on(lambda a: "ps" in a and a[-1] in services, lines=["c0ffee"])


def _update(api):
    r = api.client.post("/api/stack/update")
    return re.findall(r"^data: (.*)$", r.text, re.M)


# ── POST /api/stack/update ───────────────────────────────────────────────────

def test_update_holds_back_langfuse_while_postgres_is_unhealthy(stack):
    _running(stack, "langfuse", "grafana")
    _says(stack.exec, "postgres", UNHEALTHY)
    lines = _update(stack)
    assert "langfuse" not in _ups(stack.exec)
    assert "grafana" in _ups(stack.exec)          # the rest is still applied
    assert any(l.startswith("ERROR: langfuse: not applied") and "docker logs postgres" in l
               for l in lines), lines
    assert lines[-1].startswith("Update finished with 1 error(s): ")
    assert "langfuse: held back" in lines[-1] and "postgres" in lines[-1]
    assert "✓ langfuse is up to date" not in lines


def test_update_holds_back_authentik_and_its_worker_and_names_both(stack):
    _running(stack, "authentik", "authentik-worker", "redis")
    _says(stack.exec, "authentik-postgres", UNHEALTHY)
    _says(stack.exec, "authentik-redis", HEALTHY)
    lines = _update(stack)
    assert _ups(stack.exec) == ["redis"]
    assert any(l.startswith("Skipped authentik-worker") for l in lines), lines
    assert "authentik: held back" in lines[-1] and "authentik-postgres" in lines[-1]


def test_update_holds_back_the_worker_when_only_it_is_running(stack):
    _running(stack, "authentik-worker")
    _says(stack.exec, "authentik-postgres", HEALTHY)
    _says(stack.exec, "authentik-redis", UNHEALTHY)
    lines = _update(stack)
    assert _ups(stack.exec) == []
    assert "authentik-worker: held back" in lines[-1] and "authentik-redis" in lines[-1]


def test_update_applies_redis_before_it_waits_for_it(stack):
    _running(stack, "authentik", "redis")
    _says(stack.exec, "authentik-postgres", HEALTHY)
    _says(stack.exec, "authentik-redis", HEALTHY)
    assert _update(stack)[-1] == "Update complete"
    calls = stack.exec.calls
    redis_up = next(i for i, c in enumerate(calls) if "up" in c and c[-1] == "redis")
    checked = next(i for i, c in enumerate(calls) if _is_state(c, "authentik-redis"))
    authentik_up = next(i for i, c in enumerate(calls) if "up" in c and c[-1] == "authentik")
    assert redis_up < checked < authentik_up


@pytest.mark.parametrize("answer", [None, STOPPED, ""],
                         ids=["no container", "stopped", "unreadable"])
def test_update_holds_back_the_dependent_of_a_database_that_is_not_running(stack, answer):
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", answer)
    lines = _update(stack)
    assert "langfuse" not in _ups(stack.exec)
    assert "langfuse: held back" in lines[-1]
    # a stopped database is not started by the update, so there is nothing to wait for
    assert len(_state_checks(stack.exec, "postgres")) == 1


def test_update_waits_for_a_database_that_is_still_starting(stack, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "4")
    slept = _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", STARTING, STARTING, HEALTHY)
    assert _update(stack)[-1] == "Update complete"
    assert "langfuse" in _ups(stack.exec) and slept == [2, 2]


def test_update_gives_up_waiting_after_db_wait_timeout(stack, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "4")
    slept = _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", STARTING)
    assert "langfuse: held back" in _update(stack)[-1]
    assert slept == [2, 2] and "langfuse" not in _ups(stack.exec)


def test_update_without_a_healthcheck_wants_the_same_start_twice(stack, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "30")
    slept = _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", NO_HEALTHCHECK)
    assert _update(stack)[-1] == "Update complete"
    assert slept == [2, 2, 2] and len(_state_checks(stack.exec, "postgres")) == 4


def test_update_does_not_pass_a_crash_looping_database_without_a_healthcheck(stack, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "10")
    _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", *[f"none true false t{i}" for i in range(10)])
    assert "langfuse: held back" in _update(stack)[-1]


def test_update_checks_no_database_for_a_dependent_that_is_not_running(stack):
    _running(stack, "grafana")
    assert _update(stack)[-1] == "Update complete"
    assert _state_checks(stack.exec) == []


# ── progress lines in the update stream ─────────────────────────────────────

def test_update_says_what_it_waits_for_and_that_it_is_still_waiting(stack, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "40")
    _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", STARTING)
    lines = _update(stack)
    assert [l for l in lines if "aiting for" in l] == [
        "Waiting for postgres to be healthy (up to 40 s)…",
        "Still waiting for postgres to be healthy (16 s of up to 40 s)…",
        "Still waiting for postgres to be healthy (32 s of up to 40 s)…",
    ]
    held = next(i for i, l in enumerate(lines) if l.startswith("ERROR: langfuse: not applied"))
    assert lines.index("Waiting for postgres to be healthy (up to 40 s)…") < held


def test_update_reports_the_wait_of_a_lockstep_companion(stack, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "4")
    _fake_sleep(monkeypatch)
    _running(stack, "authentik-worker")
    _says(stack.exec, "authentik-postgres", STARTING, HEALTHY)
    _says(stack.exec, "authentik-redis", HEALTHY)
    lines = _update(stack)
    assert "Waiting for authentik-postgres to be healthy (up to 4 s)…" in lines
    assert not [l for l in lines if "for authentik-redis" in l]
    assert lines[-1] == "Update complete" and "authentik-worker" in _ups(stack.exec)


def test_update_says_nothing_about_a_healthy_database(stack, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "180")
    _running(stack, "langfuse")
    lines = _update(stack)
    assert lines[-1] == "Update complete"
    assert not [l for l in lines if "aiting for" in l]


@pytest.mark.parametrize("leave", [False, True], ids=["finishes", "client leaves"])
def test_the_waiting_line_is_sent_before_the_wait_is_over(stack, monkeypatch, leave):
    from api import db_gate, stack as stack_mod
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "180")
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", STARTING, HEALTHY)

    async def drive():
        release = asyncio.Event()

        async def sleep(_seconds):
            await release.wait()
        monkeypatch.setattr(db_gate, "_sleep", sleep)
        body = (await stack_mod.update_all_services()).body_iterator
        seen = []
        async for chunk in body:
            seen.append(chunk)
            if "Waiting for postgres" in chunk:
                break
        assert "langfuse" not in _ups(stack.exec)
        if leave:
            await body.aclose()
            await asyncio.sleep(0.05)
            assert stack_mod._stack_lock.locked()       # still waiting for postgres
        release.set()
        if leave:
            await stack_mod._job_task
        else:
            seen += [chunk async for chunk in body]
        # the update has ended: nothing is left running or locked
        assert not stack_mod._stack_lock.locked()
        assert asyncio.all_tasks() == {asyncio.current_task()}
        return seen

    seen = asyncio.run(asyncio.wait_for(drive(), 10))
    # the update goes on to the end whether or not anyone reads it (the job)
    assert "langfuse" in _ups(stack.exec)
    assert stack_mod._job.lines[-1] == "Update complete"
    assert ("data: Update complete\n\n" in seen) is not leave


# ── bad settings ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,default,value", [
    ("DB_WAIT_TIMEOUT", 180, "hunter2-not-a-number"),
    ("DB_WAIT_TIMEOUT", 180, "-7"),
    ("DB_STABLE_INTERVAL", 5, "2.5"),
    ("DB_STABLE_INTERVAL", 5, "0"),
    ("DB_WAIT_TIMEOUT", 180, "3601"),
    ("DB_STABLE_INTERVAL", 5, "100000"),
    pytest.param("DB_WAIT_TIMEOUT", 180, "9" * 400, id="timeout-400-digits"),
    pytest.param("DB_STABLE_INTERVAL", 5, "9" * 5000, id="interval-5000-digits"),
])
def test_a_bad_setting_is_the_default_with_a_warning_that_omits_the_value(
        api, monkeypatch, caplog, name, default, value):
    from api import db_gate
    monkeypatch.setenv(name, value)
    with caplog.at_level(logging.WARNING, logger=db_gate.logger.name):
        low, high = (0, 3600) if name == "DB_WAIT_TIMEOUT" else (1, 300)
        assert db_gate._seconds(name, default, low, high) == default
    assert name in caplog.text
    assert "hunter2" not in caplog.text and "-7" not in caplog.text and "2.5" not in caplog.text


@pytest.mark.parametrize("value,expected", [("", 180), ("0", 0), (" 600 ", 600)])
def test_a_usable_or_empty_setting_is_not_warned_about(api, monkeypatch, caplog, value, expected):
    from api import db_gate
    monkeypatch.setenv("DB_WAIT_TIMEOUT", value)
    assert db_gate._seconds("DB_WAIT_TIMEOUT", 180, 0, 3600) == expected
    assert "DB_WAIT_TIMEOUT" not in caplog.text


# ── bounds and the deadline ─────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["301", "100000", "9" * 400],
                         ids=["301", "100000", "400 digits"])
def test_an_interval_out_of_range_is_the_default(stack, monkeypatch, value):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "180")
    monkeypatch.setenv("DB_STABLE_INTERVAL", value)
    slept = _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", NO_HEALTHCHECK)
    assert _update(stack)[-1] == "Update complete" and slept == [2, 2, 2]


@pytest.mark.parametrize("value", ["3601", "9" * 400], ids=["3601", "400 digits"])
def test_a_timeout_out_of_range_is_the_default(stack, monkeypatch, value):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", value)
    slept = _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", STARTING)
    assert "langfuse: held back" in _update(stack)[-1] and sum(slept) == 180


@pytest.mark.parametrize("limit,interval,answer,total", [
    ("10", "300", NO_HEALTHCHECK, 10),   # passes, on a second look at the deadline
    ("5", "2", STARTING, 5),             # an odd limit with 2 s pauses
])
def test_no_pause_goes_past_the_deadline(stack, monkeypatch, limit, interval, answer, total):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", limit)
    monkeypatch.setenv("DB_STABLE_INTERVAL", interval)
    slept = _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", answer)
    _update(stack)
    assert sum(slept) == total


def test_the_short_last_pause_does_not_pass_a_database_that_just_restarted(stack, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "12")
    slept = _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    # the looks are at 0, 2, ... 12 s; only the last two see the same start
    _says(stack.exec, "postgres", *[f"none true false t{i}" for i in (0, 1, 2, 3, 4, 5, 5)])
    assert "langfuse: held back" in _update(stack)[-1] and slept == [2] * 6


def test_a_long_interval_still_says_it_is_waiting(stack, monkeypatch):
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "180")
    monkeypatch.setenv("DB_STABLE_INTERVAL", "40")
    slept = _fake_sleep(monkeypatch)
    _running(stack, "langfuse")
    _says(stack.exec, "postgres", NO_HEALTHCHECK)
    lines = _update(stack)
    assert lines[-1] == "Update complete" and slept == [2] * 20
    assert [l for l in lines if "aiting for" in l] == [
        "Waiting for postgres to be healthy (up to 180 s)…",
        "Still waiting for postgres to be healthy (16 s of up to 180 s)…",
        "Still waiting for postgres to be healthy (32 s of up to 180 s)…",
    ]


# ── the verdicts, the same as the scripts' ──────────────────────────────────

def _verdict_cases():
    """scripts/tests/db-wait-verdicts.cases, which the shell suite checks too."""
    path = DOCKER.parent / "scripts" / "tests" / "db-wait-verdicts.cases"
    for number, line in enumerate(path.read_text(encoding="ascii").split("\n"), 1):
        if not line or line.startswith("#"):
            continue
        limit, interval, looks, verdict, count, seconds = line.split("|")
        yield pytest.param(limit, interval, looks.split(";"), verdict == "pass", int(count),
                           int(seconds), id=f"line{number}")


@pytest.mark.parametrize("limit,interval,looks,passes,count,seconds", _verdict_cases())
def test_a_wait_ends_as_it_does_in_the_scripts(api, monkeypatch, limit, interval, looks, passes,
                                               count, seconds):
    from api import db_gate
    monkeypatch.setenv("DB_WAIT_TIMEOUT", limit)
    monkeypatch.setenv("DB_STABLE_INTERVAL", interval)
    slept = _fake_sleep(monkeypatch)
    _says(api.exec, "db", *looks)
    assert asyncio.run(db_gate.wait_healthy(["db"])) == [passes]
    assert (len(_state_checks(api.exec, "db")), sum(slept)) == (count, seconds)


def test_a_database_without_a_healthcheck_does_not_slow_the_looks_at_another(api, monkeypatch):
    """One look and one progress line per pause for all of them together."""
    from api import db_gate
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "180")
    monkeypatch.setenv("DB_STABLE_INTERVAL", "300")
    slept = _fake_sleep(monkeypatch)
    _says(api.exec, "slow", NO_HEALTHCHECK)
    _says(api.exec, "quick", STARTING, STARTING, HEALTHY)
    lines = []
    assert asyncio.run(db_gate.wait_healthy(["slow", "quick"], lines.append)) == [True, True]
    assert len(_state_checks(api.exec, "quick")) == 3     # found healthy at 4 s
    assert slept == [2] * 90
    assert lines[:3] == [
        "Waiting for slow to be healthy (up to 180 s)… "
        "Waiting for quick to be healthy (up to 180 s)…",
        "Still waiting for slow to be healthy (4 s of up to 180 s)…",
        "Still waiting for slow to be healthy (20 s of up to 180 s)…",
    ]


def test_the_scripts_take_the_same_range_of_wait_settings():
    from api import db_gate
    text = (DOCKER.parent / "scripts" / "lib" / "databases.sh").read_text()
    assert (f"db_wait_seconds DB_WAIT_TIMEOUT {db_gate.DEFAULT_WAIT_TIMEOUT} 0 "
            f"{db_gate.MAX_WAIT_TIMEOUT})") in text
    assert (f"db_wait_seconds DB_STABLE_INTERVAL {db_gate.DEFAULT_STABLE_INTERVAL} 1 "
            f"{db_gate.MAX_STABLE_INTERVAL})") in text


def _setting_cases():
    """scripts/tests/db-wait-settings.cases, which the shell suite checks too."""
    path = DOCKER.parent / "scripts" / "tests" / "db-wait-settings.cases"
    for number, line in enumerate(path.read_text(encoding="ascii").split("\n"), 1):
        if not line or line.startswith("#"):
            continue
        setting, field, used, warns = line.split("|")
        raw = field.replace("{nines}", "9" * 400).replace("{zeros}", "0" * 5000)
        value = raw.encode("ascii").decode("unicode_escape").encode("latin-1")
        yield pytest.param(setting, value.decode("utf-8", "surrogateescape"), int(used),
                           warns == "yes", id=f"line{number}-{setting}")


@pytest.mark.parametrize("setting,value,used,warns", _setting_cases())
def test_a_wait_setting_is_read_as_the_scripts_read_it(api, monkeypatch, caplog,
                                                       setting, value, used, warns):
    from api import db_gate
    name, default, low, high = {
        "timeout": ("DB_WAIT_TIMEOUT", db_gate.DEFAULT_WAIT_TIMEOUT, 0, db_gate.MAX_WAIT_TIMEOUT),
        "interval": ("DB_STABLE_INTERVAL", db_gate.DEFAULT_STABLE_INTERVAL, 1,
                     db_gate.MAX_STABLE_INTERVAL),
    }[setting]
    monkeypatch.setenv(name, value)
    with caplog.at_level(logging.WARNING, logger=db_gate.logger.name):
        assert db_gate._seconds(name, default, low, high) == used
    said = [r.getMessage() for r in caplog.records if r.name == db_gate.logger.name]
    assert said == ([f"{name} is not a whole number from {low} to {high}; using {default}"]
                    if warns else [])


def _fake_sleep(monkeypatch):
    from api import db_gate
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        # a wait that does not end would otherwise hang the test run
        assert len(slept) <= 2000, "still waiting after 2000 pauses"
    monkeypatch.setattr(db_gate, "_sleep", sleep)
    return slept


# ── POST /api/stack/rollback/{service} ───────────────────────────────────────

def test_rollback_of_langfuse_is_refused_while_postgres_is_unhealthy(stack):
    from test_stack_rollback import OLD, _key, _record
    stack.record_path = Path(stack.tmp / "previous.json")
    _record(stack, "langfuse", image_id=OLD, ref="langfuse/langfuse:2", key=_key("langfuse"))
    _says(stack.exec, "postgres", UNHEALTHY)
    r = stack.client.post("/api/stack/rollback/langfuse")
    assert r.status_code == 409, r.text
    message = r.json()["detail"]["message"]
    assert "langfuse was not rolled back" in message and "docker logs postgres" in message
    assert not stack.exec.find("tag") and _ups(stack.exec) == []
    assert stack.record_path.exists()


# ── POST /api/operations/restart-service ─────────────────────────────────────

@pytest.mark.parametrize("service,container", [
    ("postgres", "postgres"), ("qdrant", "qdrant"),
    ("authentik-postgres", "authentik-postgres"), ("dify-db", "dify-db"),
])
def test_restart_of_a_database_restarts_its_container_without_recreating_it(dk, service, container):
    dk.host.add(container, "running")
    r = dk.client.post("/api/operations/restart-service", json={"service": service})
    assert r.status_code == 200, r.text
    assert ["docker", "restart", container] in dk.exec.calls
    assert _ups(dk.exec) == []
    assert not [c for c in dk.exec.calls if "--force-recreate" in c]
    assert "not recreated" in r.json()["note"]


def test_failed_restart_of_a_database_is_502(dk):
    dk.host.add("postgres", "running")
    dk.exec.on(lambda a: a[:2] == ["docker", "restart"], rc=1, lines=["daemon says no"])
    r = dk.client.post("/api/operations/restart-service", json={"service": "postgres"})
    assert r.status_code == 502
    assert r.json()["detail"]["message"].startswith("Restarting postgres failed")


def test_a_database_that_does_not_stay_up_is_reported_as_restarted(dk):
    dk.host.add("postgres", "running")

    def crashes(argv):
        dk.host.containers["postgres"].status = "restarting"
    dk.exec.on(lambda a: a[:2] == ["docker", "restart"], effect=crashes)
    r = dk.client.post("/api/operations/restart-service", json={"service": "postgres"})
    assert r.status_code == 502
    assert "postgres was restarted but is restarting" in r.json()["detail"]["message"]


@pytest.mark.parametrize("service,database", [
    ("langfuse", "postgres"), ("authentik", "authentik-postgres"),
    ("authentik-worker", "authentik-redis"), ("dify-web", "dify-db"),   # through dify-api
])
def test_restart_of_a_dependent_is_refused_while_its_database_is_unhealthy(dk, service, database):
    dk.host.add(service, "running")
    for other in ("postgres", "authentik-postgres", "authentik-redis", "dify-db", "dify-redis"):
        _says(dk.exec, other, UNHEALTHY if other == database else HEALTHY)
    r = dk.client.post("/api/operations/restart-service", json={"service": service})
    assert r.status_code == 409, r.text
    assert f"docker logs {database}" in r.json()["detail"]["message"]
    assert _ups(dk.exec) == []


def test_restart_of_a_dependent_with_a_healthy_database_recreates_it(dk):
    dk.host.add("langfuse", "running")
    _says(dk.exec, "postgres", HEALTHY)
    r = dk.client.post("/api/operations/restart-service", json={"service": "langfuse"})
    assert r.status_code == 200, r.text
    assert _ups(dk.exec) == ["langfuse"] and "note" not in r.json()


# ── POST /api/services/{name}/start, no container yet ────────────────────────

@pytest.fixture
def never_created(api, monkeypatch):
    from api import services
    monkeypatch.setattr(services, "docker_client", object())
    monkeypatch.setattr(services, "_sdk_find", lambda name: None)
    monkeypatch.setattr(services, "_missing_secrets", lambda name: [])
    monkeypatch.setattr(services, "_COMPOSE_DIR", DOCKER)
    return api


def test_first_start_of_langfuse_is_refused_without_a_healthy_postgres(never_created):
    _says(never_created.exec, "postgres", None)
    r = never_created.client.post("/api/services/langfuse/start")
    assert r.status_code == 409, r.text
    assert "Cannot start langfuse" in r.json()["detail"]["message"]
    assert "postgres" in r.json()["detail"]["message"]
    assert _ups(never_created.exec) == []


def test_first_start_of_langfuse_with_a_healthy_postgres(never_created):
    _says(never_created.exec, "postgres", HEALTHY)
    assert never_created.client.post("/api/services/langfuse/start").status_code == 200
    assert _ups(never_created.exec) == ["langfuse"]


# ── the lists stay in step with scripts/lib/databases.sh ─────────────────────

def _shell_list(name):
    text = (DOCKER.parent / "scripts" / "lib" / "databases.sh").read_text()
    return set(re.search(rf'^{name}="([^"]*)"', text, re.M).group(1).replace("\\", " ").split())


def test_the_gate_waits_for_what_the_scripts_wait_for():
    from api import db_gate
    assert {f"{f}:{s}" for f, s in db_gate.WAIT_ONLY} == _shell_list("WAIT_ONLY_SERVICES")


@pytest.mark.parametrize("compose_file,service,containers", [
    ("compose.storage.yml", "langfuse", ["postgres"]),
    ("compose.storage.yml", "postgres", []),
    ("compose.storage.yml", "minio", []),                      # one-shot init only
    ("compose.auth.yml", "authentik", ["authentik-postgres", "authentik-redis"]),
    ("compose.auth.yml", "redis", []),
    ("compose.agentic.yml", "dify-web", ["dify-db", "dify-redis"]),
    ("compose.agentic.yml", "n8n", []),
    ("compose.monitoring.yml", "grafana", []),                 # prometheus is no database
    ("compose.missing.yml", "langfuse", []),
])
def test_what_a_service_waits_for(compose_file, service, containers):
    from api import db_gate
    assert db_gate.dependencies(DOCKER, compose_file, service) == containers


# ── what the gate cannot use or compare ─────────────────────────────────────

@pytest.mark.parametrize("make", [
    lambda path: path.mkdir(),
    lambda path: path.write_bytes(b"AUTHENTIK_REDIS_PASSWORD=\xff\xfe\n"),
], ids=["unreadable", "not UTF-8"])
def test_a_docker_env_that_cannot_be_read_shows_no_changed_password(api, make):
    from api import db_gate
    api.env_file.unlink(missing_ok=True)
    make(api.env_file)
    api.exec.rules.insert(0, lambda a: (0, ['["REDISCLI_AUTH=fake-a"]'])
                          if "Config.Env" in a[-2] else None)
    assert asyncio.run(db_gate.has_old_password("authentik-redis")) is False


def test_a_redis_that_was_not_recreated_is_not_waited_for(api, monkeypatch):
    from api import db_gate
    monkeypatch.setenv("DB_WAIT_TIMEOUT", "180")
    slept = _fake_sleep(monkeypatch)
    _says(api.exec, "authentik-postgres", HEALTHY)
    _says(api.exec, "authentik-redis", STARTING)
    held = asyncio.run(db_gate.held_back(DOCKER, "compose.auth.yml", "authentik",
                                         not_recreated={"authentik-redis"}))
    assert held.first == ["authentik-redis"] and slept == []
    # healthy or not was never looked at, so it is not called unhealthy
    assert "not healthy" not in held.summary
