"""Writing the state files, and keeping one that could not be used before a new
one takes its place."""

import contextlib
import os
import stat
import tempfile
from pathlib import Path
from typing import Callable, Optional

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


def _write_synced(fd: int, data) -> None:
    """Write ``data`` (str or bytes) to ``fd``, on disk when this returns."""
    with os.fdopen(fd, "wb" if isinstance(data, bytes) else "w") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _sync_directory(directory: str) -> None:
    # Best effort: the file is written, so this must not report a failed write.
    with contextlib.suppress(OSError):      # Windows cannot open a directory
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def replace_durably(path, text, tmp=None, *, mode: int = 0o666, prefix: str = ".tmp-",
                    suffix: str = "",
                    before_replace: Optional[Callable] = None) -> None:
    """Replace ``path`` with ``text`` (str or bytes) so that a crash or power cut
    leaves the old file or the new one: a temp file in the same directory, on disk
    before it is renamed over ``path``, then the directory. When this raises,
    ``path`` is as it was and the temp file is removed.

    ``tmp`` names the temp file, created with ``mode`` less the umask; without it
    one with a new name (mode 600) is made from ``prefix`` and ``suffix``.
    ``before_replace(tmp)`` runs between writing and renaming."""
    directory = os.path.dirname(path) or "."
    fd = None
    if tmp is None:
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=suffix)
    try:
        if fd is None:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                         | getattr(os, "O_BINARY", 0), mode)
        _write_synced(fd, text)     # or a power cut can leave the renamed file empty
        if before_replace:
            before_replace(tmp)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _sync_directory(directory)


def copy_durably(source: Path, copy: Path) -> None:
    """replace_durably() ``copy`` with what ``source`` holds. A copy that is there
    keeps its mode; a new one gets 666 less the umask."""
    tmp = copy.with_name(copy.name + ".tmp")
    try:
        mode = stat.S_IMODE(os.stat(copy).st_mode)
    except FileNotFoundError:
        replace_durably(copy, source.read_bytes(), tmp)
    else:       # chmod: the umask, or a temp file left by a crash, can differ
        replace_durably(copy, source.read_bytes(), tmp, mode=mode,
                        before_replace=lambda t: os.chmod(t, mode))


def create_durably(path, data, mode: int = 0o600) -> None:
    """Write ``data`` to a file that is not there yet (FileExistsError when it is),
    created with ``mode`` less the umask and on disk when this returns. When the
    write fails, the file is removed again."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), mode)
    try:
        _write_synced(fd, data)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise
    _sync_directory(os.path.dirname(path) or ".")
