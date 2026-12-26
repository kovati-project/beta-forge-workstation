"""The VRAM figures are GiB (NVML bytes / 1024**3, api/gpu.py), and the gate's
messages say so. Relabelling them must not move the gate.

BOUNDARIES pins, for every built-in loadout with a VRAM requirement, the least
free memory per GPU that _check_vram accepts. It was read from main before the
GB -> GiB relabelling and is written out as numbers, so a change to the gate's
thresholds or comparisons fails here even if every other test is updated with it.
Telemetry reaches the gate rounded to 0.1 GiB, so each figure is the requirement
rounded up to the next 0.1: at it the gate accepts, 0.1 below it refuses.

Pinned: the driver reserve (0.5 GiB per GPU) and whisper's fixed footprint
(2 GiB), so environment overrides cannot move the boundaries.
"""

import re

import pytest

RESERVE = 0.5
WHISPER = 2.0
CARD = 24.0

# loadout -> {GPU: least free GiB the gate accepts}. GPUs not listed are not
# checked for that loadout.
BOUNDARIES = {
    "image-studio": {0: 23.5, 1: 22.0, 2: 22.0},
    "inference-4gpu": {0: 19.6, 1: 21.5, 2: 21.6, 3: 19.6},
    "inference-4gpu-large": {0: 19.6, 1: 19.6, 2: 21.6, 3: 19.6},
    "inference-huihui-4gpu": {0: 19.6, 1: 21.5, 2: 21.6, 3: 19.6},
    "inference-huihui-coder-4gpu": {0: 19.6, 1: 21.5, 2: 21.6, 3: 19.6},
    "inference-huihui-fp8-dual": {0: 22.0, 1: 22.0, 2: 22.1, 3: 22.0},
    "inference-pair-a": {0: 22.0, 1: 1.9, 3: 22.0},
    "inference-pair-b": {1: 22.0, 2: 22.0},
    "training-lora-image": {1: 23.5, 2: 23.5},
    "training-lora-text": {0: 22.0, 1: 22.0, 2: 22.0, 3: 22.0},
    "training-unsloth": {0: 23.5, 3: 23.5},
}

# Non-vLLM GPUs: the least card size the capacity check (a profile still
# running) accepts, the even share of vram_required_gb.
CAPACITY = {
    "training-lora-image": {1: 24.0, 2: 24.0},
    "training-lora-text": {0: 22.5, 1: 22.5, 2: 22.5, 3: 22.5},
    "training-unsloth": {0: 24.0, 3: 24.0},
    "image-studio": {0: 24.0},
}

GB_WORD = re.compile(r"\bGB\b")


@pytest.fixture(autouse=True)
def _pin(lm, monkeypatch):
    monkeypatch.setattr(lm.main.activation_gates, "VRAM_RESERVE_GB_PER_GPU", RESERVE)
    monkeypatch.setitem(lm.main.config.FIXED_VRAM_GB, "whisper", WHISPER)


def _telemetry(free, total=None):
    """free / total: {GPU: GiB}; GPUs not given are full (0 free) 24 GiB cards."""
    total = total or {}
    return {"available": True, "error": None,
            "gpus": [{"index": i, "vram_free_gb": free.get(i, 0.0),
                      "vram_total_gb": total.get(i, CARD)} for i in range(4)]}


def _check(lm, name, telemetry, outgoing_running=False):
    return lm.main.activation_gates._check_vram(name, lm.profiles[name], telemetry, outgoing_running)


def _loadout(lm, name):
    if name not in lm.profiles:
        pytest.skip(f"{name} is not a built-in loadout any more")


def test_every_gated_loadout_has_pinned_boundaries(lm):
    gated = {n for n, p in lm.profiles.items()
             if not p.get("custom") and (p.get("vram_required_gb") or 0) > 0}
    assert gated <= set(BOUNDARIES), sorted(gated - set(BOUNDARIES))


@pytest.mark.parametrize("name", sorted(BOUNDARIES))
def test_exactly_at_the_boundary_is_accepted(lm, name):
    _loadout(lm, name)
    assert _check(lm, name, _telemetry(BOUNDARIES[name])) is None


@pytest.mark.parametrize("name,gpu", [(n, g) for n in sorted(BOUNDARIES) for g in BOUNDARIES[n]])
def test_a_tenth_of_a_gib_short_on_one_gpu_is_refused(lm, name, gpu):
    _loadout(lm, name)
    free = dict(BOUNDARIES[name])
    free[gpu] = round(free[gpu] - 0.1, 1)
    reason = _check(lm, name, _telemetry(free))
    assert reason and reason.startswith("Insufficient VRAM"), reason
    assert f"GPU{gpu} {free[gpu]:.1f}GiB free" in reason


@pytest.mark.parametrize("name", sorted(BOUNDARIES))
def test_gpus_outside_the_pinned_set_do_not_count(lm, name):
    """Full free memory on every GPU the loadout does not use cannot make up
    for one of its own GPUs being short."""
    _loadout(lm, name)
    own = BOUNDARIES[name]
    gpu = min(own)
    free = {i: (round(own[i] - 0.1, 1) if i == gpu else own[i]) if i in own else CARD
            for i in range(4)}
    assert _check(lm, name, _telemetry(free)) is not None


@pytest.mark.parametrize("name,gpu", [(n, g) for n in sorted(CAPACITY) for g in CAPACITY[n]])
def test_capacity_boundary_while_a_profile_runs(lm, name, gpu):
    _loadout(lm, name)
    at = {g: CAPACITY[name].get(g, CARD) for g in range(4)}
    assert _check(lm, name, _telemetry({}, at), outgoing_running=True) is None
    below = dict(at)
    below[gpu] = round(below[gpu] - 0.1, 1)
    reason = _check(lm, name, _telemetry({}, below), outgoing_running=True)
    assert reason and reason.startswith("Insufficient VRAM"), reason
    assert f"GPU(s) [{gpu}]" in reason


def test_the_driver_reserve_default_is_half_a_gib(lm, monkeypatch):
    """The fixtures above pin the reserve, so this is what notices its default
    (LOADOUT_VRAM_RESERVE_GB_PER_GPU unset) moving: every non-vLLM boundary
    above assumes 0.5 GiB."""
    monkeypatch.delenv("LOADOUT_VRAM_RESERVE_GB_PER_GPU", raising=False)
    assert lm.main.activation_gates._vram_reserve_per_gpu() == RESERVE
    monkeypatch.setenv("LOADOUT_VRAM_RESERVE_GB_PER_GPU", "not a number")
    assert lm.main.activation_gates._vram_reserve_per_gpu() == RESERVE


# ── the messages say GiB ─────────────────────────────────────────────────────

def test_free_memory_refusal_says_gib(lm):
    reason = _check(lm, "training-lora-text", _telemetry({i: 10.0 for i in range(4)}))
    assert "GPU0 10.0GiB free (needs 22.0)" in reason
    assert "90GiB over GPUs [0, 1, 2, 3] less 0.5GiB driver reserve each" in reason
    assert not GB_WORD.search(reason), reason


def test_capacity_refusal_says_gib(lm):
    reason = _check(lm, "training-unsloth", _telemetry({}, {0: 16.0, 3: 16.0}),
                    outgoing_running=True)
    assert "less than the 24.0GiB per GPU" in reason and "(48GiB over GPUs [0, 3])" in reason
    assert not GB_WORD.search(reason), reason


def test_custom_loadout_too_large_says_gib(lm):
    r = lm.client.post("/loadouts", json={
        "name": "mine", "description": "x", "services": ["comfyui"], "vram_required_gb": 500})
    assert r.status_code == 422, r.text
    errors = r.json()["detail"]["errors"]
    (msg,) = [e for e in errors if "exceeds" in e]
    assert "GiB of GPUs" in msg and not GB_WORD.search(msg), msg


def test_vram_history_unit_is_gib(lm):
    from api import metrics_history
    assert metrics_history.GPU_METRICS["vram_used"]["unit"] == "GiB"
