"""Which entries of profiles.yaml can be used as loadouts.

It is edited by hand, so one bad entry is left out and named rather than
breaking every route that reads the file, as custom_loadouts does for its own.
What is left out keeps its name: callers must not take it as free or as unknown.
"""

import logging
import re
from pathlib import Path
from typing import Dict, Optional

from fastapi import HTTPException

from . import custom_loadouts, yaml_load
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

UNREADABLE = "Cannot read profiles.yaml; see the loadout-manager log"
_GPU = re.compile(r"[0-9]{1,3}")


class ProfilesUnreadable(HTTPException):
    """profiles.yaml as a whole cannot be used. An HTTPException, so that a
    route which does not catch it answers 503 with fixed text."""

    def __init__(self) -> None:
        super().__init__(status_code=503, detail=UNREADABLE)


class Builtins(dict):
    """The usable loadouts of profiles.yaml. ``unusable``: name -> why (fixed
    text, safe to serve) for the entries left out."""

    def __init__(self, usable: Optional[Dict] = None, unusable: Optional[Dict] = None):
        super().__init__(usable or {})
        self.unusable: Dict[str, str] = unusable or {}


def _names(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _gpus(value) -> bool:
    return isinstance(value, list) and all(
        (type(v) is int and 0 <= v < 1000) or (isinstance(v, str) and bool(_GPU.fullmatch(v)))
        for v in value)


def _text(value) -> bool:
    return value is None or isinstance(value, str)


# Keys that may be left blank, and what that stands for.
_BLANK = {"services": list, "compose_files": list, "gpu_assignment": dict,
          "exclusive_gpus": list, "incompatible_with": list, "compatible_with": list}

# key -> (check, what it has to be). Only `services` has to be there.
_FIELDS = {
    "services": (_names, "a list of service names"),
    "compose_files": (_names, "a list of file names"),
    "gpu_assignment": (lambda v: isinstance(v, dict) and all(
        isinstance(k, str) and _gpus(g) for k, g in v.items()), "services with lists of GPUs"),
    "exclusive_gpus": (_gpus, "a list of GPUs"),
    "incompatible_with": (_names, "a list of loadout names"),
    "compatible_with": (_names, "a list of loadout names"),
    "nvlink_pairs": (lambda v: v is None or (isinstance(v, list) and all(map(_gpus, v))),
                     "a list of GPU pairs"),
    # NaN and infinity fail the comparison: no response could carry them
    "vram_required_gb": (lambda v: v is None or (type(v) in (int, float) and -1e9 < v < 1e9),
                         "a number"),
    "description": (_text, "text"),
    "accent": (_text, "text"),
}


def _filled(entry: Dict) -> Dict:
    """``entry`` with a blank key (``services:`` with nothing after it) as the
    empty list or mapping, so that no reader meets None."""
    filled = {k: _BLANK[k]() if v is None and k in _BLANK else v for k, v in entry.items()}
    assigned = filled.get("gpu_assignment")
    if isinstance(assigned, dict):
        filled["gpu_assignment"] = {s: [] if g is None else g for s, g in assigned.items()}
    return filled


def _problem(name, entry) -> Optional[str]:
    """Why this entry cannot be a loadout, without quoting it; None if it can."""
    if not isinstance(name, str):
        return "its name is not text"
    if not isinstance(entry, dict):
        return "it is not a mapping"
    if "services" not in entry:
        return "'services' is missing"
    for key, (ok, wanted) in _FIELDS.items():
        if key in entry and not ok(entry[key]):
            return f"'{key}' is not {wanted}"
    # As good as missing: what it left running would belong to no loadout.
    if not entry["services"] and (entry.get("gpu_assignment") or entry.get("exclusive_gpus")):
        return "it has GPUs and no 'services'"
    if not custom_loadouts._all_encodable(name, entry):
        return "its text is not valid UTF-8"
    return None


def check(entries: Dict) -> Builtins:
    """``entries`` split into the usable ones and the rest, which are logged."""
    found = Builtins()
    for name, entry in entries.items():
        if isinstance(entry, dict):
            entry = _filled(entry)
        problem = _problem(name, entry)
        if problem is None:
            found[name] = entry
            continue
        label = custom_loadouts._label(name)
        warn_occasionally(logger, "profiles.yaml: loadout '%s' is left out: %s", label, problem)
        found.unusable[label] = (f"its entry in profiles.yaml cannot be used ({problem}); "
                                 f"see the loadout-manager log")
    return found


def read(path: Path) -> Builtins:
    """check() of the file's `profiles` mapping. Raises ProfilesUnreadable."""
    try:
        entries = yaml_load.load(path)["profiles"]
        if not isinstance(entries, dict):
            raise TypeError("'profiles' is not a mapping")
    except (OSError, yaml_load.YamlParseError) as e:
        warn_occasionally(logger, "Cannot read %s: %s", path, e)
        raise ProfilesUnreadable() from e
    except (KeyError, TypeError) as e:     # not their text: it can quote the file
        warn_occasionally(logger, "%s has no 'profiles' mapping", path)
        raise ProfilesUnreadable() from e
    return check(entries)
