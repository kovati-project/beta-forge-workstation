"""Activity logging API endpoints.

The feed is kept in memory (``activity_log``, newest first) and appended to a
JSON-lines file under the data dir, so it survives a restart (#361):

* ``ACTIVITY_LOG_PATH`` (default ``/data/loadout-manager/activity.jsonl``) holds
  the newest events, one JSON object per line, oldest first.
* When it grows past ``ACTIVITY_LOG_MAX_BYTES`` it is renamed to ``<path>.1``
  (replacing the previous one) and a new file is started, so the disk use is at
  most about twice that. Only one rotated file is kept.
* At startup the last ``ACTIVITY_LOG_MAX_ENTRIES`` events of ``<path>.1`` and
  ``<path>`` are loaded. A line that does not parse (a write cut off by a crash)
  is skipped, and the next event starts on a new line.

Writes are serialised by a thread lock (handlers run on the event loop and in
worker threads) and, where the OS has it, an exclusive ``flock`` on
``<path>.lock``, so a second process writing the same file (a second worker,
a one-off script) cannot interleave lines or rotate under a writer. Each event
is one ``write`` of one line on a file opened for appending.

A failed write is logged and otherwise ignored: the event is still in memory,
and recording activity must never fail the action being recorded.
"""

import json
import logging
import math
import os
import re
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List

from fastapi import APIRouter

try:  # POSIX only; on Windows (dev machines) the thread lock is all there is.
    import fcntl
except ImportError:  # pragma: no cover - depends on the OS
    fcntl = None

logger = logging.getLogger(__name__)

router = APIRouter()


def _int_env(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.getenv(name, default)))
    except ValueError:
        logger.warning("%s is not a whole number; using %s", name, default)
        return default


ACTIVITY_LOG_PATH = Path(os.getenv(
    "ACTIVITY_LOG_PATH", "/data/loadout-manager/activity.jsonl"))
MAX_ENTRIES = _int_env("ACTIVITY_LOG_MAX_ENTRIES", 500, 10)
MAX_BYTES = _int_env("ACTIVITY_LOG_MAX_BYTES", 512 * 1024, 4096)
# One event's detail is cut to this many characters, so one huge message (an
# exception text, a long alert description) cannot fill the file on its own.
MAX_DETAIL_CHARS = 2000

# Newest first. GET /activity serves from here; the file is only read at startup.
activity_log = deque(maxlen=MAX_ENTRIES)

_lock = threading.Lock()


def _rotated(path: Path) -> Path:
    return path.with_name(path.name + ".1")


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """Exclusive lock shared with other processes writing ``path`` (POSIX)."""
    if fcntl is None:
        yield
        return
    fd = os.open(str(path.with_name(path.name + ".lock")), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _append(path: Path, event: Dict) -> None:
    line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with _file_lock(path):
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            size = 0
        if size and size + len(line) > MAX_BYTES:
            os.replace(path, _rotated(path))
        fd = os.open(str(path), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            if os.fstat(fd).st_size:
                os.lseek(fd, -1, os.SEEK_END)
                if os.read(fd, 1) != b"\n":        # a write was cut short
                    line = b"\n" + line
            os.write(fd, line)
        finally:
            os.close(fd)


# Events recorded before #409 carry alert text or a backend URL, which the open
# feed must not repeat; the file outlives the upgrade. (type, pattern, kept)
_BEFORE_409 = (
    ("alert", re.compile(r"(.+? firing \([^()]*\)): .*", re.S), r"\1"),
    ("loadout", re.compile(r"(assistant config '.*' set to [^ ]+) .*", re.S), r"\1"),
    ("loadout", re.compile(r"(assistant config '.*' activated \([^ )]+) .*\)", re.S), r"\1)"),
)


def _trimmed(event_type: str, detail: str) -> str:
    for kind, pattern, kept in _BEFORE_409:
        match = pattern.fullmatch(detail) if kind == event_type else None
        if match:
            return match.expand(kept)
    return detail


def _read_events(path: Path) -> List[Dict]:
    """Events in ``path``, oldest first; unreadable lines are skipped."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    events = []
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):       # also: nested too deeply
            continue
        if (isinstance(event, dict) and isinstance(event.get("ts"), (int, float))
                and isinstance(event.get("type"), str) and isinstance(event.get("detail"), str)):
            ts, kind = event["ts"], _clean(event["type"])
            if isinstance(ts, float) and not math.isfinite(ts):
                continue        # NaN, Infinity: the answer of GET /activity cannot carry them
            events.append({"ts": ts, "type": kind,
                           "detail": _trimmed(kind, _clean(event["detail"]))})
    return events


def load(path: Path = None) -> int:
    """Replace the in-memory log with the newest events on disk. Returns how
    many were loaded. A file that cannot be read leaves an empty log."""
    path = Path(path or ACTIVITY_LOG_PATH)
    with _lock:
        try:
            events = _read_events(_rotated(path)) + _read_events(path)
        except OSError as e:
            logger.warning("Could not read the activity log: %s", type(e).__name__)
            events = []
        activity_log.clear()
        activity_log.extendleft(events[-activity_log.maxlen:])
        return len(activity_log)


def _clean(text) -> str:
    """``text`` as a string that encodes as UTF-8: a lone surrogate (from a
    file name or a decoded error) would make the file write and the JSON
    response of GET /activity fail, so it becomes "?"."""
    return str(text).encode("utf-8", "replace").decode("utf-8")


def log_event(event_type: str, detail: str):
    """Log an event to the activity log (memory and disk)."""
    detail = _clean(detail)
    event_type = _clean(event_type)
    if len(detail) > MAX_DETAIL_CHARS:
        detail = detail[:MAX_DETAIL_CHARS - 1] + "…"
    event = {
        "ts": time.time(),
        "type": event_type,
        "detail": detail,
    }
    with _lock:
        activity_log.appendleft(event)
        try:
            _append(ACTIVITY_LOG_PATH, event)
        except (OSError, ValueError) as e:
            # Not the path or the message: both can name host directories.
            logger.warning("Could not write the activity log: %s", type(e).__name__)


@router.get("/activity")
async def get_activity(n: int = 10) -> Dict:
    """Get the last N activity log entries, newest first. N is clamped to
    0..activity_log.maxlen: a negative N used to slice from the end (#289).
    The log is persisted under the data dir and reloaded at startup (#361)."""
    n = max(0, min(n, activity_log.maxlen))
    return {
        "events": list(activity_log)[:n]
    }


load()
