"""
The VRAM gate with a loadout definition it cannot read, or one that leaves the
GPUs to be worked out (#682). profiles.yaml is edited by hand, so each of these
must refuse before anything is stopped, or check the right cards.

NVML is conftest's stub and docker compose a recorder. Not proven here: memory use
on real cards.
"""

import pytest


def _define(lm, monkeypatch, **profile):
    profiles = dict(lm.profiles)
    profiles["mine"] = {"description": "t", "services": ["comfyui"], "compose_files": [],
                        "vram_required_gb": 20, "exclusive_gpus": [0],
                        "gpu_assignment": {"comfyui": ["0"]}, **profile}
    monkeypatch.setattr(lm.main, "load_profiles", lambda: profiles)
    return lm.client.post("/activate/mine")


@pytest.mark.parametrize("field,value,said", [
    ("vram_required_gb", "lots", "invalid vram_required_gb"),
    ("exclusive_gpus", ["first"], "malformed exclusive_gpus"),
    ("gpu_assignment", {"comfyui": ["first"]}, "malformed gpu_assignment"),
    ("gpu_assignment", ["comfyui"], "malformed gpu_assignment"),
    ("vram_required_gb", [20], "invalid vram_required_gb"),
    ("exclusive_gpus", 1, "malformed exclusive_gpus"),
    ("gpu_assignment", {"comfyui": 1}, "malformed gpu_assignment"),
])
def test_a_definition_the_gate_cannot_read_is_refused(lm, monkeypatch, field, value, said):
    lm.make_active("image-studio")

    r = _define(lm, monkeypatch, **{field: value})

    assert r.status_code == 409, r.text
    assert said in r.json()["detail"]["message"]
    assert lm.docker.writes == [] and lm.state["active_profile"] == "image-studio"


def test_a_loadout_naming_no_exclusive_gpus_is_checked_on_every_card(lm, monkeypatch):
    lm.set_free([24, 24, 24, 3])

    r = _define(lm, monkeypatch, exclusive_gpus=[], vram_required_gb=40)

    assert r.status_code == 409, r.text
    assert "GPU3 3.0GiB free" in r.json()["detail"]["message"]
    assert lm.docker.writes == []


@pytest.mark.parametrize("free,status", [(1.0, 409), (2.0, 200)])
def test_whisper_on_a_card_outside_the_exclusive_ones_needs_room(lm, monkeypatch, free, status):
    lm.set_free([24, 24, free, 24])

    r = _define(lm, monkeypatch, services=["comfyui", "whisper"],
                gpu_assignment={"comfyui": ["0"], "whisper": ["2"]})

    assert r.status_code == status, r.text
    if status == 409:
        assert "GPU2" in r.json()["detail"]["message"]


@pytest.mark.parametrize("assignment", [None, {"comfyui": None}], ids=["empty", "no cards"])
def test_an_empty_gpu_assignment_still_gets_the_vram_check(lm, monkeypatch, assignment):
    """A key left empty in the yaml."""
    lm.set_free([3, 24, 24, 24])

    r = _define(lm, monkeypatch, gpu_assignment=assignment)

    assert r.status_code == 409, r.text
    assert "GPU0 3.0GiB free" in r.json()["detail"]["message"]


def test_an_assigned_card_that_is_not_there_is_refused_without_exclusive_ones(lm, monkeypatch):
    r = _define(lm, monkeypatch, exclusive_gpus=[], gpu_assignment={"comfyui": ["7"]})

    assert r.status_code == 409, r.text
    assert "GPU(s) [7]" in r.json()["detail"]["message"]
    assert lm.docker.writes == []


def test_a_driver_reserve_that_is_no_number_falls_back_to_half_a_gib(lm, monkeypatch):
    monkeypatch.setenv("LOADOUT_VRAM_RESERVE_GB_PER_GPU", "a bit")
    assert lm.main.activation_gates._vram_reserve_per_gpu() == 0.5
