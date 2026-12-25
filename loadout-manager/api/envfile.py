"""Read and update docker/.env without disturbing anything else in it."""

import os
import re
from pathlib import Path
from typing import Dict, Optional


_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "$": "$"}
_QUOTED = {'"': re.compile(r'"((?:\\.|[^"\\])*)"'), "'": re.compile(r"'((?:\\.|[^'\\])*)'")}


def _value(raw: str) -> str:
    """The value compose takes from the text after ``=``: matching quotes
    removed, ``$$`` and (in double quotes) backslash escapes resolved, and a
    `` #`` comment dropped from an unquoted value. ``${VAR}`` is left as written."""
    raw = raw.strip()
    quote = raw[:1]
    if quote in _QUOTED:
        m = _QUOTED[quote].match(raw)
        if m is None:
            return raw  # unterminated; compose refuses such a file
        if quote == "'":
            return m.group(1).replace("\\'", "'")
        return re.sub(r"\\(.)|\$\$",
                      lambda e: "$" if e.group(1) is None else _ESCAPES.get(e.group(1), e.group(0)),
                      m.group(1))
    comment = raw.find(" #", 1)  # a leading '#' is part of the value
    if comment > 0:
        raw = raw[:comment].rstrip()
    return raw.replace("$$", "$")


def read_env(path: Path) -> Dict[str, str]:
    """KEY=value pairs from a .env file, as compose reads them (the last line
    for a key wins); {} when it does not exist."""
    if not path.exists():
        return {}
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            env[key] = _value(value)
    return env


# loadout-manager's own settings under a name another compose file interpolates.
# compose.loadout.yml set LANGFUSE_URL (now LOADOUT_LANGFUSE_URL) until #408,
# so containers created before then still carry it.
_OWN_ONLY = ("LANGFUSE_URL",)


def compose_environment(path: Path) -> Optional[Dict[str, str]]:
    """Process environment for a ``docker compose`` subprocess, or None to
    inherit it unchanged.

    A process variable outranks --env-file in compose, so whatever this
    container was created with would beat the docker/.env of today. Variables
    the file defines differently are removed (the docker CLI's own excepted),
    as are the container-only ones."""
    try:
        in_file = read_env(path)
    except OSError:
        in_file = {}
    drop = {key for key, value in os.environ.items()
            if key in _OWN_ONLY
            or (key in in_file and in_file[key] != value and key not in ("PATH", "HOME")
                and not key.startswith(("DOCKER_", "COMPOSE_")))}
    if not drop:
        return None
    return {key: value for key, value in os.environ.items() if key not in drop}


def set_env_values(path: Path, values: Dict[str, str]) -> None:
    """Replace or append ``values`` in one pass; every other line (comments,
    ordering, unrelated keys) is kept byte-for-byte. A key written on several
    lines is replaced on each of them: compose takes the last one, so changing
    only the first would change nothing (#408).

    Writes in place rather than via temp-file + rename: in the container
    docker/.env is a single-file bind mount, and a rename would replace the
    inode and detach it from the host file.
    """
    existed = path.exists()
    original = path.read_text() if existed else ""
    content = original
    for key, value in values.items():
        # indentation and `export ` are kept: compose reads those lines too
        pattern = re.compile(rf"^([ \t]*(?:export[ \t]+)?){re.escape(key)}[ \t]*=.*$", re.MULTILINE)
        line = f"{key}={value}"
        if pattern.search(content):
            content = pattern.sub(lambda m: m.group(1) + line, content)
        else:
            content = (content.rstrip("\n") + "\n" if content else "") + line + "\n"
    try:
        with open(path, "r+" if existed else "w") as f:
            f.seek(0)
            f.write(content)
            f.truncate()
    except Exception:
        # A write that fails part-way (disk full) can leave the file damaged.
        # Put the original content back, best effort, before reporting failure.
        if existed:
            restore(path, original)
        raise


def restore(path: Path, content: str) -> bool:
    """Put ``content`` back into an existing file, in place. True when the file
    now holds it. Never raises."""
    try:
        if path.read_text() != content:
            with open(path, "r+") as f:
                f.seek(0)
                f.write(content)
                f.truncate()
    except Exception:
        pass
    try:
        return path.read_text() == content
    except Exception:
        return False
