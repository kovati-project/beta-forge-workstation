"""A backup killed while it archives the datasets is not reported as a success.

backup.sh writes its manifest before that archive (hours, up to the unit's timeout), so
a power loss or SIGKILL then leaves that manifest behind for good. Unlike
test_backup_api's hand-built runs, these are written by the real scripts/backup.sh and
read by the real api/backup.py. docker is a stub script on PATH: this does not prove
anything about the real daemon.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_backup_api import REPO

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="runs scripts/backup.sh")

# Only the datasets need a container here: every other source is absent from the
# temporary DATA_ROOT. The script's `sh datasets.tar.gz.partial` names the file.
STUB_DOCKER = """#!/usr/bin/env bash
case "$1" in
  info) echo ok ;;
  volume) [ "$2" = ls ] ;;
  ps) ;;
  run)
    for arg in "$@"; do
      case "$arg" in
        *:/backup) dir=${arg%:/backup} ;;
        datasets.tar.gz.partial)
          if [ -n "${STUB_HANG:-}" ]; then
            printf half > "$dir/$arg"
            : > "$STUB_HANG"
            exec sleep 60    # killed with the script's process group
          fi
          echo data | gzip > "$dir/$arg" ;;
      esac
    done ;;
  *) exit 1 ;;
esac
"""


def _start_backup(api, **env):
    """scripts/backup.sh, mode all with datasets on, from a throwaway repo layout (so
    that no real docker/.env is read), in a process group of its own."""
    repo = api.tmp / "repo"
    shutil.copytree(REPO / "scripts" / "lib", repo / "scripts" / "lib")
    shutil.copy(REPO / "scripts" / "backup.sh", repo / "scripts" / "backup.sh")
    (repo / "configs").mkdir()
    (repo / "configs" / "a.yml").write_text("x: 1\n")
    (api.data / "datasets").mkdir()
    stubs = api.tmp / "stubs"
    stubs.mkdir()
    (stubs / "docker").write_text(STUB_DOCKER)
    (stubs / "docker").chmod(0o755)
    with open(api.tmp / "backup.log", "wb") as log:
        return subprocess.Popen(
            ["bash", str(repo / "scripts" / "backup.sh"), "all"],
            env={"PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
                 "DOCKER_HOST": f"unix://{api.tmp}/no-daemon.sock",
                 "DATA_ROOT": str(api.data), "BACKUP_ROOT": str(api.backups),
                 "BACKUP_MIN_FREE_GB": "0", "BACKUP_INCLUDE_DATASETS": "true",
                 "DISABLED_SERVICES": "", **env},
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


WAIT_SECONDS = 60    # far above what a run takes here: only a hang gets this far


def _wait_for(done, what):
    """Wait until ``done()`` is true; fail the test instead of hanging."""
    deadline = time.monotonic() + WAIT_SECONDS
    while not done():
        assert time.monotonic() < deadline, f"still waiting for {what} after {WAIT_SECONDS} s"
        time.sleep(0.05)


def _kill(proc):
    """End the script and the stubs it started, if it is still running."""
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=WAIT_SECONDS)


def _exit_code(proc):
    try:
        return proc.wait(timeout=WAIT_SECONDS)
    finally:
        _kill(proc)    # a run that timed out is not left behind


def _newest(api):
    return api.client.get("/api/backup/history").json()["backups"][0]


def test_a_finished_run_with_datasets_is_a_success(api):
    assert _exit_code(_start_backup(api)) == 0, (api.tmp / "backup.log").read_text()
    run = _newest(api)
    assert run["status"] == "success"
    assert (Path(run["path"]) / "datasets.tar.gz").is_file()
    assert api.backup.health()["last_run_status"] == "success"


def _after_the_timeout(api):
    return api.backup.health(now=time.time() + api.backup.RUN_TIMEOUT_SECONDS + 60)


def test_a_run_killed_during_the_datasets_is_never_a_success(api):
    hanging = api.tmp / "hanging"
    proc = _start_backup(api, STUB_HANG=str(hanging))
    try:
        _wait_for(lambda: hanging.exists() or proc.poll() is not None, "the datasets step")
        assert hanging.exists(), (api.tmp / "backup.log").read_text()
        # While backup.sh holds the run's lock it is no result, however old it looks
        running = _newest(api)
        assert running["status"] == "incomplete"
        assert _after_the_timeout(api)["data_available"] is False
        assert api.client.delete(f"/api/backup/{running['id']}").status_code == 409
    finally:
        _kill(proc)

    run = _newest(api)
    path = Path(run["path"])
    # until the killed stub processes are gone
    _wait_for(lambda: not api.backup._locked(path), "the run's lock to be released")
    manifest = (path / "MANIFEST.txt").read_text()
    assert "project-configs.tar.gz" in manifest            # the core backup is listed
    assert "docker volume create <volume-name>" in manifest     # with its restore steps
    assert run["status"] == "incomplete"
    # Just written to, so maybe still running: neither a result nor a success
    now = api.backup.health()
    assert (now["data_available"], now["last_success_age_seconds"]) == (False, None)
    # Once nothing has been written for the unit's timeout, it counts as failed
    later = _after_the_timeout(api)
    assert (later["last_run_status"], later["failed"]) == ("incomplete", True)
    assert later["last_success_age_seconds"] is None
