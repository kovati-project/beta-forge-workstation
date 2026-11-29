"""compose.training.yml must not fall back to a well-known JupyterLab token, and a
missing token must only ever affect JupyterLab.

`${JUPYTER_TOKEN:-changeme}` exposed a notebook server (code execution over the host's
/data) behind a guessable token. A required-variable form (`${JUPYTER_TOKEN:?...}`) would
fix that but makes compose fail for the WHOLE file, and every loadout stop or switch runs
`down` over it, so the token check lives in the jupyterlab service's own command instead:
the interpolation is non-fatal and the container refuses to start without a real token.
init-secrets.sh must still generate the token on a fresh install.
"""

import re
import stat
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE_TEXT = (REPO / "docker" / "compose.training.yml").read_text(encoding="utf-8")


def _jupyterlab():
    return yaml.safe_load(COMPOSE_TEXT)["services"]["jupyterlab"]


def test_interpolation_is_non_fatal_and_has_no_default_token():
    env = [e for e in _jupyterlab()["environment"] if e.startswith("JUPYTER_TOKEN=")]
    assert env == ["JUPYTER_TOKEN=${JUPYTER_TOKEN:-}"]
    assert "changeme" not in env[0]
    # no required-variable form anywhere in the file: it would break the whole stack
    assert ":?" not in "\n".join(l for l in COMPOSE_TEXT.splitlines() if not l.strip().startswith("#"))


def _guard_script():
    cmd = _jupyterlab()["command"]
    assert cmd[:2] == ["bash", "-c"] and len(cmd) == 3
    return cmd[2].replace("$$", "$")        # compose turns $$ into $


def _run_guard(tmp_path, token):
    """Run the service command in bash with a stub start script on PATH."""
    stub = tmp_path / "start-notebook.py"
    stub.write_text('#!/bin/sh\necho "started with token=$JUPYTER_TOKEN"\n')
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin"}
    if token is not None:
        env["JUPYTER_TOKEN"] = token
    return subprocess.run(["bash", "-c", _guard_script()], env=env, capture_output=True, text=True)


def test_service_refuses_to_start_without_a_token(tmp_path):
    for token in (None, "", "changeme"):
        r = _run_guard(tmp_path, token)
        assert r.returncode == 1, (token, r.stdout, r.stderr)
        assert "started" not in r.stdout
        assert "init-secrets.sh --ensure-jupyter-token" in r.stderr


def test_service_starts_the_image_script_with_a_real_token(tmp_path):
    r = _run_guard(tmp_path, "s3cret-token")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "started with token=s3cret-token"


def test_service_falls_back_to_the_older_start_script_name(tmp_path):
    stub = tmp_path / "start-notebook.sh"
    stub.write_text('#!/bin/sh\necho "old script"\n')
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    r = subprocess.run(["bash", "-c", _guard_script()], capture_output=True, text=True,
                       env={"PATH": f"{tmp_path}:/usr/bin:/bin", "JUPYTER_TOKEN": "x"})
    assert r.returncode == 0 and r.stdout.strip() == "old script"


def test_the_entrypoint_and_gpu_and_profile_settings_are_untouched():
    svc = _jupyterlab()
    assert "entrypoint" not in svc                 # the image's tini entrypoint stays
    assert svc["profiles"] == ["notebook"]
    assert any(e == "NOTEBOOK_ARGS=--ServerApp.base_url=/jupyter" for e in svc["environment"])


def test_init_secrets_generates_the_token_and_has_an_ensure_mode():
    src = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    assert re.search(r"^JUPYTER_TOKEN=\$\(gen32\)$", src, re.M)
    assert "--ensure-jupyter-token" in src
    # a regenerated docker/.env must not drop the token it just wrote
    assert " JUPYTER_TOKEN " in re.search(r'^GENERATED_KEYS="(.*)"$', src, re.M).group(1)
