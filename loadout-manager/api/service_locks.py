"""One lifecycle action at a time per service (container).

Every path of this API that starts, stops, restarts or recreates a single
service claims its container here first. A second action on a claimed one is
refused (409), except where it follows a change already written to docker/.env,
which waits instead:

    api/services.py       POST /api/services/{name}/start|stop      refuses
    api/operations.py     POST /api/operations/restart-service      refuses
    api/stack.py          rollback (with its lock-step companions)  refuses
    api/stack.py          stack update, one service at a time       skips it
                          (with its lock-step companions)
    api/secrets.py        recreate_consumers (rotation, config)     waits
    api/whisper_watch.py  automatic restart                         holds back

Not covered: loadout switches and POST /stop, which act on whole stacks (GPU
services are kept out of them by the maintenance claim), and anything run on the
host (the scripts, a shell).

The claims live in this process. That is enough because loadout-manager is one
uvicorn process (the Dockerfile's CMD has no --workers and compose sets no
WEB_CONCURRENCY; the switch slot and the stack lock rely on that too), and every
claim is made on the event loop with no await between the check and the set.

An action keeps its claim as long as its command runs. A client that goes away
does not cancel it (run() here, api/progress.py and the stack update's apply make
it a task of its own; a plain request handler is not cancelled for that), and a
cancellation that does come stops the command first (secrets.stop_process).

What else these paths take, in the order they take it:

    stack update, rollback     stack lock (stack._stack_lock), maintenance claim, claims
    start, stop                maintenance claim (GPU services only), claim
    Operations restart         claim, maintenance claim, restart lock (operations._restart_lock)
    recreate after a change    rotation slot or maintenance claim, claim
    whisper watch              maintenance claim, claim

The switch/rotation slot, the maintenance claims (main._claim_*) and claim()
refuse instead of waiting, so their order cannot deadlock. What waits is the
stack lock, the restart lock and claim_when_free(). Only update and rollback
take the stack lock, before anything else. A holder of the restart lock waits
for none of these. Only secrets.recreate_consumers uses claim_when_free(),
holding the rotation slot or its maintenance claim but no other claim, since it
takes its consumers one at a time. So no cycle.

Some holders wait for a database or Redis to get healthy (db_gate: a start, the
stack update, rollback, restart, recreate_consumers). That is not a lock, and
nothing needed to make one healthy is held by them: starting or restarting a
database claims only its own container, which is never the one waiting.
"""

import asyncio
import contextlib
import logging
from typing import Awaitable, Callable, Dict, List, Optional, Tuple


from . import errors

logger = logging.getLogger(__name__)

# container name -> (the claim's token, the action that holds it)
_claims: Dict[str, Tuple[object, str]] = {}
_DETACHED: set = set()   # strong refs so detached actions are not garbage collected
# Called with the containers of every claim (api/switch_outcome.py).
listeners: List[Callable[[Tuple[str, ...]], None]] = []

POLL_SECONDS = 0.5
_sleep = asyncio.sleep


def current(container: str) -> Optional[str]:
    """The action running on a container, or None."""
    held_by = _claims.get(container)
    return held_by[1] if held_by else None


def actions() -> List[str]:
    """The actions running now, one per claimed container. Safe from a worker
    thread: list() takes the claims in one step."""
    return [action for _, action in list(_claims.values())]


def same_claim(one: str, other: str) -> bool:
    """Whether one claim() holds both containers."""
    held_by = _claims.get(one)
    return held_by is not None and _claims.get(other, (None, None))[0] is held_by[0]


def claim(action: str, *containers: str, name: Optional[str] = None) -> Callable[[], None]:
    """Claim every container, or none of them: 409 when one is busy, naming it
    (``name`` if given) and what is running. Returns the release function.
    ``action`` is a phrase such as "a restart"."""
    for container in containers:
        running = current(container)
        if running:
            raise errors.busy(f"{name or container} is busy: {running} is in progress. "
                              f"Try again when it has finished.")
    token = object()
    for container in containers:
        _claims[container] = (token, action)
    for listener in listeners:
        try:
            listener(containers)
        except Exception:       # must not leave the claim held with no release
            logger.exception("A listener for service claims failed")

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
