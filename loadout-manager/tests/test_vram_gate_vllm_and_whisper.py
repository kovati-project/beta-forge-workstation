"""
#190 — the VRAM gate asks for what vLLM asks for, and knows about whisper.

1. On vLLM GPUs the per-GPU requirement is --gpu-memory-utilization x the card
   (read from compose.inference.yml), not an even share of the whole-card
   vram_required_gb. The old share (22 to 22.5 GB for the 4-GPU profiles)
   refused switches vLLM itself could start (19.7 to 22 GB).
2. whisper is outside the managed stacks, so a switch never stops it. A refusal
   names it (and what to do) when it is running on a GPU involved, and when a
   profile is running the switch is refused BEFORE teardown if the target
   leaves less on whisper's GPU than whisper needs. The manager never stops
   whisper itself.

Nothing here talks to docker or a GPU: `docker ps` goes through FakeDocker and
NVML through the stub in conftest.
"""

import subprocess

import pytest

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
    "inference-huihui-4gpu": {0: .92, 3: .92, 1: .92, 2: .84},
    "dual-stack": {0: .92, 1: .92, 2: .92, 3: .92},
    "image-studio": {1: .92, 2: .92},
}
VLLM_ONLY = [n for n in EXPECTED_FRACTIONS if n != "image-studio"]


@pytest.fixture(autouse=True)
def _pin_reserve(lm, monkeypatch):
    monkeypatch.setattr(lm.main, "VRAM_RESERVE_GB_PER_GPU", RESERVE)


def whisper_on(monkeypatch, lm, gpu):
    monkeypatch.setitem(lm.main.config.GPU_ASSIGNMENT, "whisper-stt", [gpu])


def whisper_running(h, running=True):
    """Make `docker ps` report (or not report) the whisper container."""
    def rule(c):
        if c.cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(c.cmd, 0, "whisper\n" if running else "", "")
    h.docker.rules.append(rule)


def ps_calls(h):
    return [c for c in h.docker.calls if c.cmd[:2] == ["docker", "ps"]]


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
    """The #190 case: whisper holds ~2 GB of GPU2, leaving 21.5 GB. vllm-huihui-coder
    there needs 0.84 x 24 = 20.2. The old even share (90 / 4 = 22.5, less the 0.5
    reserve) wanted 22.0 free and refused, after the outgoing profile was gone."""
    free = [24, 24, 21.5, 24]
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
    lm.set_free([24, 24, 21.5, 24])  # fine for vLLM (20.2), short of the 22.0 share
    reason = lm.main._check_vram("inference-huihui-4gpu", profile, lm.main.get_gpu_telemetry(),
                                 outgoing_running=False)
    assert reason and "GPU2" in reason


# ── whisper ──────────────────────────────────────────────────────────────────

def test_refusal_names_whisper_when_it_runs_on_a_short_gpu(lm, monkeypatch):
    whisper_on(monkeypatch, lm, 0)
    whisper_running(lm)
    lm.set_free([21.5, 24, 24, 24])  # whisper's ~2 GB gone from GPU0, vllm-huihui wants 22.0
    r = lm.activate("inference-huihui-4gpu")
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "GPU0" in detail and "whisper" in detail
    assert "WHISPER_GPU" in detail and "compose.voice.yml stop whisper" in detail
    assert lm.docker.writes == []


def test_refusal_does_not_blame_whisper_when_it_is_not_running(lm, monkeypatch):
    whisper_on(monkeypatch, lm, 0)
    whisper_running(lm, False)
    lm.set_free([21.5, 24, 24, 24])
    r = lm.activate("inference-huihui-4gpu")
    assert r.status_code == 409
    assert "whisper" not in r.json()["detail"]
    assert len(ps_calls(lm)) == 1


def test_whisper_that_fits_beside_the_profile_costs_no_docker_call(lm):
    """GPU2 keeps 3.8 GB under huihui: whisper is not a candidate, nothing to look up."""
    lm.set_free([24, 24, 20.0, 24])  # short on GPU2 for another reason
    r = lm.activate("inference-huihui-4gpu")
    assert r.status_code == 409
    assert "whisper" not in r.json()["detail"]
    assert ps_calls(lm) == []


def test_whisper_is_not_looked_up_for_a_gpu_outside_the_profile(lm, monkeypatch):
    whisper_on(monkeypatch, lm, 3)
    lm.set_free([0, 0, 0, 24])  # pair-b: GPUs 1,2 are short; GPU3 is not its GPU
    assert lm.activate("inference-pair-b").status_code == 409
    assert ps_calls(lm) == []


def test_switch_that_whisper_would_break_is_refused_before_teardown(lm):
    """pair-a -> image-studio. whisper (default GPU2) is not managed, so teardown
    will not free its ~2 GB, and vllm-pair-b at 0.92 leaves 1.9 on GPU2. The
    refusal comes with the outgoing profile still running."""
    lm.make_active("inference-pair-a")
    lm.set_free(1)               # held by the outgoing profile and whisper
    set_free_after_down(lm, 24)  # what teardown frees
    whisper_running(lm)
    r = lm.activate("image-studio")
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "whisper" in detail and "GPU2" in detail and "Nothing was stopped" in detail
    assert lm.docker.writes == []                       # no `down`, no `up`
    assert lm.state["active_profile"] == "inference-pair-a"
    assert lm.state["running_services"] == ["vllm-pair-a", "vllm-embed"]
    assert lm.state["switching"] is False


def test_the_same_switch_goes_ahead_without_whisper(lm):
    lm.make_active("inference-pair-a")
    lm.set_free(1)
    set_free_after_down(lm, 24)
    whisper_running(lm, False)
    assert lm.activate("image-studio").status_code == 200
    assert lm.state["active_profile"] == "image-studio"


def test_the_same_switch_goes_ahead_when_whisper_runs_outside_the_target_gpus(lm, monkeypatch):
    whisper_on(monkeypatch, lm, 3)   # image-studio uses GPUs 0, 1, 2
    whisper_running(lm)
    lm.make_active("inference-pair-a")
    lm.set_free(1)
    set_free_after_down(lm, 24)
    assert lm.activate("image-studio").status_code == 200
    assert ps_calls(lm) == []


def test_restart_of_a_profile_whisper_cannot_share_is_refused_up_front(lm):
    lm.make_active("dual-stack")
    lm.set_free(1)
    set_free_after_down(lm, 24)
    whisper_running(lm)
    assert lm.activate("dual-stack").status_code == 409
    assert lm.docker.writes == []
    assert lm.state["active_profile"] == "dual-stack"


def test_whisper_never_stopped_by_a_switch(lm):
    """Not even when it is the reason for the refusal: nothing but the managed
    compose files is ever passed to docker compose."""
    lm.make_active("dual-stack")
    lm.set_free(1)
    set_free_after_down(lm, 24)
    whisper_running(lm)
    lm.activate("dual-stack")
    assert not [c for c in lm.docker.calls if "whisper" in c.cmd and c.cmd[:2] != ["docker", "ps"]]
    assert not [c for c in lm.docker.calls if "compose.voice.yml" in c.compose_files]


def test_a_failed_docker_ps_does_not_block_or_crash_the_gate(lm):
    """Unknown is not a reason to refuse before teardown: the post-teardown check
    reads real free memory either way."""
    def rule(c):
        if c.cmd[:2] == ["docker", "ps"]:
            return OSError("docker not found")
    lm.docker.rules.append(rule)
    lm.make_active("inference-pair-a")
    lm.set_free(1)
    set_free_after_down(lm, 24)
    assert lm.activate("image-studio").status_code == 200


def test_abort_after_teardown_names_whisper_in_last_error(lm):
    """The activation check did not see whisper (it was not up yet), the
    post-teardown check does: the abort's message, shown as last_error, says so."""
    lm.make_active("inference-pair-a")
    lm.set_free(1)
    set_free_after_down(lm, [24, 24, 21.5, 24])  # GPU2: 21.5 free, vllm-pair-b wants 22.0
    seen = []

    def rule(c):
        if c.cmd[:2] == ["docker", "ps"]:
            seen.append(c)
            return subprocess.CompletedProcess(c.cmd, 0, "whisper\n" if len(seen) > 1 else "", "")
    lm.docker.rules.append(rule)

    assert lm.activate("image-studio").status_code == 200   # accepted, then aborted
    assert len(seen) == 2
    assert lm.docker.starts == []
    assert lm.state["active_profile"] is None
    assert "whisper" in lm.state["last_error"] and "GPU2" in lm.state["last_error"]


@pytest.mark.anyio
async def test_gate_telemetry_carries_whisper_only_when_it_matters(lm, monkeypatch):
    whisper_running(lm)
    read = lm.main._read_gpu_telemetry
    p = lm.profiles
    assert (await read(p["image-studio"]))["external_holders"] == {2: ["whisper"]}
    assert (await read(p["inference-huihui-4gpu"]))["external_holders"] == {}  # fits on GPU2
    assert (await read())["external_holders"] == {}                            # no target given
    lm.telemetry_down()
    assert (await read(p["image-studio"]))["external_holders"] == {}           # no NVML, no lookup
