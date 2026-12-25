"""The Authentik upgrade marker (#290).

scripts/upgrade-authentik.sh writes AUTHENTIK_UPGRADE_IN_PROGRESS=<release> to
docker/.env before it recreates Authentik on that release, and removes it once the
release is healthy. While it is set, AUTHENTIK_TAG is the last release that came up
but the database may be partly migrated past it, so nothing in this API may
(re)create or start the Authentik server or worker: Update stack, Stack rollback,
service start, Operations restart and secret rotation all refuse.
scripts/lib/authentik-upgrade.sh holds the same key for update.sh, start-all.sh and
deploy-phase13.sh.
"""

from pathlib import Path
from typing import Optional

from fastapi import HTTPException

KEY = "AUTHENTIK_UPGRADE_IN_PROGRESS"
COMPOSE_FILE = "compose.auth.yml"
SERVICES = ("authentik", "authentik-worker")


def marker(env_file: Path) -> Optional[str]:
    """The release an unfinished upgrade-authentik.sh step names, else None."""
    try:
        text = Path(env_file).read_text(encoding="utf-8")
    except OSError:
        return None
    value = ""
    for line in text.splitlines():
        if line.startswith(KEY + "="):
            value = line.split("=", 1)[1].strip().strip('"')
    return value or None


def is_authentik(compose_file: Optional[str], service: Optional[str]) -> bool:
    return compose_file == COMPOSE_FILE and service in SERVICES


def help_text(release: str) -> str:
    return (f"The Authentik upgrade to {release} did not finish ({KEY}={release} in "
            f"docker/.env), so authentik and authentik-worker are not (re)created or started: "
            f"the database may be partly migrated to {release}, and an older Authentik must not "
            f"run against it. If {release} is still migrating, wait until authentik is healthy, "
            f"then on the host run bash scripts/upgrade-authentik.sh (it continues from there). "
            f"If it failed, restore the database dump upgrade-authentik.sh printed (CHANGELOG, "
            f"Authentik upgrade note), then run bash scripts/upgrade-authentik.sh --clear-marker.")


def refuse_if_in_progress(env_file: Path, compose_file: Optional[str], service: Optional[str]) -> None:
    """409 when ``service`` is the Authentik server or worker and the marker is set."""
    if not is_authentik(compose_file, service):
        return
    release = marker(env_file)
    if release:
        raise HTTPException(status_code=409, detail=help_text(release))
