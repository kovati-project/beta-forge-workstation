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
import os
from pathlib import Path
from typing import Dict, List, Tuple

import yaml

from . import secrets as secrets_api  # _run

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


def _seconds(name: str, default: int, minimum: int) -> int:
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value >= minimum else default


async def wait_healthy(container: str) -> bool:
    """wait_db_healthy of databases.sh. A container without a healthcheck has to be
    running, not restarting and have the same start time at two checks
    DB_STABLE_INTERVAL seconds apart. Gives up after DB_WAIT_TIMEOUT seconds; at
    once for one that is absent, unreadable or not running."""
    limit = _seconds("DB_WAIT_TIMEOUT", 180, 0)
    gap = _seconds("DB_STABLE_INTERVAL", 5, 1)
    waited, seen = 0, None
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
            if restarting == "false":
                if started == seen:
                    return True
                seen = started
            else:
                seen = None
        if waited >= limit:
            return False
        await _sleep(pause)
        waited += pause


async def unhealthy_dependencies(compose_dir: Path, compose_file: str, service: str) -> List[str]:
    """The databases and Redis ``service`` depends on that did not get healthy:
    while there are any, it must not be applied."""
    containers = dependencies(compose_dir, compose_file, service)
    healthy = await asyncio.gather(*(wait_healthy(c) for c in containers))
    return [c for c, ok in zip(containers, healthy) if not ok]


def why_held(containers: List[str]) -> str:
    """The rest of a sentence that starts with what was not done."""
    checks = " ; ".join(f"docker logs {c}" for c in containers)
    return (f"because it depends on {' and '.join(containers)}, not running and healthy "
            f"(check: {checks})")
