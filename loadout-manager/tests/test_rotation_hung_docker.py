"""
A config save or a secret rotation with Docker hung (api-failure-run B2).

Both hold the switch slot while they recreate, so Stop, every loadout switch
and every secret rotation are refused (409) until they end. That refusal
stays; what changed is how long it lasts. The read-only `docker compose ps` that
asks whether each consumer runs gets QUERY_TIMEOUT, not the COMMAND_TIMEOUT of a
recreate, and once one has timed out Docker is not asked about the rest. A save
that could not ask is not reported as applied.

Docker is faked (FakeExec): a `ps` that never answers stands for the hung
daemon. The time limits are shrunk so that a wait of the wrong length shows as
seconds, not minutes.
"""

import asyncio
import logging
import time

import pytest

from test_secrets_api import _running

QUERY = 0.1       # QUERY_TIMEOUT in these tests
COMMAND = 3.0     # COMMAND_TIMEOUT in these tests: what a `ps` used to get


def _is_ps(argv):
    return argv[:2] == ["docker", "compose"] and "ps" in argv


def _is_up(argv):
    return argv[:2] == ["docker", "compose"] and "up" in argv


def _hang(api, monkeypatch, which):
    """Commands ``which`` (argv) picks start, and never answer."""
    fake = asyncio.create_subprocess_exec

    async def start(*argv, **kwargs):
        proc = await fake(*argv, **kwargs)
        if which([str(a) for a in argv]):
            async def never(input=None):
                await asyncio.Event().wait()

            proc.communicate = never
        return proc

    monkeypatch.setattr(api.secrets.asyncio, "create_subprocess_exec", start)


@pytest.fixture
def hung(api, monkeypatch):
    """Every `docker compose ps` hangs; the time limits are short."""
    monkeypatch.setattr(api.secrets, "QUERY_TIMEOUT", QUERY)
    monkeypatch.setattr(api.secrets, "COMMAND_TIMEOUT", COMMAND)
    api.env_file.write_text("WANDB_API_KEY=old\nWEBUI_SECRET_KEY=webui-old\n")
    _hang(api, monkeypatch, _is_ps)
    return api


def _timed(call):
    start = time.monotonic()
    r = call()
    return r, time.monotonic() - start


def test_a_save_with_docker_hung_ends_within_the_short_limit(hung, caplog):
    # WANDB_API_KEY affects two services: before, each `ps` got COMMAND_TIMEOUT (360 s live)
    with caplog.at_level(logging.ERROR):
        r, took = _timed(lambda: hung.client.patch("/api/config/WANDB_API_KEY",
                                                   json={"value": "fake-new"}))
    assert took < COMMAND, f"the save waited {took:.1f}s"
    # one `ps`, for the first service; the second is not asked, nothing recreated
    assert len([c for c in hung.exec.calls if _is_ps(c)]) == 1
    assert [c for c in hung.exec.calls if _is_up(c)] == []
    assert f"timed out after {QUERY}s" in caplog.text

    # saved, and not reported as applied: the route's "saved but not applied" 502
    assert r.status_code == 502, r.text
    message = r.json()["detail"]["message"]
    assert message.startswith("WANDB_API_KEY was saved to docker/.env but not applied")
    assert f"axolotl: not recreated: Docker did not answer `docker compose ps` within {QUERY}s" \
        in message
    assert "unsloth: not recreated: Docker did not answer for a service before it" in message
    # axolotl is a batch job: a stopped one keeps its last run's log, so no command
    # that recreates a stopped one is given for it; unsloth gets both
    axolotl, unsloth = message.split("; unsloth: ")
    assert "--no-start" not in axolotl and "--force-recreate" not in axolotl
    assert "up -d --no-deps axolotl`" in axolotl
    assert "leave it until its last run's log has been read" in axolotl
    assert "up --no-start --no-deps --force-recreate unsloth`" in unsloth
    assert "not recreated, as Docker did not answer before: unsloth" in caplog.text
    assert "Applied to" not in message
    assert "WANDB_API_KEY=fake-new" in hung.env_file.read_text()


def test_stop_and_switch_are_refused_only_while_the_save_runs(hung, lm):
    seen = []

    def meanwhile(argv):
        seen.append(("stop", hung.client.post("/stop")))
        seen.append(("switch", hung.client.post("/activate/inference-4gpu")))
        seen.append(("rotation", hung.client.post("/api/secrets/WEBUI_SECRET_KEY/rotate")))

    hung.exec.on(lambda a: _is_ps(a) and not seen, effect=meanwhile)
    r = hung.client.patch("/api/config/WANDB_API_KEY", json={"value": "fake-new"})
    assert r.status_code == 502, r.text
    assert [(what, s.status_code, s.json()["detail"].get("code")) for what, s in seen] == [
        ("stop", 409, "busy"), ("switch", 409, "busy"), ("rotation", 409, "busy")]

    # the slot is given back when the save ends
    assert lm.state["switching"] is False and lm.state["rotating"] is False
    assert "WEBUI_SECRET_KEY=webui-old" in hung.env_file.read_text()
    assert hung.client.post("/stop").status_code == 200


def test_a_rotation_with_docker_hung_is_partial_not_rotated(hung):
    r, took = _timed(lambda: hung.client.post("/api/secrets/WEBUI_SECRET_KEY/rotate"))
    assert took < COMMAND, f"the rotation waited {took:.1f}s"
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "partial"
    assert [(s["service"], s["status"]) for s in body["services"]] == [("open-webui", "error")]
    assert "did not answer" in body["services"][0]["detail"]
    # the new value is in docker/.env, but its consumer was not recreated with it
    listed = {s["key"]: s for s in hung.client.get("/api/secrets").json()["secrets"]}
    assert listed["WEBUI_SECRET_KEY"]["rotation_record"] != "recreated"


def _slow_ps(api, monkeypatch, seconds, which=lambda n: True):
    """`docker compose ps` answers after ``seconds`` (a callable, read when the
    `ps` runs), for the n-th `ps` (from 1) that ``which`` picks."""
    fake = asyncio.create_subprocess_exec
    count = [0]

    async def start(*argv, **kwargs):
        proc = await fake(*argv, **kwargs)
        if _is_ps([str(a) for a in argv]):
            count[0] += 1
            if which(count[0]):
                done = proc.communicate

                async def slow(input=None):
                    await asyncio.sleep(seconds())
                    return await done(input)

                proc.communicate = slow
        return proc

    monkeypatch.setattr(api.secrets.asyncio, "create_subprocess_exec", start)


@pytest.mark.parametrize("share, answered", [(0.6, True), (1.5, False)])
def test_a_slow_ps_is_waited_for_up_to_the_limit_and_no_longer(api, monkeypatch, share, answered):
    """Each `ps` answers after ``share`` of QUERY_TIMEOUT: just under the limit
    it is waited for and the save is applied; over it, it is given up on."""
    monkeypatch.setattr(api.secrets, "QUERY_TIMEOUT", 0.5)
    api.env_file.write_text("WANDB_API_KEY=old\n")
    _running(api, "axolotl")
    _slow_ps(api, monkeypatch, lambda: share * api.secrets.QUERY_TIMEOUT)
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "fake-new"})
    if answered:
        assert r.status_code == 200, r.text
        assert [(s["service"], s["status"]) for s in r.json()["services"]] == [
            ("axolotl", "recreated"), ("unsloth", "not running")]
    else:
        assert r.status_code == 502, r.text
        assert "Docker did not answer" in r.json()["detail"]["message"]
        assert [c for c in api.exec.calls if _is_up(c)] == []


DIFY = ["dify-api", "dify-worker", "dify-beat", "dify-plugin-daemon"]


@pytest.fixture
def seeded(api):
    from conftest import ENV_SAMPLE
    api.env_file.write_text(ENV_SAMPLE + "DIFY_REDIS_PASSWORD=dify-redis-old\n")
    # every database container exists and runs
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    return api


def test_a_slow_but_working_docker_still_gets_every_service_recreated(seeded, monkeypatch):
    """The review case: a busy daemon answering one `ps` after 17 s. With the real
    limit that is waited for, and the rest is asked and recreated as before."""
    assert seeded.secrets.QUERY_TIMEOUT > 17
    monkeypatch.setattr(seeded.secrets, "QUERY_TIMEOUT", 0.6)
    _running(seeded, *DIFY)
    # the third `ps` answers after 2/3 of the limit (17 s of 60 s is less)
    _slow_ps(seeded, monkeypatch, lambda: 0.4, which=lambda n: n == 3)
    r = seeded.client.post("/api/secrets/DIFY_DB_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rotated", r.text
    assert [(s["service"], s["status"]) for s in r.json()["services"]] == [
        (svc, "recreated") for svc in DIFY]


def test_a_database_password_left_unapplied_says_it_was_changed(seeded, monkeypatch, caplog):
    monkeypatch.setattr(seeded.secrets, "QUERY_TIMEOUT", QUERY)
    _hang(seeded, monkeypatch, _is_ps)
    with caplog.at_level(logging.ERROR):
        r = seeded.client.post("/api/secrets/DIFY_DB_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "partial"
    assert [s["service"] for s in body["services"]] == DIFY
    for s in body["services"]:
        assert s["status"] == "error"
        assert ("The database password (DIFY_DB_PASSWORD) has already been changed, so it "
                "cannot connect to its database until it is recreated") in s["detail"]
    assert "dify-db-old" not in seeded.env_file.read_text()
    assert len([c for c in seeded.exec.calls if _is_ps(c)]) == 1
    # the ones not asked are logged by name
    assert ("not recreated, as Docker did not answer before: dify-worker, dify-beat, "
            "dify-plugin-daemon") in caplog.text


def test_a_redis_password_left_unapplied_says_redis_goes_first(seeded, monkeypatch):
    monkeypatch.setattr(seeded.secrets, "QUERY_TIMEOUT", QUERY)
    _hang(seeded, monkeypatch, _is_ps)
    r = seeded.client.post("/api/secrets/DIFY_REDIS_PASSWORD/rotate")
    assert r.json()["status"] == "partial", r.text
    services = r.json()["services"]
    assert [s["service"] for s in services] == ["dify-redis", *DIFY]
    for s in services:
        assert "recreate dify-redis first and only then" in s["detail"], s
        assert "database password" not in s["detail"]


def test_the_recreate_keeps_the_long_limit(api, monkeypatch, caplog):
    """Only the reads are short: an `up` that takes longer than QUERY_TIMEOUT is
    waited for up to COMMAND_TIMEOUT."""
    monkeypatch.setattr(api.secrets, "QUERY_TIMEOUT", 0.05)
    monkeypatch.setattr(api.secrets, "COMMAND_TIMEOUT", 0.5)
    api.env_file.write_text("WANDB_API_KEY=old\n")
    _running(api, "axolotl")
    _hang(api, monkeypatch, _is_up)
    with caplog.at_level(logging.ERROR):
        r, took = _timed(lambda: api.client.patch("/api/config/WANDB_API_KEY",
                                                  json={"value": "fake-new"}))
    assert took >= 0.5
    assert "timed out after 0.5s" in caplog.text
    assert "timed out after 0.05s" not in caplog.text
    assert r.status_code == 502
    assert "axolotl: docker compose up timed out after 0.5s" in r.json()["detail"]["message"]


def test_only_the_reads_get_the_short_limit(api, monkeypatch):
    limits = []
    real = api.secrets._run

    async def spy(argv, *a, **k):
        limits.append((argv[argv.index("-f") + 2] if "-f" in argv else argv[1],
                       k.get("timeout")))
        return await real(argv, *a, **k)

    monkeypatch.setattr(api.secrets, "_run", spy)
    api.env_file.write_text("WANDB_API_KEY=old\n")
    _running(api, "axolotl")
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "fake-new"})
    assert r.status_code == 200, r.text
    query = api.secrets.QUERY_TIMEOUT
    assert ("ps", query) in limits
    assert {t for what, t in limits if what == "ps"} == {query}
    # None: COMMAND_TIMEOUT
    assert {t for what, t in limits if what == "up"} == {None}
    # a daemon that passed the check before a rotation is given at least as long
    assert api.secrets.DAEMON_CHECK_TIMEOUT < query < api.secrets.COMMAND_TIMEOUT


# ── a database wait whose `docker inspect` hangs (follow-up to #1034) ─────────
# A rotation or a save stops asking Docker after it, as after a `ps` that timed
# out: before, each later service that needed that database waited for it again.

HEALTHY = "healthy true false 2026-12-25T00:00:00Z"
INNER = ["dify-api", "dify-worker", "dify-plugin-daemon"]   # DIFY_INNER_API_KEY's


def _state(container):
    """db_gate.wait_healthy's `docker inspect` of ``container``."""
    from api import db_gate
    return lambda a: (a[:2] == ["docker", "inspect"] and a[-2] == db_gate.STATE_FORMAT
                      and a[-1] == container)


def _states(api, container):
    return [c for c in api.exec.calls if _state(container)(c)]


@pytest.fixture
def dify_db_hangs(seeded, monkeypatch):
    """Every Dify service runs, dify-redis is healthy, and the inspect of dify-db
    never answers."""
    monkeypatch.setattr(seeded.secrets, "QUERY_TIMEOUT", QUERY)
    monkeypatch.setattr(seeded.secrets, "COMMAND_TIMEOUT", COMMAND)
    _running(seeded, *DIFY)
    seeded.exec.on(_state("dify-redis"), lines=[HEALTHY])
    _hang(seeded, monkeypatch, _state("dify-db"))
    return seeded


def test_a_rotation_asks_a_hung_database_once(dify_db_hangs, caplog):
    api = dify_db_hangs
    with caplog.at_level(logging.ERROR):
        r = api.client.post("/api/secrets/DIFY_INNER_API_KEY/rotate")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "partial"
    # one inspect of dify-db in all: one limit, not one per service that needs it
    assert len(_states(api, "dify-db")) == 1
    # the first service asked is the one held back, and nothing after it is asked
    assert len([c for c in api.exec.calls if _is_ps(c)]) == 1
    assert [c for c in api.exec.calls if _is_up(c)] == []
    first, *rest = body["services"]
    assert (first["service"], first["status"]) == ("dify-api", "held back")
    assert ("because Docker did not answer `docker inspect` about dify-db, which it depends "
            f"on, within {QUERY}s") in first["detail"]
    assert [s["service"] for s in rest] == ["dify-worker", "dify-plugin-daemon"]
    for s in rest:
        assert s["status"] == "error"
        assert s["detail"].startswith("not recreated: Docker did not answer for a service "
                                      "before it, so it was not asked."), s
        # with the commands to recreate it by hand
        assert f"up -d --no-deps {s['service']}" in s["detail"], s
    assert ("not recreated, as Docker did not answer before: dify-worker, "
            "dify-plugin-daemon") in caplog.text


def test_a_save_asks_a_hung_database_once(api, lm, monkeypatch):
    from api import config as config_api
    from test_rotation_db_gate import DOCKER
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    monkeypatch.setattr(api.secrets, "QUERY_TIMEOUT", QUERY)
    monkeypatch.setattr(api.secrets, "COMMAND_TIMEOUT", COMMAND)
    monkeypatch.setitem(config_api.CONFIG_SCHEMA_MAP["JUPYTER_TOKEN"], "affects",
                        ["langfuse", "jupyterlab"])
    api.env_file.write_text("JUPYTER_TOKEN=jupyter-old\n")
    _running(api, "langfuse", "jupyterlab")
    _hang(api, monkeypatch, _state("postgres"))
    r = api.client.patch("/api/config/JUPYTER_TOKEN", json={"value": "jupyter-new"})
    assert r.status_code == 502, r.text
    message = r.json()["detail"]["message"]
    assert len(_states(api, "postgres")) == 1
    assert [c for c in api.exec.calls if _is_up(c)] == []
    assert "langfuse: not recreated, because Docker did not answer `docker inspect` about " \
           "postgres" in message
    assert "jupyterlab: not recreated: Docker did not answer for a service before it" in message
    assert "up -d --no-deps jupyterlab`" in message
    assert "Applied to" not in message


def test_a_slow_database_inspect_is_waited_for_and_every_service_recreated(seeded, monkeypatch):
    monkeypatch.setattr(seeded.secrets, "QUERY_TIMEOUT", 0.5)
    _running(seeded, *DIFY)
    seeded.exec.on(_state("dify-redis"), lines=[HEALTHY])
    seeded.exec.on(_state("dify-db"), lines=[HEALTHY])
    fake = asyncio.create_subprocess_exec

    async def start(*argv, **kwargs):
        proc = await fake(*argv, **kwargs)
        if _state("dify-db")([str(a) for a in argv]):
            done = proc.communicate

            async def slow(input=None):
                await asyncio.sleep(0.3)
                return await done(input)

            proc.communicate = slow
        return proc

    monkeypatch.setattr(seeded.secrets.asyncio, "create_subprocess_exec", start)
    r = seeded.client.post("/api/secrets/DIFY_INNER_API_KEY/rotate")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rotated", r.text
    assert [(s["service"], s["status"]) for s in r.json()["services"]] == [
        (svc, "recreated") for svc in INNER]


def test_a_rotate_all_left_unapplied_names_each_service_its_own_database_password(seeded,
                                                                                  monkeypatch):
    """rotate-all with Docker hung: each service's result names only the database
    passwords it uses, out of everything rotated; one that uses none (MinIO) says
    it may still have the old value."""
    monkeypatch.setattr(seeded.secrets, "QUERY_TIMEOUT", QUERY)
    _hang(seeded, monkeypatch, _is_ps)
    r = seeded.client.post("/api/secrets/rotate-all")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "partial"
    assert {"DIFY_DB_PASSWORD", "LANGFUSE_DB_PASSWORD", "MINIO_ROOT_PASSWORD"} <= set(body["rotated"])
    services = {s["service"]: s for s in body["services"]}
    for s in services.values():
        assert s["status"] == "error", s
        assert "; once Docker answers, " in s["detail"], s
    minio = services["minio"]["detail"]
    assert "database password" not in minio
    assert "Its container, if any, may still have the old value" in minio
    dify, langfuse = services["dify-api"]["detail"], services["langfuse"]["detail"]
    assert "DIFY_DB_PASSWORD" in dify and "LANGFUSE_DB_PASSWORD" not in dify
    assert "LANGFUSE_DB_PASSWORD" in langfuse and "DIFY_DB_PASSWORD" not in langfuse
    assert "has already been changed" in dify and "has already been changed" in langfuse


def test_each_ps_asks_only_for_the_states_it_means(api):
    """A save asks whether a consumer runs (running, restarting) and, for one that
    does not, whether a stopped container is left (exited, created); a `ps` without
    them would count a stopped container as running, and start it."""
    api.env_file.write_text("WANDB_API_KEY=old\n")
    _running(api, "axolotl")
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "fake-new"})
    assert r.status_code == 200, r.text

    def states(argv):
        return tuple(argv[i + 1] for i, a in enumerate(argv) if a == "--status")

    asked = {(c[-1], states(c)) for c in api.exec.calls if _is_ps(c)}
    assert asked == {("axolotl", ("running", "restarting")),
                     ("unsloth", ("running", "restarting")), ("unsloth", ("exited", "created"))}
