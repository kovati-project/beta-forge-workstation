"""Databases and `up` from the API (#233, follow-up to #507).

Every `up` here runs with --no-deps (compose_deps.py), so compose waits for
nothing. This gives the API the rules scripts/lib/databases.sh gives update.sh and
start-all.sh: a database container is never recreated, a database or Redis gets its
healthcheck before what depends on it is applied, and what depends on an unhealthy
one is left as it is. The shell library is not in the loadout-manager image, so the
rules are repeated here; tests keep the two lists in step.

One difference: nothing here starts a stopped database (the stack update leaves
stopped services stopped), so a stopped one counts as unhealthy at once.
"""

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import yaml

from . import secrets as secrets_api  # _run

logger = logging.getLogger(__name__)

# The defaults of databases.sh; compose.loadout.yml repeats them.
DEFAULT_WAIT_TIMEOUT = 180
DEFAULT_STABLE_INTERVAL = 5
# The largest values taken; databases.sh has the same. The wait holds the stack
# lock, so it must end: an hour covers a long crash recovery, and an interval is one
# pause between two looks, for which 5 minutes is already far more than needed.
MAX_WAIT_TIMEOUT = 3600
MAX_STABLE_INTERVAL = 300
# seconds of waiting between two "still waiting" progress lines
PROGRESS_INTERVAL = 15

# Containers that hold a database with data on disk: {container: (compose file,
# compose service)}. They are never recreated (#233, owner decision): the stack
# update pulls their image and reports when one is behind, and "restart" restarts
# the existing container. Recreating one is a deliberate act after a backup.
# Not listed, so still applied: the redis containers (session cache and job queue)
# and MinIO (object store, pinned and built locally).
# scripts/lib/databases.sh keeps the same list for update.sh and start-all.sh.
REPORT_ONLY: Dict[str, Tuple[str, str]] = {
    "postgres": ("compose.storage.yml", "postgres"),          # Langfuse, Dify, n8n roles/DBs
    "authentik-postgres": ("compose.auth.yml", "postgres"),
    "dify-db": ("compose.agentic.yml", "dify-db"),
    "qdrant": ("compose.storage.yml", "qdrant"),              # storage format upgrades are one-way
}

# Applied and recreated like any service, but waited for like a database.
# databases.sh: WAIT_ONLY_SERVICES.
WAIT_ONLY = {("compose.auth.yml", "redis"), ("compose.agentic.yml", "dify-redis")}

_STATE_FORMAT = ("{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} "
                 "{{.State.Running}} {{.State.Restarting}} {{.State.StartedAt}}")

_sleep = asyncio.sleep


def is_database(compose_file: str, service: str) -> bool:
    return (compose_file, service) in REPORT_ONLY.values()


def dependencies(compose_dir: Path, compose_file: str, service: str) -> List[str]:
    """The containers of the databases and Redis that ``service`` depends on,
    directly or through another service. [] for a file that cannot be read."""
    try:
        doc = yaml.safe_load((Path(compose_dir) / compose_file).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    services = doc.get("services") or {}
    seen, todo, found = set(), [service], []
    while todo:
        # depends_on is a mapping or a list; iterating either gives the names
        for dep in (services.get(todo.pop()) or {}).get("depends_on") or []:
            if dep in seen:
                continue
            seen.add(dep)
            todo.append(dep)
            if is_database(compose_file, dep) or (compose_file, dep) in WAIT_ONLY:
                found.append((services.get(dep) or {}).get("container_name") or dep)
    return sorted(found)


def _seconds(name: str, default: int, minimum: int, maximum: int) -> int:
    """db_wait_seconds of databases.sh: one to four ASCII digits, with ASCII blanks
    around them or not. Unset or blank is the default; so is anything else, with a
    warning. Both sides check the cases in scripts/tests/db-wait-settings.cases."""
    raw = os.environ.get(name, "")
    if re.fullmatch(r"\s*", raw, re.ASCII):
        return default
    number = re.fullmatch(r"\s*([0-9]{1,4})\s*", raw, re.ASCII)
    value = int(number.group(1)) if number else None
    if value is None or not minimum <= value <= maximum:
        # the name only: the value may be anything, a mispasted secret included
        logger.warning("%s is not a whole number from %d to %d; using %d",
                       name, minimum, maximum, default)
        return default
    return value


async def wait_healthy(container: str, report: Optional[Callable[[str], None]] = None) -> bool:
    """wait_db_healthy of databases.sh. A container without a healthcheck has to be
    running, not restarting and have kept one start time for DB_STABLE_INTERVAL
    seconds (for DB_WAIT_TIMEOUT when that is shorter). Gives up after
    DB_WAIT_TIMEOUT seconds of pauses, none of which passes that deadline; at once
    for one that is absent, unreadable or not running. ``report`` gets a progress
    line before the first pause and then every PROGRESS_INTERVAL seconds or so;
    nothing when no pause is needed, so a healthy healthcheck is silent, while a
    container without one gets the first line, as it takes two looks."""
    limit = _seconds("DB_WAIT_TIMEOUT", DEFAULT_WAIT_TIMEOUT, 0, MAX_WAIT_TIMEOUT)
    gap = _seconds("DB_STABLE_INTERVAL", DEFAULT_STABLE_INTERVAL, 1, MAX_STABLE_INTERVAL)
    # since: when the start time ``seen`` was first looked at
    waited, seen, since, next_line = 0, None, 0, 0
    while True:
        rc, out = await secrets_api._run(["docker", "inspect", "--format", _STATE_FORMAT, container])
        fields = out.split()
        if rc != 0 or len(fields) != 4:
            return False
        health, running, restarting, started = fields
        # a stopped container keeps the health it had, so this is checked first
        if running != "true":
            return False
        if health == "healthy":
            return True
        pause = 2
        if health == "none":
            pause = gap
            if restarting != "false":
                seen = None
            elif started != seen:
                seen, since = started, waited
            elif waited - since >= min(gap, limit):
                return True
            else:
                pause = since + gap - waited
        if waited >= limit:
            return False
        if report is not None and waited >= next_line:
            report(f"Still waiting for {container} to be healthy ({waited} s of up to {limit} s)…"
                   if waited else f"Waiting for {container} to be healthy (up to {limit} s)…")
            next_line = waited + PROGRESS_INTERVAL
        # never past the deadline, and short enough for the next progress line
        pause = min(pause, PROGRESS_INTERVAL, limit - waited)
        await _sleep(pause)
        waited += pause


async def unhealthy_dependencies(compose_dir: Path, compose_file: str, service: str,
                                 report: Optional[Callable[[str], None]] = None) -> List[str]:
    """The databases and Redis ``service`` depends on that did not get healthy:
    while there are any, it must not be applied. ``report``: see wait_healthy."""
    containers = dependencies(compose_dir, compose_file, service)
    healthy = await asyncio.gather(*(wait_healthy(c, report) for c in containers))
    return [c for c, ok in zip(containers, healthy) if not ok]


def why_held(containers: List[str]) -> str:
    """The rest of a sentence that starts with what was not done."""
    checks = " ; ".join(f"docker logs {c}" for c in containers)
    return (f"because it depends on {' and '.join(containers)}, not running and healthy "
            f"(check: {checks})")


def container_of(compose_dir: Path, compose_file: str, service: str) -> str:
    """The container name of ``service``, as dependencies() names it."""
    try:
        doc = yaml.safe_load((Path(compose_dir) / compose_file).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return service
    return ((doc.get("services") or {}).get(service) or {}).get("container_name") or service
