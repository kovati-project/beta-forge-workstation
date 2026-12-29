"""
Admin API - Authentication & User Management
Endpoints for Authentik integration and admin operations
"""

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from typing import Annotated, Dict, List, Optional
import logging
import asyncio
import httpx
import os
from pathlib import Path

logger = logging.getLogger(__name__)

from . import access, limits
from .envfile import EnvUnreadableError, read_env
from .errors import error_body, normalize_detail, unavailable
from .log_limit import warn_env_unreadable

router = APIRouter(tags=["admin"])

# Bound at import: tests replace this module's ``httpx`` with a stub that only
# has AsyncClient, and an ``except httpx.HTTPError`` would then fail itself.
_HTTPError = httpx.HTTPError
# Errors raised before a request reached Authentik: it cannot have acted on it.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout)

AUTHENTIK_URL = os.getenv("AUTHENTIK_URL", "http://host.docker.internal:9080")
AUTHENTIK_TOKEN = os.getenv("AUTHENTIK_TOKEN", "")
# Message of the 503 answers when there is no token.
_NO_TOKEN = "AUTHENTIK_TOKEN is not configured (set it under Settings)"

# The superuser group promote adds users to. Authentik's built-in admin group is
# "authentik Admins"; set AUTHENTIK_ADMIN_GROUP if yours is named differently. If
# the name matches no superuser group and there is exactly one superuser group,
# that one is used. "Admin" means membership of an Authentik superuser group
# (is_superuser), which is how Authentik itself grants admin rights.
ADMIN_GROUP = os.getenv("AUTHENTIK_ADMIN_GROUP", "authentik Admins")

# Authentik's UserTypeEnum: only people's accounts can be deleted here (#607).
_PERSON_TYPES = ("internal", "external")
_SERVICE_TYPES = ("service_account", "internal_service_account")


def _token() -> str:
    """The Authentik API token: docker/.env, else the start-up environment.

    docker/.env is read on every call and wins when it has the key (even
    empty), as in traces.py: a token changed or cleared on the Settings page
    applies without recreating loadout-manager, whose start-up environment
    still holds the old value (#289). While the file cannot be read: the
    start-up value, else EnvUnreadableError (a 503 that says so, not "not
    configured").
    """
    env_file = Path(os.getenv("ENV_FILE", "/compose/.env"))
    try:
        file_env = read_env(env_file)
    except (OSError, UnicodeError) as e:
        warn_env_unreadable(e)
        if not AUTHENTIK_TOKEN:
            raise EnvUnreadableError() from None
        file_env = {}
    if "AUTHENTIK_TOKEN" in file_env:
        return file_env["AUTHENTIK_TOKEN"].strip()   # read_env unquotes (#408, #429)
    return AUTHENTIK_TOKEN

# Upper bound on pages followed when listing every group (Authentik pages at 100).
_MAX_PAGES = 50

# How the user routes answer when Authentik is the problem (#60, the 503 rule of #414):
#   no AUTHENTIK_TOKEN                       503 on every route
#   reads (GET users, user, groups):
#     Authentik unreachable or erroring      503 with the reason
#     an answer that is not Authentik's      503, says to check AUTHENTIK_URL
#   writes (create, update, delete, promote, demote):
#     Authentik unreachable                  502 "Authentik is unreachable"
#     Authentik refuses the input (400)      400, its field errors in detail.errors
#     the user does not exist                404
#     any other Authentik error              502 with the HTTP status
#     sent, but no answer, a 5xx, or an
#     answer that is not Authentik's         502 "not known whether the change was made"
# A bug of ours stays a 500 with fixed text. Every body is {"detail": {"message", "errors"?}}.


def _auth_headers():
    token = _token()
    if not token:
        raise unavailable(_NO_TOKEN)
    return {"Authorization": f"Bearer {token}"}


def _data(resp: httpx.Response, what: str) -> Dict:
    """The JSON object of a 2xx answer. Raises ``AuthentikError`` for anything else,
    such as the page of a proxy that AUTHENTIK_URL leads to."""
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise _odd_answer(resp, what)
    return data


_CHECK_URL = "check that AUTHENTIK_URL leads to Authentik itself"


def _odd_answer(resp: httpx.Response, what: str) -> "AuthentikError":
    logger.warning("Authentik returned no usable data %s: HTTP %s, content type %r, %d bytes",
                   what, resp.status_code, resp.headers.get("content-type"), len(resp.content))
    return AuthentikError(f"Authentik returned no usable data {what}; {_CHECK_URL}")


def _rows(resp: httpx.Response, what: str, data: Dict, key: str = "results", needs: tuple = ()) -> List[Dict]:
    """The list ``data[key]``: objects that have every field in ``needs``. A missing
    list is not an empty one."""
    rows = data.get(key)
    if not isinstance(rows, list) or not all(
            isinstance(r, dict) and all(r.get(f) is not None for f in needs) for r in rows):
        raise _odd_answer(resp, what)
    return rows


def _user(resp: httpx.Response, what: str) -> Dict:
    """The user in a 2xx answer."""
    user = _data(resp, what)
    if not _is_user(user):
        raise _odd_answer(resp, what)
    return user


def _is_user(user: Dict) -> bool:
    groups, objs = user.get("groups"), user.get("groups_obj")
    return (user.get("pk") is not None and (groups is None or isinstance(groups, list))
            and (objs is None or isinstance(objs, list) and all(isinstance(g, dict) for g in objs)))


def _upstream_problem(resp: httpx.Response, action: str) -> str:
    """Readable reason for an Authentik error answer to a write."""
    if resp.status_code in (401, 403):
        return f"Authentik rejected the API token {action} (HTTP {resp.status_code})"
    if resp.is_success:      # success, but not the one Authentik answers with
        return str(_odd_answer(resp, action))
    return f"Authentik returned HTTP {resp.status_code} {action}" + (
        f"; {_CHECK_URL}" if resp.is_redirect else "")


def _rejected(resp: httpx.Response, what: str) -> HTTPException:
    """400 for input Authentik refused. Its ValidationError body ({field: [msg]},
    ``non_field_errors``) becomes ``detail.errors`` as {loc, msg, type} items."""
    try:
        body = resp.json()
    except ValueError:
        body = None
    errors = []
    if isinstance(body, dict):
        for field, msgs in body.items():
            if field == "code":
                continue
            for msg in msgs if isinstance(msgs, list) else [msgs]:
                if isinstance(msg, str) and msg:
                    loc = [] if field in ("non_field_errors", "detail") else ["body", field]
                    errors.append({"loc": loc, "msg": msg, "type": "authentik"})
    text = "; ".join(f"{e['loc'][-1]}: {e['msg']}" if e["loc"] else e["msg"] for e in errors)
    message = f"Authentik refused {what}" + (f": {text}" if text else "")
    return HTTPException(status_code=400, detail=error_body(message, errors=errors or None))


def _read_unavailable(e: Exception) -> HTTPException:
    """503 for a read route that could not get its answer from Authentik."""
    if isinstance(e, AuthentikError):
        return unavailable(str(e))
    # The exception text names the internal Authentik URL; it goes to the log only.
    logger.error("Authentik is unreachable: %s", e or type(e).__name__, exc_info=e)
    return unavailable("Authentik is unreachable")


# A group name or pk; an unknown one is quoted back in the error.
GroupRef = Annotated[str, Field(max_length=limits.MAX_ID)]


class UserCreate(BaseModel):
    username: str = Field(max_length=limits.MAX_USERNAME)
    email: str = Field(max_length=limits.MAX_EMAIL)
    password: str = Field(max_length=limits.MAX_PASSWORD)
    name: Optional[str] = Field("", max_length=limits.MAX_DISPLAY_NAME)
    # Authentik groups to put the user in, by name ("Developer") or pk (UUID).
    groups: Optional[List[GroupRef]] = Field(None, max_length=limits.MAX_LIST_ITEMS)


class UserUpdate(BaseModel):
    email: Optional[str] = Field(None, max_length=limits.MAX_EMAIL)
    name: Optional[str] = Field(None, max_length=limits.MAX_DISPLAY_NAME)
    is_active: Optional[bool] = None
    # Replaces the user's group membership (names or pks); [] removes every
    # group, None leaves membership untouched.
    groups: Optional[List[GroupRef]] = Field(None, max_length=limits.MAX_LIST_ITEMS)


# ── Authentik group helpers ─────────────────────────────────────────────────

async def _fetch_groups(client: httpx.AsyncClient) -> List[Dict]:
    """Every Authentik group (all pages), without the member lists. Raises
    ``AuthentikError`` on an error answer."""
    return await _fetch_paged(client, "/api/v3/core/groups/", {"include_users": "false", "ordering": "name"},
                              needs=("pk", "name"))


async def _resolve_groups(client: httpx.AsyncClient, refs: List[str],
                          names_by_pk: Optional[Dict[str, str]] = None) -> List[str]:
    """Map group names or pks to pks. Unknown references are a 400. If
    ``names_by_pk`` is given, it is filled with every group's pk -> name."""
    groups = await _fetch_groups(client)
    if names_by_pk is not None:
        names_by_pk.update({str(g["pk"]): g["name"] for g in groups})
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
        raise AuthentikError(_authentik_problem(resp, f"user {user_id}"))
    return _user(resp, f"reading user {user_id}")


async def _set_user_groups(client: httpx.AsyncClient, user_id: int, current: List[str], wanted: List[str],
                           done: Optional[List[str]] = None):
    """Move a user from ``current`` to ``wanted`` group pks via add_user/remove_user.
    Each change Authentik accepted is appended to ``done`` (if given) as it goes,
    so a caller can say how far it got when a later one fails."""
    current_set = {str(pk) for pk in current}
    changes = [("add_user", pk) for pk in wanted if pk not in current_set]
    changes += [("remove_user", pk) for pk in sorted(current_set - set(wanted))]
    for action, pk in changes:
        resp = await client.post(
            f"{AUTHENTIK_URL}/api/v3/core/groups/{pk}/{action}/",
            headers=_auth_headers(),
            json={"pk": user_id},
        )
        if resp.status_code != 204:     # Authentik's only success here; a 200 is a proxy's
            failure = HTTPException(
                status_code=502,
                detail=_upstream_problem(resp, f"changing the groups ({action} {pk})")
                if resp.is_success or resp.is_redirect
                else f"Authentik {action} failed for group {pk}: {resp.status_code}",
            )
            # update_user tells a refusal (4xx: not applied) from a 5xx or a 200,
            # which a proxy may send for a change Authentik went on to make.
            failure.upstream_status = resp.status_code
            raise failure
        if done is not None:
            done.append(f"{action} {pk}")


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
        raise unavailable(_NO_TOKEN)

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            groups = [_group_summary(g) for g in await _fetch_groups(client)]
            return {"groups": groups, "count": len(groups)}
    except HTTPException:
        raise
    except (AuthentikError, _HTTPError) as e:
        raise _read_unavailable(e)
    except Exception:
        logger.exception("Authentik group listing failed")
        raise HTTPException(status_code=500, detail="Group listing failed; see the loadout-manager log")


@router.get("/admin/users")
async def list_users():
    """List every Authentik user (all pages), each with its group names."""
    if not _token():
        raise unavailable(_NO_TOKEN)

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            users = await _fetch_paged(client, "/api/v3/core/users/", {"include_groups": "true"}, valid=_is_user)
            users = await _annotate_users(client, users)
            return {"users": users, "count": len(users)}
    except HTTPException:
        raise
    except (AuthentikError, _HTTPError) as e:
        raise _read_unavailable(e)
    except Exception:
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
    except (AuthentikError, _HTTPError) as e:
        raise _read_unavailable(e)
    except Exception:
        logger.exception("Authentik get user %s failed", user_id)
        raise HTTPException(status_code=500, detail="Could not read the user; see the loadout-manager log")


async def _finish_create(client: httpx.AsyncClient, pk: int, password: str, group_pks: List[str]) -> None:
    """Set the new user's password and groups. Raises HTTPException with a str detail."""
    try:
        pw_resp = await client.post(
            f"{AUTHENTIK_URL}/api/v3/core/users/{pk}/set_password/",
            headers=_auth_headers(),
            json={"password": password},
        )
    except _HTTPError as e:
        raise HTTPException(status_code=502, detail=_failure_text(e))
    if pw_resp.status_code == 400:
        # Authentik 2025.2 answers 400 with an empty body when the password is refused.
        raise HTTPException(status_code=400, detail="Authentik refused the password")
    if pw_resp.status_code != 204:      # Authentik's only success; a 200 is a proxy's
        raise HTTPException(status_code=502, detail=_upstream_problem(pw_resp, "setting the password"))
    if group_pks:
        try:
            await _set_user_groups(client, pk, [], group_pks)
        except HTTPException as e:
            raise HTTPException(status_code=502, detail=f"group assignment failed: {e.detail}")
        except _HTTPError as e:
            raise HTTPException(status_code=502, detail=f"group assignment failed: {_failure_text(e)}")


async def _discard_new_user(client: httpx.AsyncClient, pk: int, failure: HTTPException) -> HTTPException:
    """Delete a user whose creation could not be finished, so a retry with the
    same username works. Returns ``failure`` with the outcome in its message."""
    unsure = False
    try:
        resp = await client.delete(f"{AUTHENTIK_URL}/api/v3/core/users/{pk}/", headers=_auth_headers())
        removed = resp.status_code in (204, 404)
        unsure = resp.status_code >= 500
    except Exception as e:
        logger.error("Removing half-created Authentik user %s failed: %s", pk, e or type(e).__name__, exc_info=e)
        removed = False
        # Sent but not answered: the delete may have been made, as after a 5xx.
        unsure = isinstance(e, _HTTPError) and not isinstance(e, _NOT_SENT)
    if removed:
        outcome = "the user was not created"
    elif unsure:
        outcome = (f"it is not known whether the half-created user {pk} was removed; "
                   "look for it in Authentik and delete it there")
    else:
        outcome = f"the half-created user {pk} could not be removed; delete it in Authentik"
    return HTTPException(status_code=failure.status_code,
                         detail=f"Could not finish creating the user: {failure.detail}; {outcome}")


@router.post("/admin/users")
async def create_user(payload: UserCreate):
    """Create a new user in Authentik, optionally in some groups.

    If Authentik answers that the password or a group cannot be set, the new
    user is deleted again so the same username can be retried. One case cannot
    be undone: when the create request itself gets no answer (a timeout),
    Authentik may have made the user without a password; the error says to
    check for it in Authentik.
    """
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            # Resolve groups first so an unknown name fails before anything is created.
            group_names: Dict[str, str] = {}
            group_pks = await _resolve_groups(client, payload.groups, group_names) if payload.groups else []

            # UserRequest of Authentik 2025.2: username and name are required.
            try:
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
            except _NOT_SENT as e:
                raise _unreachable(e)    # never reached Authentik: nothing was created
            except _HTTPError as e:
                # Sent, but no answer (a timeout, a dropped connection): Authentik may
                # have made the user. No pk, so nothing to roll back.
                _unreachable(e)          # logs the real error
                raise HTTPException(status_code=502, detail=(
                    f"Authentik did not answer the create request; user {payload.username!r} may "
                    "have been created anyway without a password. Check Directory > Users in "
                    "Authentik (set a password or delete it) before trying again"))
            if resp.status_code == 400:
                raise _rejected(resp, "the new user")
            if resp.status_code not in (200, 201):
                raise HTTPException(status_code=502, detail=_upstream_problem(resp, "creating the user"))

            try:
                created = _user(resp, "creating the user")
            except AuthentikError as e:
                raise HTTPException(status_code=502, detail=(
                    f"{e}. If it was Authentik, user {payload.username!r} may have been created without a "
                    "password: look under Directory > Users in Authentik before trying again"))
            try:
                await _finish_create(client, created["pk"], payload.password, group_pks)
            except HTTPException as e:
                raise await _discard_new_user(client, created["pk"], e)

            if not group_pks:
                return _with_group_names(created)
            # The user is complete now. If only re-reading it fails, answer from
            # what was sent rather than report a finished create as failed.
            try:
                user = await _get_user(client, created["pk"])
                return (await _annotate_users(client, [user]))[0]
            except (AuthentikError, _HTTPError) as e:
                logger.warning("User %s created, but reading it back failed: %s",
                               created["pk"], e or type(e).__name__)
                return _with_group_names({**created, "groups": group_pks, "groups_obj": None}, group_names)
    except HTTPException:
        raise
    except AuthentikError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except _HTTPError as e:
        raise _unreachable(e)
    except Exception:
        logger.exception("Authentik create user failed")
        raise HTTPException(status_code=500, detail="Could not create the user; see the loadout-manager log")


@router.patch("/admin/users/{user_id}")
async def update_user(user_id: int, payload: UserUpdate):
    """Update a user in Authentik (email, name, active status, group membership).

    ``groups`` replaces the membership: missing groups are added with
    add_user/, extra ones removed with remove_user/.

    Unknown groups and the last-admin guard are checked before anything is
    written. The fields are saved before the groups, so a group change that
    Authentik then fails answers 502 with ``detail.saved`` (the fields that
    were saved), ``detail.group_changes_made``, ``detail.last_change_unknown``
    (the failed call may have been made: no answer, or a 5xx) and a message
    that says so. A save of the fields that gets no answer, or a 5xx, says it is
    not known whether it was made. ``detail.outcome_unknown`` is true whenever a
    change may have been made that was not confirmed.
    """
    update_body = {k: v for k, v in payload.model_dump(exclude={"groups"}).items() if v is not None}
    if not update_body and payload.groups is None:
        raise HTTPException(status_code=400, detail="No fields to update")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            # Resolve before writing anything, so an unknown group changes nothing.
            group_pks = await _resolve_groups(client, payload.groups) if payload.groups else []

            # The last-admin guard of demote and delete applies here too (#288):
            # deactivating the only active admin, or replacing their groups with
            # a set that has no superuser group, would leave nobody to undo it.
            if payload.is_active is False or payload.groups is not None:
                await _guard_patch_keeps_an_admin(client, user_id, payload.is_active, payload.groups, group_pks)

            if update_body:
                try:
                    resp = await client.patch(
                        f"{AUTHENTIK_URL}/api/v3/core/users/{user_id}/",
                        headers=_auth_headers(),
                        json=update_body,
                    )
                except _HTTPError as e:
                    raise _write_failed(e, tail="" if payload.groups is None else "; the groups were not changed")
                if resp.status_code == 400:
                    raise _rejected(resp, "the change")
                if resp.status_code == 404:
                    raise HTTPException(status_code=404, detail=f"User {user_id} not found")
                if resp.status_code != 200:
                    raise _write_failed(_refused_write(resp, "updating the user"),
                                        tail="" if payload.groups is None else "; the groups were not changed")
                try:
                    user = _user(resp, "updating the user")
                except AuthentikError as e:
                    raise _write_failed(e, tail="" if payload.groups is None else "; the groups were not changed")
            else:
                user = await _get_user(client, user_id)

            if payload.groups is not None:
                # Unknown groups and the last-admin guard were checked above, so
                # what fails here is Authentik itself, after the fields were saved.
                done: List[str] = []
                try:
                    await _set_user_groups(client, user_id, user.get("groups") or [], group_pks, done)
                except (HTTPException, AuthentikError, _HTTPError) as e:
                    raise _groups_failed(list(update_body), done, e) from e
                try:
                    user = await _get_user(client, user_id)
                    return (await _annotate_users(client, [user]))[0]
                except (HTTPException, AuthentikError, _HTTPError) as e:
                    raise _saved_but_unread(list(update_body), e) from e

            return (await _annotate_users(client, [user]))[0]
    except HTTPException:
        raise
    except AuthentikError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except _HTTPError as e:
        raise _unreachable(e)
    except Exception:
        logger.exception("Authentik update user %s failed", user_id)
        raise HTTPException(status_code=500, detail="Could not update the user; see the loadout-manager log")


# What the PATCH fields are called in the answer that says they were saved.
_FIELD_LABELS = {"email": "email", "name": "name", "is_active": "active state"}


def _failure_text(e: Exception) -> str:
    """The reason to show for a failed Authentik step (the URL goes to the log only)."""
    if isinstance(e, HTTPException):
        return normalize_detail(e.detail, e.status_code)["message"]
    if isinstance(e, AuthentikError):
        return str(e)
    if isinstance(e, _NOT_SENT):
        return _unreachable(e).detail
    # Sent, but no answer (a timeout, a dropped connection).
    logger.error("Authentik did not answer: %s", e or type(e).__name__, exc_info=e)
    return "Authentik did not answer; see the loadout-manager log"


def _may_have_been_applied(e: Exception) -> bool:
    """Whether the write that raised ``e`` may have been made all the same. Only a
    refusal (4xx, or a redirect) or a request that never left (``_NOT_SENT``, or an
    HTTPException of our own without an ``upstream_status``) shows it was not; a
    timeout, a dropped connection, a 5xx or a success that is not Authentik's does not."""
    if isinstance(e, _NOT_SENT):
        return False
    if isinstance(e, HTTPException):
        status = getattr(e, "upstream_status", None)
        return status is not None and not 300 <= status < 500
    return True


def _saved_text(saved: List[str]) -> str:
    labels = [_FIELD_LABELS.get(f, f) for f in saved]
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]


def _groups_failed(saved: List[str], done: List[str], e: Exception) -> HTTPException:
    """502 for a group change that failed after the PATCH fields were saved.
    ``detail.saved`` lists those fields, ``detail.group_changes_made`` how many
    add/remove calls Authentik accepted before the failure, and
    ``detail.last_change_unknown`` whether the failed call may have been made
    anyway (no answer, or a 5xx), which ``detail.outcome_unknown`` repeats."""
    reason = _failure_text(e)
    unknown = _may_have_been_applied(e)
    prefix = f"Saved the {_saved_text(saved)}, but changing" if saved else "Changing"
    if unknown and done:
        made = f"{len(done)} group change(s) were made, and the one that failed may have been made too"
    elif unknown:
        made = "the group change that failed may have been made anyway"
    elif done:
        made = f"{len(done)} group change(s) were made before it"
    else:
        made = "the groups were not changed"
    if unknown or done:
        made += "; reload the users to see their groups now"
    elif saved:
        made += "; reload the users to see the saved values"
    return HTTPException(status_code=502, detail=error_body(
        f"{prefix} the groups failed: {reason}; {made}",
        saved=saved, group_changes_made=len(done), last_change_unknown=unknown,
        outcome_unknown=unknown))


def _saved_but_unread(saved: List[str], e: Exception) -> HTTPException:
    """502 for a re-read that failed after every change was saved."""
    what = f"the {_saved_text(saved)} and the groups" if saved else "the groups"
    return HTTPException(status_code=502, detail=error_body(
        f"Saved {what}, but could not read the user back: {_failure_text(e)}; reload the users",
        saved=saved + ["groups"]))


async def _guard_patch_keeps_an_admin(client: httpx.AsyncClient, user_id: int, is_active: Optional[bool],
                                      groups: Optional[List[str]], group_pks: List[str]) -> None:
    """409 if the PATCH would take away the only active admin's admin rights."""
    user = await _get_user(client, user_id)
    if not user.get("is_superuser") or not user.get("is_active", True):
        return
    if is_active is False:
        await _guard_last_admin(client, user_id, await _superuser_groups(client), "deactivating them")
    if groups is not None:
        su_groups = await _superuser_groups(client)
        su_pks = {str(g["pk"]) for g in su_groups}
        had = [g for g in _current_groups(user) if g in su_pks]
        keeps = [g for g in group_pks if g in su_pks]
        if had and not keeps:
            await _guard_last_admin(client, user_id, su_groups, "removing their superuser group")


def _refuse_unless_person(user_id: int, user: Dict) -> None:
    """409 unless Authentik says the account is a person's (#607). Deleting an
    app's service account can break its sign-in connection; a missing or
    unrecognised ``type`` (optional in the User schema) could be one, so it is
    refused too."""
    kind = user.get("type")
    if kind in _PERSON_TYPES:
        return
    if kind in _SERVICE_TYPES:
        reason = (f"User {user_id} is a service account, used by an app rather than a person, "
                  "so it cannot be deleted here")
    else:
        reason = (f"Authentik did not report a known account type for user {user_id}, so it may "
                  "be a service account and cannot be deleted here")
    raise HTTPException(status_code=409, detail=f"{reason}; delete it in Authentik if you are sure")


@router.delete("/admin/users/{user_id}")
async def delete_user(user_id: int):
    """Delete a user from Authentik. Refused (409) for the only active admin,
    for service accounts and for an account whose type is unknown."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            user = await _get_user(client, user_id)
            _refuse_unless_person(user_id, user)
            if user.get("is_superuser"):
                await _guard_last_admin(client, user_id, await _superuser_groups(client), "deleting them")
            try:
                resp = await client.delete(
                    f"{AUTHENTIK_URL}/api/v3/core/users/{user_id}/",
                    headers=_auth_headers(),
                )
            except _HTTPError as e:
                raise _write_failed(e)
            if resp.status_code == 204:
                return {"status": "deleted", "user_id": user_id}
            if resp.status_code == 404:
                raise HTTPException(status_code=404, detail=f"User {user_id} not found")
            raise _write_failed(_refused_write(resp, "deleting the user"))
    except HTTPException:
        raise
    except AuthentikError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except _HTTPError as e:
        raise _unreachable(e)
    except Exception:
        logger.exception("Authentik delete user %s failed", user_id)
        raise HTTPException(status_code=500, detail="Could not delete the user; see the loadout-manager log")


# ── Admin role: promote / demote (Authentik superuser-group membership) ─────
#
# Moved here from api/auth.py (#288): Admin > Users is the only user-management
# screen, and the /api/auth/users routes are gone.

async def _superuser_groups(client: httpx.AsyncClient) -> List[Dict]:
    return [g for g in await _fetch_groups(client) if g.get("is_superuser")]


async def _active_admin_pks(client: httpx.AsyncClient, groups: List[Dict]) -> set:
    """pks of the active users who are members of any of the superuser ``groups``."""
    pks = set()
    for g in groups:
        resp = await client.get(f"{AUTHENTIK_URL}/api/v3/core/groups/{g['pk']}/",
                                headers=_auth_headers(), params={"include_users": "true"})
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Authentik group lookup failed: {resp.status_code}")
        what = f"reading the members of group {g['name']!r}"
        members = _rows(resp, what, _data(resp, what), "users_obj", needs=("pk",))
        pks.update(u["pk"] for u in members if u.get("is_active", True))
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


def _refused_write(resp: httpx.Response, action: str) -> HTTPException:
    """The failure of a write Authentik answered with an error status."""
    failure = HTTPException(status_code=502, detail=_upstream_problem(resp, action))
    failure.upstream_status = resp.status_code    # for _may_have_been_applied
    return failure


def _write_failed(e: Exception, done: Optional[List[str]] = None, tail: str = "") -> HTTPException:
    """The answer for a write that failed. ``done``: the group changes Authentik
    accepted before this one. A refusal (4xx) or a request that never left
    changed nothing more; otherwise it may have been applied. When anything may
    have changed, ``detail.outcome_unknown`` tells the UI to read the users back."""
    text = _failure_text(e)    # logs the real error
    if not done and not _may_have_been_applied(e):
        return e if isinstance(e, HTTPException) else HTTPException(status_code=502, detail=text)
    if done:
        text += f"; {len(done)} group change(s) were made before it, so the change may be partial"
    else:
        text += ". It is not known whether the change was made"
    return HTTPException(status_code=502, detail=error_body(
        f"{text}{tail}; reload the users to see how they are now", outcome_unknown=True))


async def _change_role_groups(client: httpx.AsyncClient, user_id: int, current: List[str],
                              wanted: List[str]) -> Dict:
    """The group changes of promote and demote; returns the user as Authentik then has them."""
    done: List[str] = []
    try:
        await _set_user_groups(client, user_id, current, wanted, done)
    except (HTTPException, _HTTPError) as e:
        raise _write_failed(e, done)
    try:
        return await _get_user(client, user_id)
    except (HTTPException, AuthentikError, _HTTPError) as e:
        raise HTTPException(status_code=502, detail=error_body(
            "The groups were changed, but the user could not be read back to check the role: "
            f"{_failure_text(e)}; reload the users", saved=["groups"], outcome_unknown=True)) from e


@router.post("/admin/users/{user_id}/promote")
async def promote_user(user_id: int) -> Dict:
    """Make the user an admin by adding them to the Authentik superuser group."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            user = await _get_user(client, user_id)
            if user.get("is_superuser"):
                return {"status": "unchanged", "user_id": user_id, "role": "admin",
                        "detail": "already an admin"}
            target = _admin_target(await _superuser_groups(client))
            current = _current_groups(user)
            after = await _change_role_groups(client, user_id, current, current + [str(target["pk"])])
            if not after.get("is_superuser"):
                raise HTTPException(status_code=502, detail=f"Added user {user_id} to {target['name']!r} "
                                                            "but Authentik does not report them as an admin")
            return {"status": "promoted", "user_id": user_id, "role": "admin", "group": target["name"]}
    except HTTPException:
        raise
    except AuthentikError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except _HTTPError as e:
        raise _unreachable(e)
    except Exception:
        logger.exception("Authentik promote user %s failed", user_id)
        raise HTTPException(status_code=500, detail="Could not promote the user; see the loadout-manager log")


@router.post("/admin/users/{user_id}/demote")
async def demote_user(user_id: int) -> Dict:
    """Remove the user from every Authentik superuser group (refused for the last admin)."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            user = await _get_user(client, user_id)
            groups = await _superuser_groups(client)
            su_pks = {str(g["pk"]) for g in groups}
            current = _current_groups(user)
            if not [g for g in current if g in su_pks]:
                if user.get("is_superuser"):
                    raise HTTPException(status_code=409, detail=(
                        f"User {user_id} is an admin through a parent group, not a direct membership; "
                        "change it in Authentik"))
                return {"status": "unchanged", "user_id": user_id, "role": "user",
                        "detail": "not an admin"}
            await _guard_last_admin(client, user_id, groups, "demoting them")
            after = await _change_role_groups(client, user_id, current, [g for g in current if g not in su_pks])
            if after.get("is_superuser"):
                raise HTTPException(status_code=502, detail=f"Removed user {user_id} from the superuser "
                                                            "group(s) but Authentik still reports them as an admin")
            return {"status": "demoted", "user_id": user_id, "role": "user"}
    except HTTPException:
        raise
    except AuthentikError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except _HTTPError as e:
        raise _unreachable(e)
    except Exception:
        logger.exception("Authentik demote user %s failed", user_id)
        raise HTTPException(status_code=500, detail="Could not demote the user; see the loadout-manager log")

# ── Read-only Authentik views: real data, or 503 with the reason ────────────
#
# These used to return hand-written entries (a fake admin@example.com, stub
# redirect URIs, 2026-06-06 log lines). Now each is read from Authentik, or says
# why it cannot be (#124). "No token yet" and "Authentik is down" answer 503
# {"detail": {"message": <reason>}} (until #289 they were 200
# {"available": false, "reason": ...}); the panel shows the message.

def _authentik_problem(resp: httpx.Response, what: str) -> str:
    if resp.status_code in (401, 403):
        return f"Authentik rejected the API token reading {what} (HTTP {resp.status_code})"
    return _upstream_problem(resp, f"reading {what}")


class AuthentikError(Exception):
    """Authentik answered, but not with data; str(exc) is the reason to show."""


async def _fetch_paged(client: httpx.AsyncClient, path: str, params: Optional[Dict] = None,
                       needs: tuple = (), valid=None) -> List[Dict]:
    """Every result of a paginated Authentik list endpoint. Raises
    ``AuthentikError`` (with a reason) on a non-200 answer, and on one that is not a
    list of objects with the fields in ``needs`` for which ``valid`` holds."""
    results: List[Dict] = []
    page = 1
    for _ in range(_MAX_PAGES):
        resp = await client.get(f"{AUTHENTIK_URL}{path}", headers=_auth_headers(),
                                params={**(params or {}), "page": page, "page_size": 100})
        if resp.status_code != 200:
            raise AuthentikError(_authentik_problem(resp, path))
        data = _data(resp, f"reading {path}")
        rows = _rows(resp, f"reading {path}", data, needs=needs)
        if valid and not all(valid(r) for r in rows):
            raise _odd_answer(resp, f"reading {path}")
        results.extend(rows)
        page = _pagination(data).get("next") or 0
        if not page:
            break
    return results


def _pagination(data: Dict) -> Dict:
    return _dict(data.get("pagination"))


def _dict(value) -> Dict:
    return value if isinstance(value, dict) else {}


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
        raise unavailable(_NO_TOKEN)
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            providers = await _fetch_paged(client, "/api/v3/providers/oauth2/")
    except HTTPException:
        raise
    except (AuthentikError, _HTTPError) as e:
        raise _read_unavailable(e)
    except Exception:
        logger.exception("Authentik application listing failed")
        raise HTTPException(status_code=500, detail="Application listing failed; see the loadout-manager log")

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
    # The effective state the auth middleware applies: the switch, or appliance
    # mode, which enforces sign-in whatever the switch says. The reason is read
    # only when it is on, so a settings change between the two reads can never
    # pair "off" with a reason (at worst "on" without one, shown as plain Yes).
    require_auth = access.auth_enforced()
    return {
        "available": True,
        "source": "loadout-manager configuration (LOADOUT_REQUIRE_AUTH, KOVATI_OS_MODE, "
                  "LOADOUT_TRUSTED_PROXIES)",
        "policies": {
            "require_auth": require_auth,
            # "env", "appliance", "both", "unreadable" (docker/.env cannot be
            # read, so no setting is named), or None while auth is not enforced.
            "require_auth_source": access.auth_enforcement_source() if require_auth else None,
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
    ctx = _dict(event.get("context"))
    authorized = _dict(ctx.get("authorized_application"))
    return {
        "timestamp": event.get("created"),
        "user": _dict(event.get("user")).get("username") or ctx.get("username"),
        "event": event.get("action"),
        "ip": event.get("client_ip"),
        "application": authorized.get("name") or event.get("app"),
    }


# Most auth events one GET /api/admin/auth-logs returns; also the page_size asked
# of Authentik for each event type.
MAX_AUTH_LOGS = 200


@router.get("/admin/auth-logs")
async def get_auth_logs(limit: Annotated[int, Query(ge=1, le=MAX_AUTH_LOGS)] = 50):
    """Recent authentication events (login, failed login, logout, application
    authorisation) from Authentik's event log, newest first. ``total`` is how
    many such events Authentik holds, not how many are returned. ``limit`` is
    1..MAX_AUTH_LOGS, else 422 (it was clamped)."""
    if not _token():
        raise unavailable(_NO_TOKEN)

    async def fetch(client, action):
        resp = await client.get(f"{AUTHENTIK_URL}/api/v3/events/events/", headers=_auth_headers(),
                                params={"action": action, "ordering": "-created", "page_size": limit})
        if resp.status_code != 200:
            raise AuthentikError(_authentik_problem(resp, "events"))
        data = _data(resp, "reading events")
        count = _pagination(data).get("count", 0)
        if not isinstance(count, int):
            raise _odd_answer(resp, "reading events")
        return _rows(resp, "reading events", data), count

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            pages = await asyncio.gather(*(fetch(client, a) for a in AUTH_EVENT_ACTIONS))
    except HTTPException:
        raise
    except (AuthentikError, _HTTPError) as e:
        raise _read_unavailable(e)
    except Exception:
        logger.exception("Authentik sign-in log failed")
        raise HTTPException(status_code=500, detail="Could not read the sign-in log; see the loadout-manager log")

    events = sorted((e for results, _ in pages for e in results),
                    key=lambda e: str(e.get("created") or ""), reverse=True)[:limit]
    return {"available": True, "logs": [_auth_event(e) for e in events],
            "total": sum(count for _, count in pages)}
