"""Progress lines for an action that answers with one JSON object.

Rollback, Operations restart and a service start can wait minutes for a database
(db_gate). A client that sends ``Accept: text/event-stream`` gets that wait as it
happens, as the ``data:`` lines of POST /api/stack/update. Any other client gets
what it got before.

The stream only starts when there is something to show: an action that ends, or
is refused, without waiting answers with the same JSON and status code either way.
A stream is HTTP 200 once it starts, so its last event carries the outcome:

    event: result
    data: {"status": 200, "body": {...}}
    data: {"status": 409, "detail": {"message": "..."}}      (one of the two)
"""

import asyncio
import json
import logging
from pathlib import Path
from typing import Awaitable, Callable, Dict, Optional

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from . import db_gate
from . import errors
from .envfile import EnvPendingError, EnvUncheckedError, EnvUnreadableError

logger = logging.getLogger(__name__)

EVENT_STREAM = "text/event-stream"
Report = Callable[[str], None]

_running: set = set()   # strong refs: the loop keeps only weak ones


async def wait_for_databases(compose_dir: Path, compose_file: str, service: str,
                             report: Optional[Report], then: str) -> Optional[db_gate.Held]:
    """db_gate.held_back, with ``then`` as a last progress line when
    a wait that was reported ends well, so the stream does not keep saying
    "waiting" while the action itself runs."""
    if report is None:
        return await db_gate.held_back(compose_dir, compose_file, service)
    waited = False

    def note(line: str) -> None:
        nonlocal waited
        waited = True
        report(line)

    held = await db_gate.held_back(compose_dir, compose_file, service, note)
    if waited and not held:
        report(then)
    return held


def _finished(task: "asyncio.Task") -> None:
    _running.discard(task)
    if task.cancelled():
        return
    # read here too: nothing else does when the client has gone away
    error = task.exception()
    if error is not None and not isinstance(error, (HTTPException, EnvPendingError)):
        # the type only: the text can quote compose or docker/.env (service_locks.py)
        logger.error("A streamed action failed: %s", type(error).__name__)


def _outcome(task: "asyncio.Task") -> Dict:
    try:
        try:
            return {"status": 200, "body": task.result()}
        except EnvPendingError as e:
            raise errors.env_write_pending(e)
        except (EnvUnreadableError, EnvUncheckedError) as e:    # fixed texts, as errors.install
            raise errors.unavailable(str(e))
    except HTTPException as e:
        return {"status": e.status_code, "detail": errors.normalize_detail(e.detail, e.status_code)}
    except Exception:
        # logged by _finished; the text can name paths, so it stays out
        return {"status": 500, "detail": {"message": errors.INTERNAL_ERROR_MESSAGE}}


async def respond(request: Optional[Request],
                  action: Callable[[Optional[Report]], Awaitable[Dict]]):
    """The answer of ``action(report)``: what it returns or raises, or, for a
    client that asked for it and once ``report`` has been called, a stream.

    A streamed action is a task of its own, so a client that goes away stops only
    the stream, never the action half way (the same as for a JSON answer)."""
    if request is None or EVENT_STREAM not in request.headers.get("accept", ""):
        return await action(None)

    lines: asyncio.Queue = asyncio.Queue()
    task = asyncio.ensure_future(action(lines.put_nowait))
    _running.add(task)
    task.add_done_callback(_finished)
    task.add_done_callback(lambda _: lines.put_nowait(None))
    first = await lines.get()
    if first is None:   # it ended without reporting anything
        return task.result()

    async def events():
        line = first
        while line is not None:
            yield f"data: {line}\n\n"
            line = await lines.get()
        yield f"event: result\ndata: {json.dumps(_outcome(task))}\n\n"

    return StreamingResponse(events(), media_type=EVENT_STREAM)
