"""DISABLED_SERVICES: the services this host has opted out of (#385).

The host scripts read it (scripts/lib/optional-services.sh) to not create or
start them. The API reads the same line of docker/.env the same way, so that
neither the UI nor a loadout switch starts what the host opted out of: a single
start is refused, a loadout is started without the listed services (main.py).
Only the file is read: a variable exported in a host shell is not visible here.
Stopping is always allowed.
"""

import logging
import re
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, List, Optional, Set

from fastapi import HTTPException

logger = logging.getLogger(__name__)

# What the host scripts offer to opt out of (OPTIONAL_SERVICES in
# scripts/lib/optional-services.sh). DISABLED_SERVICES binds any service named in
# it; this list only says which ones a loadout switch must not start while
# docker/.env cannot be read.
OPTIONAL_SERVICES = frozenset({"langfuse", "label-studio", "mcp-filesystem", "mcp-fetch",
                               "mcp-browser", "openhands"})

# Both as in scripts/lib/env-file.sh, whose reader this follows. Not
# envfile.read_env: it misses `export<TAB>KEY`, and it reads an assignment inside
# another key's quoted value over several lines; a miss here starts the service.
_ASSIGNMENT = re.compile(r"\s*(?:export\s+)?DISABLED_SERVICES\s*=(.*)", re.ASCII)
_ANY_ASSIGNMENT = re.compile(r"\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_.-]*\s*[=:]\s*", re.ASCII)
_CLOSING = {q: re.compile(rf"[^{q}\\]*(?:\\.[^{q}\\]*)*{q}") for q in "\"'"}


def _inside_quoted_values(lines: List[str]) -> Set[int]:
    """The indexes of the lines inside a quoted value over several lines, which are
    no assignments (env_file_sed_skip). A quote that is never closed hides
    nothing. After a closing quote compose reads on, so another may open there."""
    hidden: Set[int] = set()
    quote, first = "", None
    for index, line in enumerate(lines):
        while True:
            if not quote:
                assigned = _ANY_ASSIGNMENT.match(line)
                if not assigned:
                    break
                line = line[assigned.end():]
                if line[:1] not in _CLOSING:
                    break
                quote, line = line[0], line[1:]
            closing = _CLOSING[quote].match(line)
            if not closing:
                break
            line, quote = line[closing.end():], ""
        if quote:
            first = index + 1 if first is None else first
        elif first is not None:
            hidden.update(range(first, index + 1))
            first = None
    return hidden


def disabled_services(env_file: Path) -> FrozenSet[str]:
    """The compose service names listed in DISABLED_SERVICES, parsed as
    env_file_value and _read_disabled_services do: a BOM is dropped and lines
    inside another value over several lines are passed over; the last assignment
    wins; a quoted value is what is between the quotes, an unquoted one ends at
    " #"; then anything from a "#" on is dropped, as are quotes and CRs; commas
    count as spaces. Empty without a file. Raises OSError for one that cannot be
    read."""
    env_file = Path(env_file)
    if not env_file.is_file():
        return frozenset()
    text = env_file.read_bytes().removeprefix(b"\xef\xbb\xbf").decode("utf-8", errors="replace")
    lines = text.split("\n")
    hidden = _inside_quoted_values(lines)
    value = ""
    for index, line in enumerate(lines):
        assigned = _ASSIGNMENT.match(line)
        if assigned and index not in hidden:
            value = assigned[1]
    value = value.removesuffix("\r").lstrip(" \t\n\r\f\v")
    quote = value[:1]
    if quote in ('"', "'") and quote in value[1:]:
        value = value[1:value.index(quote, 1)]
    else:
        value = value.split(" #", 1)[0].rstrip()
    value = re.sub("[\r\"']", "", value.split("#", 1)[0])
    return frozenset(value.replace(",", " ").split())


def opt_out_reason(service: str, disabled: FrozenSet[str]) -> Optional[str]:
    """Why the compose service ``service`` must not be started, or None."""
    if service not in disabled:
        return None
    return f"{service} is listed in DISABLED_SERVICES in docker/.env, so this host does not start it"


def refuse_if_opted_out(env_file: Path, service: str) -> None:
    """409 for an opted-out compose service; 503 when that cannot be told."""
    try:
        disabled = disabled_services(env_file)
    except OSError:
        logger.exception("Cannot read DISABLED_SERVICES")
        raise HTTPException(status_code=503, detail="docker/.env cannot be read, so DISABLED_SERVICES "
                                                    "cannot be checked; see the loadout-manager log")
    reason = opt_out_reason(service, disabled)
    if reason:
        raise HTTPException(status_code=409, detail=f"{reason}.")


# ── loadouts ─────────────────────────────────────────────────────────────────

def disabled_services_or_none(env_file: Path) -> Optional[FrozenSet[str]]:
    """disabled_services(), or None (logged) when docker/.env cannot be read."""
    try:
        return disabled_services(env_file)
    except OSError as e:
        logger.warning("Cannot read DISABLED_SERVICES: %s", e)
        return None


def no_longer_opted_out_reason(service: str) -> str:
    """For a service a loadout was started without that is no longer listed."""
    return (f"{service} was skipped at the last switch; it's no longer opted out — "
            f"start it or re-activate the loadout")


def unverifiable_reason(loadout: str, services: Iterable[str],
                        disabled: Optional[FrozenSet[str]]) -> Optional[str]:
    """Why ``loadout`` must not be started at all, or None. Only when docker/.env
    cannot be read and it has a service a host can opt out of: the others, and a
    loadout with nothing to start, stay reachable."""
    if disabled is not None:
        return None
    unsure = [s for s in services if s in OPTIONAL_SERVICES]
    if not unsure:
        return None
    return (f"docker/.env cannot be read, so DISABLED_SERVICES cannot be checked for "
            f"{', '.join(unsure)} in loadout '{loadout}'")


def left_out(services: Iterable[str],
             disabled: Optional[FrozenSet[str]]) -> List[Dict[str, str]]:
    """[{service, reason}] for the services a loadout start must not start.
    ``disabled`` None (unreadable): every optional one, as any may be opted out."""
    if disabled is None:
        return [{"service": s, "reason": f"{s} was not started: docker/.env cannot be read, "
                                         f"so DISABLED_SERVICES cannot be checked"}
                for s in services if s in OPTIONAL_SERVICES]
    return [{"service": s, "reason": opt_out_reason(s, disabled)}
            for s in services if s in disabled]


def without(profile: Dict, skipped: List[Dict[str, str]]) -> Dict:
    """The loadout as it is started: ``profile`` without the ``skipped`` services
    and their GPU assignment. Its GPU reservation is unchanged."""
    if not skipped:
        return profile
    names = {e["service"] for e in skipped}
    started = {**profile, "services": [s for s in profile.get("services") or []
                                       if s not in names]}
    assigned = profile.get("gpu_assignment")
    if isinstance(assigned, dict):
        started["gpu_assignment"] = {s: g for s, g in assigned.items() if s not in names}
    return started
