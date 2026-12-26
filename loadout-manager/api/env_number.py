"""
Numeric settings from the process environment. A bare ``int(os.getenv(...))``
at import time stops the service on a typo; this warns and uses the default.
"""

import logging
import os
from typing import Union

from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

Number = Union[int, float]


def env_number(name: str, default: Number, *, minimum: Number, maximum: Number,
               integer: bool = False) -> Number:
    """``name`` as a number from ``minimum`` to ``maximum`` (an int with
    ``integer``). Unset or blank is the default; so is anything else, with a
    warning that names the variable and not its value."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw) if integer else float(raw)
    except ValueError:
        value = None
    # NaN fails every comparison, so the range check refuses it and infinity
    if value is None or not minimum <= value <= maximum:
        warn_occasionally(logger, "%s is not a number from %s to %s; using %s",
                          name, minimum, maximum, default)
        return default
    return value
