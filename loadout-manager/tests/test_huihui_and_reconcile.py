"""inference-huihui-4gpu loadout, and adopting a stack that is already running.

Ported from the 2026-11-24 changes staged on Adapress (/home/claude/vllm-tune):
the huihui services exist in compose.inference.yml behind profile "huihui", and
loadout-manager must be able to select them. reconcile_state() keeps the
dashboard truthful when loadout-manager restarts while vLLM keeps running,
which is exactly what a redeploy of loadout-manager does.
"""
import subprocess

HUIHUI = "inference-huihui-4gpu"
HUIHUI_CODER = "inference-huihui-coder-4gpu"
HUIHUIS = (HUIHUI, HUIHUI_CODER)


import pytest


@pytest.mark.parametrize("profile,service", [(HUIHUI, "vllm-huihui"),
                                             (HUIHUI_CODER, "vllm-huihui-coder")])
def test_each_huihui_profile_starts_one_finetune_and_embeddings(lm, profile, service):
    """Each finetune gets all four GPUs (bf16), so they are separate loadouts."""
    r = lm.activate(profile)
    assert r.status_code == 200, r.text
    (up,) = lm.docker.starts
    assert up.compose_files == ["compose.inference.yml"]
    assert up.cmd[-2:] == [service, "vllm-embed"]
    # The finetunes sit behind compose profile "huihui". Naming one on the
    # `up` command line activates it (checked on Adapress's Compose v5.2.0
    # with --dry-run), the same way vllm-pair-a/b are started.
    assert lm.state["active_profile"] == profile


@pytest.mark.parametrize("huihui", HUIHUIS)
def test_huihui_profile_is_mutually_exclusive_with_every_gpu_profile(lm, huihui):
    profs = lm.profiles
    for name, p in profs.items():
        if name in ("idle", huihui):
            continue
        assert huihui in p["incompatible_with"], name
        assert name in profs[huihui]["incompatible_with"], name
    assert huihui not in profs[huihui]["incompatible_with"]
    assert profs["idle"].get("incompatible_with") in (None, [])


def test_huihui_services_are_known_to_the_service_maps(lm):
    import config
    for svc, gpus in (("vllm-huihui", [0, 1, 2, 3]), ("vllm-huihui-coder", [0, 1, 2, 3])):
        assert config.SERVICE_PROFILES[svc] == "huihui"
        assert config.GPU_ASSIGNMENT[svc] == gpus
        assert config.VLLM_URLS[svc] == f"http://{svc}:8000"
        assert "localhost" not in config.VLLM_URLS[svc]


def _ps(lm, names, rc=0):
    def rule(c):
        if c.cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(c.cmd, rc, "\n".join(names) + "\n", "")
    lm.docker.rules.append(rule)


def test_reconcile_adopts_running_default_stack(lm):
    _ps(lm, ["vllm-4gpu", "vllm-embed", "open-webui", "loadout-manager"])
    lm.main.reconcile_state()
    assert lm.state["active_profile"] == "inference-4gpu"
    assert lm.state["running_services"] == ["vllm-4gpu", "vllm-embed"]


@pytest.mark.parametrize("profile,service", [(HUIHUI, "vllm-huihui"),
                                             (HUIHUI_CODER, "vllm-huihui-coder")])
def test_reconcile_adopts_huihui_stack(lm, profile, service):
    _ps(lm, [service, "vllm-embed"])
    lm.main.reconcile_state()
    assert lm.state["active_profile"] == profile


def test_reconcile_only_reads_docker(lm):
    """Restarting loadout-manager must never start or stop containers."""
    _ps(lm, ["vllm-4gpu", "vllm-embed"])
    lm.main.reconcile_state()
    assert lm.docker.starts == [] and lm.docker.downs == [] and lm.docker.pulls == []


def test_reconcile_leaves_partial_or_unknown_sets_alone(lm):
    _ps(lm, ["vllm-huihui", "open-webui"])
    lm.main.reconcile_state()
    assert lm.state["active_profile"] is None


def test_reconcile_ignores_a_failing_docker_ps(lm):
    _ps(lm, [], rc=1)
    lm.main.reconcile_state()
    assert lm.state["active_profile"] is None


def test_reconcile_never_overrides_a_recorded_profile(lm):
    lm.make_active("inference-pair-a")
    _ps(lm, ["vllm-4gpu", "vllm-embed"])
    lm.main.reconcile_state()
    assert lm.state["active_profile"] == "inference-pair-a"


# Adapress on 2026-11-27: comfyui, rembg and label-studio run beside the
# default stack, so the running set matched no profile exactly and nothing was
# adopted. Every GPU profile was then refused as "Insufficient VRAM".
ADAPRESS_PS = ["comfyui", "label-studio", "rembg", "vllm-4gpu", "vllm-embed",
               "open-webui", "loadout-manager"]


def test_reconcile_adopts_default_stack_beside_other_managed_services(lm):
    _ps(lm, ADAPRESS_PS)
    lm.main.reconcile_state()
    # inference-4gpu-large (vllm-4gpu alone) also fits; the wider one wins.
    assert lm.state["active_profile"] == "inference-4gpu"
    assert lm.state["running_services"] == ["vllm-4gpu", "vllm-embed"]


def test_reconcile_refuses_candidates_that_do_not_nest(lm):
    # inference-4gpu and inference-pair-a both fit; neither contains the other.
    _ps(lm, ["vllm-4gpu", "vllm-embed", "vllm-pair-a"])
    lm.main.reconcile_state()
    assert lm.state["active_profile"] is None


def test_adopted_stack_is_not_refused_as_insufficient_vram(lm):
    _ps(lm, ADAPRESS_PS)
    lm.set_free(2.0)  # vllm-4gpu holds ~22 GB of each 24 GB card
    lm.main.reconcile_state()
    # Huihui is refused by the incompatibility gate (stop first), as designed,
    # not by the VRAM gate counting vllm-4gpu's memory as unmanaged.
    r = lm.activate(HUIHUI)
    assert r.status_code == 409
    assert "incompatible" in r.json()["detail"], r.text
    # Restarting the adopted profile passes the VRAM gate.
    r = lm.activate("inference-4gpu")
    assert r.status_code == 200, r.text
