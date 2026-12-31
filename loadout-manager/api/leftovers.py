"""Clean up temporary files left by an interrupted save.

A save writes a temporary file and renames or removes it at once. A process that
is killed in between leaves it behind, under a new name each time.

Only a regular file with exactly such a name (_places), in exactly its folder, is
removed, and only after this process has seen it unchanged for STALE_SECONDS. A
running save needs moments, so this holds also for one of a second process or of
a host script. The time is measured with the monotonic clock: the date of the
file and the date of the host, which may be wrong or be set right at any moment,
play no part. So nothing is removed right at start, but STALE_SECONDS later.
"""

import asyncio
import contextlib
import logging
import os
import re
import stat
import time
from pathlib import Path
from typing import Dict, Iterator, Optional, Set, Tuple

from . import envfile, keys, operations, rotation_times, setup, stack
from . import secrets as secrets_api
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

STALE_SECONDS = 600     # as env_file_complete in scripts/lib/env-file.sh

_MKSTEMP = "[a-z0-9_]{8}"       # the random part tempfile.mkstemp gives a name
_MKTEMP = "[A-Za-z0-9]{6}"      # and the one mktemp gives it in the host scripts

# path -> (what the file was like, time.monotonic() when it was first seen so)
_seen: Dict[str, Tuple[tuple, float]] = {}
_refused: Set[str] = set()      # could not be removed, and that has been logged
_task: Optional[asyncio.Task] = None


def _env_is_settled(env: Path) -> bool:
    """docker/.env is there, holds something and no write of it is unfinished.
    Until then nothing beside it is touched."""
    try:
        return env.is_file() and env.stat().st_size > 0 and not envfile.pending_copies(env)
    except (OSError, UnicodeError):
        return False


def _places() -> Iterator[Tuple[Path, str]]:
    """(folder, pattern of the whole name) of every temporary file that is
    removed. A file that is kept on purpose (.env.bak-write-*, .env.bak-<time>,
    <name>.damaged, ...) must match none of them. A temporary file whose name is
    the same every time is not listed: the next save takes it over."""
    env = Path(secrets_api.ENV_FILE)
    if _env_is_settled(env):
        name = re.escape(env.name)
        # loadout-manager, env_file_write and n8n-key.sh, in that order
        yield env.parent, rf"{name}\.bak-(?:new-(?:{_MKSTEMP}|{_MKTEMP})|n8n-{_MKTEMP})"
        yield env.parent / envfile.PENDING_DIR, rf"{name}\.bak-new-{_MKSTEMP}"
    yield Path(keys.KEYS_FILE).parent, rf"\.api_keys\.{_MKSTEMP}"
    yield Path(rotation_times.PATH).parent, rf"\.secret-rotations-{_MKSTEMP}\.tmp"
    yield Path(stack.PREVIOUS_IMAGES_PATH).parent, rf"\.stack-previous-{_MKSTEMP}\.tmp"
    yield Path(operations.ALERTMANAGER_CONFIG).parent, rf"\.alertmanager-{_MKSTEMP}\.tmp"
    # the one fixed name: that file is written once only, so no later save takes it over
    key = setup._wg_key_file()
    yield key.parent, re.escape(f"{key.name}.tmp")


def _found() -> Iterator[Tuple[str, tuple]]:
    """(path, what the file is like) of the temporary files that are there now."""
    for folder, pattern in _places():
        if os.path.islink(folder):
            continue
        try:
            names = os.listdir(folder)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as e:
            warn_occasionally(logger, "Cannot look for temporary files left by an "
                              "interrupted save in %s (%s)", folder, type(e).__name__)
            continue
        for name in names:
            if not re.fullmatch(pattern, name):
                continue
            path = os.path.join(folder, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue        # gone since, or not to be looked at
            if stat.S_ISREG(info.st_mode):
                yield path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        return
    except OSError as e:
        if path not in _refused:
            _refused.add(path)
            logger.warning("Cannot remove a temporary file left by an interrupted save: "
                           "%s (%s)", path, type(e).__name__)
        return
    logger.info("Removed a temporary file left by an interrupted save: %s", path)


def sweep() -> None:
    """Remove the files that have been seen unchanged for STALE_SECONDS, and note
    the ones that are new."""
    now = time.monotonic()
    seen: Dict[str, Tuple[tuple, float]] = {}
    for path, state in _found():
        before = _seen.get(path)
        if before is None or before[0] != state:
            seen[path] = (state, now)
            continue
        seen[path] = before
        if now - before[1] >= STALE_SECONDS:
            _remove(path)
    _seen.clear()
    _seen.update(seen)


async def _run() -> None:
    while True:
        try:
            await asyncio.to_thread(sweep)
        except Exception as e:      # this must not end the watch, nor be loud
            warn_occasionally(logger, "Could not clean up temporary files left by an "
                              "interrupted save (%s)", type(e).__name__)
        # a second more, so that what this pass noted is due at the next one
        await asyncio.sleep(STALE_SECONDS + 1)


def start() -> None:
    """Look now and then every STALE_SECONDS, beside everything else."""
    global _task
    _task = asyncio.create_task(_run())


async def stop() -> None:
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _task
