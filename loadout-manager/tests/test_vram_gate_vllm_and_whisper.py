"""
#190 -- the VRAM gate asks for what vLLM asks for, and deals with whisper.

1. On vLLM GPUs the per-GPU requirement is --gpu-memory-utilization x the card
   (read from compose.inference.yml), not an even share of the whole-card
   vram_required_gb. The old share (22 to 22.5 GB for the 4-GPU profiles)
   refused switches vLLM itself could start (19.7 to 22 GB).
2. whisper (speech-to-text, #250) is a member of the loadouts that leave GPU 2
   room for it: its fixed footprint (config.FIXED_VRAM_GB, 2 GB) is added to
   what the gate asks for on its GPU, and it starts and stops with the loadout.

Nothing here talks to docker or a GPU: docker and NVML are replaced by fakes.
"""

import math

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
    "image-studio": {1: .92, 2: .92},
}
VLLM_ONLY = [n for n in EXPECTED_FRACTIONS if n != "image-studio"]


@pytest.fixture(autouse=True)
def _pin_reserve(lm, monkeypatch):
    monkeypatch.setattr(lm.main.activation_gates, "VRAM_RESERVE_GB_PER_GPU", RESERVE)


def set_free_after_down(h, free_gb):
    def rule(c):
        if c.verb == "down":
            h.set_free(free_gb)
    h.docker.rules.append(rule)


# ── the requirement comes from vLLM's own setting ────────────────────────────

@pytest.mark.parametrize("name", sorted(EXPECTED_FRACTIONS))
def test_requirement_is_read_from_the_compose_utilization(lm, name):
    got = lm.main.activation_gates._vllm_gpu_fractions(lm.profiles[name])
    assert got == pytest.approx(EXPECTED_FRACTIONS[name])


@pytest.mark.parametrize("name", ["training-lora-text", "training-lora-image",
                                  "training-unsloth", "idle"])
def test_profiles_without_vllm_gpus_have_no_derived_requirement(lm, name):
    assert lm.main.activation_gates._vllm_gpu_fractions(lm.profiles[name]) == {}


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
    got = lm.main.activation_gates._command_utilization(command)
    assert got == (pytest.approx(expected) if expected is not None else None)


def test_every_vllm_gpu_in_a_profile_gets_a_derived_requirement(lm):
    """If a utilization stopped being a literal, the derivation would silently
    fall back to the whole-card figure for that profile."""
    for name, p in lm.profiles.items():
        vllm_gpus = {int(g) for svc, gpus in (p.get("gpu_assignment") or {}).items()
                     if svc.startswith("vllm-") for g in gpus}
        assert vllm_gpus <= set(lm.main.activation_gates._vllm_gpu_fractions(p)), name


def free_at_boundary(h, name, delta):
    """Free VRAM per GPU with every derived GPU `delta` GiB off the least vLLM
    accepts (utilization x card, less the rounding slack). GPUs the profile does
    not claim (exclusive_gpus or gpu_assignment) report 0 (they must not
    count); its non-vLLM GPUs are fully free."""
    p = h.profiles[name]
    fractions = EXPECTED_FRACTIONS[name]
    own = {int(i) for i in p["exclusive_gpus"]} | {
        int(i) for gpus in (p.get("gpu_assignment") or {}).values() for i in gpus}
    fixed = h.main.activation_gates._fixed_vram_gb(p)
    # NVML figures reach the gate rounded to 0.1 GiB, so the least a card can
    # report and be accepted is that figure rounded up to the next 0.1
    # (vllm-embed's 1.92 - 0.1 on GPU1 would round down to 1.8).
    return [0 if i not in own
            else (math.ceil(round((fractions[i] * CARD + fixed.get(i, 0.0)
                                   - h.main.activation_gates.VLLM_ROUNDING_SLACK_GB) * 10, 6)) / 10 + delta)
            if i in fractions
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


def test_4gpu_default_profile_needs_19_7_not_22_on_most_cards(lm):
    lm.set_free([20.0, 21.6, 21.6, 20.0])  # GPU1 also hosts vllm-embed (0.90 in all); GPU2 whisper (+2)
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
    assert lm.main.activation_gates._vllm_gpu_fractions(profile) == {}
    lm.set_free([24, 24, 21.0, 24])  # fine for vLLM (19.7), short of the 21.5 share
    reason = lm.main.activation_gates._check_vram("inference-huihui-4gpu", profile, lm.main.get_gpu_telemetry(),
                                                  outgoing_running=False)
    assert reason and "GPU2" in reason


# ── whisper is a loadout member (#250) ─────────────────────────────────────

WHISPER_GB = 2.0
WITH_WHISPER = ["inference-4gpu", "inference-4gpu-large", "inference-huihui-4gpu",
                "inference-huihui-coder-4gpu", "inference-huihui-fp8-dual"]


@pytest.mark.parametrize("name", WITH_WHISPER)
def test_the_loadouts_with_room_include_whisper_on_gpu2(lm, name):
    p = lm.profiles[name]
    assert "whisper" in p["services"]
    assert p["gpu_assignment"]["whisper"] == ["2"]
    import config
    assert config.GPU_ASSIGNMENT["whisper-stt"] == [2]
    assert lm.main.activation_gates._fixed_vram_gb(p) == {2: WHISPER_GB}


@pytest.mark.parametrize("name", ["inference-pair-a", "inference-pair-b",
                                  "image-studio", "training-lora-text", "idle"])
def test_the_other_loadouts_do_not_include_whisper(lm, name):
    p = lm.profiles[name]
    assert "whisper" not in (p.get("services") or [])
    assert lm.main.activation_gates._fixed_vram_gb(p) == {}


def test_whisper_is_not_counted_as_vllm_and_the_fractions_are_unchanged(lm):
    got = lm.main.activation_gates._vllm_gpu_fractions(lm.profiles["inference-huihui-fp8-dual"])
    assert got == pytest.approx(EXPECTED_FRACTIONS["inference-huihui-fp8-dual"])


def test_gpu2_must_have_room_for_whisper_as_well_as_vllm(lm):
    """huihui bf16 asks 0.82 x 24 = 19.7 GB on GPU2; with whisper's 2 GB in the
    loadout that GPU needs 21.7 GB free (less the 0.1 rounding slack)."""
    lm.set_free([24, 24, 21.0, 24])      # fine for vLLM alone, no room for whisper
    r = lm.activate("inference-huihui-4gpu")
    assert r.status_code == 409 and "GPU2" in r.json()["detail"]["message"]
    assert lm.docker.writes == []
    lm.set_free([24, 24, 21.6, 24])
    assert lm.activate("inference-huihui-4gpu").status_code == 200


def test_the_footprint_is_overridable_and_validated(monkeypatch):
    import config
    assert config._env_gb("WHISPER_VRAM_GB_TEST", 2.0) == 2.0
    monkeypatch.setenv("WHISPER_VRAM_GB_TEST", "4.5")
    assert config._env_gb("WHISPER_VRAM_GB_TEST", 2.0) == 4.5
    for bad in ("abc", "0", "-1"):
        monkeypatch.setenv("WHISPER_VRAM_GB_TEST", bad)
        assert config._env_gb("WHISPER_VRAM_GB_TEST", 2.0) == 2.0


def test_whisper_is_brought_up_with_its_loadout_from_the_inference_file(lm):
    r = lm.activate("inference-4gpu")
    assert r.status_code == 200, r.text
    ups = [c for c in lm.docker.calls if c.verb == "up"]
    assert any("whisper" in c.cmd and c.compose_files == ["compose.inference.yml"] for c in ups), \
        [(c.compose_files, c.cmd) for c in ups]
    assert not [c for c in lm.docker.calls if "compose.voice.yml" in c.compose_files]


def test_a_loadout_without_whisper_does_not_start_it(lm):
    assert lm.activate("inference-pair-b").status_code == 200
    assert not [c for c in lm.docker.calls if c.verb == "up" and "whisper" in c.cmd]


def test_status_no_longer_carries_a_whisper_report(lm):
    assert "whisper" not in lm.client.get("/status").json()


def test_process_vram_matches_the_host_pid(lm):
    from api import gpu
    lm.nvml.processes = {2: [(4242, 1.6), (99, 8.0)]}
    assert gpu.process_vram_gb(2, 4242) == pytest.approx(1.6)
    assert gpu.process_vram_gb(2, 7) is None            # unknown pid: unknown, not 0
    assert gpu.process_vram_gb(1, 4242) is None
