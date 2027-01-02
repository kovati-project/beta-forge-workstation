"""User-configurable settings API endpoints."""

import contextlib
import ipaddress
import logging
from typing import Callable, Dict, Iterator, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

try:
    from config import COMPOSE_FILES, CONFIG_SCHEMA, CONFIG_SCHEMA_MAP, SERVICE_PROFILES
except ImportError:
    from ..config import COMPOSE_FILES, CONFIG_SCHEMA, CONFIG_SCHEMA_MAP, SERVICE_PROFILES

from . import access as api_access
from . import keys as api_keys
from . import limits
from . import secrets as secrets_api  # owns ENV_FILE
from .envfile import (EnvFileError, EnvPendingError, EnvValueError, control_character,
                      escapes_control_character, literal, read_back, reference_line,
                      set_env_values)
from .errors import DISK_FULL_ADVICE, disk_full, read_env_or_503

logger = logging.getLogger(__name__)
router = APIRouter()

MASKED = "••••••"

# Said when a value is saved and then read as something else than what was sent.
# Not the value: it can be a secret.
NOT_AS_TYPED = ("{key} was saved, but not exactly as typed: quotes or spaces around a value, "
                "and anything after a closing quote, are not kept.")

# Settings that only take a fixed set of values; anything else is refused with
# 400 before docker/.env is touched. An empty value (unset: the default) is
# always accepted.
ALLOWED_VALUES = {
    api_access.SYSTEM_MODE_SETTING: api_access.SYSTEM_MODES,
}

# The settings that say which Authentik sign-in is an admin's.
ADMIN_SIGN_IN_SETTINGS = (api_access.ADMIN_GROUP_SETTING, api_access.TRUSTED_PROXIES_SETTING)

# The settings that say which names and browser origins this service accepts.
NAME_SETTINGS = (api_access.ALLOWED_HOSTS_SETTING, api_access.ALLOWED_ORIGINS_SETTING)


class UpdateConfigRequest(BaseModel):
    value: str = Field(max_length=limits.MAX_SETTING_VALUE)


def _compose_file(service: str):
    """The file of a service a setting names in its `affects` list; a test
    checks every entry resolves to one."""
    return COMPOSE_FILES.get(service)


async def _recreate_services(service_names: List[str]) -> List[Dict]:
    """Recreate the affected services, so they re-read docker/.env.

    `docker compose restart` keeps the container's old environment, so it is not
    used. Same code as secret rotation (secrets.recreate_consumers): a running
    service is recreated with `up -d --force-recreate --no-deps`, the result is
    awaited and its exit code checked, and one whose database or Redis is not
    healthy is held back. A stopped service (including a GPU or profile service
    that is simply not in the active loadout) is NOT started: its container is
    recreated so that a later start does not bring the old value back.
    """
    results, consumers = [], []
    for svc in service_names:
        compose_file = _compose_file(svc)
        if compose_file is None:
            results.append({"service": svc, "status": "error",
                            "detail": "no compose file known for this service"})
            continue
        consumers.append((compose_file, svc, SERVICE_PROFILES.get(svc)))
    return results + await secrets_api.recreate_consumers(consumers)


@router.get("/config")
async def get_config() -> Dict:
    """Return all user-configurable settings (sensitive values masked). 503
    when docker/.env cannot be read."""
    env_vars = read_env_or_503(secrets_api.ENV_FILE)
    result = []
    for category, key, description, sensitive, affects in CONFIG_SCHEMA:
        raw = env_vars.get(key, "")
        result.append({
            "key": key,
            "category": category,
            "description": description,
            "sensitive": sensitive,
            "value_set": bool(raw),
            "current_value": MASKED if (sensitive and raw) else (raw if not sensitive else ""),
            "affects": affects,
        })
    return {"config": result}


_BOOL_VALUES = {"", "1", "0", "true", "false", "yes", "no", "on", "off"}


def _check_bool(value: str) -> Optional[str]:
    if value.strip().lower() not in _BOOL_VALUES:
        return "must be true or false"
    return None


def _check_cidrs(value: str) -> Optional[str]:
    bad = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ipaddress.ip_network(part, strict=False)
        except ValueError:
            bad.append(part)
    return f"not a CIDR: {', '.join(bad)}" if bad else None


# Per-key checks (#289), next to ALLOWED_VALUES for the fixed-choice settings.
# Without them a typo was saved as is and read as the default: "ture" left
# LOADOUT_REQUIRE_AUTH off, a bad proxy CIDR was silently dropped (fail closed).
VALIDATORS: Dict[str, Callable[[str], Optional[str]]] = {
    "LOADOUT_REQUIRE_AUTH": _check_bool,
    "LOADOUT_TRUSTED_PROXIES": _check_cidrs,
}


def _write_value(key: str, value: str) -> bool:
    """Write a setting so that compose takes it literally (envfile.literal). The
    form is filled with the value as docker/.env has it, so one that refers to a
    variable and comes back unchanged is left as it is. True when what was written
    is not read as ``value``."""
    env_file = secrets_api.ENV_FILE
    # a 503 before anything is written when the file cannot be read
    if value == read_env_or_503(env_file).get(key) and reference_line(env_file, key):
        return False
    set_env_values(env_file, {key: literal(value)})
    return read_back(value) != value


def _refuse_control_characters(key: str, value: str) -> None:
    """400 for a value with a control character, or one that compose would read
    with one. The answer names the kind, never the value."""
    kind = control_character(value)
    if kind:
        raise HTTPException(status_code=400,
                            detail=f"{key}: the value has {kind}. Nothing was saved.")
    if escapes_control_character(value):
        raise HTTPException(status_code=400, detail=(
            f"{key}: between double quotes, a backslash in the value would be read as a control "
            "character. Nothing was saved. Leave out the quotes."))


def _validate_value(key: str, value: str) -> None:
    """400 for a value the key cannot take."""
    check = VALIDATORS.get(key)
    problem = check(value) if check else None
    if problem:
        raise HTTPException(status_code=400, detail=f"{key} {problem}")


def _lockout_refusal(has_admin_key: Optional[bool]) -> str:
    why = ("the API key file cannot be read, so it is not known whether there is an admin "
           "API key (see the loadout-manager log). Repair the file first"
           if has_admin_key is None else
           "there is no admin API key. Create one first (Expose > API Keys, scope Full "
           "access) and keep it")
    return (f"Turning sign-in on is refused while no one could get in as admin: {why}, or make "
            "this change signed in through https://ai.local/loadout/ as a member of "
            f"'{api_access.admin_group()}'.")


def _sign_in_refusal(has_admin_key: Optional[bool]) -> str:
    why = ("the API key file cannot be read, so it is not known whether there is an admin "
           "API key (see the loadout-manager log). Repair the file first, or use a value "
           "with which your sign-in still counts as admin"
           if has_admin_key is None else
           "there is no admin API key. Use a value with which your sign-in still counts as "
           "admin, or create an admin API key first (Expose > API Keys, scope Full access) "
           "and keep it")
    return ("The check that an admin can still get in did not pass: with this value your "
            f"sign-in does not count as admin, and {why}.")


def _check_reachable(key: str, value: str, request: Request) -> None:
    """409 for one of NAME_SETTINGS when this page does not stay reachable with
    ``value``: the request saving it would not be accepted then."""
    if key not in NAME_SETTINGS:
        return
    refused = api_access.refused_address(request, (key, read_back(value)))
    if refused is not None:
        raise HTTPException(status_code=409, detail=(
            "The check that this page stays reachable did not pass: with this value "
            f"{refused!r}, used by this request, would not be accepted. Keep it in the value, "
            "or make this change at https://ai.local/loadout/."))


@contextlib.contextmanager
def _admin_can_get_in(key: str, value: str, request: Request) -> Iterator[None]:
    """409, with nothing written, when the check that an admin can still get in
    after saving ``value`` does not pass. It is made for a change that turns
    sign-in on and, while sign-in is on, for ADMIN_SIGN_IN_SETTINGS. No key is
    revoked before the block ends."""
    turns_on = api_access.would_turn_sign_in_on(key, value)
    checked = turns_on or (key in ADMIN_SIGN_IN_SETTINGS and api_access.auth_enforced())
    if not checked or api_access.signs_in_as_admin(request, (key, read_back(value))):
        yield
        return
    with api_keys.admin_key_check() as has_admin_key:
        if not has_admin_key:
            refusal = _lockout_refusal if turns_on else _sign_in_refusal
            raise HTTPException(status_code=409, detail=refusal(has_admin_key))
        yield


@router.patch("/config/{key}")
async def update_config(key: str, body: UpdateConfigRequest, request: Request) -> Dict:
    """Update a single user-configurable setting and apply it.

    409 for a change that turns sign-in on (LOADOUT_REQUIRE_AUTH, or
    KOVATI_OS_MODE=appliance) while no admin could get in afterwards. While
    sign-in is on, LOADOUT_ADMIN_GROUP and LOADOUT_TRUSTED_PROXIES get a check
    that an admin can still get in before saving (409). LOADOUT_ALLOWED_HOSTS and
    LOADOUT_ALLOWED_ORIGINS get a check that this page stays reachable before
    saving (409).

    400 for a value with a control character (a tab excepted). A value that is
    read back differently (quotes or spaces around it) is saved, and ``note``
    says so.

    The value is written to docker/.env, then every affected service that is
    running is recreated and the outcome awaited. If a recreate fails, or a
    service is held back because its database or Redis is not healthy, the value
    is still saved but the response is a 502 that says which services did not
    pick it up (and which did), instead of claiming success.
    """
    if key not in CONFIG_SCHEMA_MAP:
        raise HTTPException(status_code=400, detail=f"Unknown config key: {key}")
    # GET returns MASKED in place of a sensitive value. Sending it back would
    # replace the real secret with the bullets and recreate services (#288).
    # Any run of the mask character counts: a pasted or retyped mask can be one
    # bullet longer or shorter than the six GET sends.
    stripped = body.value.strip()
    if stripped and set(stripped) == {MASKED[0]}:
        raise HTTPException(status_code=400, detail=(
            f"{key}: that is the masked placeholder, not a value. Type the new value."))
    _refuse_control_characters(key, body.value)
    _validate_value(key, body.value)

    allowed = ALLOWED_VALUES.get(key)
    if allowed is not None and body.value and body.value not in allowed:
        raise HTTPException(status_code=400,
                            detail=f"{key} must be one of: {', '.join(allowed)}")

    affects = CONFIG_SCHEMA_MAP[key]["affects"]
    # before the write: a value that is written already recreates without one
    secrets_api.refuse_if_env_pending()
    # Refused (409, nothing saved) while a profile switch or a secret rotation
    # runs; both are refused while this recreates.
    with secrets_api.outside_switch(f"a config update ({key})"):
        try:
            _check_reachable(key, body.value, request)
            with _admin_can_get_in(key, body.value, request):
                note = NOT_AS_TYPED.format(key=key) if _write_value(key, body.value) else None
        except EnvPendingError:
            raise
        except EnvFileError as e:          # names keys and lines only, never a value
            logger.error("config %s: %s", key, e)
            raise HTTPException(status_code=400 if isinstance(e, EnvValueError) else 409,
                                detail=str(e))
        except OSError as e:
            logger.exception("Failed to update .env for %s", key)
            why = f". {DISK_FULL_ADVICE}" if disk_full(e) else "; see the loadout-manager log"
            raise HTTPException(status_code=500, detail=f"Failed to update docker/.env{why}")
        services = await _recreate_services(affects) if affects else []

    failed = [s for s in services if s["status"] in ("error", secrets_api.HELD_BACK)]
    if failed:
        for s in failed:
            logger.error("config %s: %s not recreated: %s", key, s["service"], s.get("detail"))
        applied = [s["service"] for s in services if s["status"] == "recreated"]
        raise HTTPException(status_code=502, detail=(
            f"{key} was saved to docker/.env but not applied: "
            + "; ".join(f"{s['service']}: {s.get('detail') or 'error'}" for s in failed)
            + (f". Applied to: {', '.join(applied)}" if applied else "")
            + (f". {note}" if note else "")))

    result = {"status": "updated", "key": key, "affects": affects, "services": services}
    if note:
        result["note"] = note
    return result
