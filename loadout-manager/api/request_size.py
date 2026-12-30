"""A size limit for requests (LOADOUT_MAX_REQUEST_MB).

A plain ASGI middleware, so the limit is applied while a request body is being
received. A request whose Content-Length is over the limit is answered 413 at
once. A body without one is counted as it arrives: where it passes the limit
the app is told that the request has ended (http.disconnect, never a body that
looks whole), what the app then answers is dropped, and 413 is sent instead.
An answer that had already started is left to the app: there is no second one.
"""

import logging

from .env_number import env_number
from .errors import error_response
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

_MIB = 1024 * 1024
MAX_REQUEST_BYTES = int(env_number("LOADOUT_MAX_REQUEST_MB", 10,
                                   minimum=1, maximum=1024) * _MIB)

# Routes that check a limit of their own while receiving (api/voice.py).
OWN_LIMIT = frozenset({("POST", "/api/voice/transcribe")})


def _declared_length(scope) -> int:
    for name, value in scope["headers"]:
        if name == b"content-length" and value.isdigit():
            return int(value)
    return 0


class RequestSizeLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or (scope["method"], scope["path"]) in OWN_LIMIT:
            await self.app(scope, receive, send)
            return

        limit = MAX_REQUEST_BYTES
        received = 0
        over = False
        started = False

        async def refuse():
            warn_occasionally(logger, "Refused a request over the size limit of %s bytes "
                              "(LOADOUT_MAX_REQUEST_MB)", limit)
            response = error_response(413, f"Request too large (limit {limit / _MIB:g} MB)")
            await response(scope, receive, send)

        async def counted():
            nonlocal received, over
            if not over:
                message = await receive()
                if message["type"] != "http.request":
                    return message
                received += len(message.get("body", b""))
                if received <= limit:
                    return message
                over = True
            return {"type": "http.disconnect"}

        async def answer(message):
            nonlocal started
            if over and not started:
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        if _declared_length(scope) > limit:
            await refuse()
            return
        try:
            await self.app(scope, counted, answer)
        except Exception:
            # The app's own failure to read a request that was cut off.
            if not over or started:
                raise
        if over and not started:
            await refuse()
