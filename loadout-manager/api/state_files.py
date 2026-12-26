"""Keeping a state file that could not be used, before a new one takes its place."""

import os
from pathlib import Path
from typing import Optional

# <name>.damaged, .damaged-2, .damaged-3: bounded, so a fault that repeats cannot
# fill the disk.
MAX_COPIES = 3


def set_aside(path: Path) -> Optional[Path]:
    """Rename ``path`` to the first free copy name and return that: atomic,
    content and mode kept, no earlier copy replaced. None, with nothing renamed,
    when every name is taken. OSError when it cannot be done.

    loadout-manager is the only writer of these files and calls this for one
    file from one place at a time, so no copy appears between check and rename."""
    for n in range(1, MAX_COPIES + 1):
        copy = path.with_name(path.name + ".damaged" + (f"-{n}" if n > 1 else ""))
        try:
            os.lstat(copy)
        except FileNotFoundError:       # any other error: the name may be taken
            os.rename(path, copy)
            return copy
    return None
