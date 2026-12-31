"""Live connections follow changes to access settings and keys.

Access is checked when a connection starts (api/access.py). While the /ws socket or
an event stream stays open, the same checks are made again every LOOK_SECONDS, and it
is closed once they would refuse it. All open connections share one look at
docker/.env and the key file, so more of them do not mean more reads. A file that
cannot be read closes nothing: it counts as last read. A look records no use of a key.
"""

import asyncio
import contextlib
import logging
import time
from typing import Optional

import anyio
from starlette.requests import HTTPConnection

from . import access, keys
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

LOOK_SECONDS = 1.0

# The last event of a stream that is ended here. One plain data line: not a result,
# and no "✓" or "✗", which would say how the run behind the stream ended.
CLOSED_LINE = ("Live view closed: access settings or keys changed. "
               "This does not stop anything that is running.")
_CLOSED_EVENT = f"data: {CLOSED_LINE}\n\n".encode()


class _Look:
    """docker/.env and the keys as they are at one moment."""

    def __init__(self, at: float):
        self.at = at
        self.settings = access.env_file_settings()
        self._lookup = None

    def lookup(self, key: str):
        if self._lookup is None:    # read only when a connection has a key
            self._lookup = keys.lookup_for_open_connections()
        return self._lookup(key)


_look: Optional[_Look] = None


def _refused(connection: HTTPConnection) -> bool:
    """Whether ``connection`` would be refused now."""
    global _look
    now = time.monotonic()
    if _look is None or now - _look.at >= LOOK_SECONDS:
        _look = _Look(now)
    return access.would_refuse(connection, _look.settings, _look.lookup)


async def _until_refused(connection: HTTPConnection) -> None:
    while True:
        # before the first look too, so that a shared one is never older than the
        # connection (it could lack the key the connection came with)
        await asyncio.sleep(LOOK_SECONDS)
        try:
            if _refused(connection):
                return
        except Exception as e:      # says nothing about the caller: look again
            warn_occasionally(logger, "Cannot check an open connection again: %s",
                              type(e).__name__)


def watch_socket(websocket: HTTPConnection) -> "asyncio.Task":
    """Close an accepted /ws once it would be refused, with the code of a refused
    handshake. Nothing can be sent on it from then on. The caller cancels the task
    when the socket ends."""

    async def watch() -> None:
        await _until_refused(websocket)
        logger.info("Closing /ws: it would be refused now")
        with contextlib.suppress(Exception):    # it may be gone already
            await websocket.close(code=1008)

    return asyncio.create_task(watch())


class EventStreams:
    """ASGI middleware that ends a text/event-stream answer once its request would
    be refused.

    The application behind it sees what it sees when the client goes away: the
    stream is cancelled, and a job the stream follows runs on (api/jobs.py)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        watch = None

        with anyio.CancelScope() as stream:
            async def end_when_refused() -> None:
                await _until_refused(HTTPConnection(scope))
                stream.cancel()

            async def watched(message):
                nonlocal watch
                if message["type"] == "http.response.start" and _is_event_stream(message):
                    watch = asyncio.create_task(end_when_refused())
                elif watch is not None and not message.get("more_body"):
                    watch.cancel()      # the last part is on its way: leave it alone
                await send(message)

            try:
                await self.app(scope, receive, watched)
            finally:
                if watch is not None:
                    watch.cancel()

        if stream.cancelled_caught:
            logger.info("Ending the event stream of %s %s: it would be refused now",
                        scope["method"], scope["path"])
            await send({"type": "http.response.body", "body": _CLOSED_EVENT, "more_body": True})
            await send({"type": "http.response.body", "body": b""})


def _is_event_stream(start) -> bool:
    return any(name.lower() == b"content-type" and value.startswith(b"text/event-stream")
               for name, value in start.get("headers", ()))
