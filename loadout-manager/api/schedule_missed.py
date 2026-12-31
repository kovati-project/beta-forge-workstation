"""Scheduled switches whose minute passed while the scheduler did not look.

scheduler_loop (main.py) starts an entry only in its own minute, so a restart, a
reboot or a sleeping machine used to skip the run without a trace. Each such run
is reported here: in the log, in the Activity feed and on the entry (GET
/schedule: ``last_missed``, ``missed_count``). It is never run late.

``<schedule file name>-checked.json``, next to the schedule file, holds the
minute the scheduler last looked and the enabled entries it saw then. Only an
entry that is still as it was seen can have missed a run: one added, edited or
enabled since is not reported, nor is anything without such a file. What ran is
told by the entry's ``last_run``, which is saved at once, so this file does not
have to be exact: it is written when the entries change, when a run is reported,
and otherwise every SAVE_EVERY seconds, not on every 30 s pass.
"""

import json
import logging
import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from api import state_files
from api.activity import log_event
from api.log_limit import warn_occasionally

logger = logging.getLogger(__name__)

SAVE_EVERY = 300
# A clock this little behind the saved minute is waited out; further behind, the
# saved minute was wrong and is replaced.
CLOCK_BACK_LIMIT = 2 * 86400
# A saved minute older than this is not believed (a clock that was never set).
MAX_GAP = 366 * 86400

Look = Tuple[int, Dict[str, str]]       # (minute as Unix time, {entry id: shape})

# This process's last look ("seen") and what the file holds ("saved"). Empty
# until the file has been read.
_memory: Dict[str, Optional[Look]] = {}


def check(entries: List[Dict], now: datetime, schedule_path: Path,
          save_entries: Callable[[List[Dict]], None]) -> None:
    """Report the runs missed since the last look, and remember this one. Call
    on each scheduler pass, before the due entries are started; ``now`` is the
    pass's time in the schedule's time zone. Never raises: the due entries of
    this pass must still run."""
    try:
        _check(entries, now, Path(schedule_path), save_entries)
    except Exception as e:
        warn_occasionally(logger, "Could not check for missed scheduled switches (%s)",
                          type(e).__name__)


def _check(entries, now, schedule_path, save_entries) -> None:
    path = schedule_path.with_name(schedule_path.stem + "-checked.json")
    if not _memory:
        _memory["seen"] = _memory["saved"] = _read(path)
    tz = now.tzinfo                     # None: the process's local time
    minute = int(now.timestamp() // 60) * 60
    armed = {e["id"]: json.dumps([e["profile"], e["time"], e.get("days"), str(tz)])
             for e in entries if e.get("enabled", True)}

    mark, missed = minute, []
    if _memory["seen"] is not None:
        before, was_armed = _memory["seen"]
        if minute < before:
            if before - minute <= CLOCK_BACK_LIMIT:
                mark = before           # looked at already; nothing is new
        elif minute - before <= MAX_GAP:
            for entry in entries:
                shape = armed.get(entry["id"])
                if shape is None or was_armed.get(entry["id"]) != shape:
                    continue
                times = _missed_times(entry, before, minute, tz)
                if times:
                    missed.append((entry, times))

    # In memory first: whatever fails below, this process reports a run once.
    _memory["seen"] = (mark, armed)
    # Then the report, the entry and last the file: a crash in between reports
    # the run again after the restart, where the other order would lose it.
    for entry, times in missed:
        entry["last_missed"] = times[-1]
        entry["missed_count"] = len(times)
        latest = datetime.fromtimestamp(times[-1], tz).strftime("%Y-%m-%d %H:%M")
        if len(times) == 1:
            text = (f"scheduled switch to loadout '{entry['profile']}' missed at {latest}; "
                    "it is not run late")
        else:
            text = (f"{len(times)} scheduled switches to loadout '{entry['profile']}' missed, "
                    f"the latest at {latest}; none is run late")
        logger.warning(f"Schedule {entry['id']}: {text}")
        log_event("loadout", text)
    if missed:
        try:
            save_entries(entries)
        except Exception as e:
            logger.warning(f"Could not persist schedule: {e}")
    # `missed`: without it a restart soon after repeats a report whose entry
    # could not be saved.
    saved = _memory["saved"]
    if missed or saved is None or saved[1] != armed or abs(mark - saved[0]) >= SAVE_EVERY:
        if _write(path, _memory["seen"]):
            _memory["saved"] = _memory["seen"]


def _missed_times(entry: Dict, start: int, end: int, tz) -> List[float]:
    """The scheduled times of ``entry`` in [start, end) that have no run."""
    at, days = entry["time"], entry.get("days")
    try:
        clock = datetime.strptime(at, "%H:%M")
    except ValueError:
        return []                       # the scheduler never matches it either
    # A run, or an earlier report, covers every time up to its own. A value
    # later than the current minute (`end` starts it) is from a clock that was
    # ahead, and would hide real misses until that date.
    done = max((t for t in (entry.get("last_run"), entry.get("last_missed"))
                if isinstance(t, (int, float)) and t < end + 60), default=0)
    day = datetime.fromtimestamp(start, tz).date()
    last_day = datetime.fromtimestamp(end, tz).date()
    times = []
    while day <= last_day:
        if not days or day.weekday() in days:
            wall = datetime(day.year, day.month, day.day, clock.hour, clock.minute, tzinfo=tz)
            # Daylight saving: a time the clock skips has no instant (not
            # missed), a repeated one has two, and both must be in the gap.
            instants = [t for t in (wall.replace(fold=f).timestamp() for f in (0, 1))
                        if datetime.fromtimestamp(t, tz).strftime("%H:%M") == at]
            if instants and start <= min(instants) and max(instants) < end \
                    and min(instants) > done:
                times.append(min(instants))
        day += timedelta(days=1)
    return times


def entries_last_seen(schedule_path: Path) -> int:
    """How many enabled entries the scheduler saw when it last looked."""
    look = _read(schedule_path.with_name(schedule_path.stem + "-checked.json"))
    return len(look[1]) if look else 0


def _read(path: Path) -> Optional[Look]:
    """None, so that nothing is reported, without a usable file."""
    try:
        data = json.loads(path.read_bytes())
        mark, armed = data["checked"], data["entries"]
        if type(mark) not in (int, float) or not math.isfinite(mark) \
                or not isinstance(armed, dict):
            raise ValueError("unexpected content")
        return int(mark), armed
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as e:
        logger.warning("Ignoring unreadable %s (%s): no scheduled switch is reported as missed "
                       "for the time before now", path.name, type(e).__name__)
        return None


def _write(path: Path, look: Look) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        state_files.replace_durably(path, json.dumps({"checked": look[0], "entries": look[1]}),
                                    path.with_suffix(".json.tmp"))
        return True
    except OSError as e:
        warn_occasionally(logger, "Could not save %s (%s): missed scheduled switches may be "
                          "wrong after a restart", path.name, type(e).__name__)
        return False
