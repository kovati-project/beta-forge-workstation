"""How a training job ended: one line in the Activity feed, and `health` of /status.

A job (config.BATCH_SERVICES) runs for hours and then ends by itself, long after
the watch on the loadout's start (api/switch_outcome.py) is over. This one looks
for as long as the active loadout has a job, and says of each run once whether it
finished, failed (exit code, out of memory), was killed, or lost its container.

It reads the active loadout on each look, so it goes on after a restart of
loadout-manager. A run that ended meanwhile is reported then, unless the feed
already has its line. A bad end is reported at the second look.

A run that Stop on Tools ended is said to be stopped, not to have failed. A stop
counts when it falls between the run's start and end. While a switch or Stop of
the loadout takes the containers down (switch_in_progress, api/switch_recovery.py)
nothing is judged.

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

KILLED = (137, 143)                 # SIGKILL and SIGTERM
FINISHED, STOPPED, FAILED = "job_finished", "job_stopped", "job_failed"

Run = Tuple[str, str]               # container id, StartedAt


class _Seen:
    """What is known of a job's latest run."""

    def __init__(self, run: Run):
        self.which = run
        self.ran = False                # seen running by this process
        self.failed_once = False        # seen ended badly at one look
        self.gone_since: Optional[float] = None
        self.told: Optional[Tuple[str, str]] = None     # (state, words), once it has ended


_seen: Dict[str, _Seen] = {}
# job -> (when its container was last told to stop, whether that gets a line)
_stops: Dict[str, Tuple[float, bool]] = {}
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


def _run_of(container) -> Run:
    state = (container.attrs or {}).get("State") or {}
    return str(container.id), str(state.get("StartedAt"))


def _stop_of(job: str, container) -> Optional[Tuple[float, bool]]:
    """The stop that ended this run: one between its start and its end."""
    stop = _stops.get(job)
    if stop is None:
        return None
    state = (container.attrs or {}).get("State") or {}
    began, ended = _time(state.get("StartedAt")), _time(state.get("FinishedAt"))
    if began and stop[0] < began.timestamp() or ended and ended.timestamp() < stop[0]:
        return None
    return stop


def explain(job: str, container) -> Optional[Tuple[str, str]]:
    """(state, words) of a job that has ended, else None. Also for its card on Tools."""
    end = how_it_ended(container)
    if end is None:
        return None
    seen = _seen.get(job)
    if seen and seen.told and seen.which == _run_of(container):
        return seen.told
    worked, words = end
    if worked:
        return FINISHED, words
    return (STOPPED, "was stopped") if _stop_of(job, container) else (FAILED, words)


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


def _look_at(profile: str, job: str, container, asked: float) -> Optional[str]:
    """Judge one job as Docker, `asked` at that time, saw it, and write its line if it
    has ended. Its state for /status."""
    prefix = f"loadout '{profile}': {job} "
    seen = _seen.get(job)
    if container is None:
        if seen is None:
            return None             # the watch on the start says so
        if seen.gone_since is None:
            seen.gone_since = _now()
        if _now() - seen.gone_since < GONE_AFTER_S:
            return None
        if seen.told is None:
            seen.told = FAILED, "has no container any more; how the job ended is not known"
            _say(prefix + seen.told[1])
        return seen.told[0]
    if seen is None or seen.which != _run_of(container):
        seen = _seen[job] = _Seen(_run_of(container))
    seen.gone_since = None
    end = explain(job, container)
    if end is None:
        seen.ran = True
        if job in _stops and _stops[job][0] < asked:
            del _stops[job]         # that stop did not end it
        return None
    if seen.told:
        return seen.told[0]
    state = (container.attrs or {}).get("State") or {}
    took, ended = _took(state), _time(state.get("FinishedAt"))
    # Of a run this process has not seen running, the feed may have the line already.
    if end[0] == FAILED and not seen.ran and _in_feed(f"{prefix}was stopped{took}", ended):
        end = STOPPED, "was stopped"
    if end[0] == FAILED and not seen.failed_once:
        seen.failed_once = True     # a restart by hand passes through this
        return None
    seen.told = end
    line = prefix + end[1] + took
    stop = _stop_of(job, container) if end[0] == STOPPED else None
    if (stop is None or stop[1]) and (seen.ran or not _in_feed(line, ended)):
        _say(line)
    return end[0]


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
    asked = time.time()
    found = await asyncio.to_thread(runtime.inspected, set(names.values()))
    if _active(lm) != (profile, jobs):
        return                      # a switch or Stop began: it takes the job down
    states = {job: _look_at(profile, job, found.get(names[job]), asked) for job in jobs
              if service_locks.current(names[job]) is None}
    for state in (FAILED, STOPPED, FINISHED):
        ended = tuple(j for j, s in states.items() if s == state)
        if ended:
            _health = (profile, state, ended)
            return
    _health = None


def seen(job: str) -> bool:
    """Whether this watch has seen a run of the job, and so says when it is gone."""
    return job in _seen


def _claimed(containers: Tuple[str, ...]) -> None:
    """Told of every claim (api/service_locks.py), before its action runs."""
    for job in config.BATCH_SERVICES:
        name = config.SERVICE_MAP.get(job, job)
        if name in containers and service_locks.current(name) == "a stop":
            _stops[job] = time.time(), True


def taken_down() -> None:
    """A switch or Stop takes every container down now, which has a line of its own.
    A job may be left exited when that fails half way, and is not to blame then."""
    _seen.clear()
    for job in config.BATCH_SERVICES:
        _stops[job] = time.time(), False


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
