"""One lifecycle action at a time per service (container).

Every path of this API that starts, stops, restarts or recreates a single
service claims its container here first. A second action on a claimed one is
refused (409), except where it follows a change already written to docker/.env,
which waits instead:

    api/services.py       POST /api/services/{name}/start|stop      refuses
    api/operations.py     POST /api/operations/restart-service      refuses
    api/stack.py          rollback (with its lock-step companions)  refuses
    api/stack.py          stack update, one service at a time       skips it
    api/secrets.py        recreate after a rotation/config change   waits
    api/whisper_watch.py  automatic restart                         holds back

Not covered: loadout switches and POST /stop, which act on whole stacks (GPU
services are kept out of them by the maintenance claim), and anything run on the
host (the scripts, a shell).

The claims live in this process. That is enough because loadout-manager is one
uvicorn process (the Dockerfile's CMD has no --workers and compose sets no
WEB_CONCURRENCY; the switch slot and the stack lock rely on that too), and every
claim is made on the event loop with no await between the check and the set.

Lock order, outermost first:

    1. the stack update/rollback lock      (stack._stack_lock)
    2. the switch/rotation slot, or a maintenance claim   (main._claim_*)
    3. the claims here

No holder of a claim here goes on to wait for 1 or 2. Only the recreate after a
rotation or config change waits for a claim: it holds 2 but no other claim while
it does, and whoever it waits for already has all it needs. So no cycle.
"""

import asyncio
import contextlib
import logging
from typing import Awaitable, Callable, Dict, Optional, Tuple

from fastapi import HTTPException

try:
    from config import SERVICE_MAP, COMPOSE_FILES, COMPOSE_SERVICE_NAME
except ImportError:
    from ..config import SERVICE_MAP, COMPOSE_FILES, COMPOSE_SERVICE_NAME

logger = logging.getLogger(__name__)

# container name -> (the claim's token, the action that holds it)
_claims: Dict[str, Tuple[object, str]] = {}
_DETACHED: set = set()   # strong refs so detached actions are not garbage collected

POLL_SECONDS = 0.5
_sleep = asyncio.sleep


def container_of(compose_file: str, service: str) -> str:
    """The container of a compose service (``redis`` of compose.auth.yml is
    ``authentik-redis``); the service name for one SERVICE_MAP does not list."""
    return next((c for n, c in SERVICE_MAP.items()
                 if COMPOSE_FILES.get(n) == compose_file
                 and COMPOSE_SERVICE_NAME.get(n, c) == service), service)


def current(container: str) -> Optional[str]:
    """The action running on a container, or None."""
    held_by = _claims.get(container)
    return held_by[1] if held_by else None


def claim(action: str, *containers: str, name: Optional[str] = None) -> Callable[[], None]:
    """Claim every container, or none of them: 409 when one is busy, naming it
    (``name`` if given) and what is running. Returns the release function.
    ``action`` is a phrase such as "a restart"."""
    for container in containers:
        running = current(container)
        if running:
            raise HTTPException(
                status_code=409,
                detail=f"{name or container} is busy: {running} is in progress. "
                       f"Try again when it has finished.")
    token = object()
    for container in containers:
        _claims[container] = (token, action)

    def release() -> None:
        for container in containers:
            if _claims.get(container, (None, None))[0] is token:
                del _claims[container]
    return release


@contextlib.contextmanager
def held(action: str, *containers: str):
    """claim() for the length of a ``with`` block."""
    release = claim(action, *containers)
    try:
        yield
    finally:
        release()


async def claim_when_free(action: str, container: str, timeout: float,
                          name: Optional[str] = None) -> Callable[[], None]:
    """claim(), waiting up to ``timeout`` seconds for a busy container first."""
    waited = 0.0
    while current(container) and waited < timeout:
        await _sleep(POLL_SECONDS)
        waited += POLL_SECONDS
    return claim(action, container, name=name)


async def run(action: str, container: str, work: Callable[[], Awaitable],
              name: Optional[str] = None, done: Optional[Callable[[], None]] = None):
    """Run ``work()`` holding the container's claim.

    The work is a task of its own that the request only waits for: a request
    that is cancelled (client gone) does not stop a Docker call already made in
    a thread or a compose process, so the claim is released when the work ends,
    however it ends, not when the request does. ``done`` is called then too, or
    at once when the claim is refused."""
    try:
        release = claim(action, container, name=name)
    except BaseException:
        if done:
            done()
        raise

    def finish(_task) -> None:
        release()
        if done:
            done()

    task = asyncio.ensure_future(work())
    _DETACHED.add(task)
    task.add_done_callback(finish)     # before shield's: released before the answer
    task.add_done_callback(_DETACHED.discard)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        def report(t) -> None:
            if not t.cancelled() and t.exception() is not None:
                # the type only: the text can quote compose or docker/.env
                logger.warning("%s of %s failed after the request was cancelled: %s",
                               action, name or container, type(t.exception()).__name__)
        task.add_done_callback(report)
        raise
