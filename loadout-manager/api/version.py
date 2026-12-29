"""
GET /api/version: which release this loadout-manager is.

The version comes from the VERSION file at the repository root, the single
source of truth (docs/releasing.md). It is read from disk, not baked into the
image: compose.loadout.yml bind-mounts ../loadout-manager over /app, so the
code that runs is the checkout, and it mounts ../VERSION at /VERSION. Relative
to this file the root is parents[2] in both places (the repo checkout, and "/"
inside the container), so one lookup serves both.

The build and commit are whatever the operator put in KOVATI_BUILD and GIT_SHA
(optionally in docker/.env; no script sets them, so the compose config stays the
same between commands and compose never recreates the container because of
them). Unset or empty means "unknown"; nothing is guessed.
"""

import os
from pathlib import Path

from fastapi import APIRouter

router = APIRouter()

UNKNOWN = "unknown"
VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"


def get_version() -> str:
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip() or UNKNOWN
    except (OSError, UnicodeError):
        return UNKNOWN


def _env(name: str) -> str:
    return os.environ.get(name, "").strip() or UNKNOWN


@router.get("/version")
def version():
    return {
        "version": get_version(),
        "build": _env("KOVATI_BUILD"),
        "commit": _env("GIT_SHA"),
    }
