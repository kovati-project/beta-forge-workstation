"""When each platform secret was last rotated through this API (#580).

One JSON file in loadout-manager's persisted data directory:
``{key: {"at": "<UTC time>", "all_services_recreated": bool}}``. Times only,
never a value or anything derived from one.

A key without an entry is "not recorded", which is not "never rotated": its
value can have been changed by hand, by scripts/init-secrets.sh or before
rotations were recorded, so the API never says "never". Nor does an entry notice
a later change to docker/.env.

Nothing here raises: by the time a time is written the secret has been changed,
and a lost record must not report that rotation as failed.
"""

import contextlib
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable

logger = logging.getLogger(__name__)

# /data/loadout-manager is the volume compose.loadout.yml persists.
PATH = Path(os.getenv("SECRET_ROTATIONS_PATH", "/data/loadout-manager/secret_rotations.json"))


def _read() -> Dict[str, Dict]:
    """The usable entries of the file; OSError if it cannot be read, ValueError
    if it is not what this module writes."""
    data = json.loads(PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return {key: {"at": entry["at"],
                  "all_services_recreated": entry.get("all_services_recreated") is True}
            for key, entry in data.items()
            if isinstance(entry, dict) and isinstance(entry.get("at"), str)}


def load() -> Dict[str, Dict]:
    """The recorded rotations by key. A file that is missing or cannot be used
    records nothing."""
    try:
        return _read()
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.warning("Ignoring unreadable rotation times %s: %s", PATH, e)
        return {}


def _write(records: Dict[str, Dict]) -> None:
    """Atomically: a crash leaves the old file or the new one."""
    PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=PATH.parent, prefix=".secret-rotations-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(records, f, indent=2)
        os.replace(tmp, PATH)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _update(change: Callable[[Dict[str, Dict]], None]) -> None:
    """Read, change and replace the file. No lock: rotations hold one claim
    (secrets._claim_rotation) and this never awaits."""
    try:
        try:
            records = _read()
        except FileNotFoundError:
            records = {}
        except ValueError as e:     # nothing in it can be read, so start again
            logger.warning("Replacing unreadable rotation times %s: %s", PATH, e)
            records = {}
        # any other OSError: leave a file that may be fine alone
        change(records)
        _write(records)
    except OSError as e:
        logger.warning("Could not record the rotation time in %s: %s", PATH, e)


def record_rotated(key: str) -> None:
    """``key`` got a new value now. Its services count as not recreated until
    record_recreated, so a rotation cut off before that is not shown as complete."""
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def change(records):
        records[key] = {"at": at, "all_services_recreated": False}

    _update(change)


def record_recreated(keys: Iterable[str]) -> None:
    """No service that uses one of ``keys`` was left with the old value."""
    keys = list(keys)
    if not keys:
        return

    def change(records):
        for key in keys:
            if key in records:
                records[key]["all_services_recreated"] = True

    _update(change)
