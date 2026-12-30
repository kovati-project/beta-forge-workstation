"""Authentication status API.

Only the sign-in service's status lives here; Settings > Auth shows it. Users
and roles are managed on Admin > Users through api/admin.py (/api/admin/users,
including promote and demote). The /api/auth/users routes that Settings > Auth
used for a second user list were removed (#288).
"""

from typing import Dict

from fastapi import APIRouter

try:
    from config import AUTHENTIK_URL, PORT_MAP
except ImportError:
    from ..config import AUTHENTIK_URL, PORT_MAP
try:
    from api import authentik_probe
except ImportError:
    from . import authentik_probe

router = APIRouter()


@router.get("/auth/status")
async def get_auth_status() -> Dict:
    """Whether Authentik answers, as itself.

    ``running`` is true only for Authentik's own public configuration; otherwise
    ``reason`` says what was wrong, without the internal address. ``port`` is the
    host port compose publishes (PORT_MAP). The services behind forward auth are
    not reported: that is Caddyfile configuration this API cannot see.
    """
    reason, _ = await authentik_probe.check(AUTHENTIK_URL)
    if reason is None:
        return {"running": True, "port": PORT_MAP["authentik"]}
    return {"running": False, "port": PORT_MAP["authentik"], "reason": reason}
