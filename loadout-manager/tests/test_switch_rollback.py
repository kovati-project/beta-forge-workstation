"""
#275 -- a failed switch no longer leaves nothing running, and the operations
around a switch are bounded and visible.

1. Rollback: when the new profile cannot start after the old one was torn
   down (VRAM taken by something unmanaged, a failed `up`), the old profile is
   started again and last_error says so.
2. The VRAM gate also checks GPUs that gpu_assignment uses outside
   exclusive_gpus (vllm-embed on GPU1 in inference-pair-a).
3. docker compose calls made from api/services.py have a timeout.
4. `phase` in /status and /ws says which step a switch or stop is on.
5. /stop runs in the background, as /activate does, and broadcasts on entry.
6. A single GPU service start/stop keeps switches out without raising
   `switching` (see test_service_gates_and_storage_delete.py).
7. Config updates, stack updates/rollbacks and service restarts are refused
   while a switch runs, and a switch is refused while they run.

Nothing here talks to docker or a GPU: both are faked (conftest.py).
"""

import asyncio
import re
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"


def up_fails(h, compose_file=None, rc=1, stderr="port already allocated"):
    """`up` fails (for one compose file, or for all)."""
    def rule(c):
        if c.verb == "up" and (compose_file is None or compose_file in c.compose_files):
            return subprocess.CompletedProcess(c.cmd, rc, "", stderr)
    h.docker.rules.append(rule)


def set_free_after_down(h, free_gb):
    def rule(c):
        if c.verb == "down":
            h.set_free(free_gb)
    h.docker.rules.append(rule)


def started(h):
    return [(c.compose_files, c.cmd[c.cmd.index("-d") + 1:]) for c in h.docker.starts]


# ── 1. rollback ──────────────────────────────────────────────────────────────

def test_failed_up_rolls_back_to_the_outgoing_profile(lm):
    lm.make_active("inference-pair-b")
    up_fails(lm, "compose.training.yml")
    assert lm.activate("training-unsloth").status_code == 200

    assert started(lm) == [(["compose.training.yml"], ["unsloth"]),
                           (["compose.inference.yml"], ["vllm-pair-b"])]
    # the failed start was cleaned up before the old profile came back
    rollback_up = lm.docker.starts[-1]
    assert [c for c in lm.docker.downs if lm.docker.starts[0].seq < c.seq < rollback_up.seq]
    assert lm.state["active_profile"] == "inference-pair-b"
    assert lm.state["running_services"] == ["vllm-pair-b"]
    assert lm.state["last_switched"] == 1000.0          # not a new switch
    err = lm.state["last_error"]
    assert "Switch to 'training-unsloth' failed" in err
    assert "docker compose up for compose.training.yml: exit 1" in err
    assert "Rolled back to 'inference-pair-b'" in err
    assert lm.state["switching"] is False and lm.state["phase"] is None
    assert lm.ws.events[-1]["active_profile"] == "inference-pair-b"


def test_vram_refused_after_teardown_rolls_back(lm):
    """Something unmanaged holds GPU0/3 once the old profile is down: the
    pre-check could not see it (the outgoing profile's VRAM was about to be
    freed), the post-teardown check refuses, and the old profile restarts."""
    lm.make_active("inference-pair-b")
    set_free_after_down(lm, [1, 24, 24, 1])
    assert lm.activate("training-unsloth").status_code == 200

    assert started(lm) == [(["compose.inference.yml"], ["vllm-pair-b"])]
    assert lm.state["active_profile"] == "inference-pair-b"
    assert "Insufficient VRAM" in lm.state["last_error"]
    assert "Rolled back to 'inference-pair-b'" in lm.state["last_error"]


def test_rollback_that_fails_too_leaves_nothing_recorded(lm):
    lm.make_active("inference-pair-b")
    up_fails(lm)
    assert lm.activate("training-unsloth").status_code == 200

    assert len(lm.docker.starts) == 2                    # new profile, then the rollback
    assert lm.state["active_profile"] is None
    assert lm.state["running_services"] == []
    assert "Rolling back to 'inference-pair-b' failed too" in lm.state["last_error"]
    assert "nothing is running" in lm.state["last_error"]
    assert lm.state["switching"] is False


def test_rollback_vram_refusal_starts_nothing(lm):
    lm.make_active("inference-pair-b")
    set_free_after_down(lm, 1)                           # nothing fits any more
    assert lm.activate("training-unsloth").status_code == 200
    assert lm.docker.starts == []
    assert lm.state["active_profile"] is None
    assert "failed too" in lm.state["last_error"]


def test_rollback_whose_cleanup_fails_keeps_the_old_profile_recorded(lm):
    lm.make_active("inference-pair-b")
    up_fails(lm)

    def second_cleanup_fails(c):
        if c.verb == "down" and len(lm.docker.starts) >= 2:
            return subprocess.CompletedProcess(c.cmd, 1, "", "cannot stop container")
    lm.docker.rules.insert(0, second_cleanup_fails)

    assert lm.activate("training-unsloth").status_code == 200
    # Some of inference-pair-b may be up: the gates must keep seeing it.
    assert lm.state["active_profile"] == "inference-pair-b"
    assert "/stop it" in lm.state["last_error"]


def test_no_rollback_when_nothing_was_running(lm):
    up_fails(lm)
    assert lm.activate("training-unsloth").status_code == 200
    assert len(lm.docker.starts) == 1
    assert lm.state["active_profile"] is None
    assert "Nothing was running before the switch" in lm.state["last_error"]


def test_no_rollback_on_top_of_a_failed_cleanup(lm):
    """If the new profile may still be partly up, starting the old one on top
    of it is the VRAM conflict the gates exist to prevent."""
    lm.make_active("inference-pair-b")
    up_fails(lm, "compose.training.yml")

    def cleanup_fails(c):
        if c.verb == "down" and lm.docker.starts:
            return subprocess.CompletedProcess(c.cmd, 1, "", "cannot stop container")
    lm.docker.rules.insert(0, cleanup_fails)

    assert lm.activate("training-unsloth").status_code == 200
    assert len(lm.docker.starts) == 1
    assert lm.state["active_profile"] == "training-unsloth"


def test_rollback_reports_its_phases(lm):
    lm.make_active("inference-pair-b")
    up_fails(lm, "compose.training.yml")
    lm.activate("training-unsloth")
    phases = [e["phase"] for e in lm.ws.events]
    assert phases == [None, "pulling", "stopping", "checking_vram", "starting",
                      "cleaning_up", "rolling_back", None]


# ── 2. the VRAM gate sees gpu_assignment ─────────────────────────────────────

def test_gate_checks_a_gpu_assigned_outside_exclusive_gpus(lm):
    """inference-pair-a: exclusive_gpus [0, 3], but vllm-embed runs on GPU1.
    With GPU1 full it used to pass the gate and fail only once started."""
    lm.set_free([24, 0.5, 24, 24])
    r = lm.activate("inference-pair-a")
    assert r.status_code == 409
    assert "GPU1" in r.json()["detail"]["message"]
    assert lm.docker.writes == []


def test_gate_accepts_room_for_the_assigned_gpu(lm):
    lm.set_free([24, 2.0, 0, 24])            # GPU2 is not the profile's: not counted
    assert lm.activate("inference-pair-a").status_code == 200


def test_assigned_gpu_that_is_not_visible_is_refused(lm, monkeypatch):
    profile = dict(lm.profiles["inference-pair-a"])
    profile["gpu_assignment"] = {**profile["gpu_assignment"], "vllm-embed": ["7"]}
    reason = lm.main.activation_gates._check_vram("inference-pair-a", profile, lm.main.get_gpu_telemetry(),
                                                  outgoing_running=False)
    assert reason and "[7]" in reason


# ── 3. compose calls from api/services.py are bounded ────────────────────────

@pytest.mark.anyio
async def test_service_compose_call_times_out_and_kills(lm, monkeypatch):
    from api import services

    class Hung:
        returncode = None
        killed = False

        async def communicate(self):
            await asyncio.sleep(3600)

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            return -9

    proc = Hung()

    async def fake_exec(*argv, **kwargs):
        return proc
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(services, "COMPOSE_TIMEOUT_S", 0.05)
    rc, out = await services._compose("compose.inference.yml", "up", "-d", "vllm-pair-a")
    assert rc == 124 and "timed out" in out
    assert proc.killed


# ── 4. phase in /status ──────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_status_reports_the_phase_mid_switch(lm, async_client):
    parked = asyncio.Event()
    release = asyncio.Event()

    async def sleep(delay):
        parked.set()
        await release.wait()
    lm.sleep_hook = sleep
    lm.make_active("inference-pair-b")

    first = asyncio.create_task(async_client.post("/activate/training-unsloth"))
    await asyncio.wait_for(parked.wait(), 5)       # the GPU-release pause after teardown
    s = (await async_client.get("/status")).json()
    assert s["switching"] is True and s["phase"] == "stopping"
    release.set()
    assert (await asyncio.wait_for(first, 5)).status_code == 200
    s = (await async_client.get("/status")).json()
    assert s["switching"] is False and s["phase"] is None


# ── 5. /stop in the background ───────────────────────────────────────────────

def test_stop_is_accepted_and_broadcast_on_entry(lm):
    lm.make_active("inference-pair-b")
    r = lm.client.post("/stop")
    assert r.status_code == 200 and r.json()["status"] == "stopping"
    ev = lm.ws.events
    assert (ev[0]["switching"], ev[0]["phase"]) == (True, "stopping")
    assert (ev[-1]["switching"], ev[-1]["phase"]) == (False, None)
    assert ev[-1]["active_profile"] is None


# ── 7. one slot for everything that recreates containers ─────────────────────

def test_maintenance_and_switch_exclude_each_other(lm):
    m = lm.main
    assert m._claim_maintenance("a config update")
    assert m._claim_maintenance("restarting grafana")      # not exclusive between themselves
    assert m._claim_switch() is False
    r = lm.activate("idle")
    assert r.status_code == 409 and "config update" in r.json()["detail"]["message"]
    assert lm.client.post("/stop").status_code == 409
    m._release_maintenance("a config update")
    m._release_maintenance("restarting grafana")
    assert m._claim_switch() is True
    assert m._claim_maintenance("a config update") is False
    lm.state["switching"] = False


@pytest.fixture
def cfg(api, monkeypatch):
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    monkeypatch.setattr(api.secrets, "HOST_COMPOSE_DIR", "/srv/beta-workstation/docker")
    api.env_file.write_text("HUGGINGFACE_TOKEN=old\n")
    return api


def test_config_update_is_refused_while_switching(lm, cfg):
    lm.state["switching"] = True
    r = cfg.client.patch("/api/config/HUGGINGFACE_TOKEN", json={"value": "new"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "busy"
    assert cfg.env_file.read_text() == "HUGGINGFACE_TOKEN=old\n"     # nothing saved
    assert cfg.exec.calls == []
    lm.state["switching"] = False


def test_switch_is_refused_while_a_config_update_recreates(lm, cfg):
    seen = {}
    cfg.exec.on(lambda a: "ps" in a and a[-1] == "axolotl", lines=["c0ffee"])
    cfg.exec.on(lambda a: "up" in a and "--force-recreate" in a,
                effect=lambda a: seen.setdefault("activate", lm.client.post("/activate/idle")))
    r = cfg.client.patch("/api/config/HUGGINGFACE_TOKEN", json={"value": "new"})
    assert r.status_code == 200, r.text
    assert seen["activate"].status_code == 409
    assert "config update" in seen["activate"].json()["detail"]["message"]
    assert lm.main._maintenance == []


@pytest.mark.anyio
async def test_service_restart_is_refused_while_switching(lm, api):
    from api import operations
    lm.state["switching"] = True
    entry = {"name": "grafana", "container": "grafana", "profiles": [],
             "compose_file": "compose.monitoring.yml"}
    with pytest.raises(HTTPException) as e:
        await operations._recreate_and_verify(entry, "running")
    assert e.value.status_code == 409
    assert api.exec.calls == []
    lm.state["switching"] = False


def test_stack_update_is_refused_while_switching(lm, api, monkeypatch):
    from api import stack
    monkeypatch.setattr(stack, "docker_client", object())
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    lm.state["switching"] = True
    r = api.client.post("/api/stack/update")
    lines = re.findall(r"^data: (.*)$", r.text, re.M)
    assert any("profile switch is in progress" in l for l in lines), lines
    assert api.exec.calls == []
    assert not stack._stack_lock.locked()
    lm.state["switching"] = False
