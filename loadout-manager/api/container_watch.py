"""Docker's restart counts and out-of-memory events, for /metrics.

No scraped exporter counts restarts, and cAdvisor's OOM counter goes away with
the cgroup of a container that died. ContainerRestartLoop and ContainerOOMKilled
(configs/prometheus/alerts.yml) read them as loadout_container_restarts_total
and loadout_container_oom_events_total. Detection only: nothing is ever
restarted.

Restart counts: a background task reads every container each
WATCH_INTERVAL_SECONDS and /metrics only reads what it left: a slow or hung
Docker daemon must not make the scrape time out, which would page ServiceDown
for loadout-manager. A read older than STALE_SECONDS is not reported at all.

OOM kills: a thread of its own follows the daemon's ``oom`` events and counts
them per container name. Docker's State.OOMKilled will not do: it is cleared
when the container starts again, which the restart policy does at once. The
counts start at 0 with each loadout-manager process. After a lost connection the
daemon is asked to replay from then on (it keeps only a short history); events
while loadout-manager itself was down are not counted.

Either half failing raises ContainerStateNoData.
"""

import asyncio
import collections
import contextlib
import logging
import threading
import time
from typing import Dict, Optional, Tuple

from . import runtime
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

WATCH_INTERVAL_SECONDS = 30.0
DOCKER_TIMEOUT_SECONDS = 10.0
STALE_SECONDS = 120.0       # a few missed reads; one failed read changes nothing
EVENT_RECONNECT_SECONDS = 10.0
MAX_OOM_NAMES = 200         # one-off containers must not add series for ever

# (time.monotonic() of the last read that worked, {name: restart count})
_snapshot: Optional[Tuple[float, Dict[str, Optional[int]]]] = None

_oom_counts: Dict[str, int] = {}      # name -> oom events; the last to get one last
_oom_lock = threading.Lock()          # the event thread writes, /metrics copies
_seen: collections.deque = collections.deque(maxlen=256)    # events a replay repeats
_following = False                    # the event stream is open
_resume_from: Optional[int] = None    # when the last one ended (epoch seconds)
_stream = None                        # the open one, for stop() to close


def check_once() -> None:
    """Read the restart counts once; a failed read keeps the last ones. Blocking."""
    global _snapshot
    try:
        read = runtime.restart_counts(timeout=DOCKER_TIMEOUT_SECONDS)
    except runtime.DockerUnavailable as e:
        warn_occasionally(logger, "container restart counts not read: %s", e)
        return
    _snapshot = (time.monotonic(), read)


def restarts() -> Optional[Dict[str, Optional[int]]]:
    """The last read (see runtime.restart_counts), or None if there is none from
    the last STALE_SECONDS."""
    snapshot = _snapshot
    if snapshot is None or time.monotonic() - snapshot[0] > STALE_SECONDS:
        return None
    return snapshot[1]


def oom_events() -> Dict[str, int]:
    """{container name: oom events since this process started}, only those with one."""
    with _oom_lock:
        return dict(_oom_counts)


def following_oom_events() -> bool:
    return _following


def _count(event: Dict) -> None:
    name = ((event.get("Actor") or {}).get("Attributes") or {}).get("name")
    if not name:
        return
    stamp = event.get("timeNano")
    if stamp:
        if (stamp, name) in _seen:
            return
        _seen.append((stamp, name))
    with _oom_lock:
        _oom_counts[name] = _oom_counts.pop(name, 0) + 1
        while len(_oom_counts) > MAX_OOM_NAMES:
            del _oom_counts[next(iter(_oom_counts))]


def read_events(stop: threading.Event) -> None:
    """Count the events of one connection until it ends. Blocking."""
    global _following, _resume_from, _stream
    client, stream = runtime.oom_event_stream(_resume_from, timeout=DOCKER_TIMEOUT_SECONDS)
    try:
        _stream = stream
        if stop.is_set():       # stopped while connecting: nothing closed this one
            return
        _following = True
        for event in stream:
            _count(event)
    finally:
        _following = False
        _stream = None
        _resume_from = int(time.time())
        for closeable in (stream, client):
            with contextlib.suppress(Exception):
                closeable.close()


def _follow(stop: threading.Event) -> None:
    """Keep reading the events, reconnecting, until ``stop``."""
    while not stop.is_set():
        try:
            read_events(stop)
        except Exception as e:  # nothing may end the thread
            if not stop.is_set():
                warn_occasionally(logger, "container oom events not followed: %s: %s",
                                  type(e).__name__, e)
        stop.wait(EVENT_RECONNECT_SECONDS)


async def _run() -> None:
    while True:
        try:
            await asyncio.to_thread(check_once)
        except Exception:  # one bad pass must not end the watch
            logger.exception("container watch failed")
        await asyncio.sleep(WATCH_INTERVAL_SECONDS)


_task: Optional[asyncio.Task] = None
_thread: Optional[threading.Thread] = None
_stop_events: Optional[threading.Event] = None


def start() -> None:
    global _task, _thread, _stop_events
    _task = asyncio.create_task(_run())
    _stop_events = threading.Event()
    # Not asyncio.to_thread: the read blocks for as long as nothing is killed.
    _thread = threading.Thread(target=_follow, args=(_stop_events,),
                               name="docker-oom-events", daemon=True)
    _thread.start()


async def stop() -> None:
    if _stop_events is not None:
        _stop_events.set()
    stream = _stream
    if stream is not None:
        with contextlib.suppress(Exception):
            stream.close()
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _task
