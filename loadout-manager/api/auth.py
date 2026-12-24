"""Authentication and user management API endpoints.

Users and roles live in Authentik. These endpoints reuse admin.py's Authentik
client: the user list is read from Authentik, and promote / demote / delete act
on Authentik and are verified afterwards. "Admin" means membership of an
Authentik superuser group (is_superuser), which is how Authentik itself grants
admin rights.
"""

import logging
import os
from typing import Dict, List
import httpx
from fastapi import APIRouter, HTTPException

logger = logging.getLogger(__name__)

try:
    from config import AUTHENTIK_URL, PORT_MAP
except ImportError:
    from ..config import AUTHENTIK_URL, PORT_MAP

from . import admin as admin_api

router = APIRouter()

# The superuser group promote adds users to. Authentik's built-in admin group is
# "authentik Admins"; set AUTHENTIK_ADMIN_GROUP if yours is named differently. If
# the name matches no superuser group and there is exactly one superuser group,
# that one is used.
ADMIN_GROUP = os.getenv("AUTHENTIK_ADMIN_GROUP", "authentik Admins")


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


def _role(user: Dict) -> str:
    return "admin" if user.get("is_superuser") else "user"


def _user_row(user: Dict) -> Dict:
    return {
        "id": str(user["pk"]),
        "username": user.get("username"),
        "name": user.get("name"),
        "email": user.get("email"),
        "last_login": user.get("last_login"),
        "is_active": user.get("is_active", True),
        "role": _role(user),
        "groups": user.get("group_names", []),
        "type": user.get("type"),
    }


def _unavailable(reason: str) -> Dict:
    return {"available": False, "reason": reason, "users": []}


@router.get("/auth/users")
async def get_auth_users() -> Dict:
    """Users from Authentik, or ``{"available": false, "reason": ...}``."""
    if not admin_api._token():
        return _unavailable("AUTHENTIK_TOKEN is not configured (set it under Settings)")
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            users = await admin_api._fetch_paged(client, "/api/v3/core/users/",
                                                 {"include_groups": "true"})
            users = await admin_api._annotate_users(client, users)
    except admin_api.AuthentikError as e:
        return _unavailable(str(e))
    except HTTPException as e:
        return _unavailable(str(e.detail))
    except Exception as e:
        logger.error("Authentik is unreachable: %s", e or type(e).__name__)
        return _unavailable("Authentik is unreachable")
    return {"available": True, "users": [_user_row(u) for u in users], "count": len(users)}


# ── promote / demote / delete (Authentik group membership) ──────────────────

def _user_pk(user_id: str) -> int:
    try:
        return int(user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Authentik user ids are integers, got {user_id!r}")


def _require_token() -> None:
    if not admin_api._token():
        raise HTTPException(status_code=503, detail="AUTHENTIK_TOKEN is not configured")


async def _superuser_groups(client: httpx.AsyncClient) -> List[Dict]:
    return [g for g in await admin_api._fetch_groups(client) if g.get("is_superuser")]


async def _active_admin_pks(client: httpx.AsyncClient, groups: List[Dict]) -> set:
    """pks of the active users who are members of any of the superuser ``groups``."""
    pks = set()
    for g in groups:
        resp = await client.get(f"{admin_api.AUTHENTIK_URL}/api/v3/core/groups/{g['pk']}/",
                                headers=admin_api._auth_headers(), params={"include_users": "true"})
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Authentik group lookup failed: {resp.status_code}")
        pks.update(u["pk"] for u in resp.json().get("users_obj") or [] if u.get("is_active", True))
    return pks


def _admin_target(groups: List[Dict]) -> Dict:
    named = [g for g in groups if g.get("name") == ADMIN_GROUP]
    if named:
        return named[0]
    if len(groups) == 1:
        return groups[0]
    if not groups:
        detail = "Authentik has no superuser group, so there is no admin role to promote into"
    else:
        detail = (f"No Authentik superuser group is named {ADMIN_GROUP!r} and {len(groups)} "
                  "superuser groups exist; set AUTHENTIK_ADMIN_GROUP to the one users "
                  "should be promoted into")
    raise HTTPException(status_code=409, detail=detail)


def _current_groups(user: Dict) -> List[str]:
    return [str(pk) for pk in user.get("groups") or []]


async def _guard_last_admin(client: httpx.AsyncClient, pk: int, groups: List[Dict], action: str) -> None:
    """Refuse to remove the only active admin: nobody would be left to undo it."""
    if not (await _active_admin_pks(client, groups) - {pk}):
        raise HTTPException(status_code=409, detail=f"User {pk} is the only active admin; "
                                                    f"{action} would leave Authentik without one")


def _unreachable(e: Exception) -> HTTPException:
    # The exception text names the internal Authentik URL; it goes to the log only.
    logger.error("Authentik is unreachable: %s", e or type(e).__name__, exc_info=e)
    return HTTPException(status_code=502, detail="Authentik is unreachable; see the loadout-manager log")


@router.post("/auth/users/{user_id}/promote")
async def promote_user(user_id: str) -> Dict:
    """Make the user an admin by adding them to the Authentik superuser group."""
    pk = _user_pk(user_id)
    _require_token()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            user = await admin_api._get_user(client, pk)
            if user.get("is_superuser"):
                return {"status": "unchanged", "user_id": user_id, "role": "admin",
                        "detail": "already an admin"}
            target = _admin_target(await _superuser_groups(client))
            current = _current_groups(user)
            await admin_api._set_user_groups(client, pk, current, current + [str(target["pk"])])
            if not (await admin_api._get_user(client, pk)).get("is_superuser"):
                raise HTTPException(status_code=502, detail=f"Added user {pk} to {target['name']!r} "
                                                            "but Authentik does not report them as an admin")
            return {"status": "promoted", "user_id": user_id, "role": "admin", "group": target["name"]}
    except httpx.HTTPError as e:
        raise _unreachable(e)


@router.post("/auth/users/{user_id}/demote")
async def demote_user(user_id: str) -> Dict:
    """Remove the user from every Authentik superuser group."""
    pk = _user_pk(user_id)
    _require_token()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            user = await admin_api._get_user(client, pk)
            groups = await _superuser_groups(client)
            su_pks = {str(g["pk"]) for g in groups}
            current = _current_groups(user)
            if not [g for g in current if g in su_pks]:
                if user.get("is_superuser"):
                    raise HTTPException(status_code=409, detail=(
                        f"User {pk} is an admin through a parent group, not a direct membership; "
                        "change it in Authentik"))
                return {"status": "unchanged", "user_id": user_id, "role": "user",
                        "detail": "not an admin"}
            await _guard_last_admin(client, pk, groups, "demoting them")
            await admin_api._set_user_groups(client, pk, current,
                                             [g for g in current if g not in su_pks])
            if (await admin_api._get_user(client, pk)).get("is_superuser"):
                raise HTTPException(status_code=502, detail=f"Removed user {pk} from the superuser "
                                                            "group(s) but Authentik still reports them as an admin")
            return {"status": "demoted", "user_id": user_id, "role": "user"}
    except httpx.HTTPError as e:
        raise _unreachable(e)


@router.delete("/auth/users/{user_id}")
async def delete_user(user_id: str) -> Dict:
    """Delete the user from Authentik (refused for the only active admin)."""
    pk = _user_pk(user_id)
    _require_token()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            user = await admin_api._get_user(client, pk)
            if user.get("is_superuser"):
                await _guard_last_admin(client, pk, await _superuser_groups(client), "deleting them")
            resp = await client.delete(f"{admin_api.AUTHENTIK_URL}/api/v3/core/users/{pk}/",
                                       headers=admin_api._auth_headers())
            if resp.status_code != 204:
                raise HTTPException(status_code=502, detail=f"Authentik delete failed: {resp.status_code}")
            return {"status": "deleted", "user_id": user_id}
    except httpx.HTTPError as e:
        raise _unreachable(e)
