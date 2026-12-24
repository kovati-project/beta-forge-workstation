"""#68: container hardening of the GPU services (vLLM, whisper, ComfyUI, InvokeAI,
the training stack). The non-GPU half is test_compose_hardening_68.py.

Static checks on the compose files; nothing is started. What only the host can
show (the GPUs still work, the images write where they need to) is the PR's
host checklist.
"""
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"

GPU_FILES = ("compose.inference.yml", "compose.studio.yml", "compose.training.yml")
VLLM = ("vllm-pair-a", "vllm-pair-b", "vllm-4gpu", "vllm-embed", "vllm-huihui",
        "vllm-huihui-coder", "vllm-huihui-coder-fp8", "vllm-huihui-fp8")

# Services that keep a capability, with the exact set. Each says why in its compose block.
CAP_ADD = {
    "whisper": ["DAC_OVERRIDE"],          # root: app in /root; host-user-owned model dir
    "axolotl": ["DAC_OVERRIDE"],          # root: conda in /root; host-user-owned outputs
    "unsloth": ["DAC_OVERRIDE"],          # root: supervisord, no user in the image
    "comfyui": ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID", "KILL"],  # ai-dock init
}
# Run as root on purpose (the image cannot run as anyone else as is).
ROOT_BY_DESIGN = {"whisper", "axolotl", "unsloth", "comfyui",
                  "rembg"}                 # CPU, in compose.studio.yml; #68 non-GPU half
# Non-root through the image's own USER (no `user:` in compose).
IMAGE_USER = {"kohya": 1000, "label-studio": 1001, "jupyterlab": 1000}


def _services(name):
    return yaml.safe_load((DOCKER / name).read_text(encoding="utf-8"))["services"]


def _all():
    for f in GPU_FILES:
        for name, svc in _services(f).items():
            yield f, name, svc


def _block(f, name):
    text = (DOCKER / f).read_text(encoding="utf-8")
    start = text.index(f"\n  {name}:\n") + 1
    end = re.search(r"^  \S", text[start + 3:], re.M)
    return text[start:start + 3 + end.start()] if end else text[start:]


def _is_init(name):
    return name.endswith("-init-permissions")


def _uid(svc):
    return int(str(svc["user"]).split(":")[0])


def _mounts(svc):
    return {v.split(":")[1]: v.split(":")[0] for v in svc.get("volumes", [])}


def _writable(svc):
    return {v.split(":")[0] for v in svc.get("volumes", []) if not v.endswith(":ro")}


def _init_chowns(script):
    m = re.search(r"for d in ([^;]+); do.*?chown -R (\d+):\2", script, re.S)
    if m:
        return {p: int(m.group(2)) for p in m.group(1).split()}
    return {p: int(u) for u, p in re.findall(r"^\s*chown -R (\d+):\1 (\S+)$", script, re.M)}


@pytest.mark.parametrize("f,name,svc", list(_all()), ids=lambda v: v if isinstance(v, str) else "")
def test_every_service_drops_all_capabilities(f, name, svc):
    assert svc.get("cap_drop") == ["ALL"], f"{f}:{name}"
    assert "no-new-privileges:true" in svc.get("security_opt", []), f"{f}:{name}"
    if _is_init(name):
        assert svc["cap_add"] == ["CHOWN", "DAC_OVERRIDE"], name
    else:
        assert svc.get("cap_add") == CAP_ADD.get(name), name
    assert not svc.get("privileged"), name
    assert "TODO(#68)" not in _block(f, name), name


@pytest.mark.parametrize("name", sorted(CAP_ADD | {n: 0 for n in ROOT_BY_DESIGN}))
def test_root_or_capabilities_are_explained_in_compose(name):
    f = next(f for f, n, _ in _all() if n == name)
    block = _block(f, name)
    assert "#68" in block and "root" in block.lower(), name


def test_no_other_gpu_service_runs_as_root():
    for f, name, svc in _all():
        if _is_init(name) or name in ROOT_BY_DESIGN or name in IMAGE_USER:
            continue
        assert "user" in svc and _uid(svc) != 0, f"{f}:{name}"


@pytest.mark.parametrize("name", VLLM)
def test_vllm_runs_as_the_images_vllm_user_with_its_cache_in_that_home(name):
    svc = _services("compose.inference.yml")[name]
    assert svc["user"] == "2000:2000" and svc["working_dir"] == "/home/vllm"
    env = dict(e.split("=", 1) for e in svc["environment"])
    assert env["HF_HOME"] == "/home/vllm/.cache/huggingface"
    assert _mounts(svc)[env["HF_HOME"]] == "/data/models/hf-cache"
    assert not any("/root" in str(v) for v in svc["volumes"] + svc["environment"]), name
    # the model store is only read; nccl.conf too
    assert _writable(svc) == {"/data/models/hf-cache"}, name
    # GPU access and the IPC namespace NCCL uses are unchanged
    assert svc["ipc"] == "host"
    assert svc["deploy"]["resources"]["reservations"]["devices"][0]["driver"] == "nvidia"


def test_invokeai_starts_as_1000_without_the_root_entrypoint():
    svc = _services("compose.studio.yml")["invokeai"]
    assert svc["user"] == "1000:1000"
    assert svc["entrypoint"] == ["invokeai-web"]      # not docker-entrypoint.sh (usermod, gosu)
    assert svc["working_dir"] == "/invokeai"
    env = dict(e.split("=", 1) for e in svc["environment"])
    assert env["HF_HOME"].startswith("/invokeai/") and env["MPLCONFIGDIR"].startswith("/invokeai/")


INIT_BACKED = [("compose.inference.yml", n) for n in VLLM] + [("compose.studio.yml", "invokeai")]


@pytest.mark.parametrize("compose_file,name", INIT_BACKED)
def test_init_hands_exactly_its_services_writable_mounts_to_its_user(compose_file, name):
    svcs = _services(compose_file)
    svc, init = svcs[name], svcs[f"{name}-init-permissions"]
    chowned = _init_chowns(init["entrypoint"][-1])
    init_mounts = _mounts(init)
    assert set(init_mounts) == set(chowned), name
    assert set(init_mounts.values()) == _writable(svc), name
    assert set(chowned.values()) == {_uid(svc)} and _uid(svc) != 0, name
    assert init["restart"] == "no" and init["network_mode"] == "none"
    assert init["container_name"] == f"{name}-init-permissions"
    assert init["image"] == "postgres:16.16-alpine"      # already on the host (#68 non-GPU inits)
    assert "deploy" not in init, "an init must not reserve a GPU"


@pytest.mark.parametrize("compose_file,name", INIT_BACKED)
def test_its_init_is_the_only_dependency_and_shares_its_profiles(compose_file, name):
    """A loadout switch names the service, which enables its profiles: the init
    must carry the same ones, or naming the service would not enable it. A bare
    `up -d` (no profile) must start neither (#123)."""
    svcs = _services(compose_file)
    assert svcs[name]["depends_on"] == {
        f"{name}-init-permissions": {"condition": "service_completed_successfully"}}
    assert svcs[f"{name}-init-permissions"]["profiles"] == svcs[name]["profiles"]
    assert svcs[name]["profiles"]


def test_every_init_belongs_to_a_service():
    for f, name, svc in _all():
        if _is_init(name):
            assert name[: -len("-init-permissions")] in _services(f), name
