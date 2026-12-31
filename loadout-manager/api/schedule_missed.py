"""Scheduled switches whose minute passed while the scheduler did not look.

scheduler_loop (main.py) starts an entry only in its own minute, so a restart, a
reboot or a sleeping machine used to skip the run without a trace. Each such run
is reported here: in the log, in the Activity feed and on the entry (GET
/schedule: ``last_missed``, ``missed_count``). It is never run late.

``<schedule file name>-checked.json``, next to the schedule file, holds the
minute the scheduler last looked, the enabled entries it saw then and, for each,
when it was first seen like that and what was said not to run again. Only an
entry that is still as it was seen can have missed a run: one added, edited or
enabled since is not reported, nor is anything without such a file. What ran is
told by the entry's ``last_run``, which is saved at once, so this file does not
have to be exact: it is written when the entries change, when a run is reported,
when the clock stepped back, and otherwise every SAVE_EVERY seconds, not on every
30 s pass.

A clock found behind the saved minute was ahead then, or is behind now, which
cannot be told apart. Either way the runs are looked for from the time it shows
now, as the scheduler starts them by that time, and what was said about later
times is put right on that pass. Only a clock that was never set
(CLOCK_SET_SINCE) takes nothing back.
"""

import json
import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from api import state_files
from api.activity import log_event
from api.log_limit import warn_occasionally

logger = logging.getLogger(__name__)

SAVE_EVERY = 300
# A clock further behind the saved minute than this: the saved minute was wrong,
# and so is what it says about when the entries were first seen.
CLOCK_BACK_LIMIT = 2 * 86400
# A run recorded at least this far ahead of the clock was made by one that was
# ahead. Less is the switch itself, or a small correction.
RAN_EARLY = 300
# A saved minute older than this is not believed (a clock that was never set).
MAX_GAP = 366 * 86400
# No clock that shows an earlier time than this is right: it was never set. The
# size of a step back cannot tell that: a clock years ahead steps back as far.
CLOCK_SET_SINCE = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()

# (minute as Unix time, {entry id: shape}, {entry id: minute first seen so},
#  {entry id: the last_due it was said not to run again})
Look = Tuple[int, Dict[str, str], Dict[str, float], Dict[str, str]]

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

    missed, back, since, told = [], False, dict.fromkeys(armed, minute), {}
    if _memory["seen"] is not None:
        before, was_armed, was_since, was_told = _memory["seen"]
        back = minute < before
        told = {e["id"]: was_told[e["id"]] for e in entries if e["id"] in was_told}
        if before - minute <= CLOCK_BACK_LIMIT:
            for key, shape in armed.items():
                # One first seen now is dated no earlier than the last look: it
                # did not exist for the times a clock that stepped back shows again.
                first = was_since.get(key, 0) if was_armed.get(key) == shape \
                    else max(before, minute)
                # Further ahead than a step back is believed for: a damaged value,
                # which would silence its entry for good.
                if first - minute <= CLOCK_BACK_LIMIT:
                    since[key] = first
        if not back and minute - before <= MAX_GAP:
            for entry in entries:
                shape = armed.get(entry["id"])
                if shape is None or was_armed.get(entry["id"]) != shape:
                    continue
                start = max(before, since[entry["id"]])
                times = _missed_times(entry, start, minute, tz) if start < minute else []
                if times:
                    missed.append((entry, times))

    # In memory first: whatever fails below, this process reports a run once.
    _memory["seen"] = (minute, armed, since, told)     # `told` is added to below
    # Then the report, the entry and last the file: a crash in between reports
    # the run again after the restart, where the other order would lose it.
    changed = bool(missed)
    for entry, times in missed:
        entry["last_missed"] = times[-1]
        entry["missed_count"] = len(times)
        latest = _when(times[-1], tz)
        if len(times) == 1:
            text = (f"scheduled switch to loadout '{entry['profile']}' missed at {latest}; "
                    "it is not run late")
        else:
            text = (f"{len(times)} scheduled switches to loadout '{entry['profile']}' missed, "
                    f"the latest at {latest}; none is run late")
        _report(entry, text)
    if back and minute >= CLOCK_SET_SINCE:
        # A report for a time still to come would also hide a real miss of it.
        for entry in entries:
            at = entry.get("last_missed")
            if at is not None and at >= minute + 60:
                del entry["last_missed"]
                entry.pop("missed_count", None)
                changed = True
                _report(entry, "the clock now shows an earlier time than before: the note that "
                               f"the switch to loadout '{entry['profile']}' was missed at "
                               f"{_when(at, tz)} is removed, as by this clock that time is still "
                               "to come")
    # Said when it can first be told: after the step back, or after a miss.
    for entry in entries if back else [entry for entry, _ in missed]:
        key = entry["id"]
        if key in armed and told.get(key) != entry.get("last_due") \
                and _next_already_ran(entry, now):
            told[key] = entry["last_due"]
            _report(entry, f"scheduled switch to loadout '{entry['profile']}' will not run at "
                           f"{entry['last_due']}: it already ran for that time, before the clock "
                           "was set back. Delete the entry and add it again if it should run then")
    if changed:
        try:
            save_entries(entries)
        except Exception as e:
            logger.warning(f"Could not persist schedule: {e}")
    # `missed`: without it a restart soon after repeats a report whose entry
    # could not be saved. `back`: a restart must not start from the later minute.
    saved = _memory["saved"]
    if missed or back or saved is None or saved[1] != armed \
            or abs(minute - saved[0]) >= SAVE_EVERY:
        if _write(path, _memory["seen"]):
            _memory["saved"] = _memory["seen"]


def _report(entry: Dict, text: str) -> None:
    logger.warning(f"Schedule {entry['id']}: {text}")
    log_event("loadout", text)


def _when(at: float, tz) -> str:
    return datetime.fromtimestamp(at, tz).strftime("%Y-%m-%d %H:%M")


def _next_already_ran(entry: Dict, now: datetime) -> bool:
    """Whether the next time ``entry`` comes due is one it has run for, on a clock
    that showed it too early. The scheduler does not start it then (main._entry_due)."""
    due, ran, days = entry.get("last_due"), entry.get("last_run"), entry.get("days")
    if not due or ran is None or ran - now.timestamp() < RAN_EARLY:
        return False
    current = now.strftime("%Y-%m-%d %H:%M")
    for ahead in range(8):
        day = now.date() + timedelta(days=ahead)
        coming = f"{day} {entry['time']}"
        if coming >= current and (not days or day.weekday() in days):
            return coming == due
    return False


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
        # Not in a file saved before these were.
        since, told = data.get("since", {}), data.get("told", {})
        if not all(isinstance(part, dict) for part in (armed, since, told)) \
                or any(type(t) not in (int, float) or not math.isfinite(t)
                       for t in (mark, *since.values())):
            raise ValueError("unexpected content")
        return int(mark), armed, since, told
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as e:
        logger.warning("Ignoring unreadable %s (%s): no scheduled switch is reported as missed "
                       "for the time before now", path.name, type(e).__name__)
        return None


def _write(path: Path, look: Look) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        state_files.replace_durably(
            path, json.dumps(dict(zip(("checked", "entries", "since", "told"), look))),
            path.with_suffix(".json.tmp"))
        return True
    except OSError as e:
        warn_occasionally(logger, "Could not save %s (%s): missed scheduled switches may be "
                          "wrong after a restart", path.name, type(e).__name__)
        return False
