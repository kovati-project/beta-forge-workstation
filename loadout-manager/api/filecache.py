"""Small caches for values read from files and slow probes (#274).

Polled endpoints (/status every 3 s, /api/services every 10 s, the access
middleware on every request) used to re-read and re-parse the same files and
re-initialise NVML on each call. These helpers keep the last result:

* FileCache: a value derived from one or more files, reloaded when any of
  them changes. The key per file is (path, mtime_ns, size, inode, ctime_ns),
  or "missing". A file modified within the last RACY_SECONDS is never served
  from the cache: two writes inside one filesystem timestamp tick can leave
  the same mtime and size, and an in-place write (docker/.env is a bind mount
  and is rewritten in place) keeps the inode. Such a file is simply re-read
  on every call until it has been quiet for RACY_SECONDS (the "racy git"
  rule), so a stale value can never stick.

* LastValue: the last result of a slow probe (NVML, api/gpu.py).

Both are thread-safe; callers get the cached object itself and must copy it
if they mutate it.
"""

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Tuple, Union

PathLike = Union[str, Path]

# A file changed this recently is re-read on every call (see module docstring).
RACY_SECONDS = 2.0


def _signature(paths: Iterable[PathLike]) -> Optional[Tuple]:
    """Change key for `paths`, or None when one of them changed too recently
    to be trusted (or cannot be stat'ed for a reason other than not existing)."""
    now = time.time()
    sig = []
    for p in paths:
        p = str(p)
        try:
            st = os.stat(p)
        except FileNotFoundError:
            sig.append((p, None))
            continue
        except OSError:
            return None
        if now - st.st_mtime < RACY_SECONDS or now - st.st_ctime < RACY_SECONDS:
            return None
        sig.append((p, st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns))
    return tuple(sig)


class FileCache:
    """``get(paths, loader)`` returns ``loader()``, reusing the previous result
    while the same `paths` are unchanged. A loader that raises is not cached."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._key: Optional[Tuple] = None
        self._value: Any = None

    def get(self, paths: Iterable[PathLike], loader: Callable[[], Any]) -> Any:
        paths = list(paths)
        key = _signature(paths)
        if key is not None:
            with self._lock:
                if self._key == key:
                    return self._value
        value = loader()
        if key is not None and _signature(paths) == key:   # unchanged while loading
            with self._lock:
                self._key, self._value = key, value
        return value

    def clear(self) -> None:
        with self._lock:
            self._key, self._value = None, None


class LastValue:
    """The last value that was put in, for a probe whose result is reused for a
    while. Nothing waits here: whoever finds it too old runs the probe itself."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._value: Any = None

    def put(self, value: Any) -> None:
        with self._lock:
            self._value = value

    def last(self) -> Any:
        """The value, or None when there is none."""
        with self._lock:
            return self._value

    def clear(self) -> None:
        self.put(None)
