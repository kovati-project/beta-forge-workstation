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


def _mounts(compose, name):
    """{container path: (source, read only)} of a service's volumes."""
    out = {}
    for v in _service(compose, name)["volumes"]:
        source, target, *mode = v.split(":")
        out[target] = (source, mode == ["ro"])
    return out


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
    return sorted({v.split(":")[0] for s in doc["services"].values()
                   for v in s.get("volumes", []) if v.startswith("/data/")})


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
