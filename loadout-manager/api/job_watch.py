"""How a training job ended: one line in the Activity feed, and `health` of /status.

A job (config.BATCH_SERVICES) runs for hours and then ends by itself, long after
the watch on the loadout's start (api/switch_outcome.py) is over. This one looks
for as long as the active loadout has a job, and says of each run once whether it
finished, failed (exit code, out of memory), was killed, or lost its container.

It reads the active loadout on each look, so it goes on after a restart of
loadout-manager. A run that ended meanwhile is reported then, unless the feed
already has its line. One that was stopped with Stop on Tools is said to be
stopped, not to have failed. While a switch or Stop of the loadout takes the
containers down (switch_in_progress, api/switch_recovery.py) nothing is judged.

/status and the feed are readable without credentials: fixed text, names and exit
codes only.
"""

import asyncio
import contextlib
import logging
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from . import activity, runtime, service_locks
from . import services as services_api
from .log_limit import warn_occasionally

try:
    import config
except ImportError:
    from .. import config

logger = logging.getLogger(__name__)

POLL_S = 15
# A container that is recreated is gone for a moment.
GONE_AFTER_S = 60

_sleep = asyncio.sleep      # seams for tests
_now = time.monotonic

# SIGKILL and SIGTERM: also what the old run of a restart by hand ends with.
KILLED = (137, 143)
STOPPED = "was stopped"

Run = Tuple[str, str]               # container id, StartedAt

_last: Dict[str, Run] = {}          # job -> its run at the last look
_ran: Dict[str, Run] = {}           # job -> the run that was last seen running
_told: Dict[str, Run] = {}          # job -> the run whose end has been told
_said: Dict[str, str] = {}          # job -> what _look_at returned for that end
_killed: Dict[str, Run] = {}        # job -> a run that was seen killed once
_stopped: set = set()               # jobs that Stop was pressed for since the last look
_gone_since: Dict[str, float] = {}
# (loadout, state, jobs) for /status. Rebound whole: it is read from a worker thread.
_health: Optional[Tuple[str, str, tuple]] = None
_task: Optional[asyncio.Task] = None


def _time(value) -> Optional[datetime]:
    """One of Docker's times, None for its zero ("0001-01-01T00:00:00Z")."""
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return t if t.year > 1 and t.tzinfo else None
    except (AttributeError, TypeError, ValueError):
        return None


def how_it_ended(container) -> Optional[Tuple[bool, str]]:
    """(it worked, what to say) of a job's container that has exited, else None."""
    if container is None or container.status not in ("exited", "dead"):
        return None
    state = (container.attrs or {}).get("State") or {}
    code = state.get("ExitCode")
    if code == 0:       # first: OOMKilled is also set when only a helper process was killed
        return True, "finished"
    if state.get("OOMKilled") is True:
        return False, "failed (out of memory)"
    if code in KILLED:
        return False, f"was stopped or killed (exit code {code})"
    return False, f"failed (exit code {code})" if isinstance(code, int) else "failed"


def _took(state: Dict) -> str:
    began, ended = _time(state.get("StartedAt")), _time(state.get("FinishedAt"))
    if began is None or ended is None or ended < began:
        return ""
    minutes = int((ended - began).total_seconds()) // 60
    if minutes < 1:
        return " after less than a minute"
    hours, minutes = divmod(minutes, 60)
    return f" after {hours} h {minutes} min" if hours else f" after {minutes} min"


def _in_feed(line: str, ended: Optional[datetime]) -> bool:
    """Whether the feed has this line from after the job's end: written before a
    restart of loadout-manager."""
    since = ended.timestamp() if ended else 0
    return any(e["detail"] == line and e["ts"] >= since for e in list(activity.activity_log))


def _say(line: str) -> None:
    logger.info(line)
    activity.log_event("loadout", line)


def _look_at(profile: str, job: str, container) -> Optional[str]:
    """Judge one job, and write its line if it has ended. Its state for /status."""
    prefix = f"loadout '{profile}': {job}"
    if container is None:
        if job not in _last:
            return None             # never seen: the watch on the start says so
        if _now() - _gone_since.setdefault(job, _now()) < GONE_AFTER_S:
            return None
        if _told.get(job) != _last[job]:
            _told[job], _said[job] = _last[job], "job_failed"
            _say(f"{prefix} has no container any more; how the job ended is not known")
        return _said[job]
    _gone_since.pop(job, None)
    state = (container.attrs or {}).get("State") or {}
    run = (str(container.id), str(state.get("StartedAt")))
    _last[job] = run
    pressed = job in _stopped
    _stopped.discard(job)
    end = how_it_ended(container)
    if end is None:
        _ran[job] = run
        return None
    worked, said = end
    took, ended = _took(state), _time(state.get("FinishedAt"))
    unseen = _ran.get(job) != run       # it may have been told before a restart
    by_stop = f"{prefix} {STOPPED}{took}"
    if _told.get(job) == run:
        return _said.get(job)
    if not worked and (pressed or unseen and _in_feed(by_stop, ended)):
        line, result = by_stop, "job_stopped"
    else:
        line, result = f"{prefix} {said}{took}", "job_finished" if worked else "job_failed"
        killed = (state.get("ExitCode") in KILLED and state.get("OOMKilled") is not True)
        if killed and _killed.get(job) != run:
            _killed[job] = run          # a restart by hand passes through this
            return None
    _told[job], _said[job] = run, result
    if not (unseen and _in_feed(line, ended)):
        _say(line)
    return result


def _active(lm) -> Tuple[Optional[str], List[str]]:
    """The active loadout and its jobs; none while a switch or Stop takes them down,
    or one that a restart cut off is still being checked."""
    if lm is None or lm.state["switch_in_progress"]:
        return None, []
    return lm.state["active_profile"], [s for s in lm.state["running_services"]
                                        if s in config.BATCH_SERVICES]


async def check_once() -> None:
    """One look. Docker is not asked when the active loadout has no job."""
    global _health
    lm = services_api._loadout_main()
    profile, jobs = _active(lm)
    if not profile or not jobs:
        _health = None
        return
    names = {j: config.SERVICE_MAP.get(j, j) for j in jobs}
    found = await asyncio.to_thread(runtime.inspected, set(names.values()))
    if _active(lm) != (profile, jobs):
        return                      # a switch or Stop began: it takes the job down
    states = {job: _look_at(profile, job, found.get(names[job])) for job in jobs
              if service_locks.current(names[job]) is None}
    for state in ("job_failed", "job_stopped", "job_finished"):
        ended = tuple(j for j, s in states.items() if s == state)
        if ended:
            _health = (profile, state, ended)
            return
    _health = None


def seen(job: str) -> bool:
    """Whether this watch has seen a run of the job, and so says when it is gone."""
    return job in _last


def _claimed(containers: Tuple[str, ...]) -> None:
    """Told of every claim (api/service_locks.py): a stop explains the end of the run
    it was for, which the next look finds. If the job still runs then, it does not."""
    for job in config.BATCH_SERVICES:
        name = config.SERVICE_MAP.get(job, job)
        if name in containers:
            if service_locks.current(name) == "a stop":
                _stopped.add(job)
            else:
                _stopped.discard(job)


service_locks.listeners.append(_claimed)


def status_health(active_profile: Optional[str]) -> Optional[Dict]:
    """`health` of GET /status about a job that has ended, else None."""
    health = _health
    if health is None or health[0] != active_profile:
        return None
    return {"state": health[1], "services": list(health[2])}


async def _run() -> None:
    while True:
        try:
            await check_once()
        except runtime.DockerUnavailable as e:
            warn_occasionally(logger, "job watch: Docker did not answer: %s", e)
        except Exception:           # one bad look must not end the watch
            logger.exception("job watch failed")
        await _sleep(POLL_S)


def start() -> None:
    global _task
    _task = asyncio.create_task(_run())


async def stop() -> None:
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _task
