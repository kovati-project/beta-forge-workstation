"""The host path of docker/ (HOST_COMPOSE_DIR), taken from this container's mounts.

compose.loadout.yml sets HOST_COMPOSE_DIR from REPO_ROOT, which the deploy
scripts export but a plain `docker compose -f docker/compose.loadout.yml up -d`
does not, leaving a fixed fallback path. With a checkout elsewhere, every
relative bind mount compose resolves here points at the wrong host directory and
a database with one (postgres, init.sql) reports a definition change that no
recreate clears (#379). The host source of the /compose mount is the directory
compose really started this container from, so it wins.
"""

import json
import logging
import os
import socket
import subprocess
from typing import Optional

from . import backup, services
from . import secrets as secrets_api

logger = logging.getLogger(__name__)


def mounted_source(destination: str) -> Optional[str]:
    """Host path bind-mounted at `destination` in this container, or None when
    docker cannot say (run outside a container, no socket)."""
    try:
        # inside a container the hostname is its own id
        out = subprocess.run(
            ["docker", "container", "inspect", "--format", "{{json .Mounts}}", socket.gethostname()],
            capture_output=True, text=True, timeout=10)
        if out.returncode != 0:
            return None
        return next((m["Source"] for m in json.loads(out.stdout)
                     if m.get("Destination") == destination and m.get("Type") == "bind"
                     and os.path.isabs(m.get("Source", ""))), None)
    except Exception as e:
        logger.warning("Could not read this container's mounts: %s", e)
        return None


def apply() -> None:
    """Point every compose invocation at the mounted checkout. Keeps the
    configured HOST_COMPOSE_DIR when the mount cannot be read."""
    source = mounted_source(str(secrets_api.COMPOSE_DIR))
    if not source:
        return
    if source != secrets_api.HOST_COMPOSE_DIR:
        logger.warning("HOST_COMPOSE_DIR is %r but %s is mounted from %s; using the mounted path",
                       secrets_api.HOST_COMPOSE_DIR, secrets_api.COMPOSE_DIR, source)
    secrets_api.HOST_COMPOSE_DIR = source
    services._HOST_COMPOSE_DIR = source
    backup.HOST_COMPOSE_DIR = source
