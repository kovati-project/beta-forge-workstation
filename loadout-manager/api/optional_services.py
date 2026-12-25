"""DISABLED_SERVICES: the services this host has opted out of (#385).

The host scripts read it (scripts/lib/optional-services.sh) to not create or
start them. The API reads the same line of docker/.env the same way, so that the
UI cannot start what the host opted out of. Only the file is read: a variable
exported in a host shell is not visible here. Stopping is always allowed.
"""

import logging
import re
from pathlib import Path
from typing import FrozenSet, Optional

from fastapi import HTTPException

from .envfile import shell_value

logger = logging.getLogger(__name__)


def disabled_services(env_file: Path) -> FrozenSet[str]:
    """The compose service names listed in DISABLED_SERVICES, parsed as
    _read_disabled_services does (not envfile.read_env, whose value is
    compose's): from env_file_value's value anything from a "#" on is dropped, as
    are quotes and CRs; commas count as spaces. Empty without a file. Raises
    OSError for one that cannot be read."""
    value = shell_value(Path(env_file), "DISABLED_SERVICES")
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
