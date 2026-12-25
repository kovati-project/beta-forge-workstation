"""Authentication status API.

Only the sign-in service's status lives here; Settings > Auth shows it. Users
and roles are managed on Admin > Users through api/admin.py (/api/admin/users,
including promote and demote). The /api/auth/users routes that Settings > Auth
used for a second user list were removed (#288).
"""

from typing import Dict
import httpx
from fastapi import APIRouter

try:
    from config import AUTHENTIK_URL, PORT_MAP
except ImportError:
    from ..config import AUTHENTIK_URL, PORT_MAP

router = APIRouter()


@router.get("/auth/status")
async def get_auth_status() -> Dict:
    """Authentik reachability, from its version endpoint.

    ``port`` is the host port compose publishes (PORT_MAP). The services behind
    forward auth are not reported: that is Caddyfile configuration this API
    cannot see.
    """
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(f"{AUTHENTIK_URL}/api/v3/admin/version/")
            if response.status_code == 200:
                return {"running": True, "port": PORT_MAP["authentik"]}
    except Exception:
        pass
    return {"running": False, "port": PORT_MAP["authentik"]}
