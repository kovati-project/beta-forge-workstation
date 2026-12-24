"""
Admin API - Authentication & User Management
Endpoints for Authentik integration and admin operations
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Dict, List, Optional
import logging
import asyncio
import httpx
import os
from pathlib import Path

logger = logging.getLogger(__name__)

from . import access
from .envfile import read_env

router = APIRouter(tags=["admin"])

AUTHENTIK_URL = os.getenv("AUTHENTIK_URL", "http://host.docker.internal:9080")
AUTHENTIK_TOKEN = os.getenv("AUTHENTIK_TOKEN", "")
# `reason` of the {"available": false} answers when there is no token.
_NO_TOKEN = "AUTHENTIK_TOKEN is not configured (set it under Settings)"


def _token() -> str:
    """The Authentik API token: docker/.env, else the start-up environment.

    docker/.env is read on every call and wins when it has the key (even
    empty), as in traces.py: a token changed or cleared on the Settings page
    applies without recreating loadout-manager, whose start-up environment
    still holds the old value (#289).
    """
    env_file = Path(os.getenv("ENV_FILE", "/compose/.env"))
    try:
        file_env = read_env(env_file)
    except OSError:
        file_env = {}
    if "AUTHENTIK_TOKEN" in file_env:
        return file_env["AUTHENTIK_TOKEN"].strip().strip('"').strip("'")
    return AUTHENTIK_TOKEN

# Upper bound on pages followed when listing every group (Authentik pages at 100).
_MAX_PAGES = 50


def _auth_headers():
    token = _token()
    if not token:
        raise HTTPException(status_code=503, detail="AUTHENTIK_TOKEN not configured")
    return {"Authorization": f"Bearer {token}"}


class UserCreate(BaseModel):
    username: str
    email: str
    password: str
    name: Optional[str] = ""
    # Authentik groups to put the user in, by name ("Developer") or pk (UUID).
    groups: Optional[List[str]] = None


class UserUpdate(BaseModel):
    email: Optional[str] = None
    name: Optional[str] = None
    is_active: Optional[bool] = None
    # Replaces the user's group membership (names or pks); [] removes every
    # group, None leaves membership untouched.
    groups: Optional[List[str]] = None


# ── Authentik group helpers ─────────────────────────────────────────────────

async def _fetch_groups(client: httpx.AsyncClient) -> List[Dict]:
    """Every Authentik group (all pages), without the member lists."""
    groups: List[Dict] = []
    page = 1
    for _ in range(_MAX_PAGES):
        resp = await client.get(
            f"{AUTHENTIK_URL}/api/v3/core/groups/",
            headers=_auth_headers(),
            params={"include_users": "false", "ordering": "name", "page": page},
        )
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Authentik group listing failed: {resp.status_code}")
        data = resp.json()
        groups.extend(data.get("results", []))
        page = (data.get("pagination") or {}).get("next") or 0
        if not page:
            break
    return groups


async def _resolve_groups(client: httpx.AsyncClient, refs: List[str]) -> List[str]:
    """Map group names or pks to pks. Unknown references are a 400."""
    groups = await _fetch_groups(client)
    by_pk = {str(g["pk"]): str(g["pk"]) for g in groups}
    by_name = {g["name"]: str(g["pk"]) for g in groups}
    pks: List[str] = []
    unknown: List[str] = []
    for ref in refs:
        pk = by_pk.get(str(ref)) or by_name.get(ref)
        if pk is None:
            unknown.append(ref)
        elif pk not in pks:
            pks.append(pk)
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown Authentik group(s): {', '.join(unknown)}")
    return pks


async def _get_user(client: httpx.AsyncClient, user_id: int) -> Dict:
    resp = await client.get(
        f"{AUTHENTIK_URL}/api/v3/core/users/{user_id}/",
        headers=_auth_headers(),
        params={"include_groups": "true"},
    )
    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail=f"User {user_id} not found")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Authentik user lookup failed: {resp.status_code}")
    return resp.json()


async def _set_user_groups(client: httpx.AsyncClient, user_id: int, current: List[str], wanted: List[str]):
    """Move a user from ``current`` to ``wanted`` group pks via add_user/remove_user."""
    current_set = {str(pk) for pk in current}
    changes = [("add_user", pk) for pk in wanted if pk not in current_set]
    changes += [("remove_user", pk) for pk in sorted(current_set - set(wanted))]
    for action, pk in changes:
        resp = await client.post(
            f"{AUTHENTIK_URL}/api/v3/core/groups/{pk}/{action}/",
            headers=_auth_headers(),
            json={"pk": user_id},
        )
        if resp.status_code not in (200, 204):
            raise HTTPException(
                status_code=502,
                detail=f"Authentik {action} failed for group {pk}: {resp.status_code}",
            )


def _with_group_names(user: Dict, names_by_pk: Optional[Dict[str, str]] = None) -> Dict:
    """Add ``group_names`` to an Authentik user (from groups_obj, else the pk map)."""
    groups_obj = user.get("groups_obj")
    if groups_obj is not None:
        names = [g.get("name") for g in groups_obj if g.get("name")]
    else:
        lookup = names_by_pk or {}
        names = [lookup.get(str(pk), str(pk)) for pk in user.get("groups") or []]
    return {**user, "group_names": sorted(names)}


async def _annotate_users(client: httpx.AsyncClient, users: List[Dict]) -> List[Dict]:
    """``_with_group_names`` for each user; fetches the group list only if some
    user came back without ``groups_obj``."""
    names_by_pk = None
    if any(u.get("groups_obj") is None and u.get("groups") for u in users):
        names_by_pk = {str(g["pk"]): g["name"] for g in await _fetch_groups(client)}
    return [_with_group_names(u, names_by_pk) for u in users]


def _group_summary(group: Dict) -> Dict:
    return {
        "pk": group.get("pk"),
        "name": group.get("name"),
        "is_superuser": bool(group.get("is_superuser")),
        "parent_name": group.get("parent_name"),
    }

@router.get("/admin/status")
async def get_admin_status():
    """Check that the admin API is usable: Authentik is live AND we hold a token.

    200 {"authentik": "ready"} only when both hold. Otherwise 503 with
    detail.authentik saying which part is missing, so "Authentik is down" and
    "AUTHENTIK_TOKEN is not set" are not confused:
      "unreachable"          the health endpoint could not be reached
      "not_ready"            it answered, but not 204
      "token_not_configured" Authentik is live; there is no API token
    """
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{AUTHENTIK_URL}/-/health/live/")
    except Exception as e:
        logger.error("Authentik health check failed: %s", e or type(e).__name__)
        raise HTTPException(status_code=503, detail={
            "authentik": "unreachable",
            "url": AUTHENTIK_URL,
            "message": "Authentik is unreachable",
        })
    if resp.status_code != 204:
        raise HTTPException(status_code=503, detail={
            "authentik": "not_ready",
            "url": AUTHENTIK_URL,
            "message": f"Authentik is not ready (health check returned {resp.status_code})",
        })
    if not _token():
        raise HTTPException(status_code=503, detail={
            "authentik": "token_not_configured",
            "url": AUTHENTIK_URL,
            "message": "Authentik is running but AUTHENTIK_TOKEN is not configured "
                       "(set it under Settings, or in docker/.env)",
        })
    return {"authentik": "ready", "url": AUTHENTIK_URL, "token_configured": True}

@router.get("/admin/groups")
async def list_groups():
    """List Authentik groups (the roles that can be assigned to users)."""
    if not _token():
        return _unavailable(_NO_TOKEN, groups=[])

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            groups = [_group_summary(g) for g in await _fetch_groups(client)]
            return {"groups": groups, "count": len(groups)}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Authentik group listing failed")
        raise HTTPException(status_code=500, detail="Group listing failed; see the loadout-manager log")


@router.get("/admin/users")
async def list_users():
    """List users via Authentik API, each with its group names."""
    if not _token():
        return _unavailable(_NO_TOKEN, users=[], count=0)

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{AUTHENTIK_URL}/api/v3/core/users/",
                headers=_auth_headers(),
                params={"include_groups": "true"},
            )
            if resp.status_code == 200:
                data = resp.json()
                users = await _annotate_users(client, data.get("results", []))
                return {"users": users, "count": data.get("pagination", {}).get("count", 0)}
            raise HTTPException(status_code=502, detail=f"Authentik returned {resp.status_code}")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Authentik user listing failed")
        raise HTTPException(status_code=500, detail="User listing failed; see the loadout-manager log")


@router.get("/admin/users/{user_id}")
async def get_user(user_id: int):
    """Get one Authentik user, with its group names."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            user = await _get_user(client, user_id)
            return (await _annotate_users(client, [user]))[0]
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Authentik get user %s failed", user_id)
        raise HTTPException(status_code=500, detail="Could not read the user; see the loadout-manager log")


@router.post("/admin/users")
async def create_user(payload: UserCreate):
    """Create a new user in Authentik, optionally in some groups."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            # Resolve groups first so an unknown name fails before anything is created.
            group_pks = await _resolve_groups(client, payload.groups) if payload.groups else []

            resp = await client.post(
                f"{AUTHENTIK_URL}/api/v3/core/users/",
                headers=_auth_headers(),
                json={
                    "username": payload.username,
                    "email": payload.email,
                    "name": payload.name or payload.username,
                    "is_active": True,
                    "groups": [],
                    "attributes": {},
                },
            )
            if resp.status_code not in (200, 201):
                detail = resp.json() if resp.content else resp.status_code
                raise HTTPException(status_code=502, detail=f"Authentik create failed: {detail}")

            created = resp.json()

            # Set password via separate endpoint
            pw_resp = await client.post(
                f"{AUTHENTIK_URL}/api/v3/core/users/{created['pk']}/set_password/",
                headers=_auth_headers(),
                json={"password": payload.password},
            )
            if pw_resp.status_code not in (200, 204):
                raise HTTPException(status_code=502, detail="User created but password set failed")

            if not group_pks:
                return _with_group_names(created)

            try:
                await _set_user_groups(client, created["pk"], [], group_pks)
            except HTTPException as e:
                raise HTTPException(status_code=502, detail=f"User created but group assignment failed: {e.detail}")
            user = await _get_user(client, created["pk"])
            return (await _annotate_users(client, [user]))[0]
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Authentik create user failed")
        raise HTTPException(status_code=500, detail="Could not create the user; see the loadout-manager log")


@router.patch("/admin/users/{user_id}")
async def update_user(user_id: int, payload: UserUpdate):
    """Update a user in Authentik (email, name, active status, group membership).

    ``groups`` replaces the membership: missing groups are added with
    add_user/, extra ones removed with remove_user/.
    """
    update_body = {k: v for k, v in payload.model_dump(exclude={"groups"}).items() if v is not None}
    if not update_body and payload.groups is None:
        raise HTTPException(status_code=400, detail="No fields to update")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            # Resolve before writing anything, so an unknown group changes nothing.
            group_pks = await _resolve_groups(client, payload.groups) if payload.groups else []

            if update_body:
                resp = await client.patch(
                    f"{AUTHENTIK_URL}/api/v3/core/users/{user_id}/",
                    headers=_auth_headers(),
                    json=update_body,
                )
                if resp.status_code != 200:
                    raise HTTPException(status_code=502, detail=f"Authentik update failed: {resp.status_code}")
                user = resp.json()
            else:
                user = await _get_user(client, user_id)

            if payload.groups is not None:
                await _set_user_groups(client, user_id, user.get("groups") or [], group_pks)
                user = await _get_user(client, user_id)

            return (await _annotate_users(client, [user]))[0]
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Authentik update user %s failed", user_id)
        raise HTTPException(status_code=500, detail="Could not update the user; see the loadout-manager log")


@router.delete("/admin/users/{user_id}")
async def delete_user(user_id: int):
    """Delete a user from Authentik."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.delete(
                f"{AUTHENTIK_URL}/api/v3/core/users/{user_id}/",
                headers=_auth_headers(),
            )
            if resp.status_code == 204:
                return {"status": "deleted", "user_id": user_id}
            raise HTTPException(status_code=502, detail=f"Authentik delete failed: {resp.status_code}")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Authentik delete user %s failed", user_id)
        raise HTTPException(status_code=500, detail="Could not delete the user; see the loadout-manager log")

# ── Read-only Authentik views: real data, or {"available": false, "reason": ...} ──
#
# These used to return hand-written entries (a fake admin@example.com, stub
# redirect URIs, 2026-06-06 log lines). Now each is read from Authentik, or says
# why it cannot be (#124). They answer 200 with ``available: false`` rather than
# an error status: "no token yet" and "Authentik is down" are states the panel
# shows, not failures of this API.

def _unavailable(reason: str, **empty) -> Dict:
    return {"available": False, "reason": reason, **empty}


def _authentik_problem(resp: httpx.Response, what: str) -> str:
    if resp.status_code in (401, 403):
        return f"Authentik rejected the API token reading {what} (HTTP {resp.status_code})"
    return f"Authentik returned HTTP {resp.status_code} reading {what}"


class AuthentikError(Exception):
    """Authentik answered, but not with data; str(exc) is the reason to show."""


async def _fetch_paged(client: httpx.AsyncClient, path: str, params: Optional[Dict] = None) -> List[Dict]:
    """Every result of a paginated Authentik list endpoint. Raises
    ``AuthentikError`` (with a reason) on a non-200 answer."""
    results: List[Dict] = []
    page = 1
    for _ in range(_MAX_PAGES):
        resp = await client.get(f"{AUTHENTIK_URL}{path}", headers=_auth_headers(),
                                params={**(params or {}), "page": page, "page_size": 100})
        if resp.status_code != 200:
            raise AuthentikError(_authentik_problem(resp, path))
        data = resp.json()
        results.extend(data.get("results", []))
        page = (data.get("pagination") or {}).get("next") or 0
        if not page:
            break
    return results


def _redirect_uris(raw) -> List[str]:
    """Authentik stores redirect URIs as newline-separated text (older releases)
    or a list of {matching_mode, url} (newer ones)."""
    if isinstance(raw, list):
        return [str(r.get("url") if isinstance(r, dict) else r) for r in raw if r]
    return [u.strip() for u in str(raw or "").splitlines() if u.strip()]


@router.get("/admin/oauth2-apps")
async def list_oauth2_apps():
    """OAuth2 providers configured in Authentik, with the application each serves."""
    if not _token():
        return _unavailable(_NO_TOKEN,
                            applications=[], count=0)
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            providers = await _fetch_paged(client, "/api/v3/providers/oauth2/")
    except AuthentikError as e:
        return _unavailable(str(e), applications=[], count=0)
    except Exception as e:
        logger.error("Authentik is unreachable: %s", e or type(e).__name__)
        return _unavailable("Authentik is unreachable", applications=[], count=0)

    apps = [{
        "name": p.get("assigned_application_name") or p.get("name"),
        "slug": p.get("assigned_application_slug"),
        "provider": p.get("name"),
        "client_id": p.get("client_id"),
        "redirect_uris": _redirect_uris(p.get("redirect_uris")),
    } for p in providers]
    return {"available": True, "applications": apps, "count": len(apps)}


@router.get("/admin/security-policies")
async def get_security_policies():
    """The access policy this API enforces, read from its live configuration.

    Only what loadout-manager itself decides is reported (API-access
    enforcement, the proxies whose identity header it trusts). Password rules,
    MFA and session lifetime are Authentik settings and are not read here, so
    they are not listed rather than invented.
    """
    open_routes = sorted(access.OPEN_PATHS | access.OPEN_READ_PATHS | {access.BOOTSTRAP_PATH})
    return {
        "available": True,
        "source": "loadout-manager configuration (LOADOUT_REQUIRE_AUTH, LOADOUT_TRUSTED_PROXIES)",
        "policies": {
            "require_auth": access.require_auth_enabled(),
            "trusted_proxies": [str(n) for n in access.trusted_proxies()],
            "identity_header": access.IDENTITY_HEADER,
            # Default-deny: everything not listed here needs credentials. The static
            # UI files are also readable, and /ws needs them.
            "open_without_credentials": open_routes,
            "writes_protected": sorted(access.WRITE_METHODS),
            "admin_only_prefixes": sorted(access.ADMIN_PREFIXES),
        },
        "not_reported": "Password rules, MFA and session lifetime are configured in Authentik "
                        "(Admin interface, Flows and Policies) and are not read by this API.",
    }


# Authentik event actions that make up the authentication log.
AUTH_EVENT_ACTIONS = ("login", "login_failed", "logout", "authorize_application")


def _auth_event(event: Dict) -> Dict:
    ctx = event.get("context") or {}
    authorized = ctx.get("authorized_application") or {}
    return {
        "timestamp": event.get("created"),
        "user": (event.get("user") or {}).get("username") or ctx.get("username"),
        "event": event.get("action"),
        "ip": event.get("client_ip"),
        "application": authorized.get("name") or event.get("app"),
    }


@router.get("/admin/auth-logs")
async def get_auth_logs(limit: int = 50):
    """Recent authentication events (login, failed login, logout, application
    authorisation) from Authentik's event log, newest first. ``total`` is how
    many such events Authentik holds, not how many are returned."""
    if not _token():
        return _unavailable(_NO_TOKEN,
                            logs=[], total=0)
    limit = max(1, min(limit, 200))

    async def fetch(client, action):
        resp = await client.get(f"{AUTHENTIK_URL}/api/v3/events/events/", headers=_auth_headers(),
                                params={"action": action, "ordering": "-created", "page_size": limit})
        if resp.status_code != 200:
            raise AuthentikError(_authentik_problem(resp, "events"))
        data = resp.json()
        return data.get("results", []), (data.get("pagination") or {}).get("count", 0)

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            pages = await asyncio.gather(*(fetch(client, a) for a in AUTH_EVENT_ACTIONS))
    except AuthentikError as e:
        return _unavailable(str(e), logs=[], total=0)
    except Exception as e:
        logger.error("Authentik is unreachable: %s", e or type(e).__name__)
        return _unavailable("Authentik is unreachable", logs=[], total=0)

    events = sorted((e for results, _ in pages for e in results),
                    key=lambda e: e.get("created") or "", reverse=True)[:limit]
    return {"available": True, "logs": [_auth_event(e) for e in events],
            "total": sum(count for _, count in pages)}
