"""Authentication status API.

Only the sign-in service's status lives here; Settings > Auth shows it. Users
and roles are managed on Admin > Users through api/admin.py (/api/admin/users,
including promote and demote). The /api/auth/users routes that Settings > Auth
used for a second user list were removed (#288).
"""

import asyncio
import json
import logging
from typing import Dict, Optional, Tuple

import httpx
from fastapi import APIRouter

try:
    from config import AUTHENTIK_URL, PORT_MAP
except ImportError:
    from ..config import AUTHENTIK_URL, PORT_MAP
try:
    from api.log_limit import warn_occasionally
except ImportError:
    from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

router = APIRouter()

# Authentik's public configuration: no token needed, and served by the
# application itself, so it also shows that Authentik is past starting up.
# /-/health/live/ is an empty 200, which any server can send.
_CONFIG_PATH = "/api/v3/root/config/"
_TIMEOUT = 5.0              # seconds, for the whole request
_MAX_BYTES = 64 * 1024      # the real answer is well under 1 KiB

_UNREACHABLE = "Authentik did not answer; check that it is running"
_STARTING = "Authentik is starting up"
_NOT_AUTHENTIK = ("The answer was not Authentik's public configuration; check that AUTHENTIK_URL "
                  "leads to Authentik itself, and see Authentik's log")


async def _fetch_config() -> Tuple[int, Optional[bytes]]:
    """Status and body; the body is None when it is longer than _MAX_BYTES."""
    async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False) as client:
        async with client.stream("GET", f"{AUTHENTIK_URL}{_CONFIG_PATH}",
                                 headers={"Accept": "application/json",
                                          "Accept-Encoding": "identity"}) as response:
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
            and isinstance(data.get("cache_timeout_flows"), int)
            and isinstance(data.get("cache_timeout_policies"), int))


async def _problem() -> Optional[str]:
    """Why Authentik does not count as running, or None when it does."""
    try:
        status, body = await asyncio.wait_for(_fetch_config(), _TIMEOUT)
    except Exception as e:
        warn_occasionally(logger, "Authentik status: no answer from %s (%s)",
                          AUTHENTIK_URL, type(e).__name__)
        return _UNREACHABLE
    if status == 200 and body is not None and _is_authentik_config(body):
        return None
    # Its own router says this until the application is up: 502 in 2025.2, 503 later.
    if status in (502, 503) and body is not None and b"authentik starting" in body:
        return _STARTING
    warn_occasionally(logger, "Authentik status: HTTP %s from %s is not Authentik's configuration",
                      status, AUTHENTIK_URL)
    return _NOT_AUTHENTIK


@router.get("/auth/status")
async def get_auth_status() -> Dict:
    """Whether Authentik answers, as itself.

    ``running`` is true only for Authentik's own public configuration; otherwise
    ``reason`` says what was wrong, without the internal address. ``port`` is the
    host port compose publishes (PORT_MAP). The services behind forward auth are
    not reported: that is Caddyfile configuration this API cannot see.
    """
    reason = await _problem()
    if reason is None:
        return {"running": True, "port": PORT_MAP["authentik"]}
    return {"running": False, "port": PORT_MAP["authentik"], "reason": reason}
