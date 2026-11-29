"""
#190 -- the VRAM gate asks for what vLLM asks for, and deals with whisper.

1. On vLLM GPUs the per-GPU requirement is --gpu-memory-utilization x the card
   (read from compose.inference.yml), not an even share of the whole-card
   vram_required_gb. The old share (22 to 22.5 GB for the 4-GPU profiles)
   refused switches vLLM itself could start (19.7 to 22 GB).
2. whisper-stt is outside the managed stacks (a teardown never stops it) but the
   manager may stop it itself: when a switch needs the VRAM it holds, or leaves
   no room for it, do_switch stops it (the same helper POST
   /services/whisper-stt/stop uses) and says so in state["whisper"]; when the
   target leaves room it is left running; it is started again afterwards only
   if the new profile leaves room. The activation gate credits what stopping
   it frees instead of refusing. Footprint and GPU come from the services layer
   and config, measured per-process VRAM is preferred when NVML can match it.

Nothing here talks to docker or a GPU: the docker SDK lookup, the services-layer
stop/start and NVML are replaced by fakes.
"""

import pytest
from fastapi import HTTPException

CARD = 24.0
RESERVE = 0.5

# Fraction of each GPU the profile's vLLM services claim, from the
# --gpu-memory-utilization values in compose.inference.yml (vllm-embed 0.08
# shares GPU1 with the 0.84 / 0.92 services). Profiles with non-vLLM GPUs
# (training, ComfyUI) only list their vLLM ones.
EXPECTED_FRACTIONS = {
    "inference-pair-a": {0: .92, 3: .92, 1: .08},
    "inference-pair-b": {1: .92, 2: .92},
    "inference-4gpu": {0: .82, 1: .90, 2: .82, 3: .82},
    "inference-4gpu-large": {0: .82, 1: .82, 2: .82, 3: .82},
    "inference-huihui-4gpu": {0: .82, 1: .90, 2: .82, 3: .82},
    "inference-huihui-coder-4gpu": {0: .82, 1: .90, 2: .82, 3: .82},
    "inference-huihui-fp8-dual": {0: .92, 3: .92, 1: .92, 2: .84},
    "dual-stack": {0: .92, 1: .92, 2: .92, 3: .92},
    "image-studio": {1: .92, 2: .92},
}
VLLM_ONLY = [n for n in EXPECTED_FRACTIONS if n != "image-studio"]


@pytest.fixture(autouse=True)
def _pin_reserve(lm, monkeypatch):
    monkeypatch.setattr(lm.main, "VRAM_RESERVE_GB_PER_GPU", RESERVE)


def set_free_after_down(h, free_gb):
    def rule(c):
        if c.verb == "down":
            h.set_free(free_gb)
    h.docker.rules.append(rule)


# ── the requirement comes from vLLM's own setting ────────────────────────────

@pytest.mark.parametrize("name", sorted(EXPECTED_FRACTIONS))
def test_requirement_is_read_from_the_compose_utilization(lm, name):
    got = lm.main._vllm_gpu_fractions(lm.profiles[name])
    assert got == pytest.approx(EXPECTED_FRACTIONS[name])


@pytest.mark.parametrize("name", ["training-lora-text", "training-lora-image",
                                  "training-unsloth", "idle"])
def test_profiles_without_vllm_gpus_have_no_derived_requirement(lm, name):
    assert lm.main._vllm_gpu_fractions(lm.profiles[name]) == {}


@pytest.mark.parametrize("command,expected", [
    ("/models/x\n --gpu-memory-utilization 0.92 --max-num-seqs 16", 0.92),
    ("--gpu-memory-utilization=0.8", 0.8),
    (["serve", "--gpu-memory-utilization", "0.5"], 0.5),
    ("--gpu-memory-utilization 1", 1.0),
    ("--gpu-memory-utilization ${VLLM_UTIL:-0.9}", None),   # resolved at start
    ("--gpu-memory-utilization 1.5", None),
    ("--gpu-memory-utilization 0", None),
    ("--max-num-seqs 16", None),
    (None, None),
])
def test_utilization_parsing(lm, command, expected):
    got = lm.main._command_utilization(command)
    assert got == (pytest.approx(expected) if expected is not None else None)


def test_every_vllm_gpu_in_a_profile_gets_a_derived_requirement(lm):
    """If a utilization stopped being a literal, the derivation would silently
    fall back to the whole-card figure for that profile."""
    for name, p in lm.profiles.items():
        vllm_gpus = {int(g) for svc, gpus in (p.get("gpu_assignment") or {}).items()
                     if svc.startswith("vllm-") for g in gpus}
        assert vllm_gpus <= set(lm.main._vllm_gpu_fractions(p)), name


def free_at_boundary(h, name, delta):
    """Free VRAM per GPU with every derived GPU `delta` GiB off the least vLLM
    accepts (utilization x card, less the rounding slack). GPUs the profile does
    not claim report 0 (they must not count); its non-vLLM GPUs are fully free."""
    p = h.profiles[name]
    fractions = EXPECTED_FRACTIONS[name]
    own = {int(i) for i in p["exclusive_gpus"]}
    return [0 if i not in own
            else (fractions[i] * CARD - h.main.VLLM_ROUNDING_SLACK_GB + delta) if i in fractions
            else CARD
            for i in range(4)]


@pytest.mark.parametrize("name", EXPECTED_FRACTIONS)
def test_exactly_what_vllm_needs_is_accepted(lm, name):
    lm.set_free(free_at_boundary(lm, name, 0))
    r = lm.activate(name)
    assert r.status_code == 200, r.text
    assert lm.state["active_profile"] == name


@pytest.mark.parametrize("name", EXPECTED_FRACTIONS)
def test_less_than_vllm_needs_is_refused_before_anything_happens(lm, name):
    lm.set_free(free_at_boundary(lm, name, -0.3))
    r = lm.activate(name)
    assert r.status_code == 409
    assert lm.docker.writes == []


def test_huihui_with_whisper_on_gpu2_is_accepted_though_the_old_share_refused_it(lm):
    """The #190 case: something holds 3 GB of GPU2, leaving 21.0 GB. vllm-huihui there needs
    0.82 x 24 = 19.7. The old even share (88 / 4 = 22, less the 0.5 reserve)
    wanted 21.5 free and refused, after the outgoing profile was gone."""
    free = [24, 24, 21.0, 24]
    old_need = lm.profiles["inference-huihui-4gpu"]["vram_required_gb"] / 4 - RESERVE
    assert free[2] < old_need
    lm.set_free(free)
    r = lm.activate("inference-huihui-4gpu")
    assert r.status_code == 200, r.text
    assert lm.state["active_profile"] == "inference-huihui-4gpu"


def test_4gpu_default_profile_needs_19_7_not_22_on_most_cards(lm):
    lm.set_free([20.0, 21.6, 20.0, 20.0])  # GPU1 also hosts vllm-embed (0.90 in all)
    assert lm.activate("inference-4gpu").status_code == 200


def test_vllm_requirement_scales_with_the_card(lm):
    """0.92 of a 16 GB card is 14.7 GB; an even share of 44 GB would be 22 and
    could never be met."""
    lm.set_free([15.0, 24, 24, 15.0], total_gb=16.0)
    assert lm.activate("inference-pair-a").status_code == 200


def test_unreadable_compose_falls_back_to_the_whole_card_share(lm, monkeypatch, tmp_path):
    """No compose file to read utilization from: the old requirement applies
    rather than none."""
    monkeypatch.setattr(lm.main.secrets_api, "COMPOSE_DIR", tmp_path)
    profile = lm.profiles["inference-huihui-4gpu"]
    assert lm.main._vllm_gpu_fractions(profile) == {}
    lm.set_free([24, 24, 21.0, 24])  # fine for vLLM (19.7), short of the 21.5 share
    reason = lm.main._check_vram("inference-huihui-4gpu", profile, lm.main.get_gpu_telemetry(),
                                 outgoing_running=False)
    assert reason and "GPU2" in reason


# ── whisper ──────────────────────────────────────────────────────────────────

class FakeContainer:
    status = "running"
    attrs = {"State": {"Pid": 4242}}


class Whisper:
    """Fakes the docker SDK lookup, NVML's per-process figure and the services
    layer's stop/start; records what the switch did to it."""

    def __init__(self, lm, monkeypatch, gpu=2, running=True, measured=None, held=2.0):
        self.lm, self.gpu, self.running, self.held = lm, gpu, running, held
        self.calls = []
        self.stop_error = None
        self.start_error = None
        self.measured = measured
        main = lm.main
        monkeypatch.setitem(main.config.GPU_ASSIGNMENT, "whisper-stt", [gpu])
        monkeypatch.setattr(main.services_api, "_sdk_find",
                            lambda name: FakeContainer() if self.running and name == "whisper" else None)
        monkeypatch.setattr(main.gpu_api, "process_vram_gb",
                            lambda g, pid: self.measured if (g, pid) == (self.gpu, 4242) else None)
        monkeypatch.setattr(main.services_api, "_stop", self.stop)
        monkeypatch.setattr(main.services_api, "_start", self.start)

    async def stop(self, name):
        self.calls.append(("stop", name, self.lm.docker.starts[:]))
        if self.stop_error:
            raise self.stop_error
        self.running = False
        dev = self.lm.nvml.devices[self.gpu]      # its VRAM comes back
        dev["free_gb"] = min(dev["total_gb"], dev["free_gb"] + self.held)
        return {"status": "stopping", "service": name}

    async def start(self, name):
        self.calls.append(("start", name, self.lm.docker.starts[:]))
        if self.start_error:
            raise self.start_error
        self.running = True
        return {"status": "starting", "service": name}

    @property
    def verbs(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def whisper(lm, monkeypatch):
    return lambda **kw: Whisper(lm, monkeypatch, **kw)


def test_whisper_is_stopped_when_the_target_leaves_it_no_room(lm, whisper):
    """image-studio's vllm-pair-b at 0.92 leaves 1.9 GB on GPU2. whisper (default
    GPU2) cannot load its model beside that, so the switch stops it: the vLLM
    start would otherwise sit at 1.9 GB of headroom with the card critical."""
    w = whisper()
    lm.make_active("inference-pair-a")
    lm.set_free(1)
    set_free_after_down(lm, [24, 24, 22.0, 24])      # whisper still holds 2 GB of GPU2
    assert lm.activate("image-studio").status_code == 200
    assert lm.state["active_profile"] == "image-studio"
    assert w.verbs[0] == "stop"
    assert w.calls[0][2] == []                        # stopped before anything was started
    info = lm.state["whisper"]
    assert info["action"] == "left_stopped" and info["gpu"] == 2
    assert info["source"] == "estimated" and info["held_gb"] == 2.0
    assert "stays stopped" in info["message"] and "GPU2" in info["message"]
    assert "start" not in w.verbs


def test_whisper_that_fits_beside_the_profile_is_left_running(lm, whisper):
    """inference-4gpu leaves 4.3 GB on GPU2: whisper's 2 GB plus 1 GB headroom fit."""
    w = whisper()
    lm.set_free([24, 24, 22.0, 24])
    assert lm.activate("inference-4gpu").status_code == 200
    assert w.calls == [] and lm.state["whisper"] is None


def test_footprint_comes_from_the_services_layer(lm, whisper, monkeypatch):
    """One footprint constant for the app: raise WHISPER_VRAM_GB (services) and
    the 4.3 GB under inference-4gpu stops being enough."""
    monkeypatch.setitem(lm.main.services_api.VRAM_GATED_SERVICES, "whisper-stt", 3.5)
    w = whisper()
    lm.set_free([24, 24, 20.5, 24])
    assert lm.activate("inference-4gpu").status_code == 200
    assert w.verbs[0] == "stop"
    assert not hasattr(lm.main, "EXTERNAL_HOLDER_VRAM_GB")


def test_gpu_comes_from_config(lm, whisper):
    """whisper on GPU3 is outside pair-b's GPUs 1,2: not touched, not even looked up."""
    seen = []
    w = whisper(gpu=3)
    lm.main.services_api._sdk_find = lambda name: seen.append(name)
    lm.set_free([24, 24, 24, 24])
    assert lm.activate("inference-pair-b").status_code == 200
    assert w.calls == [] and seen == []


def test_measured_vram_is_preferred_to_the_estimate(lm, whisper):
    w = whisper(measured=0.4, held=0.4)     # model unloaded after 300 s idle: only the context
    lm.set_free([24, 24, 23.6, 24])
    assert lm.activate("image-studio").status_code == 200
    info = lm.state["whisper"]
    assert (info["source"], info["held_gb"]) == ("measured", 0.4)
    assert w.verbs[0] == "stop"             # still no room for a model load beside 0.92


def test_idle_whisper_does_not_cause_a_false_refusal(lm, whisper):
    """The #193 finding: whisper up but idle used to make switches 409. Now the
    switch is accepted and whisper is dealt with by the switch."""
    whisper(measured=0.4, held=0.4)
    lm.set_free([24, 24, 23.6, 24])
    assert lm.activate("inference-pair-b").status_code == 200


def test_free_memory_short_only_because_of_whisper_is_not_a_refusal(lm, whisper):
    w = whisper(measured=2.5, held=2.5)
    lm.set_free([24, 24, 21.5, 24])          # pair-b wants 22.0 - 0.1 on GPU2
    r = lm.activate("inference-pair-b")
    assert r.status_code == 200, r.text
    assert w.verbs[0] == "stop" and lm.state["active_profile"] == "inference-pair-b"


def test_without_whisper_the_same_free_memory_is_refused(lm, whisper):
    whisper(running=False)
    lm.set_free([24, 24, 21.5, 24])
    r = lm.activate("inference-pair-b")
    assert r.status_code == 409 and "whisper" not in r.json()["detail"]


def test_short_even_without_whisper_is_refused_and_names_it(lm, whisper):
    w = whisper(measured=1.0, held=1.0)
    lm.set_free([24, 24, 20.0, 24])          # 21.0 with whisper gone: still short
    r = lm.activate("inference-pair-b")
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "whisper is running on GPU2" in detail and "even then this GPU is short" in detail
    assert w.calls == [] and lm.docker.writes == []


def test_whisper_stop_is_forced_by_missing_memory_even_with_room(lm, whisper):
    """Room by geometry (4.3 GB left) but an unmanaged holder has GPU2 at 19.0 GB
    free: stopping whisper's 1.0 GB makes it 20.0, enough. It is started again
    afterwards because the profile leaves room."""
    w = whisper(measured=1.0, held=1.0)
    lm.set_free([24, 24, 19.0, 24])
    assert lm.activate("inference-4gpu").status_code == 200
    assert w.verbs == ["stop", "start"]
    assert w.calls[0][2] == [] and len(w.calls[1][2]) > 0    # restart only after `up`
    info = lm.state["whisper"]
    assert info["action"] == "restarted" and "started it again" in info["message"]


def test_failed_restart_is_reported(lm, whisper):
    w = whisper(measured=1.0, held=1.0)
    w.start_error = HTTPException(status_code=500, detail="boom")
    lm.set_free([24, 24, 19.0, 24])
    assert lm.activate("inference-4gpu").status_code == 200
    assert lm.state["active_profile"] == "inference-4gpu"
    info = lm.state["whisper"]
    assert info["action"] == "left_stopped" and "boom" in info["message"]


def test_a_whisper_that_cannot_be_stopped_aborts_the_switch_before_up(lm, whisper):
    w = whisper()
    w.stop_error = HTTPException(status_code=500, detail="docker said no")
    lm.make_active("inference-pair-a")
    lm.set_free(1)
    set_free_after_down(lm, [24, 24, 22.0, 24])
    assert lm.activate("image-studio").status_code == 200       # accepted, then aborted
    assert lm.docker.starts == []
    assert lm.state["active_profile"] is None
    assert "whisper" in lm.state["last_error"] and "docker said no" in lm.state["last_error"]


def test_a_switch_that_fails_after_stopping_whisper_says_it_was_not_restarted(lm, whisper):
    """`up` fails after whisper was stopped: only the success path restarts it, so
    the report must not stay "stopped for this switch" beside the last_error."""
    w = whisper()
    lm.make_active("inference-pair-a")
    lm.set_free(1)
    set_free_after_down(lm, [24, 24, 22.0, 24])
    lm.docker.fail("up", stderr="port already allocated")
    assert lm.activate("image-studio").status_code == 200
    assert lm.state["active_profile"] is None
    assert "failed" in lm.state["last_error"]
    assert w.verbs == ["stop"]                       # never restarted
    info = lm.state["whisper"]
    assert info["action"] == "left_stopped"
    assert "switch failed" in info["message"] and "not restarted" in info["message"]
    assert lm.client.get("/status").json()["whisper"]["action"] == "left_stopped"
    assert lm.ws.events[-1]["whisper"]["action"] == "left_stopped"


def test_failed_switch_report_only_touches_a_stopped_whisper(lm):
    """The abort/failure handlers call this for every failed switch: it must leave
    "no report" and an already-final report alone."""
    lm.state["whisper"] = None
    lm.main._whisper_left_by_failed_switch("image-studio")
    assert lm.state["whisper"] is None
    done = {"action": "restarted", "gpu": 2, "held_gb": 2.0, "source": "estimated", "message": "m"}
    lm.state["whisper"] = dict(done)
    lm.main._whisper_left_by_failed_switch("image-studio")
    assert lm.state["whisper"] == done


def test_a_missing_whisper_container_is_not_an_error(lm, whisper):
    w = whisper()
    w.stop_error = HTTPException(status_code=404, detail="Container 'whisper' not found")
    lm.set_free([24, 24, 22.0, 24])
    assert lm.activate("image-studio").status_code == 200
    assert lm.state["active_profile"] == "image-studio"


def test_a_switch_that_does_not_involve_whisper_clears_the_last_report(lm, whisper):
    whisper(measured=1.0, held=1.0)
    lm.set_free([24, 24, 19.0, 24])
    lm.activate("inference-4gpu")
    assert lm.state["whisper"]["action"] == "restarted"
    lm.set_free(24)
    assert lm.client.post("/activate/idle").status_code == 200
    assert lm.state["whisper"] is None


def test_status_and_event_stream_report_what_happened_to_whisper(lm, whisper):
    whisper()
    lm.set_free([24, 24, 22.0, 24])
    lm.activate("image-studio")
    assert lm.client.get("/status").json()["whisper"]["action"] == "left_stopped"
    assert lm.main._state_event()["whisper"]["action"] == "left_stopped"
    from api import activity
    assert any(e["type"] == "whisper" and "whisper-stt" in e["detail"] for e in activity.activity_log)


def test_the_switch_never_runs_compose_for_the_voice_stack(lm, whisper):
    """Stopping goes through the services layer (docker SDK), not `docker compose`."""
    whisper()
    lm.set_free([24, 24, 22.0, 24])
    lm.activate("image-studio")
    assert not [c for c in lm.docker.calls if "compose.voice.yml" in c.compose_files]


def test_no_whisper_lookup_without_nvml(lm, whisper):
    seen = []
    whisper()
    lm.main.services_api._sdk_find = lambda name: seen.append(name)
    lm.telemetry_down()
    assert lm.activate("image-studio").status_code == 409     # fail closed, as before
    assert seen == []


@pytest.mark.anyio
async def test_gate_telemetry_carries_whisper_only_when_it_is_on_a_target_gpu(lm, whisper):
    whisper()
    read = lm.main._read_gpu_telemetry
    p = lm.profiles
    assert (await read(p["image-studio"]))["whisper"]["gpu"] == 2
    assert (await read(p["inference-pair-a"]))["whisper"] is None      # GPUs 0,3
    assert (await read(p["idle"]))["whisper"] is None
    assert (await read())["whisper"] is None


def test_process_vram_matches_the_host_pid(lm):
    from api import gpu
    lm.nvml.processes = {2: [(4242, 1.6), (99, 8.0)]}
    assert gpu.process_vram_gb(2, 4242) == pytest.approx(1.6)
    assert gpu.process_vram_gb(2, 7) is None            # unknown pid: unknown, not 0
    assert gpu.process_vram_gb(1, 4242) is None
