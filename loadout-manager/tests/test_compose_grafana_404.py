"""#404: Grafana must not create admin/admin on its LAN port.

Grafana ignores an empty GF_* variable, so the compose entrypoint refuses a first
start without GF_ADMIN_PASSWORD. The script is taken from compose.monitoring.yml and
run with /bin/sh; nothing else is started.
"""
import os
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]


def _grafana():
    doc = yaml.safe_load((REPO / "docker" / "compose.monitoring.yml").read_text(encoding="utf-8"))
    return doc["services"]["grafana"]


def _start(tmp_path, password, initialised):
    svc = _grafana()
    assert svc["entrypoint"] == ["/bin/sh", "-c"]
    [script] = svc["command"]
    assert script.rstrip().endswith("exec /run.sh")          # the image's own entrypoint
    if initialised:
        (tmp_path / "grafana.db").write_text("")
    script = (script.replace("$$", "$")
              .replace("/var/lib/grafana", str(tmp_path))
              .replace("exec /run.sh", "echo STARTED"))
    env = {"PATH": os.environ["PATH"]}
    if password is not None:
        env["GF_SECURITY_ADMIN_PASSWORD"] = password
    return subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True, text=True, timeout=10)


def test_password_still_comes_from_gf_admin_password_without_a_parse_time_requirement():
    # ${VAR:?} would break `compose config`, stop and down for the whole file
    assert "GF_SECURITY_ADMIN_PASSWORD=${GF_ADMIN_PASSWORD}" in _grafana()["environment"]


def test_first_start_without_a_password_is_refused(tmp_path):
    for password in ("", None):
        r = _start(tmp_path, password, initialised=False)
        assert r.returncode == 1 and "STARTED" not in r.stdout, password
        assert "GF_ADMIN_PASSWORD is empty" in r.stderr


def test_first_start_with_a_password_runs_grafana(tmp_path):
    r = _start(tmp_path, "s3cret", initialised=False)
    assert r.returncode == 0 and r.stdout == "STARTED\n" and r.stderr == ""


def test_an_existing_grafana_keeps_running_without_the_variable_and_warns(tmp_path):
    """The password is read only when the database is created: refusing here would take
    down a working Grafana and change nothing about its password."""
    r = _start(tmp_path, "", initialised=True)
    assert r.returncode == 0 and r.stdout == "STARTED\n"
    assert "WARNING" in r.stderr and "reset-admin-password" in r.stderr
