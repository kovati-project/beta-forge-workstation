"""
One Activity line for how each switch and Stop ended, and the watch on the new
loadout's health (api/switch_outcome.py, switch-failure run S1 and S2).

Docker's containers are fakes behind runtime._client, and the watch's clock and
pause are the test's, so each look is made when the test says. Not proven here:
how a real daemon reports a crash loop, or how long a real model takes.
"""

import asyncio
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from docker_fakes import by_id, listed
from loop_probe import LoopProbe
from test_keep_unreadable_files import _entry, schedule  # noqa: F401

PAIR = "inference-pair-a"               # vllm-pair-a, vllm-embed
OTHER = "training-unsloth"
SECRET = "hf_not-for-the-feed"
LOG = "see the loadout-manager log"
STARTED = f"loadout '{PAIR}' started; waiting for vllm-pair-a, vllm-embed to become healthy"


class Container:
    def __init__(self, name, status="running", health="starting", restarts=0, up=0, exit_code=0):
        self.id = self.name = name
        self.set(status, health, restarts, up, exit_code)

    def set(self, status="running", health="healthy", restarts=0, up=600, exit_code=0):
        self.status = status
        started = datetime.now(timezone.utc) - timedelta(seconds=up)
        state = {"StartedAt": started.isoformat(), "ExitCode": exit_code}
        if health:                      # None: the service has no healthcheck
            state["Health"] = {"Status": health}
        self.attrs = {"State": state, "RestartCount": restarts}


@pytest.fixture
def watched(lm, monkeypatch):
    """Containers for every service of the built-ins, all starting, and the
    watch's time in the test's hands."""
    from api import activity, runtime, service_locks, switch_outcome

    names = {s for p in lm.profiles.values() for s in p["services"]}
    w = SimpleNamespace(containers={n: Container(n) for n in names}, down=False, now=1000.0,
                        pause=None, mod=switch_outcome, lm=lm, locks=service_locks, probe=None)

    def client(**_options):
        if w.probe:
            w.probe.block("docker")
        if w.down:
            raise runtime.DockerUnavailable("unix:///var/run/docker.sock: " + SECRET)
        everything = list(w.containers.values())
        return SimpleNamespace(close=lambda: None, containers=SimpleNamespace(
            list=lambda **kw: listed(everything, **kw),
            get=lambda cid: by_id(everything, cid)))

    async def pause(_delay):
        w.pause = asyncio.get_running_loop().create_future()
        await w.pause

    monkeypatch.setattr(runtime, "_client", client)
    monkeypatch.setattr(switch_outcome, "_sleep", pause)
    monkeypatch.setattr(switch_outcome, "_now", lambda: w.now)
    activity.activity_log.clear()

    def lines():
        return [e["detail"] for e in reversed(activity.activity_log) if e["type"] == "loadout"]

    async def settle(task):
        for _ in range(5000):
            if task.done() or (w.pause is not None and not w.pause.done()):
                return
            await asyncio.sleep(0.001)
        raise AssertionError("the watch neither paused nor ended")

    async def look(after=10):
        """Let `after` seconds pass and have the watch look once."""
        task = switch_outcome._watch.task
        await settle(task)
        w.now += after
        w.pause.set_result(None)
        await settle(task)

    async def switch(name):
        assert lm.main._claim_switch()
        await lm.main.do_switch(name)

    async def stop():
        lm.main._claim_stop()
        await lm.main.do_stop()

    def healthy(*names):
        for n in names:
            w.containers[n].set()

    def health():
        return lm.main.get_status()["health"]

    def watching():
        return switch_outcome._watch is not None

    w.lines, w.look, w.switch, w.stop = lines, look, switch, stop
    w.healthy, w.health, w.watching = healthy, health, watching
    return w


# ── the health after `up` ────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_a_slow_model_is_waited_for_and_not_a_failure(watched):
    await watched.switch(PAIR)

    assert watched.lines() == [STARTED]
    assert watched.health() == {"state": "waiting", "services": ["vllm-pair-a", "vllm-embed"]}
    assert watched.lm.state["switching"] is False       # the slot is free meanwhile

    watched.healthy("vllm-embed")
    await watched.look()
    watched.containers["vllm-pair-a"].set(health="unhealthy", up=1200)     # still loading
    await watched.look(after=20 * 60)

    assert watched.lines() == [STARTED]
    assert watched.health() == {"state": "waiting", "services": ["vllm-pair-a"]}

    watched.healthy("vllm-pair-a")
    await watched.look()

    assert watched.lines() == [STARTED, f"loadout '{PAIR}': all services healthy after 20 min 20 s"]
    assert watched.health() is None and not watched.watching()
    assert watched.lm.state["last_error"] is None


@pytest.mark.anyio
async def test_past_the_limit_it_says_not_healthy_yet_once_and_keeps_looking(watched):
    await watched.switch(PAIR)
    watched.healthy("vllm-embed")

    await watched.look(after=watched.mod.LIMIT_S - 1)
    assert watched.lines() == [STARTED]
    await watched.look(after=1)
    await watched.look()

    line = f"loadout '{PAIR}' started, not healthy yet after 40 min 0 s: vllm-pair-a"
    assert watched.lines() == [STARTED, line]
    assert watched.health() == {"state": "waiting", "services": ["vllm-pair-a"]}

    watched.healthy("vllm-pair-a")
    await watched.look()

    assert watched.lines() == [STARTED, line,
                               f"loadout '{PAIR}': all services healthy after 40 min 20 s"]
    assert watched.health() is None and not watched.watching()


@pytest.mark.anyio
async def test_a_crash_loop_is_reported_when_it_is_clear(watched):
    await watched.switch(PAIR)
    watched.containers["vllm-pair-a"].set("restarting", None, restarts=2, exit_code=1)
    await watched.look()
    assert watched.lines() == [STARTED]                 # not clear yet

    watched.containers["vllm-pair-a"].set("restarting", None, restarts=3, exit_code=1)
    await watched.look()
    watched.containers["vllm-pair-a"].set("running", "starting", restarts=4, up=5)
    await watched.look()

    assert watched.lines() == [
        STARTED, f"loadout '{PAIR}' started, but vllm-pair-a keeps restarting (restarted 3 times, "
                 f"last exit code 1); not healthy yet: vllm-embed"]
    assert watched.health() == {"state": "not_healthy", "services": ["vllm-pair-a"]}
    status = watched.lm.main.get_status()
    assert status["last_error"] is None and status["active_profile"] == PAIR

    watched.healthy("vllm-pair-a", "vllm-embed")        # it got over it
    await watched.look()

    assert watched.lines()[2:] == [f"loadout '{PAIR}': all services healthy after 40 s"]
    assert watched.health() is None


@pytest.mark.anyio
@pytest.mark.parametrize("gone,said", [("exited", "has exited (last exit code 3)"),
                                       ("missing", "has no container")])
async def test_a_container_that_stays_gone_is_reported(watched, gone, said):
    await watched.switch(PAIR)
    watched.healthy("vllm-embed")
    if gone == "exited":
        watched.containers["vllm-pair-a"].set("exited", None, exit_code=3)
    else:
        del watched.containers["vllm-pair-a"]

    await watched.look()
    await watched.look(after=59)
    assert watched.lines() == [STARTED]
    await watched.look(after=1)

    assert watched.lines() == [STARTED, f"loadout '{PAIR}' started, but vllm-pair-a {said}"]
    assert watched.health() == {"state": "not_healthy", "services": ["vllm-pair-a"]}


@pytest.mark.anyio
async def test_a_restart_on_the_host_passes_through_exited_and_is_no_alarm(watched):
    await watched.switch(PAIR)
    watched.healthy("vllm-embed")
    pair = watched.containers["vllm-pair-a"]

    pair.set("exited", None, exit_code=137)
    await watched.look()
    pair.set("running", "starting", up=5)
    await watched.look(after=50)
    pair.set("exited", None, exit_code=137)             # and once more, much later
    await watched.look(after=600)

    assert watched.lines() == [STARTED]


@pytest.mark.anyio
@pytest.mark.parametrize("exit_code", [0, 1])
async def test_how_a_job_ended_is_left_to_the_job_watch(watched, exit_code):
    """api/job_watch.py has the line (test_job_watch.py); two would be one too many."""
    await watched.switch("training-lora-text")
    watched.containers["axolotl"].set("exited", None, exit_code=exit_code)

    await watched.look()

    assert watched.lines()[1:] == []
    assert not watched.watching() and watched.health() is None


@pytest.mark.anyio
async def test_a_job_whose_container_is_gone_is_left_to_the_job_watch_too(watched, monkeypatch):
    from api import job_watch
    await watched.switch("training-lora-text")
    monkeypatch.setitem(job_watch._seen, "axolotl", job_watch._Seen(("c1", "then")))
    del watched.containers["axolotl"]
    await watched.look()
    assert watched.lines()[1:] == [] and not watched.watching()


@pytest.mark.anyio
async def test_a_job_that_never_had_a_container_is_reported_here(watched):
    await watched.switch("training-lora-text")
    del watched.containers["axolotl"]
    await watched.look()
    await watched.look(after=60)
    assert watched.lines()[1:] == [
        "loadout 'training-lora-text' started, but axolotl has no container"]


@pytest.mark.anyio
async def test_without_a_healthcheck_it_has_to_stay_up(watched):
    await watched.switch("training-lora-text")
    watched.containers["axolotl"].set("running", None, up=10)
    await watched.look()
    assert watched.health() == {"state": "waiting", "services": ["axolotl"]}

    watched.containers["axolotl"].set("running", None, up=61)
    await watched.look(after=50)

    assert watched.lines()[1:] == ["loadout 'training-lora-text': all services healthy after 1 min 0 s"]
    assert watched.health() is None


@pytest.mark.anyio
async def test_docker_not_answering_is_unknown_until_the_limit(watched):
    await watched.switch(PAIR)
    watched.down = True

    await watched.look()
    await watched.look(after=600)

    assert watched.lines() == [STARTED]
    assert watched.health() == {"state": "unknown", "services": ["vllm-pair-a", "vllm-embed"]}

    await watched.look(after=watched.mod.LIMIT_S)

    assert watched.lines() == [
        STARTED, f"loadout '{PAIR}' started; whether it is healthy could not be told after "
                 f"50 min 10 s, as Docker did not answer"]
    assert watched.lm.state["last_error"] is None
    assert SECRET not in str(watched.lm.main.get_status())

    await watched.look()
    assert len(watched.lines()) == 2                    # said once
    watched.down = False
    await watched.look()
    await watched.look()
    assert watched.lines()[2:] == [f"loadout '{PAIR}' started, not healthy yet after "
                                   f"50 min 30 s: vllm-pair-a, vllm-embed"]


@pytest.mark.anyio
async def test_docker_coming_back_before_the_limit_ends_as_usual(watched):
    await watched.switch(PAIR)
    watched.down = True
    await watched.look()
    watched.down = False
    watched.healthy("vllm-pair-a", "vllm-embed")

    await watched.look()

    assert watched.lines() == [STARTED, f"loadout '{PAIR}': all services healthy after 20 s"]


@pytest.mark.anyio
async def test_docker_is_read_off_the_event_loop(watched):
    watched.probe = LoopProbe(asyncio.get_running_loop())
    await watched.switch(PAIR)

    await watched.look()

    assert watched.probe.calls
    watched.probe.assert_loop_stayed_free()


@pytest.mark.anyio
async def test_status_says_nothing_of_another_loadout_or_after_a_restart(watched):
    await watched.switch(PAIR)
    watched.lm.state["active_profile"] = "inference-pair-b"
    assert watched.health() is None

    watched.lm.state["active_profile"] = PAIR
    await watched.mod.shutdown()                        # all a new process has
    assert watched.health() is None and not watched.watching()


@pytest.mark.anyio
async def test_shutdown_ends_the_watch_without_a_line(watched):
    await watched.switch(PAIR)
    task = watched.mod._watch.task

    await asyncio.wait_for(watched.mod.shutdown(), 5)

    assert task.cancelled()
    assert watched.lines() == [STARTED]


# ── what takes over ──────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_another_switch_ends_the_watch_silently(watched):
    await watched.switch(PAIR)
    first = watched.mod._watch.task

    await watched.switch("idle")            # the only one that needs no Stop first
    await asyncio.wait({first}, timeout=5)

    assert first.cancelled()
    assert watched.lines() == [STARTED, "loadout 'idle' started; it has no service to wait for"]
    assert watched.health() is None and not watched.watching()


@pytest.mark.anyio
async def test_a_switch_that_takes_nothing_down_leaves_the_watch(watched):
    await watched.switch(PAIR)

    await watched.switch("no-such-loadout")

    assert watched.watching()
    watched.healthy("vllm-pair-a", "vllm-embed")
    await watched.look()
    assert watched.lines()[1:] == [
        f"switch to loadout 'no-such-loadout' failed: Cannot load profile 'no-such-loadout' "
        f"(KeyError); {LOG}",
        f"loadout '{PAIR}': all services healthy after 10 s"]


@pytest.mark.anyio
async def test_a_stop_ends_the_watch_silently(watched):
    await watched.switch(PAIR)
    first = watched.mod._watch.task

    await watched.stop()
    await asyncio.wait({first}, timeout=5)

    assert first.cancelled()
    assert watched.lines() == [STARTED, f"stopped loadout '{PAIR}'"]
    assert watched.health() is None


@pytest.mark.anyio
async def test_a_service_taken_by_hand_is_no_longer_watched(watched):
    await watched.switch(PAIR)
    watched.locks.claim("a stop", "vllm-pair-a")()      # claimed and done between two looks
    watched.containers["vllm-pair-a"].set("exited", None, exit_code=137)

    assert watched.health() == {"state": "waiting", "services": ["vllm-embed"]}
    await watched.look()
    await watched.look(after=600)
    assert watched.lines() == [STARTED]

    watched.healthy("vllm-embed")
    await watched.look()

    assert watched.lines() == [STARTED, f"loadout '{PAIR}': vllm-embed healthy after 10 min 20 s"]


@pytest.mark.anyio
async def test_all_services_taken_by_hand_end_the_watch_silently(watched):
    await watched.switch(PAIR)
    first = watched.mod._watch.task

    watched.locks.claim("a config update", "vllm-pair-a")()
    watched.locks.claim("a config update", "vllm-embed")()
    await asyncio.wait({first}, timeout=5)

    assert first.cancelled()
    assert watched.lines() == [STARTED]
    assert watched.health() is None and not watched.watching()


@pytest.mark.anyio
async def test_a_claim_on_another_service_changes_nothing(watched):
    await watched.switch(PAIR)

    watched.locks.claim("a restart", "open-webui")()

    assert watched.health() == {"state": "waiting", "services": ["vllm-pair-a", "vllm-embed"]}


# ── how a switch ended ───────────────────────────────────────────────────────

def _fail_up_of(lm, *services):
    def rule(c):
        if c.verb == "up" and set(services) & set(c.cmd):
            return subprocess.CompletedProcess(c.cmd, 1, "", SECRET)
    lm.docker.rules.append(rule)


@pytest.mark.anyio
async def test_a_failed_and_rolled_back_switch_is_one_line_and_the_old_one_is_watched(watched):
    lm = watched.lm
    lm.make_active(PAIR)
    _fail_up_of(lm, "vllm-pair-b")

    await watched.switch("inference-pair-b")        # compatible with pair-a

    (line,) = watched.lines()
    assert line == ("switch to loadout 'inference-pair-b' failed: Starting 'inference-pair-b' "
                    "failed: docker compose up for compose.inference.yml: exit 1. Rolled back to "
                    f"'{PAIR}', which is running again; {LOG}")
    # the same words as last_error
    assert lm.state["last_error"] == line.replace("switch to loadout", "Switch to")
    assert watched.health()["state"] == "waiting"

    watched.healthy("vllm-pair-a", "vllm-embed")
    await watched.look()
    assert watched.lines()[1:] == [f"loadout '{PAIR}': all services healthy after 10 s"]
    assert lm.state["last_error"] is not None       # the watch leaves it


@pytest.mark.anyio
async def test_a_teardown_that_fails_ends_the_watch_of_the_old_loadout(watched):
    """What it took down must not be reported as the old loadout failing."""
    await watched.switch(PAIR)

    def rule(c):
        if "down" in c.cmd:
            return subprocess.CompletedProcess(c.cmd, 1, "", SECRET)
    watched.lm.docker.rules.append(rule)

    await watched.switch("inference-pair-b")

    assert watched.lm.state["active_profile"] == PAIR
    assert "Teardown partly failed" in watched.lines()[1]
    assert not watched.watching() and watched.health() is None


@pytest.mark.anyio
async def test_a_failed_rollback_is_one_line_and_nothing_is_watched(watched):
    watched.lm.make_active(PAIR)
    _fail_up_of(watched.lm, "vllm-pair-b", "vllm-pair-a")

    await watched.switch("inference-pair-b")

    (line,) = watched.lines()
    assert f"Rolling back to '{PAIR}' failed too" in line and SECRET not in line
    assert not watched.watching() and watched.health() is None


@pytest.mark.anyio
async def test_an_unexpected_error_is_one_line_without_its_text(watched, monkeypatch):
    async def broken():
        raise RuntimeError(SECRET)
    monkeypatch.setattr(watched.lm.main.switch_steps, "stop_all_services", broken)

    await watched.switch(PAIR)

    assert watched.lines() == [
        f"switch to loadout '{PAIR}' failed during stopping (RuntimeError); {LOG}"]


def test_a_switch_from_the_api_that_works_or_fails_is_one_line(watched):
    lm = watched.lm
    assert lm.activate(PAIR).status_code == 200
    assert watched.lines() == [STARTED]

    lm.docker.fail("down")
    assert lm.activate("idle").status_code == 200

    assert len(watched.lines()) == 2
    failed = watched.lines()[1]
    assert failed == f"switch to loadout 'idle' failed: {lm.state['last_error']}"
    assert "Teardown partly failed" in failed and "boom" not in failed


def test_a_stop_is_one_line_whether_it_works_or_not(watched):
    lm = watched.lm
    lm.make_active(PAIR)

    lm.docker.fail("down", stderr=SECRET)
    assert lm.client.post("/stop").status_code == 200
    assert watched.lines() == [lm.state["last_error"]]
    assert watched.lines()[0].startswith("Stop failed: ") and SECRET not in watched.lines()[0]

    lm.docker.rules.clear()
    assert lm.client.post("/stop").status_code == 200
    assert lm.client.post("/stop", params={"keep_resume": True}).status_code == 200

    assert watched.lines()[1:] == [f"stopped loadout '{PAIR}'", "stopped all loadout services"]


@pytest.mark.anyio
async def test_a_stop_that_raises_is_one_line(watched, monkeypatch):
    async def broken():
        raise RuntimeError(SECRET)
    monkeypatch.setattr(watched.lm.main.switch_steps, "stop_all_services", broken)

    await watched.stop()

    assert watched.lines() == [f"Stop failed: RuntimeError; {LOG}"]


# ── the schedule ─────────────────────────────────────────────────────────────

async def _run_entry(schedule, **over):
    entry = _entry(**{"profile": PAIR, **over})
    schedule.main.schedule.append(entry)
    await schedule.run()
    return entry


@pytest.mark.anyio
async def test_a_scheduled_switch_is_one_line(watched, schedule):  # noqa: F811
    entry = await _run_entry(schedule)

    assert entry["last_status"] == "fired"
    assert watched.lines() == [f"scheduled switch: {STARTED}"]


@pytest.mark.anyio
async def test_a_failed_scheduled_switch_is_one_line(watched, schedule):  # noqa: F811
    watched.lm.docker.fail("up", stderr=SECRET)

    entry = await _run_entry(schedule)

    (line,) = watched.lines()
    assert entry["last_status"] == "failed"
    assert line.startswith(f"scheduled switch to loadout '{PAIR}' failed: Starting '{PAIR}' "
                           f"failed: docker compose up for compose.inference.yml: exit 1.")
    assert SECRET not in line


@pytest.mark.anyio
async def test_the_next_manual_switch_is_not_called_scheduled(watched, schedule):  # noqa: F811
    await _run_entry(schedule)

    await watched.switch(PAIR)

    assert watched.lines()[-1] == STARTED


@pytest.mark.anyio
@pytest.mark.parametrize("setup,line", [
    ("unknown", "scheduled switch to loadout 'deleted-since' was not started: unknown profile "
                "'deleted-since'"),
    ("vram", "scheduled switch to loadout 'inference-pair-a' was not started: Insufficient VRAM:"),
    ("busy", "scheduled switch to loadout 'inference-pair-a' was not started: another switch, a "
             "Stop or other work on the services was in progress"),
    ("broken", "scheduled switch to loadout 'inference-pair-a' was not started: an error "
               f"(ValueError); {LOG}"),
])
async def test_a_scheduled_switch_that_is_not_started_is_one_line(
        watched, schedule, monkeypatch, setup, line):  # noqa: F811
    profile = PAIR
    if setup == "unknown":
        profile = "deleted-since"
    elif setup == "vram":
        watched.lm.set_free(1)
    elif setup == "busy":
        watched.lm.main._maintenance.append(f"a config update ({SECRET})")
    else:
        def broken(*_a):
            raise ValueError(SECRET)
        monkeypatch.setattr(schedule.main, "validate_activation", broken)

    await _run_entry(schedule, profile=profile)

    (said,) = watched.lines()
    assert said.startswith(line) and SECRET not in said


@pytest.mark.anyio
@pytest.mark.parametrize("kept, quoted", [
    ("has an invalid environment", " and cannot be activated: "),
    ("has an invalid vram_required_gb", ": "),
    ("holds is not known", ", as "),
    ("is not defined; stop it first", " (custom loadout no longer valid: "),
])
async def test_a_refusal_that_quotes_the_loadout_is_cut_for_the_open_feed(
        watched, schedule, monkeypatch, kept, quoted):  # noqa: F811
    monkeypatch.setattr(schedule.main, "validate_activation",
                        lambda *_a: f"Profile '{PAIR}' {kept}{quoted}{SECRET}")

    entry = await _run_entry(schedule)

    assert SECRET in entry["last_error"]        # GET /schedule, which needs a key
    assert watched.lines() == [f"scheduled switch to loadout '{PAIR}' was not started: "
                               f"Profile '{PAIR}' {kept}"]
