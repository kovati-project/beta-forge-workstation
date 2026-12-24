"""
#250: whisper is part of the loadouts. Nothing that uses GPU memory runs
outside a loadout.

Ties together the places that say where whisper lives: the compose service
(compose.inference.yml, GPU 2, behind a compose profile), the loadouts in
profiles.yaml that include it, config.GPU_ASSIGNMENT, and the claim the
placement rests on: GPU 2 keeps >= whisper's footprint free under each of them,
from the vLLM --gpu-memory-utilization values in compose.inference.yml.
Also: nothing starts whisper at boot or outside a loadout.
"""

import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WHISPER_GB = 2.0   # large-v3 int8_float16: ~1.6 GB weights + CUDA context and working memory
CARD_GB = 24.0
LOADOUTS = ["inference-4gpu", "inference-4gpu-large", "inference-huihui-4gpu",
            "inference-huihui-coder-4gpu", "inference-huihui-fp8-dual"]


def _compose(name):
    return yaml.safe_load((REPO / "docker" / name).read_text(encoding="utf-8"))


def _profiles():
    return yaml.safe_load((REPO / "loadout-manager" / "profiles.yaml").read_text(encoding="utf-8"))["profiles"]


def _env(service):
    return dict(e.split("=", 1) for e in service.get("environment", []))


def test_whisper_service_is_in_the_inference_file_on_gpu_2_behind_a_profile():
    whisper = _compose("compose.inference.yml")["services"]["whisper"]
    assert _env(whisper)["NVIDIA_VISIBLE_DEVICES"] == "2"
    (device,) = whisper["deploy"]["resources"]["reservations"]["devices"]
    assert device["device_ids"] == ["2"]
    assert whisper["profiles"] == ["whisper"]       # a bare `up -d` never creates it
    assert "whisper" not in _compose("compose.voice.yml")["services"]


def test_config_places_it_on_the_same_gpu_and_file():
    import config
    assert config.GPU_ASSIGNMENT["whisper-stt"] == [2]
    assert config.COMPOSE_FILES["whisper-stt"] == "compose.inference.yml"
    assert config.SERVICE_PROFILES["whisper-stt"] == "whisper"


def test_whisper_gpu_variable_is_gone():
    for rel in ("docker/compose.loadout.yml", "docker/compose.inference.yml", "docker/compose.voice.yml"):
        assert "WHISPER_GPU" not in (REPO / rel).read_text(encoding="utf-8"), rel
    env = (REPO / "docker" / ".env.example").read_text(encoding="utf-8")
    assert not re.search(r"^#?\s*WHISPER_GPU=", env, re.M)


def test_only_loadouts_with_room_include_whisper():
    members = {n for n, p in _profiles().items() if "whisper" in (p.get("services") or [])}
    assert members == set(LOADOUTS)
    for n in members:
        assert _profiles()[n]["gpu_assignment"]["whisper"] == ["2"]


def _vllm_util(service_name):
    cmd = _compose("compose.inference.yml")["services"][service_name]["command"]
    cmd = " ".join(cmd) if isinstance(cmd, list) else cmd
    return float(re.search(r"--gpu-memory-utilization\s+([0-9.]+)", cmd).group(1))


@pytest.mark.parametrize("name", LOADOUTS)
def test_gpu_2_has_room_for_whisper_under_each_loadout(name):
    used = sum(_vllm_util(svc) for svc, gpus in _profiles()[name]["gpu_assignment"].items()
               if "2" in gpus and svc.startswith("vllm-"))
    assert CARD_GB * (1 - used) >= WHISPER_GB


def test_vram_required_counts_whisper():
    # the whole-card figures were 88 / 90 / 96 before whisper's 2 GB was added
    got = {n: _profiles()[n]["vram_required_gb"] for n in LOADOUTS}
    assert got == {"inference-4gpu": 90, "inference-4gpu-large": 98, "inference-huihui-4gpu": 90,
                   "inference-huihui-coder-4gpu": 90, "inference-huihui-fp8-dual": 92}


def test_every_service_in_a_profile_exists_in_its_compose_files():
    for name, p in _profiles().items():
        defined = set()
        for cf in p.get("compose_files") or []:
            defined |= set(_compose(cf)["services"])
        assert set(p.get("services") or []) <= defined, name


def test_no_script_starts_whisper_outside_a_loadout():
    start_all = (REPO / "scripts" / "start-all.sh").read_text(encoding="utf-8")
    assert not re.search(r'voice_services="whisper', start_all)
    assert "up -d whisper" not in start_all
    phase12 = (REPO / "scripts" / "deploy-phase12.sh").read_text(encoding="utf-8")
    assert not re.search(r"^docker compose -f docker/compose\.voice\.yml up -d whisper", phase12, re.M)
    integ = (REPO / "scripts" / "archive" / "deploy-integration-2026-11.sh").read_text(encoding="utf-8")
    assert not re.search(r"compose\.voice\.yml\s+whisper", integ)
