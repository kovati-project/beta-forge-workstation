"""
/api/setup/* — the first-boot wizard.

nvidia-smi goes through FakeDocker (``api.docker``; it records every
subprocess.run), NVML is the conftest stub, .env and the completion flag are
temp files.

SET-4..SET-8 were strict xfails documenting defects; they are plain tests now.
"""

import base64
import errno
import itertools
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import ENV_SAMPLE, NVML

REPO = Path(__file__).resolve().parents[2]

# `nvidia-smi topo -m` on this workstation: NVLink bridges GPU0<->GPU3 (pair A)
# and GPU1<->GPU2 (pair B); see main.py and configs/drivers/verify-drivers.sh.
TOPO_M = """\
\tGPU0\tGPU1\tGPU2\tGPU3\tCPU Affinity\tNUMA Affinity\tGPU NUMA ID
GPU0\t X \tSYS\tSYS\tNV4\t0-31\t0\t\tN/A
GPU1\tSYS\t X \tNV4\tSYS\t0-31\t0\t\tN/A
GPU2\tSYS\tNV4\t X \tSYS\t0-31\t0\t\tN/A
GPU3\tNV4\tSYS\tSYS\t X \t0-31\t0\t\tN/A

Legend:

  X    = Self
  SYS  = Connection traversing PCIe as well as the SMP interconnect between NUMA nodes
  NV#  = Connection traversing a bonded set of # NVLinks
"""


def _env(api):
    return dict(l.split("=", 1) for l in api.env_file.read_text().splitlines()
                if l and not l.startswith("#") and "=" in l)


def _reply(api, prog, stdout="", rc=0):
    def rule(c):
        if c.cmd and c.cmd[0] == prog:
            return subprocess.CompletedProcess(c.cmd, rc, stdout, "")
    api.docker.rules.append(rule)


@pytest.fixture
def no_sleep(api, monkeypatch):
    import asyncio
    import types

    async def instant(*_a, **_k):
        return None
    proxy = types.SimpleNamespace(**{k: getattr(asyncio, k) for k in dir(asyncio)
                                     if not k.startswith("__")})
    proxy.sleep = instant
    monkeypatch.setattr(api.setup, "asyncio", proxy)


# ── behaviour that is correct today ─────────────────────────────────────────

def test_completion_flag_lifecycle(api):
    assert api.client.get("/api/setup/status").json()["complete"] is False
    assert api.client.post("/api/setup/complete").json() == {"status": "complete"}
    assert api.client.get("/api/setup/status").json()["complete"] is True
    assert api.client.delete("/api/setup/completion-flag").status_code == 200
    assert api.client.get("/api/setup/status").json()["complete"] is False


def _script_configured(api, monkeypatch, profile=True):
    """A host set up by scripts: every secret in docker/.env and a persisted profile."""
    from config import GENERATED_SECRETS
    api.env_file.write_text("".join(f"{k}=v-{k}\n" for k in GENERATED_SECRETS))
    state = api.tmp / "state.json"
    state.write_text(json.dumps({"active_profile": "inference-4gpu" if profile else None,
                                 "last_switched": None, "running_services": []}))
    monkeypatch.setattr(api.setup, "STATE_PATH", state)


def test_status_false_on_fresh_install(api, monkeypatch):
    monkeypatch.setattr(api.setup, "STATE_PATH", api.tmp / "none.json")
    r = api.client.get("/api/setup/status").json()
    assert r["complete"] is False and r["source"] == "none"


def test_status_true_when_configured_by_scripts(api, monkeypatch):
    _script_configured(api, monkeypatch)
    r = api.client.get("/api/setup/status").json()
    assert r["complete"] is True and r["source"] == "derived"


def test_missing_per_server_mcp_tokens_do_not_reopen_the_wizard(api, monkeypatch):
    """#215: a host set up before them still works (the servers use MCP_AUTH_TOKEN)."""
    from config import GENERATED_SECRETS, OPTIONAL_SECRETS
    _script_configured(api, monkeypatch)
    api.env_file.write_text("".join(f"{k}=v-{k}\n" for k in GENERATED_SECRETS if k not in OPTIONAL_SECRETS))
    r = api.client.get("/api/setup/status").json()
    assert r["complete"] is True and r["source"] == "derived"
    assert "✓ Secrets" in api.client.post("/api/setup/validate").text


def test_missing_unsloth_passwords_do_not_reopen_the_wizard(api, monkeypatch):
    """#137: a host that does not use Unsloth has no reason to set them."""
    from config import GENERATED_SECRETS
    unsloth = {"UNSLOTH_STUDIO_PASSWORD", "UNSLOTH_JUPYTER_PASSWORD"}
    assert unsloth <= set(GENERATED_SECRETS)        # the wizard still generates them
    _script_configured(api, monkeypatch)
    api.env_file.write_text("".join(f"{k}=v-{k}\n" for k in GENERATED_SECRETS if k not in unsloth))
    r = api.client.get("/api/setup/status").json()
    assert r["complete"] is True and r["source"] == "derived"
    assert "✓ Secrets" in api.client.post("/api/setup/validate").text


def test_status_false_with_secrets_but_no_profile(api, monkeypatch):
    _script_configured(api, monkeypatch, profile=False)
    assert api.client.get("/api/setup/status").json()["complete"] is False


def test_status_false_with_profile_but_missing_secret(api, monkeypatch):
    _script_configured(api, monkeypatch)
    api.env_file.write_text("KOVATI_OS_MODE=workstation\n")
    assert api.client.get("/api/setup/status").json()["complete"] is False


def test_status_true_after_wizard_completes(api, monkeypatch):
    monkeypatch.setattr(api.setup, "STATE_PATH", api.tmp / "none.json")
    api.client.post("/api/setup/complete")
    r = api.client.get("/api/setup/status").json()
    assert r["complete"] is True and r["source"] == "flag"


def test_delete_flag_override_forces_the_wizard_on_a_configured_host(api, monkeypatch):
    _script_configured(api, monkeypatch)
    assert api.client.delete("/api/setup/completion-flag").status_code == 200
    r = api.client.get("/api/setup/status").json()
    assert r["complete"] is False and r["source"] == "reset"
    api.client.post("/api/setup/complete")
    assert api.client.get("/api/setup/status").json()["complete"] is True


def test_reset_marker_is_on_a_path_compose_persists():
    """/data is not mounted in the container, only subpaths. A reset marker that
    is not under a mounted path is lost on recreate and the status flips back.
    The default is read from the source: the fixtures patch the module value."""
    src = (REPO / "loadout-manager" / "api" / "setup.py").read_text()
    m = re.search(r'^SETUP_RESET_FLAG = DATA_DIR((?: / "[^"]+")+)$', src, re.M)
    assert m, "SETUP_RESET_FLAG default not found"
    default = Path("/data").joinpath(*re.findall(r'"([^"]+)"', m.group(1)))

    compose = yaml.safe_load((REPO / "docker" / "compose.loadout.yml").read_text())
    mounts = []
    for v in compose["services"]["loadout-manager"]["volumes"]:
        target = v["target"] if isinstance(v, dict) else v.split(":")[1]
        mounts.append(Path(target))
    assert any(mt in default.parents for mt in mounts), (default, mounts)


def test_reset_marker_is_written_under_the_persisted_directory(api):
    api.client.delete("/api/setup/completion-flag")
    marker = api.setup.SETUP_RESET_FLAG
    assert marker.exists() and marker.parent.name == "loadout-manager"


def test_completion_flag_default_is_on_a_path_compose_persists():
    """Same check as the reset marker: the flag must survive a container recreate."""
    src = (REPO / "loadout-manager" / "api" / "setup.py").read_text()
    m = re.search(r'^SETUP_COMPLETE_FLAG = DATA_DIR((?: / "[^"]+")+)$', src, re.M)
    assert m, "SETUP_COMPLETE_FLAG default not found"
    default = Path("/data").joinpath(*re.findall(r'"([^"]+)"', m.group(1)))

    compose = yaml.safe_load((REPO / "docker" / "compose.loadout.yml").read_text())
    mounts = []
    for v in compose["services"]["loadout-manager"]["volumes"]:
        target = v["target"] if isinstance(v, dict) else v.split(":")[1]
        mounts.append(Path(target))
    assert any(mt in default.parents for mt in mounts), (default, mounts)


def test_complete_writes_the_flag_under_the_persisted_directory(api):
    api.client.post("/api/setup/complete")
    flag = api.setup.SETUP_COMPLETE_FLAG
    assert flag.exists() and flag.parent.name == "loadout-manager"
    assert api.client.get("/api/setup/status").json()["flag_path"] == str(flag)
    assert not api.setup.LEGACY_SETUP_COMPLETE_FLAG.exists()


def test_flag_at_the_old_path_still_counts_and_is_copied(api, monkeypatch):
    """An install that finished the wizard before the flag moved must not see it again."""
    monkeypatch.setattr(api.setup, "STATE_PATH", api.tmp / "none.json")
    legacy = api.setup.LEGACY_SETUP_COMPLETE_FLAG
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("")
    assert not api.setup.SETUP_COMPLETE_FLAG.exists()

    r = api.client.get("/api/setup/status").json()
    assert r["complete"] is True and r["source"] == "flag"
    # Copied to the persisted path, so it survives losing the old one.
    assert api.setup.SETUP_COMPLETE_FLAG.exists()
    legacy.unlink()
    assert api.client.get("/api/setup/status").json()["complete"] is True


def test_reset_removes_the_flag_at_both_paths(api, monkeypatch):
    monkeypatch.setattr(api.setup, "STATE_PATH", api.tmp / "none.json")
    legacy = api.setup.LEGACY_SETUP_COMPLETE_FLAG
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("")
    api.client.get("/api/setup/status")          # migrates it
    # An explicit reset removes the flag at BOTH paths, or the wizard would not stay on.
    assert api.client.delete("/api/setup/completion-flag").status_code == 200
    assert not legacy.exists() and not api.setup.SETUP_COMPLETE_FLAG.exists()
    r = api.client.get("/api/setup/status").json()
    assert r["complete"] is False and r["source"] == "reset"


def test_unwritable_persisted_dir_does_not_break_the_old_flag_fallback(api, monkeypatch):
    monkeypatch.setattr(api.setup, "STATE_PATH", api.tmp / "none.json")
    legacy = api.setup.LEGACY_SETUP_COMPLETE_FLAG
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("")
    # A plain file where the directory should be: mkdir fails.
    api.setup.SETUP_COMPLETE_FLAG.parent.parent.mkdir(parents=True, exist_ok=True)
    api.setup.SETUP_COMPLETE_FLAG.parent.write_text("not a directory")
    r = api.client.get("/api/setup/status").json()
    assert r["complete"] is True and r["source"] == "flag"


def test_wireguard_key_default_is_on_a_path_compose_persists():
    """#230: the key must survive a container recreate, like the flag. The
    default is read from the source (the fixtures patch the module value)."""
    src = (REPO / "loadout-manager" / "api" / "setup.py").read_text()
    m = re.search(r'^WIREGUARD_DIR = DATA_DIR((?: / "[^"]+")+)$', src, re.M)
    assert m, "WIREGUARD_DIR default not found"
    default = Path("/data").joinpath(*re.findall(r'"([^"]+)"', m.group(1)))

    compose = yaml.safe_load((REPO / "docker" / "compose.loadout.yml").read_text())
    mounts = []
    for v in compose["services"]["loadout-manager"]["volumes"]:
        target = v["target"] if isinstance(v, dict) else v.split(":")[1]
        mounts.append(Path(target))
    assert any(mt in default.parents for mt in mounts), (default, mounts)


def _report(*indices, nvlink=()):
    """A probe answer's part the recommendation reads, for GPUs at `indices`."""
    return _cards({i: 24 for i in indices}, nvlink=nvlink)


def _cards(sizes, nvlink=()):
    """The same, for {index: GiB of the card}."""
    return {"gpus": [{"index": i, "name": "NVIDIA RTX A5500", "vram_gb": v} for i, v in sizes.items()],
            "nvlink_pairs": [list(p) for p in nvlink], "total_vram_gb": round(sum(sizes.values()), 1)}


def _telemetry(sizes):
    """What NVML would show the activation gate for idle cards of those sizes."""
    return {"available": True, "error": None,
            "gpus": [{"index": i, "vram_total_gb": v, "vram_free_gb": v} for i, v in sizes.items()]}


def _disable(api, names):
    api.env_file.write_text(f"DISABLED_SERVICES={names}\n")


# What each built-in loadout needs: its exclusive_gpus and whatever else
# gpu_assignment puts a service on (vllm-embed on GPU1 beside pair A).
@pytest.mark.parametrize("hardware, expected", [
    (_report(0, 1, 2, 3, nvlink=[(0, 3), (1, 2)]), "inference-4gpu"),
    (_report(0, 1, 2, 3), "inference-4gpu"),
    (_report(0, 1, 2, 3, 4, 5, 6, 7), "inference-4gpu"),
    (_report(0, 1, 2), "inference-pair-b"),
    (_report(0, 1, nvlink=[(0, 1)]), "idle"),          # pair A needs 0, 1, 3; pair B 1, 2
    (_report(0, 1), "idle"),
    (_report(1, 2), "inference-pair-b"),
    (_report(0, 1, 3), "inference-pair-a"),
    (_report(0, 3, nvlink=[(0, 3)]), "idle"),          # vllm-embed runs on GPU 1
    (_report(0, 2, 4, 6), "idle"),
    (_report(0), "idle"),
    (_report(), "idle"),
    ({}, "idle"),
])
def test_recommendation(api, hardware, expected):
    r = api.client.post("/api/setup/recommend", json=hardware)
    assert r.status_code == 200 and r.json()["recommended"] == expected, r.json()


@pytest.mark.parametrize("disabled", ["", "vllm-embed", "vllm-embed,whisper"])
@pytest.mark.parametrize("indices", [c for n in range(6)
                                     for c in itertools.combinations(range(5), n)])
def test_the_recommendation_agrees_with_the_activation_gate(api, lm, indices, disabled):
    """For every set of GPUs: what is recommended is not refused by activation,
    and `missing_gpus` names exactly the loadouts that would be, for a GPU that
    is not there."""
    _disable(api, disabled)
    r = api.client.post("/api/setup/recommend", json=_report(*indices)).json()
    telemetry = _telemetry({i: 1000.0 for i in indices})
    refused = set()
    for name in lm.profiles:
        reason = lm.main.validate_activation(name, lm.profiles, telemetry)
        if reason:
            assert "are not visible" in reason, reason
            named = json.loads(re.search(r"\[[\d, ]*\]", reason).group())    # in the gate's order
            assert sorted(named) == r["missing_gpus"].get(name), (name, reason, r)
            refused.add(name)
    assert set(r["missing_gpus"]) == refused
    assert r["recommended"] not in refused


@pytest.mark.parametrize("disabled, indices, expected, pair_a_lacks", [
    ("", (0, 3), "idle", [1]),                              # vllm-embed runs on GPU 1
    ("vllm-embed", (0, 3), "inference-pair-a", None),
    ("vllm-embed", (0, 1, 3), "inference-pair-a", None),
    ("vllm-embed", (0, 1), "idle", [3]),
    ('"openhands, vllm-embed"  # this host', (0, 3), "inference-pair-a", None),
    ("openhands", (0, 3), "idle", [1]),
])
def test_recommendation_leaves_out_disabled_services(api, disabled, indices, expected, pair_a_lacks):
    _disable(api, disabled)
    r = api.client.post("/api/setup/recommend", json=_report(*indices)).json()
    assert r["recommended"] == expected, r
    assert r["missing_gpus"].get("inference-pair-a") == pair_a_lacks, r


@pytest.mark.parametrize("disabled, expected", [
    ("vllm-4gpu", "inference-pair-a"),
    ("vllm-4gpu,vllm-pair-a", "inference-pair-b"),
    ("vllm-4gpu,vllm-pair-a,vllm-pair-b", "idle"),
    ("vllm-embed", "inference-4gpu"),             # not the loadout's model
    ("whisper", "inference-4gpu"),
    ("vllm-embed,whisper", "inference-4gpu"),
])
def test_a_loadout_without_its_model_server_is_not_recommended(api, disabled, expected):
    _disable(api, disabled)
    r = api.client.post("/api/setup/recommend", json=_report(0, 1, 2, 3)).json()
    assert r["recommended"] == expected, r


def test_the_reason_names_the_disabled_model_server(api):
    head = "4 GPU(s), no NVLink, 96GiB VRAM; "
    four = "inference-4gpu would start without its model (vllm-4gpu is listed in DISABLED_SERVICES)"
    _disable(api, "vllm-4gpu")
    r = api.client.post("/api/setup/recommend", json=_report(0, 1, 2, 3)).json()
    assert r["reason"] == head + four
    _disable(api, "vllm-4gpu,vllm-pair-a,vllm-pair-b")
    r = api.client.post("/api/setup/recommend", json=_report(0, 1, 2, 3)).json()
    pairs = ", ".join(f"inference-pair-{x} would start without its model "
                      f"(vllm-pair-{x} is listed in DISABLED_SERVICES)" for x in "ab")
    assert r["reason"] == f"{head}no loadout with a language model can run here ({four}, {pairs})"


def test_recommendation_with_an_unreadable_env_file(api):
    """None of the recommended loadouts has a service a host can opt out of, so
    activation does not refuse them then either."""
    api.env_file.mkdir()
    r = api.client.post("/api/setup/recommend", json=_report(0, 1, 2, 3))
    assert r.status_code == 200 and r.json()["recommended"] == "inference-4gpu", r.text


# ── GPU memory ───────────────────────────────────────────────────────────────
# 90 GiB over four cards and 44 over two, less the 0.5 GiB driver reserve: at
# least 22 GiB per card for inference-4gpu and 21.5 for a pair.

A5500 = round(24564 / 1024, 1)          # as this workstation's cards report
A5500_ECC = round(23028 / 1024, 1)      # with ECC on
ALL4 = (0, 1, 2, 3)


def _four(a, b=None, c=None, d=None):
    return dict(zip(ALL4, (a, a if b is None else b, a if c is None else c, a if d is None else d)))


# (card sizes, recommended, {loadout short of memory: the GPUs that are too small})
MEMORY_TABLE = {
    "4x24": (_four(24), "inference-4gpu", {}),
    "4xA5500": (_four(A5500), "inference-4gpu", {}),
    "4xA5500, ECC on": (_four(A5500_ECC), "inference-4gpu", {}),
    "4x22, the least": (_four(22), "inference-4gpu", {}),
    "4x21.9": (_four(21.9), "inference-pair-a", {"inference-4gpu": [0, 1, 2, 3]}),
    "4x21.4": (_four(21.4), "idle", {"inference-4gpu": [0, 1, 2, 3],
                                     "inference-pair-a": [0, 3], "inference-pair-b": [1, 2]}),
    "4x16": (_four(16), "idle", {"inference-4gpu": [0, 1, 2, 3],
                                 "inference-pair-a": [0, 3], "inference-pair-b": [1, 2]}),
    "4x8": (_four(8), "idle", {"inference-4gpu": [0, 1, 2, 3],
                               "inference-pair-a": [0, 3], "inference-pair-b": [1, 2]}),
    "2x24": ({0: 24, 1: 24}, "idle", {}),
    "3x8": ({0: 8, 1: 8, 2: 8}, "idle", {"inference-pair-b": [1, 2]}),
    "3xA5500, ECC on": ({i: A5500_ECC for i in range(3)}, "inference-pair-b", {}),
    "small GPU3": (_four(24, d=8), "inference-pair-b",
                   {"inference-4gpu": [3], "inference-pair-a": [3]}),
    "small GPU1 (only embeds for pair A)": (_four(24, b=8), "inference-pair-a",
                                            {"inference-4gpu": [1], "inference-pair-b": [1]}),
    "large cards do not make up for a small one": (
        _four(48, d=8), "inference-pair-b", {"inference-4gpu": [3], "inference-pair-a": [3]}),
    "4x48": (_four(48), "inference-4gpu", {}),
}


@pytest.mark.parametrize("sizes, expected, short", MEMORY_TABLE.values(), ids=MEMORY_TABLE)
def test_recommendation_by_gpu_memory(api, lm, sizes, expected, short):
    r = api.client.post("/api/setup/recommend", json=_cards(sizes))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recommended"] == expected, body
    assert {n: [s["gpu"] for s in e["short"]] for n, e in body["short_memory"].items()} == short, body
    for entry in body["short_memory"].values():
        assert all(s["vram_gb"] == sizes[s["gpu"]] for s in entry["short"]), body
    # and what is recommended passes activation on those cards, idle
    assert lm.main.validate_activation(expected, lm.profiles, _telemetry(sizes)) is None


@pytest.mark.parametrize("sizes", [v[0] for v in MEMORY_TABLE.values()], ids=MEMORY_TABLE)
def test_memory_rule_is_the_gates_whole_card_rule(api, lm, monkeypatch, sizes):
    """Without a readable --gpu-memory-utilization the gate asks each card for
    the share of vram_required_gb; on idle cards that is what the wizard asks."""
    from api import activation_gates

    monkeypatch.setattr(activation_gates, "_vllm_gpu_fractions", lambda profile: {})
    r = api.client.post("/api/setup/recommend", json=_cards(sizes)).json()
    for name in api.setup.RECOMMENDED_IN_ORDER:
        if name not in r["missing_gpus"]:
            reason = activation_gates._check_vram(name, lm.profiles[name], _telemetry(sizes),
                                                  outgoing_running=False)
            assert (reason or "").startswith("Insufficient VRAM") == (name in r["short_memory"]), (
                name, reason, r)


@pytest.mark.parametrize("total_mib, expected", [(24564, "inference-4gpu"),
                                                 (23028, "inference-4gpu"),
                                                 (8192, "idle")])
def test_recommendation_of_the_probes_own_answer(api, total_mib, expected):
    NVML.devices = [{"total_gb": total_mib / 1024, "free_gb": total_mib / 1024} for _ in range(4)]
    probed = api.client.post("/api/setup/probe").json()
    r = api.client.post("/api/setup/recommend", json=probed)
    assert r.status_code == 200 and r.json()["recommended"] == expected, r.json()


def test_recommendation_uses_the_configured_driver_reserve(api, monkeypatch):
    from api import activation_gates

    monkeypatch.setattr(activation_gates, "VRAM_RESERVE_GB_PER_GPU", 0.0)
    r = api.client.post("/api/setup/recommend", json=_cards(_four(22))).json()
    assert r["recommended"] == "inference-pair-a", r
    assert r["short_memory"]["inference-4gpu"]["min_per_gpu_gb"] == 22.5


def test_short_memory_states_what_is_needed_and_what_was_found(api):
    r = api.client.post("/api/setup/recommend",
                        json=_cards(_four(24, d=8), nvlink=[(0, 3), (1, 2)])).json()
    assert r["short_memory"]["inference-4gpu"] == {
        "required_gb": 90, "gpus": [0, 1, 2, 3], "min_per_gpu_gb": 22,
        "short": [{"gpu": 3, "vram_gb": 8}]}
    assert r["reason"] == (
        "4 GPU(s), NVLink, 80GiB VRAM; inference-4gpu needs at least 22GiB on each of GPUs "
        "0 1 2 3 (GPU 3 has 8GiB); inference-pair-a needs at least 21.5GiB on each of GPUs "
        "0 3 (GPU 3 has 8GiB)")


def test_idle_says_which_obstacle_each_loadout_has(api):
    r = api.client.post("/api/setup/recommend", json=_cards({1: 8, 2: 16})).json()
    assert r["recommended"] == "idle"
    assert r["reason"] == (
        "2 GPU(s), no NVLink, 24GiB VRAM; no loadout with a language model can run here "
        "(inference-4gpu needs GPUs 0 1 2 3, inference-pair-a needs GPUs 0 1 3, "
        "inference-pair-b needs at least 21.5GiB on each of GPUs 1 2 "
        "(GPU 1 has 8GiB, GPU 2 has 16GiB))")


# A figure that says nothing about the card: unknown, so it is not refused on.
@pytest.mark.parametrize("vram", [
    "absent", None, "8", True, False, [], [8], {}, 0, -1, 10 ** 400, "NaN", "Infinity",
    "-Infinity"], ids=str)
def test_recommendation_without_a_usable_memory_figure(api, vram):
    gpus = [{"index": i} if vram == "absent" else {"index": i, "vram_gb": vram} for i in ALL4]
    content = json.dumps({"gpus": gpus})
    if vram in ("NaN", "Infinity", "-Infinity"):
        content = content.replace(f'"{vram}"', vram)     # the bare JSON-extension token
    r = api.client.post("/api/setup/recommend", content=content,
                        headers={"Content-Type": "application/json"})
    assert r.status_code == 200, r.text
    assert r.json()["recommended"] == "inference-4gpu" and r.json()["short_memory"] == {}, r.json()
    if vram != 10 ** 400:       # a number, if an absurd one
        assert r.json()["reason"].endswith(
            "; memory not checked for GPU(s) 0 1 2 3: the report has no usable vram_gb"), r.json()


def test_a_known_small_card_is_refused_beside_unknown_ones(api):
    r = api.client.post("/api/setup/recommend", json={"gpus": [
        {"index": 0}, {"index": 1}, {"index": 2}, {"index": 3, "vram_gb": 8}]}).json()
    assert r["recommended"] == "inference-pair-b", r
    assert r["short_memory"]["inference-4gpu"]["short"] == [{"gpu": 3, "vram_gb": 8}]
    assert r["reason"].endswith(
        "; memory not checked for GPU(s) 1 2: the report has no usable vram_gb"), r


def test_recommendation_says_why_nothing_fits(api):
    r = api.client.post("/api/setup/recommend", json=_report(0, 1, nvlink=[(0, 1)])).json()
    assert r["reason"] == (
        "2 GPU(s), NVLink, 48GiB VRAM; no loadout with a language model has all of its "
        "GPUs here (inference-4gpu needs GPUs 0 1 2 3, inference-pair-a needs GPUs 0 1 3, "
        "inference-pair-b needs GPUs 1 2)")
    assert r["missing_gpus"]["inference-pair-a"] == [3]
    assert r["missing_gpus"]["inference-pair-b"] == [2]
    assert "idle" not in r["missing_gpus"]


@pytest.mark.parametrize("gpu", [{}, {"index": None}, {"index": "0"}, {"index": 0.5},
                                 {"index": True}, {"index": [0]}, {"index": {}},
                                 {"index": -1}, {"index": 10 ** 100}])
def test_a_gpu_entry_without_a_usable_index_names_no_gpu(api, gpu):
    r = api.client.post("/api/setup/recommend", json={"gpus": [gpu] * 4})
    assert r.status_code == 200, r.text
    assert r.json()["recommended"] == "idle"
    assert r.json()["missing_gpus"]["inference-4gpu"] == [0, 1, 2, 3]


@pytest.mark.parametrize("profiles, why", [
    ({}, "could not be read"),
    ({"inference-4gpu": None, "inference-pair-a": {"exclusive_gpus": ["x"]},
      "inference-pair-b": {"gpu_assignment": ["1"]}}, "could not be read"),
    # a requirement activation would refuse as invalid
    ({"inference-4gpu": {"exclusive_gpus": ["0"], "vram_required_gb": "lots"},
      "inference-pair-a": {"exclusive_gpus": ["0"], "vram_required_gb": 10 ** 400},
      "inference-pair-b": {"services": [{}]}}, "could not be read"),
])
def test_recommendation_without_readable_loadouts(api, monkeypatch, profiles, why):
    monkeypatch.setattr(api.setup.runtime, "load_profiles", lambda: profiles)
    r = api.client.post("/api/setup/recommend", json=_report(0, 1, 2, 3))
    assert r.status_code == 200, r.text
    assert r.json()["recommended"] == "idle" and why in r.json()["reason"]
    assert r.json()["missing_gpus"] == {}


def test_every_recommendation_is_a_real_profile(api, lm):
    assert api.setup.RECOMMENDED_IN_ORDER
    for name in (*api.setup.RECOMMENDED_IN_ORDER, "idle"):
        assert name in lm.profiles, name


def test_generate_secrets_writes_strong_unique_values(api):
    body = api.client.post("/api/setup/generate-secrets").json()
    env = _env(api)
    assert env.pop("MCP_ACCEPT_LEGACY_TOKEN") == "0"
    assert set(body["keys"]) == set(env)
    assert len(set(env.values())) == len(env)
    assert re.fullmatch(r"[0-9a-f]{30}", env.pop("DIFY_INIT_PASSWORD"))   # Dify's limit (#329)
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{43}", v) for v in env.values())


def test_network_keeps_existing_entries_and_stores_pubkey(api):
    api.env_file.write_text(ENV_SAMPLE)
    r = api.client.post("/api/setup/network")
    assert r.status_code == 200
    env = _env(api)
    assert env["WIREGUARD_PUBKEY"] == r.json()["wireguard_pubkey"]
    assert env["WIREGUARD_PUBKEY"] == api.setup._public_key(api.setup._wg_key_file().read_text().strip())
    assert env["HUGGINGFACE_TOKEN"].startswith("hf_")


def test_generated_secrets_cover_every_required_secret():
    from config import GENERATED_SECRETS, SECRETS_REQUIRED
    required = {k for keys in SECRETS_REQUIRED.values() for k in keys}
    assert required - set(GENERATED_SECRETS) == set()


def test_generated_secrets_match_init_secrets_sh():
    """The wizard and scripts/init-secrets.sh must produce the same key set."""
    from config import GENERATED_SECRETS
    script = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    generated_by_script = set(re.findall(r"^([A-Z0-9_]+)=\$\(gen", script, re.MULTILINE))
    assert generated_by_script == set(GENERATED_SECRETS)
    assert "N8N_ENCRYPTION_KEY" not in GENERATED_SECRETS  # n8n owns its own key


def test_generate_secrets_preserves_other_entries(api):
    api.env_file.write_text(ENV_SAMPLE)
    api.client.post("/api/setup/generate-secrets")
    text = api.env_file.read_text()
    assert text.startswith(ENV_SAMPLE)          # untouched, comments included
    env = _env(api)
    assert env["HUGGINGFACE_TOKEN"].startswith("hf_") and env["GHCR_USER"] == "octocat"


def test_generate_secrets_never_replaces_an_existing_value(api):
    api.env_file.write_text(ENV_SAMPLE)
    body = api.client.post("/api/setup/generate-secrets").json()
    env = _env(api)
    assert env["POSTGRES_ADMIN_PASSWORD"] == "pg-admin-old"
    assert "POSTGRES_ADMIN_PASSWORD" in body["kept"]
    assert "POSTGRES_ADMIN_PASSWORD" not in body["secrets"]
    assert "pg-admin-old" not in str(body)


def test_generate_secrets_keeps_the_dify_init_password_within_30_characters(api):
    """#329: Dify accepts an INIT_PASSWORD of at most 30 characters."""
    api.env_file.write_text("GHCR_USER=octocat\n")
    body = api.client.post("/api/setup/generate-secrets").json()
    assert re.fullmatch(r"[0-9a-f]{30}", body["secrets"]["DIFY_INIT_PASSWORD"])
    assert _env(api)["DIFY_INIT_PASSWORD"] == body["secrets"]["DIFY_INIT_PASSWORD"]


def test_generate_secrets_is_idempotent(api):
    api.client.post("/api/setup/complete")
    first = api.client.post("/api/setup/generate-secrets").json()
    snapshot = api.env_file.read_text()
    second = api.client.post("/api/setup/generate-secrets").json()
    assert first["keys"] and second["keys"] == [] and second["secrets"] == {}
    assert api.env_file.read_text() == snapshot


def test_generate_secrets_fills_empty_values(api):
    api.env_file.write_text("LANGFUSE_DB_PASSWORD=\nGHCR_USER=octocat\n")
    body = api.client.post("/api/setup/generate-secrets").json()
    assert "LANGFUSE_DB_PASSWORD" in body["keys"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", _env(api)["LANGFUSE_DB_PASSWORD"])
    assert api.env_file.read_text().count("LANGFUSE_DB_PASSWORD=") == 1


@pytest.mark.parametrize("before, after", [
    # No MCP token yet: a fresh install, so the shared token is switched off.
    (None, "0"),
    ("GHCR_USER=octocat\n", "0"),
    ("MCP_AUTH_TOKEN=\nMCP_ACCEPT_LEGACY_TOKEN=\n", "0"),
    # An explicit value is never changed.
    ("MCP_ACCEPT_LEGACY_TOKEN=1\n", "1"),
    ("MCP_ACCEPT_LEGACY_TOKEN=0\n", "0"),
    # A client may hold an existing token: an upgraded host keeps accepting it.
    ("MCP_AUTH_TOKEN=shared-old\n", None),
    ("MCP_FETCH_TOKEN=fetch-old\n", None),
])
def test_generate_secrets_legacy_mcp_token_flag(api, before, after):
    if before is not None:
        api.env_file.write_text(before)
    body = api.client.post("/api/setup/generate-secrets").json()
    assert _env(api).get("MCP_ACCEPT_LEGACY_TOKEN") == after
    assert "MCP_ACCEPT_LEGACY_TOKEN" not in body["secrets"]
    assert api.env_file.read_text().count("MCP_ACCEPT_LEGACY_TOKEN=") == (after is not None)


# ── formerly defects (SET-4..SET-8) ─────────────────────────────────────────

# SET-4 (fixed)
def test_nvlink_pairs_parsed_from_real_topology(api):
    _reply(api, "nvidia-smi", stdout=TOPO_M)
    assert api.setup._detect_nvlink_pairs() == [[0, 3], [1, 2]]


# SET-5 (fixed)
def test_probe_with_modern_nvidia_ml_py(api, monkeypatch):
    import pynvml
    monkeypatch.setattr(pynvml, "nvmlDeviceGetName", lambda h: "NVIDIA GeForce RTX 3090",
                        raising=False)
    r = api.client.post("/api/setup/probe")
    assert r.status_code == 200, r.text
    assert len(r.json()["gpus"]) == len(NVML.devices)


# SET-6 (fixed)
def test_network_fails_when_wireguard_fails(api):
    key = api.setup._wg_key_file()
    key.parent.mkdir(parents=True)
    key.write_text("not a key\n")
    r = api.client.post("/api/setup/network")
    assert r.status_code >= 500
    assert "WIREGUARD_PUBKEY=" not in (api.env_file.read_text() if api.env_file.exists() else "")


# SET-7 (fixed)
def test_validate_reports_failure_when_nothing_is_running(api, no_sleep):
    r = api.client.post("/api/setup/validate")
    assert "✓ Validation complete" not in r.text


# SET-8 (fixed)
def test_provision_actually_pulls_images(api, no_sleep):
    api.client.post("/api/setup/provision")
    calls = api.exec.calls + [c.cmd for c in api.docker.calls]
    assert any("pull" in c for c in calls)


# ── network ─────────────────────────────────────────────────────────────────

def test_network_accepts_the_json_body_the_wizard_sends(api):
    api.env_file.write_text(ENV_SAMPLE)
    r = api.client.post("/api/setup/network",
                        json={"enable_caddy": False})
    assert r.status_code == 200, r.text
    env = _env(api)
    assert env["CADDY_ENABLED"] == "false"
    assert "note" not in r.json()
    assert api.env_file.read_text().startswith(ENV_SAMPLE)  # comments, order kept


@pytest.mark.parametrize("bad", ["10.0.0.1\nPOSTGRES_ADMIN_PASSWORD=x", "not-an-ip", "10.0.0.256"])
def test_network_rejects_a_non_ip_and_writes_nothing(api, bad):
    api.env_file.write_text(ENV_SAMPLE)
    r = api.client.post("/api/setup/network", json={"lan_ip": bad})
    assert r.status_code == 400
    assert api.env_file.read_text() == ENV_SAMPLE
    assert not api.setup._wg_key_file().exists()


@pytest.mark.parametrize("value", ["10.8.0.1", "", "not-an-ip\nEVIL=1"])
def test_network_ignores_jumpbox_ip_from_an_old_ui(api, value):
    api.env_file.write_text(ENV_SAMPLE)
    for kwargs in ({"json": {"jumpbox_ip": value}}, {"params": {"jumpbox_ip": value}}):
        r = api.client.post("/api/setup/network", **kwargs)
        assert r.status_code == 200, r.text
        assert "jumpbox_ip" not in r.json()
        assert "ignored" in r.json()["note"]
        assert "JUMPBOX_IP" not in api.env_file.read_text()
        assert "EVIL" not in api.env_file.read_text()


def test_network_does_not_invent_a_lan_ip(api):
    api.env_file.write_text(ENV_SAMPLE)
    api.client.post("/api/setup/network", json={})
    assert "KOVATI_OS_LAN_IP" not in _env(api)
    api.client.post("/api/setup/network", json={"lan_ip": "192.168.1.20"})
    assert _env(api)["KOVATI_OS_LAN_IP"] == "192.168.1.20"


# made-up keys, in the form `wg genkey` prints
OLD_KEY = base64.b64encode(b"o" * 32).decode()
NEW_KEY = base64.b64encode(b"n" * 32).decode()


@pytest.fixture
def genkeys(api, monkeypatch):
    """The private keys generated during the test."""
    made, real = [], api.setup._new_private_key

    def new_key():
        made.append(real())
        return made[-1]
    monkeypatch.setattr(api.setup, "_new_private_key", new_key)
    return made


def test_network_keeps_the_private_key_out_of_env_at_0600_and_reuses_it(api, genkeys):
    import stat
    assert api.client.post("/api/setup/network", json={}).status_code == 200
    key = api.setup._wg_key_file()
    assert genkeys == [key.read_text().strip()]
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert genkeys[0] not in api.env_file.read_text()
    api.client.post("/api/setup/network", json={})
    assert len(genkeys) == 1, "a re-run must not rotate the tunnel key"


def test_network_migrates_a_key_from_the_old_location(api, genkeys):
    import stat
    legacy = api.setup._legacy_wg_key_file()
    legacy.parent.mkdir(parents=True)
    legacy.write_text(OLD_KEY + "\n")
    assert api.client.post("/api/setup/network", json={}).status_code == 200
    key = api.setup._wg_key_file()
    assert key.parent != legacy.parent
    assert key.read_text().strip() == OLD_KEY
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
    assert not genkeys, "the existing key must be reused, not replaced"
    assert legacy.read_text().strip() == OLD_KEY, "the old copy is left in place"


def test_startup_copies_the_old_key_without_the_wizard(api, genkeys):
    legacy = api.setup._legacy_wg_key_file()
    legacy.parent.mkdir(parents=True)
    legacy.write_text(OLD_KEY + "\n")
    assert api.setup.migrate_wireguard_key() is True
    assert api.setup._wg_key_file().read_text().strip() == OLD_KEY
    assert api.setup.migrate_wireguard_key() is False      # nothing left to do
    assert not genkeys


def test_startup_migration_never_raises_or_generates(api, genkeys):
    assert api.setup.migrate_wireguard_key() is False       # no key anywhere
    legacy = api.setup._legacy_wg_key_file()
    legacy.parent.mkdir(parents=True)
    legacy.write_text(OLD_KEY + "\n")
    api.setup._wg_key_file().parent.parent.mkdir(parents=True, exist_ok=True)
    api.setup._wg_key_file().parent.write_text("not a directory")
    assert api.setup.migrate_wireguard_key() is False       # unwritable: logged, not raised
    assert not genkeys and not api.setup._wg_key_file().exists()


def test_network_prefers_the_persisted_key_over_the_old_one(api, genkeys):
    for f, text in ((api.setup._wg_key_file(), NEW_KEY), (api.setup._legacy_wg_key_file(), OLD_KEY)):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text + "\n")
    r = api.client.post("/api/setup/network", json={})
    assert r.status_code == 200
    assert r.json()["wireguard_pubkey"] == api.setup._public_key(NEW_KEY)
    assert api.setup._wg_key_file().read_text().strip() == NEW_KEY
    assert not genkeys


def test_a_key_that_cannot_be_read_now_is_not_replaced_by_the_legacy_one(api, monkeypatch):
    key, legacy = api.setup._wg_key_file(), api.setup._legacy_wg_key_file()
    for f, text in ((key, NEW_KEY), (legacy, OLD_KEY)):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text + "\n")
    read = Path.read_bytes

    def read_bytes(self):
        if self == key:
            raise OSError(errno.EIO, "Input/output error")
        return read(self)

    with monkeypatch.context() as m:
        m.setattr(Path, "read_bytes", read_bytes)
        assert api.setup.migrate_wireguard_key() is False
    assert key.read_text().strip() == NEW_KEY


def test_network_generates_the_key_under_the_persisted_directory(api, genkeys):
    assert api.client.post("/api/setup/network", json={}).status_code == 200
    key = api.setup._wg_key_file()
    assert genkeys == [key.read_text().strip()]
    assert key.parent == api.setup.SETUP_COMPLETE_FLAG.parent / "wireguard"
    assert not api.setup._legacy_wg_key_file().exists()


def test_network_uses_the_old_key_when_it_cannot_be_copied(api, genkeys):
    legacy = api.setup._legacy_wg_key_file()
    legacy.parent.mkdir(parents=True)
    legacy.write_text(OLD_KEY + "\n")
    # a plain file where the persisted directory should be: mkdir fails
    api.setup._wg_key_file().parent.parent.mkdir(parents=True, exist_ok=True)
    api.setup._wg_key_file().parent.write_text("not a directory")
    r = api.client.post("/api/setup/network", json={})
    assert r.status_code == 200, r.text
    assert r.json()["wireguard_pubkey"] == api.setup._public_key(OLD_KEY)
    assert not genkeys


def test_a_binary_garbage_old_key_neither_raises_nor_blocks_the_wizard(api, genkeys):
    legacy = api.setup._legacy_wg_key_file()
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"\xff\xfe\x00\x80garbage\xc3\x28")
    assert api.setup.migrate_wireguard_key() is False
    assert not api.setup._wg_key_file().exists()
    r = api.client.post("/api/setup/network", json={})
    assert r.status_code == 200, r.text
    assert genkeys == [api.setup._wg_key_file().read_text().strip()]


def test_startup_hook_never_raises(api, lm, monkeypatch):
    import asyncio
    def boom():
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(api.setup, "migrate_wireguard_key", boom)
    asyncio.run(lm.main._save_wireguard_key())      # must not raise


def test_network_ignores_an_empty_old_key_file(api, genkeys):
    legacy = api.setup._legacy_wg_key_file()
    legacy.parent.mkdir(parents=True)
    legacy.write_text("")
    assert api.client.post("/api/setup/network", json={}).status_code == 200
    assert genkeys == [api.setup._wg_key_file().read_text().strip()]


@pytest.mark.parametrize("left", ["", " \n"], ids=["empty", "blank"])
def test_network_replaces_an_empty_key_file(api, genkeys, left):
    import stat
    key = api.setup._wg_key_file()
    key.parent.mkdir(parents=True)
    key.write_text(left)
    r = api.client.post("/api/setup/network", json={})
    assert r.status_code == 200, r.text
    assert genkeys == [key.read_text().strip()]
    assert stat.S_IMODE(key.stat().st_mode) == 0o600


@pytest.mark.parametrize("left", ["", " \n"], ids=["empty", "blank"])
def test_the_old_key_is_copied_over_an_empty_key_file(api, genkeys, left):
    for f, text in ((api.setup._wg_key_file(), left),
                    (api.setup._legacy_wg_key_file(), OLD_KEY + "\n")):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    assert api.setup.migrate_wireguard_key() is True
    assert api.setup._wg_key_file().read_text().strip() == OLD_KEY
    assert not genkeys


def test_the_old_key_is_not_copied_over_a_key(api, caplog):
    for f, text in ((api.setup._wg_key_file(), NEW_KEY), (api.setup._legacy_wg_key_file(), OLD_KEY)):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text + "\n")
    assert api.setup.migrate_wireguard_key() is False
    assert "Could not copy" not in caplog.text
    with pytest.raises(FileExistsError):
        api.setup._write_private_key(api.setup._wg_key_file(), OLD_KEY)
    assert api.setup._wg_key_file().read_text().strip() == NEW_KEY


# ── provision / validate ────────────────────────────────────────────────────

def _sse_lines(text):
    return [l[len("data: "):] for l in text.splitlines() if l.startswith("data: ")]


def test_provision_pulls_every_stack_including_profiled_services(api, no_sleep):
    lines = _sse_lines(api.client.post("/api/setup/provision").text)
    pulls = api.exec.find("pull")
    files = api.setup._stack_files()
    assert files and len(pulls) == len(files)
    for argv in pulls:
        assert "--ignore-buildable" in argv
        assert argv[argv.index("--profile") + 1] == "*"
    assert lines[-1] == "✓ All images provisioned"
    assert f"Progress: {len(files)}/{len(files)}" in lines


def test_provision_reports_a_failed_pull(api, no_sleep):
    api.exec.on(lambda argv: "pull" in argv and any(a.endswith("compose.storage.yml") for a in argv),
                rc=1, lines=["manifest unknown"])
    lines = _sse_lines(api.client.post("/api/setup/provision").text)
    assert "✗ compose.storage.yml: manifest unknown" in lines
    assert "✓ All images provisioned" not in lines
    assert lines[-1].startswith("✗ 1 of ")


SECRET_TEXT = "/srv/internal-host-9f3a/docker: permission denied"


def _raise_on_secret_text(*_a, **_kw):
    raise OSError(SECRET_TEXT)


@pytest.mark.parametrize("target", ["create_subprocess_exec", "_compose"])
def test_provision_stream_does_not_carry_exception_text(api, monkeypatch, caplog, target):
    """_compose raising is the run failing as a whole (api/jobs.py)."""
    if target == "_compose":
        monkeypatch.setattr(api.setup.secrets_api, "_compose", _raise_on_secret_text)
    else:
        monkeypatch.setattr(api.setup.asyncio, "create_subprocess_exec", _raise_on_secret_text)
    body = api.client.post("/api/setup/provision").text
    job = api.client.get("/api/setup/provision/job").text
    assert "internal-host-9f3a" not in body + job
    assert "see the loadout-manager log" in body
    assert "internal-host-9f3a" in caplog.text


def test_validate_stream_does_not_carry_exception_text(api, monkeypatch, caplog):
    monkeypatch.setattr(api.setup.secrets_api, "_compose", _raise_on_secret_text)
    body = api.client.post("/api/setup/validate").text
    assert "internal-host-9f3a" not in body
    assert "could not be checked (OSError); see the loadout-manager log" in body
    assert "internal-host-9f3a" in caplog.text


def test_missing_compose_files_do_not_name_the_directory(api, monkeypatch, caplog, tmp_path):
    empty = tmp_path / "internal-host-9f3a"
    empty.mkdir()
    monkeypatch.setattr(api.setup.secrets_api, "COMPOSE_DIR", empty)
    body = api.client.post("/api/setup/provision").text
    assert "No compose files found" in body and "internal-host-9f3a" not in body
    assert "internal-host-9f3a" in caplog.text


class _GatedPull:
    """A `docker compose pull` that prints a line, then waits for ``gate``."""

    def __init__(self, gate):
        self.gate, self.returncode = gate, None
        self.stdout = self
        self._unread = [b"Pulling postgres...\n"]

    async def read(self, n=-1):
        if self._unread:
            return self._unread.pop()
        await self.gate.wait()
        return b""

    async def wait(self):
        self.returncode = 0
        return 0

    def kill(self):
        pass


@pytest.mark.anyio
async def test_provision_outlives_its_client_and_a_second_post_follows_it(api, monkeypatch):
    """#283: the pull ran inside the stream, so a closed wizard tab orphaned the
    docker processes and a reload started a second pull next to them."""
    import asyncio
    gate, pulls = asyncio.Event(), []

    async def fake_exec(*argv, **kwargs):
        pulls.append(argv)
        return _GatedPull(gate)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    body = (await api.setup.provision_stack()).body_iterator
    assert (await body.__anext__()).startswith("data: Pulling ")
    await body.aclose()                       # the wizard tab was closed
    await asyncio.sleep(0)
    job = (await api.setup.get_provision_job())["job"]
    assert job["status"] == "running" and job["result"] is None

    follower = (await api.setup.provision_stack()).body_iterator   # the page reloaded
    gate.set()
    events = [e async for e in follower]
    await api.setup._provision_task
    assert events[0].startswith("data: Pulling ")                  # replayed from the start
    assert events[-1] == "data: ✓ All images provisioned\n\n"
    assert len(pulls) == len(api.setup._stack_files())            # one pull per stack, not two
    assert (await api.setup.get_provision_job())["job"]["status"] == "success"


def test_provision_job_is_null_before_any_run(api):
    assert api.client.get("/api/setup/provision/job").json() == {"job": None}


@pytest.mark.parametrize("n", [0, 200, 5000])
def test_provision_job_n_in_range_is_accepted(api, n):
    assert api.client.get("/api/setup/provision/job", params={"n": n}).status_code == 200


@pytest.mark.parametrize("n, kind", [(5001, "less_than_equal"), (-1, "greater_than_equal")])
def test_provision_job_n_out_of_range_is_422(api, n, kind):
    """``n`` had no bounds; 0..MAX_DESCRIBE_LINES now, else 422."""
    r = api.client.get("/api/setup/provision/job", params={"n": n})
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith("n: ")
    assert [(e["loc"], e["type"]) for e in detail["errors"]] == [(["query", "n"], kind)]


def _compose_file_of(argv):
    return next(Path(a).name for i, a in enumerate(argv) if i and argv[i - 1] == "-f")


def _healthy_stack(api):
    import json as _json
    from api import secrets as secrets_api

    def services(cf):
        doc = yaml.safe_load((secrets_api.COMPOSE_DIR / cf).read_text())
        return [n for n, s in doc["services"].items() if not (s or {}).get("profiles")]

    def rule(argv):
        if "config" in argv:
            return 0, services(_compose_file_of(argv))
        if "ps" in argv:
            return 0, [_json.dumps({"Service": s, "State": "running", "Health": ""})
                       for s in services(_compose_file_of(argv))]
    api.exec.rules.append(rule)


def test_validate_passes_when_secrets_are_set_and_core_services_run(api, no_sleep):
    api.client.post("/api/setup/generate-secrets")
    _healthy_stack(api)
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert lines[-1] == "✓ Validation complete", lines
    assert not [l for l in lines if l.startswith("✗")]


def test_validate_names_an_unhealthy_service(api, no_sleep):
    import json as _json
    api.client.post("/api/setup/generate-secrets")

    def unhealthy(argv):
        if "ps" in argv and _compose_file_of(argv) == "compose.storage.yml":
            return 0, [_json.dumps({"Service": "qdrant", "State": "running", "Health": "unhealthy"})]
    api.exec.rules.append(unhealthy)
    _healthy_stack(api)
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert "✗ qdrant: unhealthy" in lines
    assert any(l.endswith(": not created") for l in lines)  # the rest of storage is absent
    assert lines[-1].startswith("✗ Validation failed")


def test_validate_requires_the_generated_secrets(api, no_sleep):
    _healthy_stack(api)
    lines = _sse_lines(api.client.post("/api/setup/validate").text)
    assert any(l.startswith("✗ Secrets") for l in lines)
    assert lines[-1].startswith("✗ Validation failed")


def test_ps_json_array_and_ndjson_parse_the_same():
    import json as _json
    from api import setup
    rows = [{"Service": "a", "State": "running"}, {"Service": "b", "State": "exited"}]
    assert setup._parse_ps(_json.dumps(rows)) == setup._parse_ps(
        "\n".join(_json.dumps(r) for r in rows)) == {"a": rows[0], "b": rows[1]}


# ── hardware the probe and the recommendation may meet ──────────────────────

def test_nvlink_is_asked_of_the_topology_and_not_waited_for_without_end(api, monkeypatch):
    asked = []

    def run(cmd, **kwargs):
        asked.append((cmd, kwargs.get("timeout")))
        return subprocess.CompletedProcess(cmd, 0, "a warning first\n" + TOPO_M, "")
    monkeypatch.setattr(api.setup.subprocess, "run", run)

    assert api.client.post("/api/setup/probe").json()["nvlink_pairs"] == [[0, 3], [1, 2]]
    [(cmd, timeout)] = asked
    assert cmd == ["nvidia-smi", "topo", "-m"] and timeout


@pytest.mark.parametrize("needs", [
    {"exclusive_gpus": ["0"]},                          # no memory figure
    {"vram_required_gb": 20},                           # no GPU of its own
    {"exclusive_gpus": ["0"], "vram_required_gb": 0},
], ids=["no figure", "no exclusive GPU", "zero"])
def test_a_loadout_with_nothing_to_measure_is_still_recommended(api, monkeypatch, needs):
    monkeypatch.setattr(api.setup.runtime, "load_profiles", lambda: {"inference-4gpu": needs})
    r = api.client.post("/api/setup/recommend", json=_report(0, 1, 2, 3))
    assert r.status_code == 200, r.text
    assert r.json()["recommended"] == "inference-4gpu"


# ── secrets, keys and flags that are already partly there ───────────────────

@pytest.mark.parametrize("token", ["MCP_FILESYSTEM_TOKEN", "MCP_BROWSER_TOKEN",
                                   "MCP_CODE_EXEC_TOKEN"])
def test_any_mcp_token_already_there_keeps_the_shared_one_accepted(api, token):
    api.env_file.write_text(f"{token}=made-up\n")
    api.client.post("/api/setup/generate-secrets")
    assert "MCP_ACCEPT_LEGACY_TOKEN" not in _env(api)


def test_a_key_that_cannot_be_written_whole_is_not_left_behind(api, monkeypatch):
    real = api.setup.os.fdopen

    class Full:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

        def write(self, text):
            self.f.write(text[:10])
            raise OSError(28, "No space left on device")

    with monkeypatch.context() as full:
        full.setattr(api.setup.os, "fdopen", lambda fd, *a, **kw: Full(real(fd, *a, **kw)))
        assert api.client.post("/api/setup/network", json={}).status_code == 500

    assert not api.setup._wg_key_file().exists()
    assert api.client.post("/api/setup/network", json={}).status_code == 200


def test_an_old_flag_is_copied_into_a_directory_already_there(api):
    """The usual case: the state file lives in that directory."""
    api.setup.SETUP_COMPLETE_FLAG.parent.mkdir(parents=True, exist_ok=True)
    legacy = api.setup.LEGACY_SETUP_COMPLETE_FLAG
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("")
    assert api.client.get("/api/setup/status").json()["complete"] is True
    assert api.setup.SETUP_COMPLETE_FLAG.exists()


@pytest.mark.parametrize("make, complete", [
    (lambda state: state.write_text("{not json"), False),
    (lambda state: state.write_text("[1]"), False),
    (lambda state: state.mkdir(), False),
    (lambda state: state.write_text(json.dumps(
        {"active_profile": None, "last_switched": "2026-01-01T00:00:00Z"})), True),
], ids=["not JSON", "not an object", "unreadable", "stopped after a switch"])
def test_status_copes_with_whatever_the_state_file_holds(api, monkeypatch, make, complete):
    _script_configured(api, monkeypatch)
    state = api.tmp / "other-state.json"
    make(state)
    monkeypatch.setattr(api.setup, "STATE_PATH", state)
    r = api.client.get("/api/setup/status")
    assert r.status_code == 200, r.text
    assert r.json()["complete"] is complete


# ── provisioning and validation when compose says something odd ─────────────

def test_the_reason_a_pull_wrote_to_stderr_reaches_the_wizard(api, monkeypatch):
    import asyncio
    from conftest import FakeProc

    async def docker(*argv, stderr=None, **kwargs):
        # compose says why on stderr, which is read only if it was joined to stdout
        said = ["no space left on device"] if stderr == asyncio.subprocess.STDOUT else []
        return FakeProc(1, said)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", docker)

    lines = _sse_lines(api.client.post("/api/setup/provision").text)

    assert "✗ compose.storage.yml: no space left on device" in lines


def test_a_finished_provision_can_be_run_again(api, no_sleep):
    api.client.post("/api/setup/provision")
    api.client.post("/api/setup/provision")
    assert len(api.exec.find("pull")) == 2 * len(api.setup._stack_files())


def _validate(api):
    r = api.client.post("/api/setup/validate")
    assert r.headers["content-type"].startswith("text/event-stream")
    return _sse_lines(r.text)


def test_a_finished_one_shot_container_is_seen_by_validate(api, no_sleep):
    """`ps` lists exited containers only with -a."""
    def rule(argv):
        if "config" in argv:
            return 0, ["minio-init"]
        if "ps" in argv:
            row = {"Service": "minio-init", "State": "exited", "ExitCode": 0}
            return 0, [json.dumps(row)] if "-a" in argv else []
    api.client.post("/api/setup/generate-secrets")
    api.exec.rules.append(rule)
    assert _validate(api)[-1] == "✓ Validation complete"


def test_a_stack_without_services_does_not_pass_validation(api, no_sleep):
    api.client.post("/api/setup/generate-secrets")
    api.exec.on(lambda argv: "config" in argv, rc=0, lines=[])
    assert _validate(api)[-1].startswith("✗ Validation failed")


def test_a_stack_that_cannot_be_checked_does_not_pass_validation(api, monkeypatch):
    api.client.post("/api/setup/generate-secrets")
    monkeypatch.setattr(api.setup.secrets_api, "_compose", _raise_on_secret_text)
    assert _validate(api)[-1].startswith("✗ Validation failed")


def test_status_when_the_flag_folder_cannot_be_read(api, monkeypatch, caplog):
    flag = api.setup.SETUP_COMPLETE_FLAG
    exists = type(flag).exists

    def fails(path):
        if path == flag:
            raise PermissionError(13, "Permission denied", str(path))
        return exists(path)

    monkeypatch.setattr(type(flag), "exists", fails)
    r = api.client.get("/api/setup/status")
    assert r.status_code == 503     # not "setup is not complete"
    assert r.json() == {"detail": {"message": "Whether setup is complete cannot be read; "
                                              "see the loadout-manager log"}}
    assert str(flag) in caplog.text


def test_status_with_a_state_file_nested_too_deeply(api, monkeypatch):
    _script_configured(api, monkeypatch)
    api.setup.STATE_PATH.write_text("[" * 100_000)
    r = api.client.get("/api/setup/status")
    assert r.status_code == 200 and r.json()["complete"] is False
