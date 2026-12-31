"""Whether Authentik answers, as itself. Shared by /api/auth/status and
/api/admin/status, so the two cannot disagree."""

import asyncio
import json
import logging
from typing import Dict, Optional, Tuple

import httpx

from .log_limit import warn_occasionally
from .upstream import SSL_CONTEXT

logger = logging.getLogger(__name__)

# Authentik's public configuration: no token needed, and served by the
# application itself, so it also shows that Authentik is past starting up.
# /-/health/live/ is an empty 200, which any server can send.
_CONFIG_PATH = "/api/v3/root/config/"
_TIMEOUT = 5.0              # seconds, for the whole request
_MAX_BYTES = 64 * 1024      # the real answer is well under 1 KiB

UNREACHABLE = "Authentik did not answer; check that it is running"
_STARTING = "Authentik is starting up"
_SERVER_ERROR = ("Authentik answered with a server error; see Authentik's log, then check "
                 "AUTHENTIK_URL")
_NOT_AUTHENTIK = ("The answer was not Authentik's public configuration; check that AUTHENTIK_URL "
                  "leads to Authentik itself, and see Authentik's log")

# {address: the shared reading of it}. One that has ended is not handed out again, unlike the
# container metrics': a sign-in state from before a change would be wrong.
_readings: Dict[str, asyncio.Task] = {}


async def _fetch_config(url: str) -> Tuple[int, Optional[bytes]]:
    """Status and body; the body is None when it is compressed (not asked for, and
    the size limit would count it unpacked) or longer than _MAX_BYTES."""
    async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False,
                                 verify=SSL_CONTEXT) as client:
        async with client.stream("GET", url.rstrip("/") + _CONFIG_PATH,
                                 headers={"Accept": "application/json",
                                          "Accept-Encoding": "identity"}) as response:
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                return response.status_code, None
            body = b""
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > _MAX_BYTES:
                    return response.status_code, None
            return response.status_code, body


def _is_authentik_config(body: bytes) -> bool:
    """The fields every release from 2025.2 to 2026.11 sends."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return False
    return (isinstance(data, dict)
            and isinstance(data.get("error_reporting"), dict)
            and isinstance(data.get("capabilities"), list)
            # type(), as true is an int to isinstance()
            and type(data.get("cache_timeout_flows")) is int
            and type(data.get("cache_timeout_policies")) is int)


async def _read(url: str) -> Tuple[Optional[str], Optional[int]]:
    """One reading, as check() returns it."""
    try:
        status, body = await asyncio.wait_for(_fetch_config(url), _TIMEOUT)
    except Exception as e:
        warn_occasionally(logger, "Authentik status: no answer from %s (%s)",
                          url, str(e) or type(e).__name__)
        return UNREACHABLE, None
    if status == 200 and body is not None and _is_authentik_config(body):
        return None, status
    # Its own router says this until the application is up: 502 in 2025.2, 503 later.
    if status in (502, 503) and body is not None and b"authentik starting" in body:
        return _STARTING, status
    warn_occasionally(logger, "Authentik status: HTTP %s from %s is not Authentik's configuration",
                      status, url)
    return (_SERVER_ERROR if status >= 500 else _NOT_AUTHENTIK), status


async def check(url: str) -> Tuple[Optional[str], Optional[int]]:
    """(None, 200) when Authentik at ``url`` is up. Otherwise a fixed reason,
    without the address, and the HTTP status (None when nothing answered).

    Calls that arrive while ``url`` is being read wait for that one shared reading."""
    reading = _readings.get(url)
    # one of another event loop (tests) cannot be awaited here
    if reading is None or reading.done() or reading.get_loop() is not asyncio.get_running_loop():
        reading = _readings[url] = asyncio.create_task(_read(url))
    return await asyncio.shield(reading)    # a caller that leaves does not end it for the others
