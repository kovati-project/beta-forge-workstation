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


def test_a_ps_that_answers_late_is_still_waited_for_up_to_the_short_limit(api, monkeypatch):
    """A slow `ps` that answers within QUERY_TIMEOUT is not given up on."""
    monkeypatch.setattr(api.secrets, "QUERY_TIMEOUT", 5)
    api.env_file.write_text("WANDB_API_KEY=old\n")
    fake = asyncio.create_subprocess_exec

    async def start(*argv, **kwargs):
        proc = await fake(*argv, **kwargs)
        if _is_ps([str(a) for a in argv]):
            done = proc.communicate

            async def slow(input=None):
                await asyncio.sleep(0.2)
                return await done(input)

            proc.communicate = slow
        return proc

    monkeypatch.setattr(api.secrets.asyncio, "create_subprocess_exec", start)
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "fake-new"})
    assert r.status_code == 200, r.text
    assert len([c for c in api.exec.calls if _is_ps(c)]) == 4   # running, then stopped, each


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
    assert 10 <= query <= 20 < api.secrets.COMMAND_TIMEOUT
