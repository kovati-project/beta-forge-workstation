"""
/api/backup/* — runs scripts/backup.sh in a helper container and reports the
runs it leaves under BACKUP_ROOT/<YYYYmmdd-HHMMSS>/.

docker is faked (``api.exec``); runs on disk are built by ``_make_run`` the way
backup.sh lays them out. What this can NOT prove: that backup.sh succeeds on
the host, or that the helper's mounts match the host's paths.
"""

import asyncio
import contextlib
import logging
import os
import shutil
import sys
import time
from pathlib import Path

import pytest
import yaml
from loop_probe import LoopProbe

REPO = Path(__file__).resolve().parents[2]


def _make_run(api, run_id, files=("open-webui.tar.gz", "postgres-dump.sql.gz"),
              failed=None, manifest=True, skipped=None):
    run = api.backups / run_id
    run.mkdir()
    for name in files:
        (run / name).write_bytes(b"x" * 1024)
    if manifest:
        text = "# Backup Manifest\nMode: all\n\n## Files\n"
        if skipped:   # backup.sh writes this section before FAILED
            text += "\n## Skipped (not a failure)\n" + "\n".join(f"SKIPPED {s}" for s in skipped) + "\n"
        if failed:
            text += "\n## FAILED\n" + "\n".join(failed) + "\n"
        text += "\n## Restore Instructions\n# ...\n"
        (run / "MANIFEST.txt").write_text(text)
    return run


def _sse(resp):
    return [l[len("data: "):] for l in resp.text.splitlines() if l.startswith("data: ")]


def _helper(api):
    (cmd,) = [c for c in api.exec.calls if c[:2] == ["docker", "run"] and "backup.sh" in c[-2]]
    return cmd


# ── history and config come from disk ───────────────────────────────────────

def test_history_is_empty_when_no_backup_ever_ran(api):
    assert api.client.get("/api/backup/history").json() == {"backups": []}
    assert api.client.get("/api/backup/config").json()["last_backup"] is None


def test_history_lists_runs_on_disk_newest_first(api):
    _make_run(api, "20261001-020000")
    _make_run(api, "20261002-020000", failed=["qdrant"])
    _make_run(api, "20261003-020000", manifest=False)
    (api.backups / "not-a-run").mkdir()          # ignored: not a timestamped run
    (api.backups / "stray.tar.gz").write_bytes(b"x")

    backups = api.client.get("/api/backup/history").json()["backups"]
    assert [b["id"] for b in backups] == ["20261003-020000", "20261002-020000", "20261001-020000"]
    by_id = {b["id"]: b for b in backups}
    assert by_id["20261001-020000"]["status"] == "success"
    assert by_id["20261002-020000"]["status"] == "fail"
    assert by_id["20261002-020000"]["failed"] == ["qdrant"]
    assert by_id["20261003-020000"]["status"] == "incomplete"
    assert by_id["20261001-020000"]["files"] == 2
    assert by_id["20261001-020000"]["date"] == "2026-10-01 02:00"
    assert all(b["restorable"] is False for b in backups)


def test_history_lists_what_a_run_skipped(api):
    _make_run(api, "20261001-020000")
    _make_run(api, "20261002-020000", skipped=["qdrant: volume not found",
                                               "docker-env: /repo/docker/.env not present"])
    _make_run(api, "20261003-020000", skipped=["minio: container minio not running"],
              failed=["open-webui"])

    by_id = {b["id"]: b for b in api.client.get("/api/backup/history").json()["backups"]}
    assert by_id["20261001-020000"]["skipped"] == []
    # Skips are not failures: status stays "success", and `failed` stays empty.
    assert by_id["20261002-020000"]["status"] == "success"
    assert by_id["20261002-020000"]["failed"] == []
    assert by_id["20261002-020000"]["skipped"] == ["qdrant: volume not found",
                                                   "docker-env: /repo/docker/.env not present"]
    # Both sections in one manifest are told apart.
    assert by_id["20261003-020000"]["status"] == "fail"
    assert by_id["20261003-020000"]["failed"] == ["open-webui"]
    assert by_id["20261003-020000"]["skipped"] == ["minio: container minio not running"]

    last = api.client.get("/api/backup/config").json()["last_backup"]
    assert last["status"] == "fail" and last["skipped"] == ["minio: container minio not running"]


def test_history_honours_n(api):
    for day in range(1, 6):
        _make_run(api, f"202610{day:02d}-020000")
    assert len(api.client.get("/api/backup/history", params={"n": 2}).json()["backups"]) == 2


def test_history_n_default_and_maximum(api):
    for day in range(1, 13):
        _make_run(api, f"202610{day:02d}-020000")
    assert len(api.client.get("/api/backup/history").json()["backups"]) == 10
    r = api.client.get("/api/backup/history", params={"n": api.backup.MAX_HISTORY_RUNS})
    assert r.status_code == 200 and len(r.json()["backups"]) == 12


@pytest.mark.parametrize("n, kind", [(1001, "less_than_equal"), (0, "greater_than_equal"),
                                     (-1, "greater_than_equal")])
def test_history_n_out_of_range_is_422(api, n, kind):
    """It had no maximum, and a negative n was an empty list."""
    _out_of_range(api.client.get("/api/backup/history", params={"n": n}), "n", kind)


def _out_of_range(r, param, kind):
    """422 in the API's error shape, naming the query parameter and the bound."""
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith(f"{param}: ")
    [err] = detail["errors"]
    assert err["loc"] == ["query", param] and err["type"] == kind
    assert set(err) == {"loc", "msg", "type"}           # not the submitted value


def test_config_reports_the_real_schedule_and_last_run(api):
    _make_run(api, "20261002-020000")
    cfg = api.client.get("/api/backup/config").json()
    assert cfg["schedule_editable"] is False and "systemd" in cfg["schedule_source"]
    # Nothing can see the host's systemd here: the schedule is unknown, not invented.
    assert cfg["timer"] == "unknown" and cfg["schedule"] is None
    assert cfg["destination"] == str(api.backups)
    assert cfg["last_backup"]["status"] == "success"


# ── the backup folder cannot be listed ──────────────────────────────────────

def _timer_active(api, monkeypatch):
    async def active():
        return {"timer": "active", "timer_enabled": "enabled", "schedule": "*-*-* 06:00:00",
                "schedule_source": "systemd"}
    monkeypatch.setattr(api.backup, "_timer_state", active)


def test_config_without_a_listing_problem_has_no_runs_error(api, monkeypatch):
    _timer_active(api, monkeypatch)
    _make_run(api, "20261002-020000")
    cfg = api.client.get("/api/backup/config").json()
    assert cfg["runs_error"] is None
    assert cfg["timer"] == "active" and cfg["last_backup"]["status"] == "success"
    assert cfg["health"]["data_available"] is True


def test_config_when_the_backup_folder_is_missing(api, monkeypatch, caplog):
    _timer_active(api, monkeypatch)
    shutil.rmtree(api.backups)
    with caplog.at_level(logging.WARNING, logger="api.backup"):
        r = api.client.get("/api/backup/config")
    assert r.status_code == 200
    cfg = r.json()
    assert cfg["runs_error"] == api.backup.RUNS_MISSING
    assert cfg["timer"] == "active" and cfg["schedule"] == "*-*-* 06:00:00"
    assert cfg["last_backup"] is None and cfg["health"]["data_available"] is False
    assert str(api.backups) in caplog.text      # the path goes to the log only


@pytest.mark.parametrize("error", [
    PermissionError(13, "Permission denied"),
    OSError(5, "Input/output error"),
])
def test_config_when_the_backup_folder_cannot_be_listed(api, monkeypatch, caplog, error):
    _timer_active(api, monkeypatch)
    _make_run(api, "20261002-020000")
    iterdir = type(api.backups).iterdir

    def fails(path):
        if path == api.backup.BACKUP_ROOT:
            raise type(error)(error.errno, error.strerror, str(path))
        return iterdir(path)

    monkeypatch.setattr(type(api.backups), "iterdir", fails)
    with caplog.at_level(logging.WARNING, logger="api.backup"):
        r = api.client.get("/api/backup/config")
    assert r.status_code == 200
    cfg = r.json()
    assert cfg["runs_error"] == api.backup.RUNS_UNREADABLE
    assert cfg["timer"] == "active" and cfg["timer_enabled"] == "enabled"
    assert cfg["schedule_editable"] is False and cfg["last_backup"] is None
    assert cfg["health"]["data_available"] is False
    # no host path and no exception text in the message; both are in the log
    assert str(api.backups) not in cfg["runs_error"]
    assert error.strerror not in cfg["runs_error"]
    assert error.strerror in caplog.text and str(api.backups) in caplog.text


def test_history_lists_the_runs_when_the_folder_can_be_listed(api):
    _make_run(api, "20261002-020000")
    r = api.client.get("/api/backup/history")
    assert r.status_code == 200
    assert [b["id"] for b in r.json()["backups"]] == ["20261002-020000"]


def test_history_when_the_backup_folder_is_missing(api, caplog):
    shutil.rmtree(api.backups)
    with caplog.at_level(logging.WARNING, logger="api.backup"):
        r = api.client.get("/api/backup/history")
    # not an empty list, which the UI would show as "No backups yet"
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": api.backup.RUNS_MISSING}}
    assert str(api.backups) in caplog.text      # the path goes to the log only


@pytest.mark.parametrize("error", [
    PermissionError(13, "Permission denied"),
    OSError(5, "Input/output error"),
])
def test_history_when_the_backup_folder_cannot_be_listed(api, monkeypatch, caplog, error):
    _make_run(api, "20261002-020000")
    iterdir = type(api.backups).iterdir

    def fails(path):
        if path == api.backup.BACKUP_ROOT:
            raise type(error)(error.errno, error.strerror, str(path))
        return iterdir(path)

    monkeypatch.setattr(type(api.backups), "iterdir", fails)
    with caplog.at_level(logging.WARNING, logger="api.backup"):
        r = api.client.get("/api/backup/history", params={"n": 10})
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": api.backup.RUNS_UNREADABLE}}
    # the same message as GET /api/backup/config's runs_error, with no path or
    # exception text; both are in the log
    assert api.client.get("/api/backup/config").json()["runs_error"] == api.backup.RUNS_UNREADABLE
    assert str(api.backups) not in r.text and error.strerror not in r.text
    assert error.strerror in caplog.text and str(api.backups) in caplog.text


def test_schedule_cannot_be_changed_from_the_api(api):
    r = api.client.patch("/api/backup/config", params={"schedule": "0 3 * * *"})
    assert r.status_code == 501 and "install-backup-timer.sh" in r.json()["detail"]["message"]


# ── running a backup ────────────────────────────────────────────────────────

def test_run_executes_backup_sh_in_a_helper_with_host_paths(api):
    r = api.client.post("/api/backup/run")
    assert r.status_code == 200
    cmd = _helper(api)
    repo = "/srv/beta-workstation"
    assert cmd[-2:] == [f"{repo}/scripts/backup.sh", "all"]
    assert f"{repo}:{repo}:ro" in cmd                  # repo at its host path
    assert "/data:/data" in cmd                        # data at its host path
    assert "/var/run/docker.sock:/var/run/docker.sock" in cmd
    assert f"BACKUP_ROOT={api.backups.as_posix()}" in cmd
    assert cmd[cmd.index("--name") + 1] == "loadout-backup"
    # the API stopping its CLI must not end the backup in the container
    assert "--sig-proxy=false" in cmd[:cmd.index("--entrypoint")]
    assert _sse(r)[-1] == "✓ Backup complete"


def test_run_streams_script_output_without_colour_codes(api):
    api.exec.on(lambda a: "backup.sh" in " ".join(a),
                lines=["\x1b[0;32m[02:00:01]\x1b[0m Backing up: open-webui..."])
    lines = _sse(api.client.post("/api/backup/run"))
    assert "[02:00:01] Backing up: open-webui..." in lines


def test_run_goes_on_past_an_over_long_line(api):
    """A line over the 64 KiB asyncio reads as one is cut and marked, and the run
    goes on to its end (a real shell in test_long_output_line.py)."""
    api.exec.on(lambda a: "backup.sh" in " ".join(a), lines=[
        "before", "x" * (api.secrets.LINE_BYTES + 1), "after"])
    lines = _sse(api.client.post("/api/backup/run"))
    assert api.secrets.CUT_MARK + "x" * api.secrets.LOG_CHARS in lines
    assert lines.index("before") < lines.index("after")
    assert lines[-1] == "✓ Backup complete"
    job = api.client.get("/api/backup/job").json()["job"]
    assert job["status"] == "success" and job["rc"] == 0


def test_failed_run_is_reported(api):
    api.exec.on(lambda a: "backup.sh" in " ".join(a), rc=1, lines=["=== Backup FAILED ==="])
    lines = _sse(api.client.post("/api/backup/run"))
    assert lines[-1].startswith("✗ Backup failed (exit 1)")


def test_run_without_host_compose_dir_is_503(api, monkeypatch):
    monkeypatch.setattr(api.backup, "HOST_COMPOSE_DIR", "")
    assert api.client.post("/api/backup/run").status_code == 503
    assert api.exec.calls == []


@pytest.mark.anyio
async def test_second_run_while_one_is_running_is_refused(api):
    await api.backup._run_lock.acquire()
    try:
        assert api.client.post("/api/backup/run").status_code == 409
    finally:
        api.backup._run_lock.release()
    assert api.exec.calls == []


def test_lock_is_released_after_a_run(api):
    api.client.post("/api/backup/run")
    assert not api.backup._run_lock.locked()
    assert api.client.post("/api/backup/run").status_code == 200


class _GatedProc:
    """A helper container that prints a line, then waits for ``gate`` before ending."""

    def __init__(self, gate, rc=0):
        self.gate, self._rc, self.returncode = gate, rc, None
        self.stdout = self

        self._chunks = self._iter()

    async def read(self, n):
        return await anext(self._chunks, b"")

    async def _iter(self):
        yield b"Backing up: open-webui...\n"
        await self.gate.wait()
        yield b"=== Backup complete ===\n"

    async def wait(self):
        self.returncode = self._rc
        return self._rc


def test_job_is_null_before_any_run(api):
    assert api.client.get("/api/backup/job").json() == {"job": None}


def test_job_reports_the_finished_run_and_its_log(api):
    api.exec.on(lambda a: "backup.sh" in " ".join(a), rc=1, lines=["=== Backup FAILED ==="])
    api.client.post("/api/backup/run")
    job = api.client.get("/api/backup/job").json()["job"]
    assert job["status"] == "fail" and job["rc"] == 1 and job["finished"]
    assert job["result"].startswith("✗ Backup failed (exit 1)")
    assert "=== Backup FAILED ===" in job["log"]
    assert api.client.get("/api/backup/job", params={"n": 1}).json()["job"]["log"] == [job["result"]]
    # 0 (what the UI sends to poll the status) and the maximum are accepted
    assert api.client.get("/api/backup/job", params={"n": 0}).json()["job"]["log"] == []
    r = api.client.get("/api/backup/job", params={"n": 5000})
    assert r.status_code == 200 and r.json()["job"]["log"] == job["log"]


@pytest.mark.parametrize("n, kind", [(5001, "less_than_equal"), (-1, "greater_than_equal")])
def test_job_n_out_of_range_is_422(api, n, kind):
    _out_of_range(api.client.get("/api/backup/job", params={"n": n}), "n", kind)


def test_helper_name_in_use_says_an_earlier_run_is_still_going(api):
    api.exec.on(lambda a: "backup.sh" in " ".join(a), rc=125, lines=[
        'docker: Error response from daemon: Conflict. The container name "/loadout-backup" '
        'is already in use by container "abc".'])
    api.exec.on(lambda a: a[:2] == ["docker", "rm"], rc=1, lines=[
        "Error response from daemon: cannot remove container: container is running"])
    last = _sse(api.client.post("/api/backup/run"))[-1]
    assert last.startswith("✗ A backup started earlier is still running")
    assert "docker logs -f loadout-backup" in last


def test_a_helper_that_never_started_is_removed_and_not_called_running(api):
    api.exec.on(lambda a: "backup.sh" in " ".join(a), rc=125, lines=[
        'docker: Error response from daemon: Conflict. The container name "/loadout-backup" '
        'is already in use by container "abc".'])
    last = _sse(api.client.post("/api/backup/run"))[-1]
    assert "has been removed: run the backup again" in last and "still running" not in last
    # never -f: that would end a backup that runs
    assert [c for c in api.exec.calls if c[:2] == ["docker", "rm"]] == [["docker", "rm", "loadout-backup"]]


class _SlowProc:
    """`docker run` whose output waits for ``gate``, with ``before`` printed at once."""

    def __init__(self, gate, before=b""):
        self.gate, self.unread, self.stdout, self.returncode = gate, [before] if before else [], self, None

    async def read(self, _n=-1):
        if self.unread:
            return self.unread.pop()
        await self.gate.wait()
        return b""

    async def wait(self):
        self.returncode = 0
        return 0


async def _start_slow(api, monkeypatch, before=b""):
    gate, stopped = asyncio.Event(), []

    async def fake_exec(*argv, **kwargs):
        return _SlowProc(gate, before)

    async def stop(proc):
        stopped.append(proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(api.backup.secrets_api, "stop_process", stop)
    monkeypatch.setattr(api.backup, "FIRST_LINE_TIMEOUT_SECONDS", 0.05)
    await api.backup.run_backup_now()
    return gate, stopped


@pytest.mark.anyio
async def test_a_run_that_docker_never_starts_ends_and_frees_the_next(api, monkeypatch):
    gate, stopped = await _start_slow(api, monkeypatch)
    await asyncio.wait_for(api.backup._job_task, 10)
    job = (await api.backup.get_backup_job())["job"]
    assert job["status"] == "fail" and job["result"].startswith("✗ No sign of life from the backup within")
    assert "may still start by itself" in job["result"]
    assert len(stopped) == 1 and not api.backup._run_lock.locked()
    await api.backup.run_backup_now()           # not refused
    await asyncio.wait_for(api.backup._job_task, 10)


@pytest.mark.anyio
async def test_a_run_that_has_started_may_stay_silent(api, monkeypatch):
    gate, stopped = await _start_slow(api, monkeypatch, b"=== AI Workstation Backup ===\n")
    await asyncio.sleep(0.3)
    assert (await api.backup.get_backup_job())["job"]["status"] == "running" and api.backup._run_lock.locked()
    gate.set()
    await asyncio.wait_for(api.backup._job_task, 10)
    assert (await api.backup.get_backup_job())["job"]["status"] == "success" and stopped == []


def test_job_stream_replays_the_last_run(api):
    assert api.client.get("/api/backup/job/stream").status_code == 404
    api.exec.on(lambda a: "backup.sh" in " ".join(a), rc=0, lines=["=== Backup complete ==="])
    first = _sse(api.client.post("/api/backup/run"))
    again = _sse(api.client.get("/api/backup/job/stream"))
    assert again == first and again[-1] == "✓ Backup complete"


@pytest.mark.anyio
async def test_a_client_that_disconnects_does_not_stop_or_orphan_the_run(api, monkeypatch):
    """#283: the stream's client going away used to release the lock while the
    helper container kept running; the next run then failed on its name."""
    import asyncio
    gate = asyncio.Event()

    async def fake_exec(*argv, **kwargs):
        return _GatedProc(gate)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    resp = await api.backup.run_backup_now()
    body = resp.body_iterator
    first = await body.__anext__()
    assert "helper container" in first
    await body.aclose()                       # the browser tab was closed
    for _ in range(100):                      # until the run has read its first line
        if len(api.backup._job.lines) > 1:
            break
        await asyncio.sleep(0)

    # The run goes on: still locked, a second run is refused, its state is readable.
    assert api.backup._run_lock.locked()
    with pytest.raises(Exception) as refused:
        await api.backup.run_backup_now()
    assert getattr(refused.value, "status_code", None) == 409
    job = (await api.backup.get_backup_job())["job"]
    assert job["status"] == "running" and job["result"] is None
    assert "Backing up: open-webui..." in job["log"]

    gate.set()
    await api.backup._job_task
    job = (await api.backup.get_backup_job())["job"]
    assert job["status"] == "success" and job["result"] == "✓ Backup complete"
    assert "=== Backup complete ===" in job["log"]
    assert not api.backup._run_lock.locked()


@pytest.mark.anyio
async def test_a_second_client_can_follow_a_running_job(api, monkeypatch):
    import asyncio
    gate = asyncio.Event()

    async def fake_exec(*argv, **kwargs):
        return _GatedProc(gate)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    await api.backup.run_backup_now()
    await asyncio.sleep(0)
    follower = api.backup._job.follow()
    seen = [await follower.__anext__(), await follower.__anext__()]
    assert seen[-1] == "data: Backing up: open-webui...\n\n"
    gate.set()
    seen += [e async for e in follower]
    assert seen[-1] == "data: ✓ Backup complete\n\n"
    await api.backup._job_task


# ── restore and delete ──────────────────────────────────────────────────────

def test_restore_is_not_offered(api):
    _make_run(api, "20261001-020000")
    r = api.client.post("/api/backup/restore/20261001-020000")
    assert r.status_code == 501 and "MANIFEST.txt" in r.json()["detail"]["message"]
    assert api.exec.calls == []


def test_delete_removes_the_run_via_a_root_helper(api):
    _make_run(api, "20261001-020000")
    assert api.client.delete("/api/backup/20261001-020000").status_code == 200
    (cmd,) = api.exec.calls
    root = api.backups.as_posix()
    assert cmd[-3:] == ["rm", "-rf", f"{root}/20261001-020000"]


@pytest.mark.parametrize("bad", ["..", "20261001", "20261001-020000;rm", "x"])
def test_delete_rejects_anything_but_a_run_id(api, bad):
    assert api.client.delete(f"/api/backup/{bad}").status_code in (400, 404, 405)
    assert api.exec.calls == []


def test_delete_rejects_a_run_id_with_a_trailing_newline(api):
    _make_run(api, "20261001-020000")
    bad = api.client.delete("/api/backup/x")
    r = api.client.delete("/api/backup/20261001-020000%0A")
    assert r.status_code == bad.status_code == 400, r.text
    assert r.json() == bad.json()
    assert api.exec.calls == []


@pytest.mark.skipif(sys.platform == "win32", reason="no newlines in Windows file names")
def test_a_directory_named_with_a_trailing_newline_is_not_a_run(api):
    from api import backup as backup_mod
    _make_run(api, "20261001-020000")
    _make_run(api, "20261002-020000\n")
    assert [d.name for d in backup_mod._run_dirs()] == ["20261001-020000"]


def test_delete_unknown_run_is_404(api):
    assert api.client.delete("/api/backup/20261001-020000").status_code == 404
    assert api.exec.calls == []


def test_failed_delete_is_reported(api, caplog):
    _make_run(api, "20261001-020000")
    api.exec.on(lambda a: "rm" in a, rc=1, lines=["rm: can't remove: Read-only file system"])
    with caplog.at_level(logging.ERROR, logger="api.backup"):
        r = api.client.delete("/api/backup/20261001-020000")
    # the helper's output names host paths: logged, not returned (#364)
    assert r.status_code == 500 and "failed" in r.json()["detail"]["message"]
    assert "Read-only" not in r.json()["detail"]["message"] and "Read-only" in caplog.text


# ── a run that may still be written is not deleted ──────────────────────────
# The nightly backup is started by the host's timer, not by this API.

HOUR = 3600
HALF_WRITTEN = "# Backup Manifest\nMode: all\n\n## Files\n"


def _age(run, seconds):
    at = time.time() - seconds
    for path in [*run.iterdir(), run]:
        os.utime(path, (at, at))


@contextlib.contextmanager
def _locked_as_by_backup_sh(run):
    import fcntl
    fd = os.open(run, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _refused(api, run):
    """DELETE answers 409 and starts nothing; the message the UI shows."""
    r = api.client.delete(f"/api/backup/{run.name}")
    assert r.status_code == 409, r.text
    assert api.exec.calls == []
    return r.json()["detail"]["message"]


@pytest.mark.parametrize("manifest", [None, "", HALF_WRITTEN], ids=["none", "empty", "half"])
def test_delete_refuses_a_run_that_may_still_be_written(api, manifest):
    run = _make_run(api, "20261001-020000", manifest=False)
    if manifest is not None:
        (run / "MANIFEST.txt").write_text(manifest)
    _age(run, 5 * HOUR)
    message = _refused(api, run)
    assert "may still be running" in message and "no complete MANIFEST.txt" in message
    assert "written to in the last 6 hours" in message
    assert "can be deleted in 1 h 0 min" in message


def test_delete_allows_an_abandoned_run(api):
    run = _make_run(api, "20261001-020000", manifest=False)
    _age(run, api.backup.RUN_TIMEOUT_SECONDS + 60)
    assert api.client.delete(f"/api/backup/{run.name}").status_code == 200


def test_delete_goes_by_an_archive_that_is_still_growing(api):
    """One large archive changes nothing in the directory for hours."""
    run = _make_run(api, "20261001-020000", manifest=False)
    _age(run, 8 * HOUR)
    os.utime(run / "open-webui.tar.gz")
    assert "may still be running" in _refused(api, run)


def test_delete_goes_by_a_file_that_was_just_renamed_or_removed(api):
    """That changes the time of the directory only, not of any file in it."""
    run = _make_run(api, "20261001-020000", manifest=False)
    _age(run, 8 * HOUR)
    os.utime(run)
    assert "may still be running" in _refused(api, run)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_delete_is_not_fooled_by_a_file_that_vanishes_while_it_looks(api):
    """backup.sh renames docker-env.tmp and removes failed archives as it goes."""
    run = _make_run(api, "20261001-020000", manifest=False)
    _age(run, 8 * HOUR)
    os.utime(run / "open-webui.tar.gz")
    (run / "docker-env.tmp").symlink_to(api.tmp / "gone")   # listed, but stat finds nothing
    os.utime(run, (time.time() - 8 * HOUR,) * 2)
    assert "may still be running" in _refused(api, run)


@pytest.mark.skipif(sys.platform == "win32", reason="no flock on Windows")
@pytest.mark.parametrize("manifest, age", [(True, 0), (False, 8 * HOUR)],
                         ids=["syncing-to-minio", "quiet-for-hours"])
def test_delete_refuses_a_run_backup_sh_holds_a_lock_on(api, manifest, age):
    """A complete manifest is written before the MinIO sync, which writes nothing here."""
    run = _make_run(api, "20261001-020000", manifest=manifest)
    _age(run, age)
    with _locked_as_by_backup_sh(run):
        assert "backup.sh has not finished with it" in _refused(api, run)
    assert api.client.delete(f"/api/backup/{run.name}").status_code == 200


def test_delete_refuses_a_recent_run_whose_manifest_cannot_be_read(api):
    run = _make_run(api, "20261001-020000", manifest=False)
    (run / "MANIFEST.txt").mkdir()              # reading it raises OSError
    assert "cannot be read" in _refused(api, run)
    _age(run, api.backup.RUN_TIMEOUT_SECONDS + 60)
    assert api.client.delete(f"/api/backup/{run.name}").status_code == 200


def test_delete_goes_by_the_directory_when_a_run_cannot_be_listed(api, monkeypatch):
    run = _make_run(api, "20261001-020000", manifest=False)
    iterdir = type(run).iterdir

    def denied(path):
        if path == run:
            raise PermissionError(13, "Permission denied", str(path))
        return iterdir(path)

    monkeypatch.setattr(type(run), "iterdir", denied)
    assert "may still be running" in _refused(api, run)
    os.utime(run, (time.time() - api.backup.RUN_TIMEOUT_SECONDS - 60,) * 2)
    assert api.client.delete(f"/api/backup/{run.name}").status_code == 200


def test_delete_of_a_run_that_goes_away_while_it_is_checked_is_404(api, monkeypatch):
    run = _make_run(api, "20261001-020000")
    read_manifest = api.backup._read_manifest

    def pruned(path):
        shutil.rmtree(path)
        return read_manifest(path)

    monkeypatch.setattr(api.backup, "_read_manifest", pruned)
    assert api.client.delete(f"/api/backup/{run.name}").status_code == 404
    assert api.exec.calls == []


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_delete_refuses_a_link_in_place_of_a_run(api):
    """rm would remove the link and report a deleted backup whose files are all still there."""
    target = _make_run(api, "20261001-020000")
    link = api.backups / "20261002-020000"
    link.symlink_to(target, target_is_directory=True)
    assert "is a link" in _refused(api, link)
    assert link.is_symlink() and (target / "MANIFEST.txt").exists()


# ── a slow backup disk does not stall the API ───────────────────────────────

@pytest.mark.anyio
@pytest.mark.parametrize("method, path", [
    ("GET", "/api/backup/config"),
    ("GET", "/api/backup/history"),
    ("DELETE", "/api/backup/20261001-020000"),
])
async def test_backup_files_are_read_off_the_event_loop(api, async_client, monkeypatch,
                                                        method, path):
    _make_run(api, "20261001-020000")
    units = api.tmp / "units"                   # the timer's unit file is read too
    units.mkdir()
    (units / api.backup.TIMER_UNIT).write_text("[Timer]\nOnCalendar=*-*-* 03:30:00\n")
    monkeypatch.setattr(api.backup, "SYSTEMD_UNIT_DIR", units)
    probe = LoopProbe(asyncio.get_running_loop())
    for name in ("is_dir", "iterdir", "read_text"):
        def probed(self, *a, _real=getattr(type(units), name), _name=name, **kw):
            if {api.backups, units} & {self, *self.parents}:
                probe.block(f"{_name} {self.name}")
            return _real(self, *a, **kw)
        monkeypatch.setattr(type(units), name, probed)

    r = await async_client.request(method, path)
    assert r.status_code == 200, r.text
    probe.assert_loop_stayed_free()


# ── deployment ──────────────────────────────────────────────────────────────

def test_deployed_container_can_read_the_backup_root():
    svc = yaml.safe_load((REPO / "docker" / "compose.loadout.yml").read_text(encoding="utf-8"))
    vols = svc["services"]["loadout-manager"]["volumes"]
    mounts = {(v["source"], v["target"]) if isinstance(v, dict) else tuple(v.split(":")[:2])
              for v in vols}
    assert ("/data/backups", "/data/backups") in mounts


def test_delete_when_the_backup_folder_cannot_be_read(api, monkeypatch, caplog):
    run = _make_run(api, "20261001-020000")
    is_dir = type(api.backups).is_dir

    def fails(path):
        if path == run:
            raise PermissionError(13, "Permission denied", str(path))
        return is_dir(path)

    monkeypatch.setattr(type(api.backups), "is_dir", fails)
    with caplog.at_level(logging.WARNING, logger="api.backup"):
        r = api.client.delete("/api/backup/20261001-020000")
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": api.backup.DELETE_UNREADABLE}}
    assert str(run) in caplog.text and api.exec.calls == []


def test_delete_when_the_backup_folder_is_missing(api):
    shutil.rmtree(api.backups)
    r = api.client.delete("/api/backup/20261001-020000")
    assert r.status_code == 503     # not "not found": nothing can be told
    assert r.json() == {"detail": {"message": api.backup.DELETE_MISSING}}


# ── found unnoticed by mutation-pass-5 ───────────────────────────────────────

class _TimesOutLater(_SlowProc):
    """`docker run` that has printed its first line, then fails with a
    TimeoutError of its own: not the silence before the first line."""

    async def wait(self):
        raise TimeoutError()


@pytest.mark.anyio
async def test_a_timeout_after_the_first_line_is_not_called_no_sign_of_life(api, monkeypatch):
    gate, stopped = asyncio.Event(), []
    gate.set()

    async def fake_exec(*argv, **kwargs):
        return _TimesOutLater(gate, b"=== AI Workstation Backup ===\n")

    async def stop(proc):
        stopped.append(proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(api.backup.secrets_api, "stop_process", stop)
    await api.backup.run_backup_now()
    await asyncio.wait_for(api.backup._job_task, 10)
    job = (await api.backup.get_backup_job())["job"]
    assert job["status"] != "success" and "No sign of life" not in (job["result"] or "")
    assert len(stopped) == 1 and not api.backup._run_lock.locked()


@pytest.mark.parametrize("error", [PermissionError(13, "Permission denied"), OSError(5, "I/O error")])
def test_delete_when_the_backup_folder_cannot_be_read(api, monkeypatch, error):
    def unreadable(backup_id):
        raise error
    monkeypatch.setattr(api.backup, "_why_not_delete", unreadable)
    r = api.client.delete("/api/backup/20261001-020000")
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": api.backup.DELETE_UNREADABLE}}
