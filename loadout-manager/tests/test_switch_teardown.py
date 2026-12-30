"""
TASK-027 / issue #17 — a switch tears down the previous profile's services.
TASK-013 / issue #8  — backend side of the `switching` flag and transitions.

Mechanics under test (main.py, api/switch_steps.py): POST /activate/{name} -> background do_switch():
  switching=True -> pull (one per compose file, best effort)
  -> stop_all_services() (docker compose --profile '*' down --remove-orphans x3)
  -> sleep(3) -> docker compose up -d <services> (one per compose file)
  -> state update
  -> switching=False (finally).

TestClient runs the background task to completion before the POST returns, so
"during the transition" is observed from inside the fake subprocess (Call.switching),
from the pushed /ws events, and, for true concurrency, via async tests that park
the switch mid-flight.
"""

import asyncio
import json
import subprocess

import pytest
from loop_probe import LoopProbe

ALL_COMPOSE = {"compose.inference.yml", "compose.training.yml", "compose.studio.yml"}


def is_4xx(resp):
    return 400 <= resp.status_code < 500


# ── Teardown ordering and state update ───────────────────────────────────────

# Pairs must not be declared incompatible: the incompatibility gate (#16)
# refuses those before any teardown (see test_incompatibility_gate.py).
def _undeclared(lm, monkeypatch, name):
    """``name`` without any incompatibility, for a case no two built-ins offer."""
    profiles = lm.main.load_profiles()
    for other, p in profiles.items():
        p["incompatible_with"] = [] if other == name else [n for n in p.get("incompatible_with", []) if n != name]
    monkeypatch.setattr(lm.main, "load_profiles", lambda: profiles)


@pytest.mark.parametrize("a,b", [
    ("inference-pair-b", "training-unsloth"),    # inference -> training
    ("training-unsloth", "inference-pair-b"),    # training  -> inference
    ("image-studio", "training-unsloth"),        # 2-compose-file outgoing profile
    ("inference-pair-a", "inference-pair-b"),    # multi-service outgoing profile
])
def test_switch_stops_previous_stacks_before_starting_the_new_profile(lm, monkeypatch, a, b):
    if a == "image-studio":        # the only built-in with two files; it clashes with every other one
        _undeclared(lm, monkeypatch, a)
    lm.make_active(a)
    r = lm.activate(b)
    assert r.status_code == 200, r.text

    (up,) = lm.docker.starts
    downs = lm.docker.downs
    # Every compose file the OUTGOING profile used was taken down...
    stopped_files = {f for c in downs for f in c.compose_files}
    assert set(lm.profiles[a]["compose_files"]) <= stopped_files
    # ...and every stop happened strictly before the start.
    assert downs and all(c.seq < up.seq for c in downs)

    # The new profile is what was started.
    assert up.compose_files == lm.profiles[b]["compose_files"]
    assert up.cmd[-len(lm.profiles[b]["services"]):] == lm.profiles[b]["services"]


def test_switch_stops_all_three_managed_stacks(lm):
    lm.make_active("inference-pair-b")
    lm.activate("training-unsloth")
    assert {f for c in lm.docker.downs for f in c.compose_files} == ALL_COMPOSE
    assert len(lm.docker.downs) == 3


def test_state_after_successful_switch(lm, main_module):
    lm.make_active("inference-pair-b")
    before = lm.state["last_switched"]
    assert lm.activate("training-unsloth").status_code == 200

    s = lm.client.get("/status").json()
    assert s["active_profile"] == "training-unsloth"
    assert s["running_services"] == ["unsloth"]
    assert s["switching"] is False
    assert s["last_switched"] > before

    # Persisted for restart, and `switching` is deliberately not persisted.
    saved = json.loads(main_module.STATE_PATH.read_text())
    assert saved["active_profile"] == "training-unsloth"
    assert saved["running_services"] == ["unsloth"]
    assert "switching" not in saved


def test_listing_reflects_new_active_profile(lm):
    lm.make_active("inference-pair-b")
    lm.activate("training-unsloth")
    body = lm.client.get("/loadouts").json()
    assert [n for n, p in body.items() if p["active"]] == ["training-unsloth"]


# ── `switching` flag ─────────────────────────────────────────────────────────

def test_switching_true_for_every_docker_call_and_false_afterwards(lm):
    lm.make_active("inference-pair-b")
    assert lm.state["switching"] is False
    lm.activate("training-unsloth")
    assert len(lm.docker.calls) == 5  # 1 x pull + 3 x down + 1 x up
    assert all(c.switching is True for c in lm.docker.calls)
    assert lm.state["switching"] is False


def test_ws_events_bracket_the_transition(lm):
    lm.make_active("inference-pair-b")
    lm.activate("training-unsloth")
    ev = lm.ws.events
    # Raised in the first event, lowered only in the last; the events between
    # report each step (#275).
    assert [e["switching"] for e in ev] == [True] * (len(ev) - 1) + [False]
    assert [e["phase"] for e in ev] == [None, "pulling", "stopping", "checking_vram",
                                        "starting", None]
    # Opening event: flag raised. Closing event: flag lowered, new profile visible.
    assert ev[-1]["active_profile"] == "training-unsloth"
    assert ev[-1]["running_services"] == ["unsloth"]


def test_dead_websocket_client_cannot_wedge_the_flag(lm):
    lm.add_ws(fail=True)
    lm.activate("training-unsloth")
    assert lm.state["switching"] is False
    assert lm.state["active_profile"] == "training-unsloth"


def test_unwritable_state_file_cannot_wedge_the_flag(lm, monkeypatch, tmp_path):
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x")
    monkeypatch.setattr(lm.main, "STATE_PATH", blocker / "state.json")
    assert lm.activate("training-unsloth").status_code == 200
    assert lm.state["switching"] is False
    assert lm.state["active_profile"] == "training-unsloth"


def test_persisted_switching_true_is_not_restored_after_restart(lm, tmp_path, monkeypatch):
    p = tmp_path / "persisted.json"
    p.write_text(json.dumps({"active_profile": "inference-pair-a", "switching": True,
                             "last_switched": 5.0, "running_services": ["vllm-pair-a", "vllm-embed"]}))
    monkeypatch.setattr(lm.main, "STATE_PATH", p)
    lm.main.load_state()
    assert lm.state["switching"] is False
    assert lm.state["active_profile"] == "inference-pair-a"


# ── Failure paths ────────────────────────────────────────────────────────────

FAILURES = {
    "up_nonzero_rc": lambda d: d.fail("up", rc=1, stderr="port already allocated"),
    "up_timeout": lambda d: d.raise_on("up", subprocess.TimeoutExpired("docker", 120)),
    "docker_binary_missing": lambda d: d.raise_on("up", FileNotFoundError("docker")),
}


@pytest.mark.parametrize("mode", FAILURES)
def test_failed_start_leaves_flag_and_state_consistent(lm, mode, main_module):
    FAILURES[mode](lm.docker)
    lm.make_active("inference-pair-b")
    r = lm.activate("training-unsloth")

    # Accepted at the door: failure is only visible afterwards, through state.
    assert r.status_code == 200
    # The flag is NOT stuck.
    assert lm.state["switching"] is False
    assert lm.client.get("/status").json()["switching"] is False
    # Old profile was already torn down, new one never came up: nothing active.
    assert lm.state["active_profile"] is None
    assert lm.state["running_services"] == []
    saved = json.loads(main_module.STATE_PATH.read_text())
    assert saved["active_profile"] is None
    assert saved["running_services"] == []
    # Closing event pushed so clients can leave the "switching" UI.
    assert lm.ws.events[-1]["switching"] is False
    assert lm.ws.events[-1]["active_profile"] is None


def test_failed_switch_can_be_retried(lm):
    lm.docker.fail("up")
    assert lm.activate("training-unsloth").status_code == 200
    assert lm.state["active_profile"] is None
    lm.docker.rules.clear()
    assert lm.activate("training-unsloth").status_code == 200
    assert lm.state["active_profile"] == "training-unsloth"


@pytest.mark.parametrize("mode", ["up_nonzero_rc", "up_timeout"])
def test_failed_start_triggers_cleanup_of_partially_started_services(lm, mode):
    FAILURES[mode](lm.docker)
    lm.activate("inference-huihui-fp8-dual")
    (up,) = lm.docker.starts
    cleanup = [c for c in lm.docker.downs if c.seq > up.seq]
    assert cleanup, "state was reset to 'nothing running' but no `down` followed the failed `up`"


@pytest.mark.parametrize("how", ["nonzero_rc", "timeout"])
def test_switch_does_not_start_new_profile_if_teardown_failed(lm, how):
    if how == "nonzero_rc":
        lm.docker.fail("down", rc=1, stderr="cannot stop container")
    else:
        lm.docker.raise_on("down", subprocess.TimeoutExpired("docker", 60))
    # A compatible pair, so only the teardown failure can stop the start.
    lm.make_active("inference-pair-b")
    assert lm.activate("training-unsloth").status_code == 200
    assert lm.docker.downs, "teardown must have been attempted"
    assert lm.docker.starts == []
    # We do not know what is still up, so the old profile is not written off.
    assert lm.state["active_profile"] == "inference-pair-b"
    assert lm.state["last_error"]
    # The partial failure is visible to clients, not only in the log.
    assert lm.client.get("/status").json()["last_error"]
    assert lm.ws.events[-1]["last_error"]
    assert lm.state["switching"] is False


def test_failed_start_with_failed_cleanup_keeps_the_new_profile_recorded(lm):
    """Review item 4: if `up` fails and the cleanup `down` fails too, some of the
    new profile may be running. State must not claim nothing is up."""
    lm.docker.fail("up", rc=1, stderr="port already allocated")

    def cleanup_down_fails(c):
        if c.verb == "down" and lm.docker.starts:
            return subprocess.CompletedProcess(c.cmd, 1, "", "cannot stop container")
    lm.docker.rules.append(cleanup_down_fails)

    assert lm.activate("inference-huihui-fp8-dual").status_code == 200
    (up,) = lm.docker.starts
    assert [c for c in lm.docker.downs if c.seq > up.seq], "cleanup must be attempted"
    assert lm.state["active_profile"] == "inference-huihui-fp8-dual"
    assert lm.state["running_services"] == lm.profiles["inference-huihui-fp8-dual"]["services"]
    assert lm.state["last_error"]
    assert lm.state["switching"] is False
    # ...so the incompatibility gate still sees it as running.
    assert lm.activate("training-lora-text").status_code == 409


@pytest.mark.anyio
async def test_error_before_teardown_leaves_state_alone(lm, monkeypatch):
    """Review item 6: a profile that cannot be loaded fails before anything is
    stopped, so the running profile must stay recorded."""
    lm.make_active("inference-pair-b")

    def broken():
        raise KeyError("profiles")
    monkeypatch.setattr(lm.main, "load_profiles", broken)
    await lm.main.do_switch("training-unsloth")
    assert lm.docker.calls == []
    assert lm.state["active_profile"] == "inference-pair-b"
    assert lm.state["running_services"] == ["vllm-pair-b"]
    assert lm.state["last_error"]
    assert lm.state["switching"] is False


@pytest.mark.parametrize("how", ["nonzero_rc", "timeout"])
def test_stop_reports_failure_if_teardown_failed(lm, how):
    if how == "nonzero_rc":
        lm.docker.fail("down", rc=1, stderr="cannot stop container")
    else:
        lm.docker.raise_on("down", subprocess.TimeoutExpired("docker", 60))
    lm.make_active("inference-pair-b")
    r = lm.client.post("/stop")
    # Accepted and run in the background (#275); the failure is reported the
    # way a failed switch is: last_error in /status and /ws.
    assert r.status_code == 200 and r.json()["status"] == "stopping"
    assert lm.state["active_profile"] == "inference-pair-b"
    assert lm.state["last_error"].startswith("Stop failed")
    assert lm.client.get("/status").json()["last_error"] == lm.state["last_error"]
    assert lm.ws.events[-1]["last_error"] == lm.state["last_error"]
    assert lm.state["switching"] is False


# ── Event loop ───────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_event_loop_stays_responsive_during_switch(lm, async_client):
    """Every docker call of a switch is a LoopProbe call: it only returns once
    the event loop has run while it was in progress, so a call made on the loop
    (or awaited synchronously from it) is caught without a wall-clock threshold
    (#320)."""
    probe = LoopProbe(asyncio.get_running_loop())

    def probe_rule(c):
        probe.block(" ".join(c.cmd[:2] + [c.verb or ""]))
    lm.docker.rules.insert(0, probe_rule)

    r = await async_client.post("/activate/training-unsloth")

    assert r.status_code == 200
    assert lm.docker.starts, "the switch never reached `up`"
    assert [c for c in lm.docker.calls if c.on_loop] == []
    probe.assert_loop_stayed_free()


# ── Concurrency / rejection while switching ──────────────────────────────────

@pytest.mark.anyio
async def test_activation_and_stop_are_rejected_while_switching(lm, async_client):
    parked = asyncio.Event()
    release = asyncio.Event()

    async def sleep(delay):
        parked.set()
        await release.wait()
    lm.sleep_hook = sleep

    first = asyncio.create_task(async_client.post("/activate/training-unsloth"))
    await asyncio.wait_for(parked.wait(), 5)

    # Mid-transition: flag is up and visible to a second client.
    s = (await async_client.get("/status")).json()
    assert s["switching"] is True

    calls_before = len(lm.docker.calls)
    r2 = await async_client.post("/activate/inference-pair-a")
    assert is_4xx(r2)
    assert r2.status_code == 409
    r3 = await async_client.post("/stop")
    assert r3.status_code == 409
    assert len(lm.docker.calls) == calls_before, "rejected requests must not touch docker"

    release.set()
    r1 = await asyncio.wait_for(first, 5)
    assert r1.status_code == 200
    assert lm.state["switching"] is False
    assert lm.state["active_profile"] == "training-unsloth"  # the 2nd request did not win
    assert len(lm.docker.starts) == 1


@pytest.mark.anyio
async def test_two_back_to_back_activations_cannot_both_be_accepted(lm, async_client):
    r1, r2 = await asyncio.gather(
        async_client.post("/activate/training-unsloth"),
        async_client.post("/activate/inference-pair-a"),
    )
    codes = sorted([r1.status_code, r2.status_code])
    assert codes[0] == 200 and is_4xx_code(codes[1]), codes
    assert len(lm.docker.starts) == 1


def is_4xx_code(code):
    return 400 <= code < 500


def test_no_docker_call_runs_on_the_event_loop(lm):
    lm.make_active("inference-pair-b")
    assert lm.activate("training-unsloth").status_code == 200
    lm.client.post("/stop")
    assert lm.docker.calls, "expected docker calls"
    assert [c for c in lm.docker.calls if c.on_loop] == []


def test_nvml_reads_do_not_run_on_the_event_loop(lm, monkeypatch):
    """Every NVML read a request or the switch makes happens in a worker thread:
    the activation gate, the post-teardown VRAM check, /status and /health."""
    from api import gpu as gpu_api
    reads = []

    def spy(real=lm.main.read_gpu_telemetry):
        try:
            asyncio.get_running_loop()
            reads.append("loop")
        except RuntimeError:
            reads.append("thread")
        return real()

    monkeypatch.setattr(lm.main, "read_gpu_telemetry", spy)
    # /status and /health read through api/gpu.py's cached_gpu_telemetry (#274).
    cached = gpu_api.cached_gpu_telemetry
    monkeypatch.setattr(lm.main, "cached_gpu_telemetry", lambda *a: spy(lambda: cached(*a)))
    lm.make_active("inference-pair-b")
    assert lm.activate("training-unsloth").status_code == 200   # gate + post-teardown check
    assert lm.client.get("/status").status_code == 200
    assert lm.client.get("/health").status_code == 200
    assert len(reads) >= 4, reads
    assert "loop" not in reads, reads


@pytest.mark.anyio
async def test_stop_and_activate_cannot_both_be_accepted(lm, async_client):
    lm.make_active("inference-pair-b")
    r_stop, r_act = await asyncio.gather(
        async_client.post("/stop"),
        async_client.post("/activate/training-unsloth"),
    )
    codes = sorted([r_stop.status_code, r_act.status_code])
    assert codes[0] == 200 and is_4xx_code(codes[1]), codes
    assert lm.state["switching"] is False


def test_stop_releases_the_switch_slot_even_if_stopping_fails(lm, monkeypatch):
    async def boom():
        raise RuntimeError("docker socket gone")
    monkeypatch.setattr(lm.main.switch_steps, "stop_all_services", boom)
    lm.client.post("/stop")
    assert lm.state["switching"] is False
    assert lm.state["phase"] is None
    assert "Stop failed: RuntimeError" in lm.state["last_error"]


# ── Edge cases ───────────────────────────────────────────────────────────────

def test_unknown_profile_is_404_and_touches_nothing(lm):
    lm.make_active("inference-pair-b")
    before = lm.snapshot()
    r = lm.activate("no-such-profile")
    assert r.status_code == 404
    assert lm.docker.calls == []
    assert lm.snapshot() == before
    assert lm.ws.events == []


def test_unknown_profile_is_404_even_while_switching(lm):
    lm.state["switching"] = True
    assert lm.activate("no-such-profile").status_code == 404


def test_activate_while_switching_flag_set_is_409_and_starts_nothing(lm):
    lm.state["switching"] = True
    r = lm.activate("inference-pair-a")
    assert r.status_code == 409
    assert r.json()["detail"] == {"message": "Profile switch already in progress", "code": "busy"}
    assert lm.docker.calls == []


def test_stop_while_switching_is_409(lm):
    lm.state["switching"] = True
    r = lm.client.post("/stop")
    assert r.status_code == 409
    assert r.json()["detail"] == {"message": "Profile switch in progress", "code": "busy"}
    assert lm.docker.calls == []


def test_stop_tears_down_everything_and_clears_state(lm):
    lm.make_active("training-lora-text")
    r = lm.client.post("/stop")
    assert r.status_code == 200
    assert {f for c in lm.docker.downs for f in c.compose_files} == ALL_COMPOSE
    assert lm.docker.starts == []
    assert lm.state["active_profile"] is None
    assert lm.state["running_services"] == []
    assert lm.state["switching"] is False


# ── idle ─────────────────────────────────────────────────────────────────────

def test_idle_activation_tears_down_all_stacks(lm):
    lm.make_active("inference-4gpu")
    assert lm.activate("idle").status_code == 200
    assert {f for c in lm.docker.downs for f in c.compose_files} == ALL_COMPOSE
    assert lm.state["switching"] is False


def test_idle_never_issues_a_bare_compose_up(lm):
    lm.make_active("inference-4gpu")
    lm.activate("idle")
    bare = [c for c in lm.docker.starts if not c.compose_files]
    assert bare == [], bare


def test_idle_becomes_the_active_profile(lm):
    lm.make_active("inference-4gpu")
    lm.activate("idle")
    assert lm.state["active_profile"] == "idle"
    assert lm.state["running_services"] == []


# ── #250: a whisper left in the old ai-voice project is outside every loadout ─

class _Labelled:
    def __init__(self, project):
        self.name = "whisper"
        self.labels = {"com.docker.compose.project": project}
        self.removed = False

    def remove(self, force=False):
        self.removed = force


@pytest.mark.parametrize("project,removed", [("ai-voice", True), ("ai-inference", False)])
def test_teardown_removes_only_the_legacy_whisper(lm, monkeypatch, project, removed):
    import asyncio
    c = _Labelled(project)
    monkeypatch.setattr(lm.main.switch_steps.services_api, "_sdk_find", lambda name: c if name == "whisper" else None)
    assert asyncio.run(lm.main.switch_steps.stop_all_services()) == []
    assert c.removed is removed


def test_a_legacy_whisper_that_cannot_be_removed_fails_the_teardown(lm, monkeypatch):
    import asyncio
    c = _Labelled("ai-voice")

    def boom(force=False):
        raise RuntimeError("busy")
    c.remove = boom
    monkeypatch.setattr(lm.main.switch_steps.services_api, "_sdk_find", lambda name: c)
    failures = asyncio.run(lm.main.switch_steps.stop_all_services())
    assert len(failures) == 1 and "legacy whisper" in failures[0]


@pytest.mark.parametrize("target", ["inference-4gpu", "inference-pair-a"])
def test_every_activation_removes_the_legacy_whisper_before_the_up(lm, monkeypatch, target):
    """Re-activating the loadout that is already active goes through do_switch too
    (full teardown, then up), so the legacy whisper is gone before `up` creates
    the loadout's own `whisper` (same container name)."""
    c = _Labelled("ai-voice")
    order = []

    def remove(force=False):
        order.append(("remove", len(lm.docker.starts)))
        c.removed = True
    c.remove = remove
    monkeypatch.setattr(lm.main.switch_steps.services_api, "_sdk_find",
                        lambda name: c if name == "whisper" and not c.removed else None)
    lm.make_active(target)
    assert lm.activate(target).status_code == 200      # the same loadout again
    assert order == [("remove", 0)]                    # removed with no `up` issued yet
    assert len(lm.docker.starts) == 1
