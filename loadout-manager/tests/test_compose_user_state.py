"""State users create in the studio and training apps lives outside the containers.

A loadout switch and POST /stop run `down` over compose.studio.yml and compose.training.yml,
which removes the containers: a path that is not mounted is lost. Static checks on the
compose files, plus the storage scripts run with a stub `sudo`; nothing is started.
"""
import posixpath
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"
SCRIPTS = REPO / "scripts"


def _service(compose, name):
    doc = yaml.safe_load((DOCKER / compose).read_text(encoding="utf-8"))
    return doc["services"][name]


def _volume(v):
    """(source, container path, read only) of a volume in either compose syntax."""
    if isinstance(v, dict):
        return v["source"], v["target"], bool(v.get("read_only"))
    source, target, *mode = v.split(":")
    return source, target, mode == ["ro"]


def _mounts(compose, name):
    """{container path: (source, read only)} of a service's volumes."""
    return {target: (source, read_only)
            for source, target, read_only in map(_volume, _service(compose, name)["volumes"])}


def _within(path, parent):
    return path == parent or path.startswith(parent.rstrip("/") + "/")


@pytest.mark.parametrize("service,target,source", [
    ("comfyui", "/opt/ComfyUI/user", "/data/comfyui/user"),       # workflows, settings
    ("comfyui", "/opt/ComfyUI/input", "/data/comfyui/input"),     # uploaded images
    ("invokeai", "/invokeai", "/data/invokeai"),                  # invokeai.yaml
])
def test_user_state_is_on_the_host_and_writable(service, target, source):
    assert _mounts("compose.studio.yml", service).get(target) == (source, False)


def test_invokeai_root_mount_keeps_the_mounts_inside_it():
    """The root mount is added around them: existing models, outputs and the database
    volume must still be what InvokeAI sees."""
    assert _service("compose.studio.yml", "invokeai")["environment"].count(
        "INVOKEAI_ROOT=/invokeai") == 1
    mounts = _mounts("compose.studio.yml", "invokeai")
    assert mounts["/invokeai/models"][0] == "/data/models/invokeai"
    assert mounts["/invokeai/outputs"][0] == "/data/outputs/invokeai"
    assert mounts["/invokeai/databases"][0] == "invokeai-db"


@pytest.mark.parametrize("target", ["/opt", "/opt/ComfyUI", "/opt/ComfyUI/models"])
def test_comfyui_application_directories_are_not_hidden_by_a_mount(target):
    """The image ships ComfyUI there; a bind mount would hide it."""
    assert target not in _mounts("compose.studio.yml", "comfyui")


@pytest.mark.parametrize("variable", ["JUPYTERLAB_SETTINGS_DIR", "JUPYTERLAB_WORKSPACES_DIR"])
def test_jupyterlab_settings_are_kept_in_a_mounted_directory(variable):
    env = dict(e.split("=", 1) for e in _service("compose.training.yml", "jupyterlab")["environment"])
    path = posixpath.normpath(env[variable])
    mounts = _mounts("compose.training.yml", "jupyterlab")
    holding = [t for t in mounts if _within(path, t)]
    assert holding, f"{variable}={path} is inside the container only"
    source, read_only = mounts[max(holding, key=len)]
    assert _within(source, "/data") and not read_only


# ── the host directories ────────────────────────────────────────────────────

def _studio_host_dirs():
    doc = yaml.safe_load((DOCKER / "compose.studio.yml").read_text(encoding="utf-8"))
    sources = {_volume(v)[0] for s in doc["services"].values() for v in s.get("volumes", [])}
    return sorted(s for s in sources if s.startswith("/data/"))


def _sudo_calls(tmp_path, script):
    """The commands a storage script hands to sudo. PATH holds only the stubs, so the
    real sudo cannot be reached and nothing under /data is touched."""
    stubs = tmp_path / "bin"
    stubs.mkdir()
    log = tmp_path / "sudo.log"
    (stubs / "dirname").symlink_to(shutil.which("dirname"))
    for name, body in (("sudo", f'echo "$*" >> "{log}"'), ("id", "echo 4242"), ("ls", ":")):
        stub = stubs / name
        stub.write_text(f"#!{shutil.which('bash')}\n{body}\n")
        stub.chmod(0o755)
    r = subprocess.run([shutil.which("bash"), str(SCRIPTS / script)], env={"PATH": str(stubs)},
                       capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout, r.stderr)
    return [line.split() for line in log.read_text().splitlines()]


@pytest.mark.parametrize("script", ["setup-storage-phase04.sh", "setup-storage-phase07.sh"])
def test_storage_setup_creates_and_owns_every_studio_host_directory(tmp_path, script):
    """A directory docker creates itself is owned by root, and an app that runs as a user
    cannot save into it."""
    calls = _sudo_calls(tmp_path, script)
    made = {a for c in calls if c[:2] == ["mkdir", "-p"] for a in c[2:]}
    owned = [a for c in calls if c[:3] == ["chown", "-R", "4242:4242"] for a in c[3:]]
    for directory in _studio_host_dirs():
        assert directory in made, f"{script} does not create {directory}"
        assert any(_within(directory, o) for o in owned), f"{script} leaves {directory} to root"
    # invokeai.yaml may hold API tokens
    assert ["chmod", "750", "/data/invokeai"] in calls


# ── a skipped setup is an error, not a silent root-owned directory ──────────

@pytest.mark.parametrize("target", ["/opt/ComfyUI/user", "/opt/ComfyUI/input"])
def test_docker_must_not_create_a_missing_comfyui_state_directory(target):
    volume = next(v for v in _service("compose.studio.yml", "comfyui")["volumes"]
                  if _volume(v)[1] == target)
    assert volume["type"] == "bind" and volume["bind"] == {"create_host_path": False}


def _fail_studio_up(lm, stderr):
    def rule(c):
        if c.verb == "up" and "compose.studio.yml" in c.compose_files:
            return subprocess.CompletedProcess(c.cmd, 1, "", stderr)
    lm.docker.rules.append(rule)


def test_activation_names_the_setup_command_for_a_missing_directory(lm):
    """What dockerd says for such a mount; only the fixed hint reaches last_error. The
    loadout that was running comes back. Every built-in loadout with services is
    incompatible with image-studio (/activate answers 409: stop it first), so the
    outgoing one is a custom loadout that uses no GPU."""
    assert lm.client.post("/loadouts", json={
        "name": "labelling", "description": "Label Studio only",
        "services": ["label-studio"]}).status_code == 201
    assert lm.activate("labelling").status_code == 200
    assert lm.state["active_profile"] == "labelling"
    running = list(lm.state["running_services"])
    before = len(lm.docker.starts)
    _fail_studio_up(lm, 'Error response from daemon: invalid mount config for type "bind": '
                        "bind source path does not exist: /data/comfyui/user")
    assert lm.activate("image-studio").status_code == 200

    refused, restored = lm.docker.starts[before], lm.docker.starts[-1]
    assert refused.compose_files == ["compose.studio.yml"]
    assert restored.compose_files == ["compose.training.yml"]
    assert restored.cmd[restored.cmd.index("-d") + 1:] == running == ["label-studio"]
    assert lm.state["active_profile"] == "labelling"
    assert lm.state["running_services"] == running
    error = lm.state["last_error"]
    assert "bash scripts/setup-storage-phase04.sh" in error
    assert "Rolled back to 'labelling'" in error
    assert "invalid mount config" not in error


@pytest.mark.parametrize("stderr", [
    "port already allocated",
    "bind source path does not exist: /srv/elsewhere",
    "permission denied: /data/comfyui/user",
])
def test_other_start_failures_get_no_setup_hint(lm, stderr):
    _fail_studio_up(lm, stderr)
    assert lm.activate("image-studio").status_code == 200
    error = lm.state["last_error"]
    assert "compose.studio.yml: exit 1" in error and "setup-storage" not in error


NEW_DIRS = ("comfyui/user", "comfyui/input", "invokeai")


def test_start_all_reports_a_missing_state_directory():
    text = (SCRIPTS / "start-all.sh").read_text(encoding="utf-8")
    checked = re.search(r"^for d in (.*?); do$", text, re.M | re.S).group(1).replace("\\\n", " ")
    assert set(NEW_DIRS) <= set(checked.split())


def test_phase04_runs_storage_setup_on_a_host_without_the_state_directories():
    """An already deployed host has checkpoints/ and outputs/, so those alone would not
    make it run the setup again."""
    text = (SCRIPTS / "deploy-phase04.sh").read_text(encoding="utf-8")
    checked = re.search(r"^for dir in (.*?); do$", text, re.M | re.S).group(1).replace("\\\n", " ")
    assert {f"/data/{d}" for d in NEW_DIRS} <= set(checked.split())
