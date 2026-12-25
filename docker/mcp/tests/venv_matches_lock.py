"""Check that a container venv holds exactly the releases its lock pins (#376).

    docker exec <container> <venv>/bin/pip freeze --all | python venv_matches_lock.py <lock>

`pip freeze --all` lists every installed distribution. Each one must be pinned in
the lock at the same version, and every pin whose environment marker applies on
the container's platform must be installed, so a venv that took anything from
outside the lock (or missed a pin) fails. pip, and setuptools on Pythons whose
venv still seeds it, come from `python -m venv`, not from the lock; they are the
only names allowed to be missing from it.
"""

import re
import sys
from pathlib import Path

SEEDED = {"pip", "setuptools"}


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def lock_pins(path):
    """{name: version} of a uv lock, markers dropped (every pin of the MCP locks
    applies on Linux; the CI lock's Windows-only pins are never checked here)."""
    text = Path(path).read_text(encoding="utf-8").replace("\\\n", " ")
    pins = {}
    for line in text.splitlines():
        spec = line.split("#", 1)[0].strip()
        m = re.match(r"([A-Za-z0-9._-]+)(?:\[[^\]]*\])?==([^\s;]+)\s*(;[^-]*)?", spec)
        if m:
            marker = (m.group(3) or "").lower()
            if "win32" in marker or "darwin" in marker or "windows" in marker:
                continue
            pins[norm(m.group(1))] = m.group(2)
    return pins


def main():
    pins = lock_pins(sys.argv[1])
    installed = {}
    for line in sys.stdin.read().splitlines():
        if "==" in line:
            name, version = line.strip().split("==", 1)
            installed[norm(name)] = version
    extra = {n: v for n, v in installed.items() if n not in SEEDED and pins.get(n) != v}
    missing = {n: v for n, v in pins.items() if installed.get(n) != v}
    print(f"{sys.argv[1]}: {len(pins)} pins, {len(installed)} installed")
    if extra or missing:
        print(f"installed but not pinned at that version: {extra}")
        print(f"pinned but not installed: {missing}")
        sys.exit(1)


if __name__ == "__main__":
    main()
