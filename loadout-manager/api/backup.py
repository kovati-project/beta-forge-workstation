"""Backup API: runs scripts/backup.sh and reports the runs it left on disk.

backup.sh backs up the named volumes, bind-mounted service data, Postgres dumps
and configs (not model weights) into BACKUP_ROOT/<YYYYmmdd-HHMMSS>/ and writes
a MANIFEST.txt listing what failed. It bind-mounts host paths into
`docker run alpine`, so it must see the host's paths: the API runs it in a
short-lived helper container from this image with /data and the repo mounted
at their host paths, not inside this container.

Restore is deliberately not offered here. Restoring volumes and databases means
stopping their consumers and has never been tested end to end; each run's
MANIFEST.txt carries the manual restore steps.
"""

import asyncio
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from .jobs import MAX_DESCRIBE_LINES, Job, launch
from . import secrets as secrets_api  # _run: subprocesses that never raise

logger = logging.getLogger(__name__)

router = APIRouter()

# Same path inside this container (read-only mount) and on the host.
BACKUP_ROOT = Path(os.getenv("BACKUP_ROOT", "/data/backups"))
DATA_ROOT = os.getenv("DATA_ROOT", "/data")
# Host path of the repo checkout: the parent of docker/ (HOST_COMPOSE_DIR).
HOST_COMPOSE_DIR = os.getenv("HOST_COMPOSE_DIR", "")
HELPER_IMAGE = os.getenv("BACKUP_HELPER_IMAGE", "loadout-manager:latest")
HELPER_NAME = "loadout-backup"

RUN_ID = re.compile(r"^\d{8}-\d{6}$")
# "## Skipped (not a failure)" in MANIFEST.txt: one "SKIPPED <name>: <reason>" per line.
_SKIPPED_SECTION = re.compile(r"^## Skipped[^\n]*\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
ANSI = re.compile(r"\x1b\[[0-9;]*m")
# scripts/install-backup-timer.sh installs this systemd unit pair on the host.
TIMER_UNIT = "ai-workstation-backup.timer"
# Where the host's units would be visible from this container (not mounted by
# default, so the file check usually finds nothing).
SYSTEMD_UNIT_DIR = Path(os.getenv("SYSTEMD_UNIT_DIR", "/etc/systemd/system"))
INSTALLED_BY = "installed by scripts/install-backup-timer.sh"

# The backup is nightly: it is overdue when no run has succeeded for this long (a day,
# plus room for the timer's random delay and a longer run). configs/prometheus/alerts.yml
# (BackupOverdue) and scripts/healthcheck.sh use the same number.
OVERDUE_AFTER_SECONDS = 26 * 3600
# TimeoutStartSec of scripts/install-backup-timer.sh. A run with no complete manifest
# that has written nothing for this long has died; a younger one is still running.
RUN_TIMEOUT_SECONDS = 6 * 3600

_run_lock = asyncio.Lock()


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _describe(run: Path) -> Dict:
    """One backup run as the UI shows it, read from what is on disk."""
    files = [f for f in run.iterdir() if f.is_file()]
    manifest = run / "MANIFEST.txt"
    failed: List[str] = []
    skipped: List[str] = []
    if not manifest.exists():
        status = "incomplete"  # still running, or the script died before the end
    else:
        text = manifest.read_text(errors="replace")
        if "## FAILED" in text:
            failed = [l.strip() for l in text.split("## FAILED", 1)[1].split("##", 1)[0]
                      .splitlines() if l.strip()]
        # write_manifest ends with the restore steps: without them the manifest is
        # half written (now, or for good on a full disk) and "## FAILED" may be missing.
        # backup.sh also words their heading differently while it still owes the
        # datasets archive, so a run killed then is not read as a success.
        status = ("fail" if failed else
                  "success" if "## Restore Instructions" in text else "incomplete")
        # Sources backup.sh left out on purpose (not present, container down, ...).
        # Not a failure, so `status` stays "success"; this is what lets a caller
        # tell "everything was backed up" from "backed up, minus these".
        m = _SKIPPED_SECTION.search(text)
        if m:
            skipped = [re.sub(r"^SKIPPED\s+", "", l.strip()) for l in m.group(1).splitlines()
                       if l.strip()]
    size = sum(f.stat().st_size for f in files)
    return {
        "id": run.name,
        "date": datetime.strptime(run.name, "%Y%m%d-%H%M%S").strftime("%Y-%m-%d %H:%M"),
        "size": _human(size),
        "size_bytes": size,
        "files": len([f for f in files if f.name != "MANIFEST.txt"]),
        "status": status,
        "failed": failed,
        "skipped": skipped,
        "path": str(run),
        "restorable": False,
    }


def _run_dirs() -> List[Path]:
    """The run directories, newest name first."""
    if not BACKUP_ROOT.is_dir():
        return []
    runs = [d for d in BACKUP_ROOT.iterdir() if RUN_ID.fullmatch(d.name) and _may_be_dir(d)]
    return sorted(runs, key=lambda d: d.name, reverse=True)


def _may_be_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return True     # cannot tell: whoever reads it reports it as unreadable


def _unreadable(run: Path) -> Dict:
    """A run that is there but cannot be read, so it is listed and not left out."""
    return {
        "id": run.name,
        "date": datetime.strptime(run.name, "%Y%m%d-%H%M%S").strftime("%Y-%m-%d %H:%M"),
        "size": "unknown",
        "size_bytes": None,
        "files": None,
        "status": "unreadable",
        "failed": [],
        "skipped": [],
        "path": str(run),
        "restorable": False,
    }


def _runs() -> List[Dict]:
    """Every run, the one that ran last first: by _ended_at, as health() judges, not by
    name (which mixes the host's local time and UTC)."""
    runs = []       # (time it ended, run)
    for path in _run_dirs():
        try:
            try:
                run = _describe(path)
                at = _ended_at(path, run["status"])
            except FileNotFoundError:
                raise
            except OSError:
                logger.warning("Cannot read the backup run %s", path, exc_info=True)
                run = _unreadable(path)
                try:
                    at = path.stat().st_mtime
                except OSError:
                    at = 0.0
        except (FileNotFoundError, ValueError):
            continue    # deleted while being read, or a name that is no date
        runs.append((at, run))
    return [run for _, run in sorted(runs, key=lambda r: r[0], reverse=True)]


def _ended_at(run: Path, status: str) -> float:
    """When a run ended (or last wrote something), from file times: the run's name is
    local time on the host but UTC for a run started from the API."""
    if status != "incomplete":
        return (run / "MANIFEST.txt").stat().st_mtime
    return max(p.stat().st_mtime for p in [run, *run.iterdir()])


def health(now: Optional[float] = None) -> Dict:
    """Whether the backups are all right: the last finished run and the last successful
    one. GET /api/backup/config, GET /metrics (the alerts) and, through /metrics,
    scripts/healthcheck.sh all go by this.

    A run still in progress does not count, so the previous result stands until it ends.
    With no finished run to read, ``data_available`` is False: that is not a pass.
    A run that cannot be read is left out and counted in ``unreadable_runs``.
    """
    now = time.time() if now is None else now
    ended = []      # (time it ended, status)
    unreadable, error = 0, None
    try:
        dirs = _run_dirs()
    except OSError:
        logger.warning("Cannot read the backup runs under %s", BACKUP_ROOT, exc_info=True)
        dirs = []
    for run in dirs:
        try:
            status = _describe(run)["status"]
            at = _ended_at(run, status)
        except (FileNotFoundError, ValueError):
            continue    # deleted while being read, or a name that is no date
        except OSError as e:
            unreadable, error = unreadable + 1, e
            continue    # the other runs still count
        if status == "incomplete" and now - at < RUN_TIMEOUT_SECONDS:
            continue    # still running
        ended.append((at, status))
    if unreadable:
        logger.warning("Cannot read the backup runs under %s: %d skipped", BACKUP_ROOT,
                       unreadable, exc_info=error)

    def age(at: float) -> int:
        return max(int(now - at), 0)

    last = max(ended, key=lambda r: r[0], default=None)
    successes = [at for at, status in ended if status == "success"]
    success_age = age(max(successes)) if successes else None
    return {
        "data_available": last is not None,
        "last_run_status": last[1] if last else None,
        "last_run_age_seconds": age(last[0]) if last else None,
        "last_success_age_seconds": success_age,
        "failed": last is not None and last[1] != "success",
        "overdue": last is not None
                   and (success_age is None or success_age > OVERDUE_AFTER_SECONDS),
        "overdue_after_seconds": OVERDUE_AFTER_SECONDS,
        "unreadable_runs": unreadable,
    }


def _host_repo() -> Optional[str]:
    return str(Path(HOST_COMPOSE_DIR).parent.as_posix()) if HOST_COMPOSE_DIR else None


def _helper_command(repo: str) -> List[str]:
    return [
        # --sig-proxy=false: stopping the CLI (the API shutting down) must not
        # reach the container. backup.sh would end there and mark the run FAILED.
        "docker", "run", "--rm", "--sig-proxy=false", "--name", HELPER_NAME,
        "-v", "/var/run/docker.sock:/var/run/docker.sock",
        "-v", f"{DATA_ROOT}:{DATA_ROOT}",
        "-v", f"{repo}:{repo}:ro",
        "-e", f"DATA_ROOT={DATA_ROOT}",
        "-e", f"BACKUP_ROOT={BACKUP_ROOT.as_posix()}",
        "--entrypoint", "bash",
        HELPER_IMAGE, f"{repo}/scripts/backup.sh", "all",
    ]


_ON_CALENDAR = re.compile(r"OnCalendar=([^;}\n]+)")


async def _timer_state() -> Dict:
    """The backup timer as the host's systemd reports it, if that is visible from
    here; otherwise "unknown". Nothing is assumed about a timer nobody checked.

    1. `systemctl show` (works only where systemctl can reach the host's systemd).
    2. The unit file, if the host's unit directory is mounted: gives the schedule,
       but not whether the timer is enabled or running.
    """
    rc, out = await secrets_api._run(
        ["systemctl", "show", TIMER_UNIT, "--no-pager",
         "--property=LoadState,ActiveState,UnitFileState,TimersCalendar"])
    props = dict(l.split("=", 1) for l in out.splitlines() if "=" in l) if rc == 0 else {}
    if "LoadState" in props:
        if props["LoadState"] == "not-found":
            return {"timer": "not_installed", "schedule": None,
                    "schedule_source": f"systemd: {TIMER_UNIT} is not installed "
                                       f"(run scripts/install-backup-timer.sh)"}
        m = _ON_CALENDAR.search(props.get("TimersCalendar", ""))
        return {"timer": props.get("ActiveState") or "unknown",
                "timer_enabled": props.get("UnitFileState") or None,
                "schedule": m.group(1).strip() if m else None,
                "schedule_source": f"systemd {TIMER_UNIT} ({INSTALLED_BY}), read with systemctl"}

    unit = SYSTEMD_UNIT_DIR / TIMER_UNIT
    try:
        m = _ON_CALENDAR.search(unit.read_text())
    except OSError:
        m = None
    if m:
        return {"timer": "installed", "schedule": m.group(1).strip(),
                "schedule_source": f"systemd {TIMER_UNIT} ({INSTALLED_BY}), read from {unit}; "
                                   "whether it is enabled and running is not known from here"}
    return {"timer": "unknown", "schedule": None,
            "schedule_source": f"unknown: the host's systemd is not visible from this container. "
                               f"The systemd timer {TIMER_UNIT} is {INSTALLED_BY}; check it on the "
                               f"host with: systemctl list-timers {TIMER_UNIT}"}


@router.get("/backup/config")
async def get_backup_config() -> Dict:
    runs = _runs()
    last = runs[0] if runs else None
    return {
        **await _timer_state(),
        "schedule_editable": False,
        "destination": str(BACKUP_ROOT),
        "last_backup": ({"date": last["date"], "size": last["size"], "status": last["status"],
                         "failed": last["failed"], "skipped": last["skipped"]}
                        if last else None),
        "health": health(),
    }


@router.patch("/backup/config")
async def update_backup_config() -> Dict:
    raise HTTPException(
        status_code=501,
        detail="The backup schedule is the systemd timer ai-workstation-backup.timer on the "
               "host. Change it there by re-running scripts/install-backup-timer.sh with "
               "BACKUP_ONCALENDAR set (it rewrites the unit; do not edit the unit by hand).")


# Most runs one GET /api/backup/history lists (years of daily runs).
MAX_HISTORY_RUNS = 1000


@router.get("/backup/history")
async def get_backup_history(n: Annotated[int, Query(ge=1, le=MAX_HISTORY_RUNS)] = 10) -> Dict:
    """The last ``n`` runs, newest first; ``n`` is 1..MAX_HISTORY_RUNS, else 422."""
    return {"backups": _runs()[:n]}


_job: Optional[Job] = None           # the last backup started from the API
_job_task: Optional["asyncio.Task"] = None


async def _execute(job: Job, repo: str) -> None:
    """Run backup.sh in the helper container (jobs.launch ends the job on errors)."""
    job.add("Running scripts/backup.sh in a helper container...")
    # env_gate=False: applies no stack, and matters while something is broken
    proc = await secrets_api.start_process(
        *_helper_command(repo), env_gate=False,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    name_in_use = False
    try:
        async for line in proc.stdout:
            text = ANSI.sub("", line.decode(errors="replace")).rstrip()
            if text:
                name_in_use = name_in_use or (HELPER_NAME in text and "already in use" in text)
                # the script's tools can name credentials in their errors (#480)
                job.add(secrets_api.redact_log(text))
        rc = await proc.wait()
    except BaseException:
        # The CLI and what it started here; the backup itself runs in the helper
        # container and goes on (see _helper_command).
        await secrets_api.stop_process(proc)
        raise
    job.rc = rc
    if rc == 0:
        job.finish("success", "✓ Backup complete")
    elif name_in_use:
        # A helper left over from before an API restart: that run is still going.
        job.finish("fail", f"✗ A backup started earlier is still running in the "
                           f"{HELPER_NAME} container; wait for it to end "
                           f"(docker logs -f {HELPER_NAME}) and run again")
    else:
        job.finish("fail", f"✗ Backup failed (exit {rc}); see the run's MANIFEST.txt")


@router.post("/backup/run")
async def run_backup_now():
    """Start scripts/backup.sh and stream its output (SSE). The stream's last line
    is "✓ Backup complete" or "✗ ...". The run is a job of its own (api/jobs.py),
    not part of the request: if the client goes away the backup carries on, holds
    the lock until it ends, and GET /api/backup/job[/stream] shows it."""
    global _job, _job_task
    repo = _host_repo()
    if repo is None:
        raise HTTPException(status_code=503, detail="HOST_COMPOSE_DIR is not set; cannot "
                                                    "locate scripts/backup.sh on the host")
    if _run_lock.locked():
        raise HTTPException(status_code=409, detail="A backup is already running")
    # Not locked and nothing awaited since the check: acquire() returns at once.
    await _run_lock.acquire()
    job = _job = Job()
    try:
        _job_task = launch(job, lambda j: _execute(j, repo), on_exit=_run_lock.release)
    except BaseException:
        _run_lock.release()
        raise
    return StreamingResponse(job.follow(), media_type="text/event-stream")


@router.get("/backup/job")
async def get_backup_job(n: Annotated[int, Query(ge=0, le=MAX_DESCRIBE_LINES)] = 200) -> Dict:
    """The last backup started from the API (since it started): status, result and
    the last ``n`` log lines (0..MAX_DESCRIBE_LINES, else 422; 0: none).
    ``{"job": null}`` when none has run."""
    return {"job": _job.describe(n) if _job else None}


@router.get("/backup/job/stream")
async def follow_backup_job():
    """The last backup's output (SSE) from its first line, live while it runs: how
    a page opened during a run, or reloaded, attaches to it. 404 if none has run."""
    if _job is None:
        raise HTTPException(status_code=404, detail="No backup has been started from the API")
    return StreamingResponse(_job.follow(), media_type="text/event-stream")


@router.post("/backup/restore/{backup_id}")
async def restore_backup(backup_id: str):
    raise HTTPException(
        status_code=501,
        detail="Restore is not available from the API. Follow the restore steps in the run's "
               "MANIFEST.txt (in the backup root on the host), stopping the affected services first.")


@router.delete("/backup/{backup_id}")
async def delete_backup(backup_id: str) -> Dict:
    if not RUN_ID.fullmatch(backup_id):
        raise HTTPException(status_code=400, detail="Invalid backup id")
    if not (BACKUP_ROOT / backup_id).is_dir():
        raise HTTPException(status_code=404, detail=f"Backup {backup_id} not found")
    if _run_lock.locked():
        raise HTTPException(status_code=409, detail="A backup is running")
    # Run files are root-owned mode 600 and BACKUP_ROOT is read-only here, so
    # the delete runs as root in a throwaway container.
    root = BACKUP_ROOT.as_posix()
    proc = await secrets_api.start_process(
        "docker", "run", "--rm", "-v", f"{root}:{root}", "alpine",
        "rm", "-rf", f"{root}/{backup_id}", env_gate=False,     # applies no stack
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await proc.communicate()
    except BaseException:
        await secrets_api.stop_process(proc)
        raise
    if proc.returncode != 0:
        # The helper's output names host paths (#364): log it, do not return it.
        logger.error("Deleting backup %s failed (exit %s): %s", backup_id, proc.returncode,
                     secrets_api.log_tail((out or b"").decode(errors="replace")))
        raise HTTPException(status_code=500, detail=f"Deleting backup {backup_id} failed; "
                                                    "see the loadout-manager log")
    return {"status": "deleted", "backup_id": backup_id}
