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
HUIHUI_FP8 = "inference-huihui-fp8-dual"
HUIHUIS = (HUIHUI, HUIHUI_CODER, HUIHUI_FP8)


import pytest


@pytest.mark.parametrize("profile,service", [(HUIHUI, "vllm-huihui"),
                                             (HUIHUI_CODER, "vllm-huihui-coder")])
def test_each_huihui_profile_starts_one_finetune_and_embeddings(lm, profile, service):
    """Each finetune gets all four GPUs (bf16), so they are separate loadouts."""
    r = lm.activate(profile)
    assert r.status_code == 200, r.text
    (up,) = lm.docker.starts
    assert up.compose_files == ["compose.inference.yml"]
    assert up.cmd[-3:] == [service, "vllm-embed", "whisper"]   # whisper: #250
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


def test_fp8_profile_starts_both_finetunes_and_embeddings(lm):
    """Pre-quantized FP8 copies fit one per NVLink pair, so both run at once."""
    r = lm.activate(HUIHUI_FP8)
    assert r.status_code == 200, r.text
    (up,) = lm.docker.starts
    assert up.compose_files == ["compose.inference.yml"]
    assert up.cmd[-4:] == ["vllm-huihui-coder-fp8", "vllm-huihui-fp8", "vllm-embed", "whisper"]
    assert lm.state["active_profile"] == HUIHUI_FP8


def test_fp8_services_are_known_to_the_service_maps(lm):
    import config
    for svc, gpus, port in (("vllm-huihui-coder-fp8", [0, 3], 8005),
                            ("vllm-huihui-fp8", [1, 2], 8004)):
        assert config.SERVICE_PROFILES[svc] == "huihui-fp8"
        assert config.GPU_ASSIGNMENT[svc] == gpus
        assert config.COMPOSE_FILES[svc] == "compose.inference.yml"
        assert config.PORT_MAP[svc] == port
        assert config.VLLM_URLS[svc] == f"http://{svc}:8000"


def test_bf16_and_fp8_huihui_never_share_a_host_port(lm):
    """FR-16 (#130): the bf16 and FP8 services use the same GPUs, so they must
    not also fight over ports. FP8 owns 8004/8005, bf16 sits on 8014/8015."""
    import config
    assert (config.PORT_MAP["vllm-huihui"], config.PORT_MAP["vllm-huihui-coder"]) == (8014, 8015)
    assert (config.PORT_MAP["vllm-huihui-fp8"], config.PORT_MAP["vllm-huihui-coder-fp8"]) == (8004, 8005)


def _compose_services():
    import pathlib, yaml, config
    return yaml.safe_load(
        (pathlib.Path(config.DOCKER_DIR) / "compose.inference.yml").read_text())["services"]


def test_no_two_inference_services_publish_the_same_host_port():
    seen = {}
    for name, svc in _compose_services().items():
        for mapping in svc.get("ports", []):
            host_port = str(mapping).split(":")[-2]
            assert host_port not in seen, f"{name} and {seen[host_port]} both publish {host_port}"
            seen[host_port] = name


def test_compose_host_ports_match_port_map(lm):
    import config
    for name, svc in _compose_services().items():
        if name in config.PORT_MAP and svc.get("ports"):
            assert [str(svc["ports"][0]).split(":")[-2]] == [str(config.PORT_MAP[name])], name


def test_services_sharing_a_gpu_across_profiles_are_in_incompatible_loadouts(lm):
    """If two huihui services reserve the same GPU, no loadout may list both and
    their owning loadouts must exclude each other (both directions)."""
    compose = _compose_services()
    huihui = [n for n in compose if n.startswith("vllm-huihui")
              and not n.endswith("-init-permissions")]      # one-shot, no GPU (#68)
    owner = {}
    for pname, p in lm.profiles.items():
        for svc in p.get("services", []):
            if svc in huihui:
                owner[svc] = pname
    assert set(owner) == set(huihui), "every huihui service must belong to a loadout"
    gpus = {n: set(compose[n]["deploy"]["resources"]["reservations"]["devices"][0]["device_ids"])
            for n in huihui}
    for a in huihui:
        for b in huihui:
            if a < b and gpus[a] & gpus[b]:
                assert owner[a] != owner[b], f"{a} and {b} share GPUs inside one loadout"
                assert owner[b] in lm.profiles[owner[a]]["incompatible_with"], (a, b)
                assert owner[a] in lm.profiles[owner[b]]["incompatible_with"], (a, b)


def test_fp8_profile_matches_compose(lm):
    """Profile GPU pairs, compose device_ids and compose profile agree."""
    import pathlib, yaml, config
    compose = yaml.safe_load(
        (pathlib.Path(config.DOCKER_DIR) / "compose.inference.yml").read_text())["services"]
    prof = lm.profiles[HUIHUI_FP8]
    for svc in ("vllm-huihui-coder-fp8", "vllm-huihui-fp8"):
        c = compose[svc]
        ids = c["deploy"]["resources"]["reservations"]["devices"][0]["device_ids"]
        assert ids == prof["gpu_assignment"][svc]
        assert c["profiles"] == ["huihui-fp8"]
        cmd = c["command"].split()
        assert cmd[0].endswith("-fp8") and "--quantization" not in cmd
        assert "--tensor-parallel-size" in cmd and cmd[cmd.index("--tensor-parallel-size") + 1] == "2"
    # Each FP8 service keeps the bf16 service's served name; host ports differ (FR-16).
    for fp8, bf16 in (("vllm-huihui-coder-fp8", "vllm-huihui-coder"), ("vllm-huihui-fp8", "vllm-huihui")):
        name = lambda s: compose[s]["command"].split()[compose[s]["command"].split().index("--served-model-name") + 1]
        assert name(fp8) == name(bf16)
        assert compose[fp8]["ports"] != compose[bf16]["ports"]


def test_reconcile_adopts_fp8_stack(lm):
    _ps(lm, ["vllm-huihui-coder-fp8", "vllm-huihui-fp8", "vllm-embed", "open-webui"])
    lm.main.reconcile_state()
    assert lm.state["active_profile"] == HUIHUI_FP8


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


@pytest.mark.parametrize("with_whisper", [False, True])
def test_reconcile_adopts_a_stack_whether_or_not_its_whisper_is_up(lm, with_whisper):
    """#250: whisper is a loadout member that may be down (a stack started before
    it joined the loadouts, or one stopped by hand); the stack is still adopted."""
    _ps(lm, ["vllm-huihui-coder-fp8", "vllm-huihui-fp8", "vllm-embed"] + (["whisper"] if with_whisper else []))
    lm.main.reconcile_state()
    assert lm.state["active_profile"] == HUIHUI_FP8


def test_a_lone_whisper_adopts_nothing(lm):
    _ps(lm, ["whisper"])
    lm.main.reconcile_state()
    assert lm.state["active_profile"] is None
