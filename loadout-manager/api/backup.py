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

A run is not deleted while it may still be written (_still_running), whoever
started it. The backup disk can be large and slow, so it is only read in worker
threads, never on the event loop.
"""

import asyncio
import logging
import math
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from .jobs import MAX_DESCRIBE_LINES, Job, launch
from . import secrets as secrets_api  # _run: subprocesses that never raise
from .activity import log_event
from .errors import unavailable

try:
    import fcntl
except ImportError:     # Windows, where the tests also run
    fcntl = None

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
# TimeoutStartSec of scripts/install-backup-timer.sh. A run with no complete manifest,
# whose lock nobody holds, that has written nothing for this long has died; a younger
# one may still be running.
RUN_TIMEOUT_SECONDS = 6 * 3600
# How long a started run may stay silent before its first line. A backup may take
# hours, but backup.sh prints its heading after a few quick checks, and `docker run`
# prints something too when it has to pull the image or fails: silence means that
# Docker hangs, or the backup disk.
FIRST_LINE_TIMEOUT_SECONDS = 120
# A run cannot end in the future: one whose end time is later than now was written while
# the clock was ahead (a wrong RTC at boot before NTP stepped it back, a hand-set date),
# or on a file system whose times come from another machine's clock. Taken as the newest
# run it would count as a fresh success until real time caught up, and keep the backup
# from reading as overdue (BackupOverdue) all that while. So it does not count; it is
# listed, flagged. Five minutes is room for ordinary skew (NTP slewing, an NFS server's
# clock a little off) so a real run is not flagged for that; counting a run up to five
# minutes ahead delays the overdue verdict by at most that, nothing next to its 26 hours.
FUTURE_TOLERANCE_SECONDS = 5 * 60
FUTURE_NOTE = ("This run is dated in the future (the clock was ahead when it was written), "
               "so it is not counted as the last backup or for the overdue check.")

_run_lock = asyncio.Lock()


def _human(n: int) -> str:
    """Bytes in binary units: each step divides by 1024, so KiB, MiB, GiB, TiB."""
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TiB"


def _read_manifest(run: Path) -> Tuple[str, List[str], str]:
    """A run's status ("success", "fail" or "incomplete"), what it says failed, and
    the text of its MANIFEST.txt."""
    manifest = run / "MANIFEST.txt"
    if not manifest.exists():
        return "incomplete", [], ""     # still running, or the script died before the end
    failed: List[str] = []
    text = manifest.read_text(errors="replace")
    if "## FAILED" in text:
        failed = [l.strip() for l in text.split("## FAILED", 1)[1].split("##", 1)[0]
                  .splitlines() if l.strip()]
    # write_manifest ends with the restore steps: without them the manifest is
    # half written (now, or for good on a full disk) and "## FAILED" may be missing.
    # backup.sh also words their heading differently while it still owes the
    # datasets archive or a MinIO copy, so a run killed then is not read as a success.
    status = ("fail" if failed else
              "success" if "## Restore Instructions" in text else "incomplete")
    return status, failed, text


def _describe(run: Path) -> Dict:
    """One backup run as the UI shows it, read from what is on disk."""
    files = [f for f in run.iterdir() if f.is_file()]
    status, failed, text = _read_manifest(run)
    skipped: List[str] = []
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


def _future_dated(at: float, now: float) -> bool:
    """Whether a run that ended at ``at`` is dated in the future (FUTURE_TOLERANCE_SECONDS)."""
    return at > now + FUTURE_TOLERANCE_SECONDS


def _runs(now: Optional[float] = None) -> List[Dict]:
    """Every run, the one that ran last first: by _ended_at, as health() judges, not by
    name (which mixes the host's local time and UTC). A run dated in the future is
    listed with ``future_dated`` and ``future_note``; health() does not count it."""
    now = time.time() if now is None else now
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
        future = _future_dated(at, now)
        run["future_dated"] = future
        run["future_note"] = FUTURE_NOTE if future else None
        runs.append((at, run))
    return [run for _, run in sorted(runs, key=lambda r: r[0], reverse=True)]


def _ended_at(run: Path, status: str) -> float:
    """When a run ended (or last wrote something), from file times: the run's name is
    local time on the host but UTC for a run started from the API."""
    if status != "incomplete":
        return (run / "MANIFEST.txt").stat().st_mtime
    return _last_write(run)


def _last_write(run: Path) -> float:
    """When anything in the run directory was last written: a file in it (an archive
    that is growing) or the directory itself (an entry added, renamed or removed)."""
    latest = 0.0
    for path in run.iterdir():
        try:
            latest = max(latest, path.stat().st_mtime)
        except FileNotFoundError:
            pass    # renamed or removed meanwhile: the directory's time says so
    return max(latest, run.stat().st_mtime)     # read last, for that reason


def _locked(run: Path) -> bool:
    """Whether a backup.sh is at work on the run: it holds a flock on the run
    directory until it exits, also through the MinIO sync, which writes nothing
    here. False too when that cannot be asked."""
    if fcntl is None:
        return False
    try:
        fd = os.open(run, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)     # closing releases it
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)
    return False


def _still_running(run: Path, status: str, last_write: float, now: float) -> bool:
    """Whether a run without a complete manifest is still being made: backup.sh holds
    its lock, or (no lock to go by) it was written to within RUN_TIMEOUT_SECONDS."""
    return (status not in ("success", "fail")
            and (_locked(run) or now - last_write < RUN_TIMEOUT_SECONDS))


_future_logged: frozenset = frozenset()   # the runs dated in the future, as last logged


def _log_future_dated(names: List[str]) -> None:
    """Log the runs dated in the future when that set changes: health() runs on every
    read of /metrics, and one line per scrape would bury the rest of the log."""
    global _future_logged
    if frozenset(names) == _future_logged:
        return
    _future_logged = frozenset(names)
    if names:
        logger.warning("Backup runs dated in the future, not counted: %s", ", ".join(names))
    else:
        logger.info("No backup run is dated in the future any more")


def health(now: Optional[float] = None) -> Dict:
    """Whether the backups are all right: the last finished run and the last successful
    one. GET /api/backup/config, GET /metrics (the alerts) and, through /metrics,
    scripts/healthcheck.sh all go by this.

    A run still in progress does not count, so the previous result stands until it ends.
    With no finished run to read, ``data_available`` is False: that is not a pass.
    A run that cannot be read is left out and counted in ``unreadable_runs``; one dated
    in the future (FUTURE_TOLERANCE_SECONDS) is left out and counted in ``future_dated_runs``.
    """
    now = time.time() if now is None else now
    ended = []      # (time it ended, status)
    unreadable, error = 0, None
    future = []     # names of the runs dated in the future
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
        if _future_dated(at, now):
            future.append(run.name)
            continue    # before _still_running, which would take it for a run in progress
        if _still_running(run, status, at, now):
            continue
        ended.append((at, status))
    if unreadable:
        logger.warning("Cannot read the backup runs under %s: %d skipped", BACKUP_ROOT,
                       unreadable, exc_info=error)
    _log_future_dated(future)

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
        "future_dated_runs": len(future),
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
        m = _ON_CALENDAR.search(await asyncio.to_thread(unit.read_text))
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


# GET /api/backup/config's `runs_error`, and the message of GET /api/backup/history's
# 503: why no runs are listed, in words that name no path and quote no exception (the
# cause goes to the log).
RUNS_MISSING = ("The backup folder does not exist, so no backups can be listed. "
                "The details are in the loadout-manager log.")
RUNS_UNREADABLE = ("The backup folder cannot be read, so no backups can be listed. "
                   "The details are in the loadout-manager log.")
# The same two for DELETE /api/backup/{id}'s 503.
DELETE_MISSING = ("The backup folder does not exist, so the backup cannot be deleted. "
                  "The details are in the loadout-manager log.")
DELETE_UNREADABLE = ("The backup folder cannot be read, so the backup was not deleted. "
                     "The details are in the loadout-manager log.")


def _runs_or_error() -> Tuple[List[Dict], Optional[str]]:
    """The runs, or none and why when the backup folder cannot be listed."""
    try:
        if not BACKUP_ROOT.is_dir():
            logger.warning("The backup folder %s does not exist or is not a folder", BACKUP_ROOT)
            return [], RUNS_MISSING
        return _runs(), None
    except OSError:
        logger.warning("Cannot list the backup folder %s", BACKUP_ROOT, exc_info=True)
        return [], RUNS_UNREADABLE


@router.get("/backup/config")
async def get_backup_config() -> Dict:
    runs, runs_error = await asyncio.to_thread(_runs_or_error)
    # The newest run that is not dated in the future, as health() judges.
    last = next((r for r in runs if not r["future_dated"]), None)
    return {
        **await _timer_state(),
        "schedule_editable": False,
        "destination": str(BACKUP_ROOT),
        "last_backup": ({"date": last["date"], "size": last["size"], "status": last["status"],
                         "failed": last["failed"], "skipped": last["skipped"]}
                        if last else None),
        "health": await asyncio.to_thread(health),
        "runs_error": runs_error,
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
    """The last ``n`` runs, newest first; ``n`` is 1..MAX_HISTORY_RUNS, else 422.
    503 ``{"detail": {"message": RUNS_MISSING or RUNS_UNREADABLE}}`` when the backup
    folder is missing or cannot be listed: an empty list would read as "no backups yet"."""
    runs, runs_error = await asyncio.to_thread(_runs_or_error)
    if runs_error:
        raise unavailable(runs_error)
    return {"backups": runs[:n]}


_job: Optional[Job] = None           # the last backup started from the API
_job_task: Optional["asyncio.Task"] = None


async def _remove_unstarted_helper() -> bool:
    """Remove a helper that Docker created but never started (it hung in between).
    Without -f, `docker rm` refuses a running container, so a backup is never ended."""
    rc, out = await secrets_api._run(["docker", "rm", HELPER_NAME], timeout=30)
    if rc != 0:
        logger.info("Backup: the helper container was not removed (exit %s): %s",
                    rc, secrets_api.log_tail(out))
    return rc == 0


async def _execute(job: Job, repo: str) -> None:
    """Run backup.sh in the helper container (jobs.launch ends the job on errors)."""
    job.add("Running scripts/backup.sh in a helper container...")
    # env_gate=False: applies no stack, and matters while something is broken
    proc = await secrets_api.start_process(
        *_helper_command(repo), env_gate=False,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    name_in_use = False
    silence = asyncio.timeout(FIRST_LINE_TIMEOUT_SECONDS)
    try:
        async with silence:
            # output_lines: a line over 64 KiB is cut, not the end of the job
            async for line in secrets_api.output_lines(proc.stdout):
                silence.reschedule(None)        # it runs: from here on it may take its time
                text = ANSI.sub("", line.decode(errors="replace")).rstrip()
                if text:
                    name_in_use = name_in_use or (HELPER_NAME in text and "already in use" in text)
                    # the script's tools can name credentials in their errors (#480)
                    job.add(secrets_api.redact_log(text))
            rc = await proc.wait()
    except TimeoutError:
        await secrets_api.stop_process(proc)
        if not silence.expired():
            raise
        logger.error("Backup: no output from `docker run` within %s s; Docker or the backup disk may hang",
                     FIRST_LINE_TIMEOUT_SECONDS)
        # What Docker was asked for cannot be taken back while it does not answer.
        job.finish("fail", f"✗ No sign of life from the backup within {FIRST_LINE_TIMEOUT_SECONDS} "
                           "seconds. Check on the host whether Docker answers (docker ps) and the "
                           "backup disk is there. This backup may still start by itself, or be "
                           "running already: look at the list of backups before you run another")
        return
    except BaseException:
        # The CLI and what it started here; the backup itself runs in the helper
        # container and goes on (see _helper_command).
        await secrets_api.stop_process(proc)
        raise
    job.rc = rc
    if rc == 0:
        job.finish("success", "✓ Backup complete")
    elif name_in_use and await _remove_unstarted_helper():
        job.finish("fail", f"✗ The {HELPER_NAME} container of an earlier attempt, which was not "
                           "running, was in the way. It has been removed: run the backup again")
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


def _why_not_delete(backup_id: str) -> Optional[str]:
    """Why the run is not to be removed now (and when it can be), or None; 404 if
    there is no such run. Reads the disk: call it in a worker thread."""
    run = BACKUP_ROOT / backup_id
    missing = HTTPException(status_code=404, detail=f"Backup {backup_id} not found")
    if not run.is_dir():
        if not BACKUP_ROOT.is_dir():    # not "not found": nothing can be told
            logger.warning("The backup folder %s does not exist or is not a folder", BACKUP_ROOT)
            raise unavailable(DELETE_MISSING)
        raise missing
    if run.is_symlink():
        # rm would remove the link alone, and the checks below would be of its target
        return "is a link, not a directory, so it was not deleted. Check it on the host."
    if _locked(run):    # a complete manifest too: backup.sh uploads and prunes after it
        return ("is still running: backup.sh has not finished with it. "
                "It can be deleted once that run has ended.")
    try:
        try:
            status = _read_manifest(run)[0]
        except OSError:
            logger.warning("Cannot read the backup run %s", run, exc_info=True)
            status = "unreadable"       # not known to have finished
        try:
            last_write = _last_write(run)
        except OSError:
            last_write = run.stat().st_mtime    # cannot be listed
    except FileNotFoundError:
        raise missing from None         # removed meanwhile
    now = time.time()
    if not _still_running(run, status, last_write, now):
        return None
    why = "cannot be read" if status == "unreadable" else "has no complete MANIFEST.txt"
    hours, minutes = divmod(max(math.ceil((last_write + RUN_TIMEOUT_SECONDS - now) / 60), 1), 60)
    return (f"may still be running: it {why} and was written to in the last "
            f"{RUN_TIMEOUT_SECONDS // 3600} hours. If nothing more is written to it, it can "
            f"be deleted in {f'{hours} h ' if hours else ''}{minutes} min.")


@router.delete("/backup/{backup_id}")
async def delete_backup(backup_id: str) -> Dict:
    if not RUN_ID.fullmatch(backup_id):
        raise HTTPException(status_code=400, detail="Invalid backup id")
    # Right before the rm: the nightly run is started by the host's timer, so
    # _run_lock says nothing about it.
    try:
        why_not = await asyncio.to_thread(_why_not_delete, backup_id)
    except OSError:
        logger.warning("Cannot read the backup folder %s", BACKUP_ROOT, exc_info=True)
        raise unavailable(DELETE_UNREADABLE)
    if _run_lock.locked():
        raise HTTPException(status_code=409, detail="A backup is running")
    if why_not:
        raise HTTPException(status_code=409, detail=f"Backup {backup_id} {why_not}")
    # Run files are root-owned mode 600 and BACKUP_ROOT is read-only here, so
    # the delete runs as root in a throwaway container.
    root = BACKUP_ROOT.as_posix()
    try:
        proc = await secrets_api.start_process(
            "docker", "run", "--rm", "-v", f"{root}:{root}", "alpine",
            "rm", "-rf", f"{root}/{backup_id}", env_gate=False,     # applies no stack
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except OSError:
        log_event("backup", "delete of a backup failed: docker could not be started")
        raise
    try:
        out, _ = await proc.communicate()
    except BaseException:
        await secrets_api.stop_process(proc)
        raise
    if proc.returncode != 0:
        # The helper's output names host paths (#364): log it, do not return it.
        logger.error("Deleting backup %s failed (exit %s): %s", backup_id, proc.returncode,
                     secrets_api.log_tail((out or b"").decode(errors="replace")))
        if proc.returncode in (125, 126, 127):
            # docker run itself failed (or could not start the helper's
            # command): rm did not run, so nothing was deleted.
            log_event("backup", f"delete of a backup failed (exit {proc.returncode})")
        else:
            # rm -rf goes on past an error, so part of the run may be gone.
            log_event("backup", f"delete of a backup failed (exit {proc.returncode}); "
                                "part of it may be gone")
        raise HTTPException(status_code=500, detail=f"Deleting backup {backup_id} failed; "
                                                    "see the loadout-manager log")
    log_event("backup", "deleted a backup")
    return {"status": "deleted", "backup_id": backup_id}
