"""Docker's restart count and out-of-memory flag of every container, for /metrics.

No scraped exporter has them: cAdvisor reports no restart count, and its OOM
counter goes away with the cgroup of a container that died. ContainerRestartLoop
and ContainerOOMKilled (configs/prometheus/alerts.yml) read them as
loadout_container_restarts_total and loadout_container_oom_killed.

A background task reads them every WATCH_INTERVAL_SECONDS and /metrics only
reads what it left: a slow or hung Docker daemon must not make the scrape time
out, which would page ServiceDown for loadout-manager. A read older than
STALE_SECONDS is not reported at all (loadout_container_state_available 0,
ContainerStateNoData). Detection only: nothing is ever restarted.
"""

import asyncio
import contextlib
import logging
import time
from typing import Dict, Optional, Tuple

from . import runtime
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

WATCH_INTERVAL_SECONDS = 30.0
DOCKER_TIMEOUT_SECONDS = 10.0
STALE_SECONDS = 120.0       # a few missed reads; one failed read changes nothing

# (time.monotonic() of the last read that worked, what it read)
_snapshot: Optional[Tuple[float, Dict[str, Dict]]] = None


def check_once() -> None:
    """Read Docker once; a failed read keeps the last one. Blocking."""
    global _snapshot
    try:
        read = runtime.restarts_and_oom(timeout=DOCKER_TIMEOUT_SECONDS)
    except runtime.DockerUnavailable as e:
        warn_occasionally(logger, "container restart and OOM state not read: %s", e)
        return
    _snapshot = (time.monotonic(), read)


def states() -> Optional[Dict[str, Dict]]:
    """The last read (see runtime.restarts_and_oom), or None if there is none
    from the last STALE_SECONDS."""
    snapshot = _snapshot
    if snapshot is None or time.monotonic() - snapshot[0] > STALE_SECONDS:
        return None
    return snapshot[1]


async def _run() -> None:
    while True:
        try:
            await asyncio.to_thread(check_once)
        except Exception:  # one bad pass must not end the watch
            logger.exception("container watch failed")
        await asyncio.sleep(WATCH_INTERVAL_SECONDS)


_task: Optional[asyncio.Task] = None


def start() -> None:
    global _task
    _task = asyncio.create_task(_run())


async def stop() -> None:
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _task
