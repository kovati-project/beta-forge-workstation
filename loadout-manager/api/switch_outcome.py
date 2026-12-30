"""What became of a switch or a Stop: one line in the Activity feed for each, and
the watch on the new loadout's health.

A switch ends when the containers have started. A model server can take half an
hour more to answer, or never do. So after a successful `up` (a rollback's too)
the started services are watched in the background, without the switch slot:

* all healthy: one more line, with how long it took;
* one keeps restarting (the crash-loop judgement of api/services.py) or has
  exited: the line comes at once;
* LIMIT_S has passed: the line names what is not healthy yet, or says that it
  could not be told, when Docker did not answer.

After either of the last two the watch goes on for /status. It writes a further line
only if everything becomes healthy after all, or when Docker answers again.
A training job that has ended is left to api/job_watch.py, which says how.
It ends silently when a switch or Stop takes the containers down, and a service
that is started, stopped or recreated through the API (every such path claims it,
api/service_locks.py) is no longer watched. last_error is never set from here:
scripts read it as "the switch failed".

The feed and /status are readable without credentials, so lines and `health` hold
fixed text, names, and reasons fit for last_error. Nothing is kept over a restart
of loadout-manager.
"""

import asyncio
import contextlib
import contextvars
import logging
import time
from typing import Dict, List, Optional, Tuple

from . import job_watch, runtime, service_locks
from . import services as services_api
from .activity import log_event
from .log_limit import warn_occasionally

try:
    import config
except ImportError:
    from .. import config

logger = logging.getLogger(__name__)

# A model can take about 30 minutes to load. The rest is margin, so that one that
# does is not reported just before it is ready.
LIMIT_S = 40 * 60
POLL_S = 10

_sleep = asyncio.sleep      # seams for tests
_now = time.monotonic

# After these words a gate's reason (validate_activation, api/activation_gates.py)
# quotes the loadout's configuration.
_QUOTES_AFTER = ("has an invalid environment", "has an invalid vram_required_gb",
                 "holds is not known", "stop it first")

_scheduled = contextvars.ContextVar("switch_is_scheduled", default=False)


class _Watch:
    def __init__(self, profile: str, containers: Dict[str, str]):
        self.profile = profile
        self.containers = containers        # service -> container name
        self.started = _now()
        self.down_since: Dict[str, float] = {}
        self.taken_over = False             # a service is no longer watched
        self.said = False                   # the line about a problem is written
        self.said_unknown = False           # the line that Docker did not answer is
        self.task: Optional[asyncio.Task] = None


_watch: Optional[_Watch] = None
# (loadout, state, services) for /status. Rebound whole: /status reads it from a
# worker thread.
_health: Optional[Tuple[str, str, tuple]] = None


def _say(text: str) -> None:
    logger.info(text)
    log_event("loadout", text)


# ── the switch, the Stop ─────────────────────────────────────────────────────

@contextlib.contextmanager
def scheduled_run():
    """A switch task created inside this says that the schedule started it."""
    token = _scheduled.set(True)
    try:
        yield
    finally:
        _scheduled.reset(token)


def switched(profile_name: str, profile: Dict, skipped: List[Dict]) -> None:
    """A switch worked: `profile` as started, `skipped` what was left out."""
    line = f"loadout '{profile_name}' started"
    if _scheduled.get():
        line = f"scheduled switch: {line}"
    if skipped:
        line += (f" without {', '.join(e['service'] for e in skipped)} "
                 f"({'; '.join(e['reason'] for e in skipped)})")
    services = profile.get("services") or []
    _say(f"{line}; waiting for {', '.join(services)} to become healthy" if services
         else f"{line}; it has no service to wait for")
    watch(profile_name, profile)


def switch_failed(profile_name: str, error: str) -> None:
    """`error`: what last_error says, a rollback included."""
    kind = "scheduled switch" if _scheduled.get() else "switch"
    # Most reasons begin by saying the same as the line does.
    said = f"Switch to '{profile_name}' failed"
    rest = error.removeprefix(said) if error.startswith(said) else f": {error}"
    _say(f"{kind} to loadout '{profile_name}' failed{rest}")


def scheduled_not_started(profile_name: str, reason: str) -> None:
    """A scheduled switch that was refused or could not be started. `reason` is
    the entry's, up to where a gate quotes the loadout's configuration: GET
    /schedule needs a key, the feed does not."""
    reason = reason.removeprefix("refused: ")
    for words in _QUOTES_AFTER:
        if words in reason:
            reason = reason[:reason.index(words) + len(words)]
    _say(f"scheduled switch to loadout '{profile_name}' was not started: {reason}")


def stopped(profile_name: Optional[str], error: Optional[str]) -> None:
    """A Stop ended. `profile_name`: what was active; `error`: last_error."""
    if error:
        _say(error)
    else:
        _say(f"stopped loadout '{profile_name}'" if profile_name
             else "stopped all loadout services")


# ── the watch ────────────────────────────────────────────────────────────────

def _container_names(profile: Dict, services: List[str]) -> Dict[str, str]:
    files = {cf.split("/")[-1] for cf in profile.get("compose_files") or []}
    try:
        named = {s["name"]: s["container"] for s in runtime.compose_catalog()
                 if s["compose_file"] in files}
    except Exception as e:      # must not turn a switch that worked into a failed one
        logger.warning("health watch: compose files not read (%s)", type(e).__name__)
        named = {}
    return {s: named.get(s, s) for s in services}


def watch(profile_name: str, profile: Dict) -> None:
    """Watch the services of a loadout that was just started. Call it on the
    event loop."""
    global _watch
    stop_watch()
    services = list(profile.get("services") or [])
    if not services:
        return
    _watch = _Watch(profile_name, _container_names(profile, services))
    _publish(_watch, "waiting", services)
    _watch.task = asyncio.create_task(_run(_watch))


def stop_watch() -> None:
    """End the watch without a line: something else takes the containers."""
    global _watch, _health
    if _watch is not None and _watch.task is not None:
        _watch.task.cancel()
    _watch = _health = None


async def shutdown() -> None:
    task = _watch.task if _watch else None
    stop_watch()
    if task is not None:
        with contextlib.suppress(asyncio.CancelledError):
            await task


def _taken_over(containers: Tuple[str, ...]) -> None:
    """Told of every claim: what is restarted or stopped by hand must not be
    reported as the loadout failing."""
    global _health
    w = _watch
    if w is None:
        return
    claimed = [s for s, c in w.containers.items() if c in containers]
    if not claimed:
        return
    for service in claimed:
        del w.containers[service]
    w.taken_over = True
    if not w.containers:
        stop_watch()
    elif _health is not None:
        left = tuple(s for s in _health[2] if s not in claimed)
        _health = (_health[0], _health[1], left) if left else None


service_locks.listeners.append(_taken_over)


def status_health(active_profile: Optional[str]) -> Optional[Dict]:
    """`health` of GET /status: what the watch of the active loadout last saw,
    None when there is nothing to report. After it: how a training job ended."""
    health = _health
    if health is None or health[0] != active_profile:
        return job_watch.status_health(active_profile)
    return {"state": health[1], "services": list(health[2])}


def _publish(w: _Watch, state: str, services: List[str]) -> None:
    global _health
    _health = (w.profile, state, tuple(services))


def _judge(container) -> Tuple[str, str]:
    """("ok" | "wait" | "loop" | "down", what to say of it). `container` is None
    when there is none."""
    if container is None:
        return "down", "has no container"
    uptime = services_api._get_uptime(container)
    status, detail = services_api._container_status(container, uptime)
    if status == "crash_loop":
        return "loop", f"keeps restarting ({detail})"
    state = (container.attrs or {}).get("State") or {}
    if container.status in ("exited", "dead"):
        last = services_api._last_exit(container)
        return "down", f"has exited ({last})" if last else "has exited"
    if container.status == "running":
        health = (state.get("Health") or {}).get("Status")
        # Without a healthcheck: up for as long as a crash would have taken.
        if health == "healthy" or (
                not health and uptime >= services_api._CRASH_LOOP_SETTLE_SECONDS):
            return "ok", ""
    return "wait", ""


def _duration(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"


def _look(w: _Watch, found: Optional[Dict]) -> bool:
    """Judge one read of Docker (`found`: name -> container, None when it did not
    answer). True when every service is healthy, or none is left to watch, which
    ends the watch."""
    now = _now()
    waiting: List[str] = []
    problems: Dict[str, str] = {}
    if found is None:
        w.down_since.clear()
        waiting = list(w.containers)
    else:
        for service in [s for s, c in w.containers.items() if s in config.BATCH_SERVICES
                        and (job_watch.how_it_ended(found.get(c))
                             or found.get(c) is None and job_watch.seen(s))]:
            del w.containers[service]
            w.taken_over = True
        if not w.containers:
            return True
        for service, container in w.containers.items():
            kind, said = _judge(found.get(container))
            if kind == "down":
                # A restart by hand passes through "exited" and "no container":
                # only one that stays so is reported.
                since = w.down_since.setdefault(service, now)
                if now - since < services_api._CRASH_LOOP_SETTLE_SECONDS:
                    kind = "wait"
            else:
                w.down_since.pop(service, None)
            if kind in ("down", "loop"):
                problems[service] = said
            elif kind == "wait":
                waiting.append(service)

    name, took = f"loadout '{w.profile}'", _duration(now - w.started)
    if not waiting and not problems:
        what = ", ".join(w.containers) if w.taken_over else "all services"
        _say(f"{name}: {what} healthy after {took}")
        return True
    if not w.said:
        line = None
        if problems:
            line = f"{name} started, but " + "; ".join(f"{s} {p}" for s, p in problems.items())
            if waiting:
                line += f"; not healthy yet: {', '.join(waiting)}"
        elif now - w.started >= LIMIT_S and found is not None:
            line = f"{name} started, not healthy yet after {took}: {', '.join(waiting)}"
        elif now - w.started >= LIMIT_S and not w.said_unknown:
            # Not the last word: what Docker says once it answers is still told.
            w.said_unknown = True
            _say(f"{name} started; whether it is healthy could not be told after {took}, "
                 f"as Docker did not answer")
        if line:
            w.said = True
            _say(line)
    state = "unknown" if found is None else "not_healthy" if problems else "waiting"
    _publish(w, state, list(problems) or waiting)
    return False


async def _run(w: _Watch) -> None:
    while True:
        await _sleep(POLL_S)
        try:
            found = await asyncio.to_thread(runtime.inspected, set(w.containers.values()))
        except Exception as e:
            warn_occasionally(logger, "health watch: Docker did not answer: %s", e)
            found = None
        if w is not _watch:
            return
        try:
            if _look(w, found):
                stop_watch()
                return
        except Exception:       # one bad read must not end the watch
            logger.exception("health watch failed")
