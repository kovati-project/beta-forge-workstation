"""No GPU service starts by default (#123).

A bare `docker compose -f docker/compose.<x>.yml up -d` (scripts/update.sh and
start-all.sh used to run exactly that) must not start vLLM, kohya, ComfyUI or
any other service that reserves a GPU, because that evicts or OOMs the loadout
that is serving. Every such service sits behind a compose profile; the
loadout-manager starts them by naming them, which activates the profile.
"""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "docker"
UPDATE_SH = ROOT / "scripts" / "update.sh"

# whisper is deliberately not gated: it is a small (int8, ~1.6 GB) always-on
# service that shares GPU0 with the loadout. scripts/update.sh and start-all.sh
# still refuse to create or recreate it.
UNGATED_BY_DESIGN = {("compose.voice.yml", "whisper")}
# Telemetry only: they see the GPUs (NVML) but allocate no VRAM, so they are
# safe to start and update.sh treats them like any other service.
TELEMETRY_ONLY = {"dcgm-exporter", "loadout-manager"}


def _gpu_services():
    out = []
    for f in sorted(DOCKER.glob("compose.*.yml")):
        doc = yaml.safe_load(f.read_text()) or {}
        for name, svc in (doc.get("services") or {}).items():
            devices = (((svc.get("deploy") or {}).get("resources") or {})
                       .get("reservations") or {}).get("devices") or []
            if any(d.get("driver") == "nvidia" for d in devices):
                out.append((f.name, name, svc))
    return out


def test_the_gpu_services_were_found():
    names = {n for _, n, _ in _gpu_services()}
    assert {"vllm-4gpu", "vllm-embed", "kohya", "comfyui", "whisper"} <= names


@pytest.mark.parametrize("fname,name,svc", _gpu_services(),
                         ids=[f"{f}:{n}" for f, n, _ in _gpu_services()])
def test_gpu_service_is_behind_a_compose_profile(fname, name, svc):
    if (fname, name) in UNGATED_BY_DESIGN or name in TELEMETRY_ONLY:
        pytest.skip("ungated by design")
    assert svc.get("profiles"), (
        f"{fname}:{name} reserves a GPU but has no `profiles:`; a bare "
        f"`docker compose up -d` would start it on top of the running loadout")


def test_update_sh_knows_every_gpu_service():
    text = UPDATE_SH.read_text()
    listed = set(re.search(r'GPU_SERVICES="([^"]*)"', text, re.S)
                 .group(1).replace("\\", " ").split())
    missing = {n for _, n, _ in _gpu_services() if n not in TELEMETRY_ONLY} - listed
    assert not (listed & TELEMETRY_ONLY), "telemetry-only services must stay updatable"
    assert not missing, f"add to GPU_SERVICES in scripts/update.sh: {sorted(missing)}"


def test_default_loadout_still_names_its_gated_services(lm):
    """vllm-4gpu and vllm-embed are gated now; do_switch must keep naming them
    on `up` (naming a profiled service enables its profile)."""
    r = lm.activate("inference-4gpu")
    assert r.status_code == 200, r.text
    (up,) = lm.docker.starts
    assert up.compose_files == ["compose.inference.yml"]
    assert up.cmd[-2:] == ["vllm-4gpu", "vllm-embed"]
