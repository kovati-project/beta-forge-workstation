"""
FR-17 (#131): whisper's GPU is a budgeted, configurable choice, not a hard-coded
GPU 0 that vLLM's 0.92 pair also owns.

Ties four places to one variable (WHISPER_GPU, default 2): the whisper container's
device reservation, NVIDIA_VISIBLE_DEVICES, the env passed to loadout-manager and
config.GPU_ASSIGNMENT. Also checks the claim the default rests on, from the vLLM
--gpu-memory-utilization values in compose.inference.yml and the GPU assignments
in profiles.yaml: GPU 2 keeps >= whisper's footprint free under the profiles it
is documented for.
"""

import importlib
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DEFAULT = "2"
# large-v3 int8_float16: ~1.6 GB weights + CUDA context and working memory.
WHISPER_GB = 2.0
CARD_GB = 24.0


def _compose(name):
    return yaml.safe_load((REPO / "docker" / name).read_text(encoding="utf-8"))


def _env(service):
    return dict(e.split("=", 1) for e in service.get("environment", []))


def test_whisper_container_is_pinned_through_one_variable():
    whisper = _compose("compose.voice.yml")["services"]["whisper"]
    var = "${WHISPER_GPU:-%s}" % DEFAULT
    assert _env(whisper)["NVIDIA_VISIBLE_DEVICES"] == var
    (device,) = whisper["deploy"]["resources"]["reservations"]["devices"]
    assert device["device_ids"] == [var]


def test_loadout_manager_is_told_the_same_gpu():
    env = _env(_compose("compose.loadout.yml")["services"]["loadout-manager"])
    assert env["WHISPER_GPU"] == "${WHISPER_GPU:-%s}" % DEFAULT


def _reload_config(monkeypatch, value):
    import config
    if value is None:
        monkeypatch.delenv("WHISPER_GPU", raising=False)
    else:
        monkeypatch.setenv("WHISPER_GPU", value)
    return importlib.reload(config)


@pytest.mark.parametrize("value,expected", [
    (None, 2), ("", 2), ("3", 3), (" 0 ", 0),
    ("-1", 2), ("gpu1", 2), ("1,2", 2),
])
def test_config_reports_the_configured_whisper_gpu(monkeypatch, main_module, value, expected):
    try:
        assert _reload_config(monkeypatch, value).GPU_ASSIGNMENT["whisper-stt"] == [expected]
    finally:
        monkeypatch.delenv("WHISPER_GPU", raising=False)
        importlib.reload(importlib.import_module("config"))


def test_env_example_documents_whisper_gpu():
    text = (REPO / "docker" / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^# WHISPER_GPU=%s$" % DEFAULT, text, re.M)


# ── the default is backed by the profiles ────────────────────────────────────

def _vllm_util(service_name):
    """--gpu-memory-utilization of a service in compose.inference.yml."""
    cmd = _compose("compose.inference.yml")["services"][service_name]["command"]
    cmd = " ".join(cmd) if isinstance(cmd, list) else cmd
    return float(re.search(r"--gpu-memory-utilization\s+([0-9.]+)", cmd).group(1))


def _free_gb(profile, gpu):
    profiles = yaml.safe_load((REPO / "loadout-manager" / "profiles.yaml").read_text())["profiles"]
    used = 0.0
    for svc, gpus in profiles[profile]["gpu_assignment"].items():
        if gpu in gpus and svc.startswith("vllm-"):
            used += _vllm_util(svc)
    return CARD_GB * (1 - used)


@pytest.mark.parametrize("profile", ["inference-4gpu", "inference-huihui-4gpu", "inference-huihui-fp8-dual"])
def test_default_gpu_has_room_for_whisper_under_the_main_profiles(profile):
    assert _free_gb(profile, DEFAULT) >= WHISPER_GB


@pytest.mark.parametrize("profile", ["inference-pair-a", "inference-huihui-fp8-dual"])
def test_old_default_gpu0_did_not_fit_under_the_0_92_pair(profile):
    # The finding: the card under a 0.92 vLLM leaves ~1.9 GB, less than whisper needs.
    free = _free_gb(profile, "0")
    assert free < WHISPER_GB, free
