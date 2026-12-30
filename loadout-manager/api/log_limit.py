"""Warnings for failures on a polled or per-request path, which would otherwise
be logged again on every call."""

import logging
import time
from typing import Dict, Tuple

logger = logging.getLogger(__name__)

RELOG_SECONDS = 300
_warned: Dict[Tuple, float] = {}    # (logger, message, args) -> when last logged


def warn_occasionally(log: logging.Logger, message: str, *args) -> None:
    """log.warning(message, *args), at most once per RELOG_SECONDS for the same
    logger, message and args."""
    key = (log.name, message, tuple(str(a) for a in args))
    now = time.monotonic()
    if key not in _warned or now - _warned[key] >= RELOG_SECONDS:
        _warned[key] = now
        log.warning(message, *args)


def warn_env_unreadable(error: Exception) -> None:
    """For a reader of one setting that goes on without docker/.env (an OSError,
    or a UnicodeError for bytes that are not UTF-8). The type only: every such
    reader then shares one line, and the text of a UnicodeDecodeError quotes the file."""
    warn_occasionally(logger, "Cannot read docker/.env (%s): the settings in it are not applied, "
                      "the start-up environment or the defaults are used", type(error).__name__)
