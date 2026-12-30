"""Every NVML call runs in one thread, and nobody waits for it longer than a limit.

An NVML call cannot be cut off: when the driver hangs, the thread that made the
call stays in it until the driver answers. Made from the request threads, such
calls took the whole API with them, as each one held a thread of a pool the other
endpoints need. Here a hang costs this one thread. A caller gives up after its
limit, and one that comes while a call is already stuck that long is told at once.
When the driver answers again, the thread carries on by itself.
"""

import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Optional


class NvmlNotAnswering(Exception):
    """No answer within the limit. `stuck_for` is how many seconds the call that
    is running has been waiting for the driver."""

    def __init__(self, stuck_for: float):
        super().__init__("the NVIDIA driver does not answer")
        self.stuck_for = stuck_for


class _Job:
    def __init__(self, fn: Callable[[], Any], key: Optional[str]):
        self.fn, self.key = fn, key
        self.done = threading.Event()
        self.waiting = 0
        self.value: Any = None
        self.error: Optional[BaseException] = None


class NvmlThread:
    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._jobs: Deque[_Job] = deque()
        self._running: Optional[_Job] = None
        self._since = 0.0
        self._thread: Optional[threading.Thread] = None

    def _stuck_for(self) -> float:
        return time.monotonic() - self._since if self._running else 0.0

    def call(self, fn: Callable[[], Any], limit: float, key: Optional[str] = None) -> Any:
        """``fn()``, run in the thread; what it raises is raised here. Raises
        NvmlNotAnswering after `limit` seconds. Blocking: not for the event loop.

        Callers that give the same `key` share one run of it, also one that has
        already begun. Without a key `fn` starts after this call, which is what a
        caller that needs a fresh reading wants."""
        with self._changed:
            if self._stuck_for() >= limit:
                raise NvmlNotAnswering(self._stuck_for())
            job = self._find(key) or self._add(fn, key)
            job.waiting += 1
        answered = job.done.wait(limit)
        with self._changed:
            job.waiting -= 1
            if not answered and not job.done.is_set():
                if not job.waiting and job in self._jobs:
                    self._jobs.remove(job)          # nobody is left to read it
                raise NvmlNotAnswering(self._stuck_for())
        if job.error is not None:
            raise job.error
        return job.value

    def _find(self, key: Optional[str]) -> Optional[_Job]:
        if key is None:
            return None
        jobs = [self._running, *self._jobs]
        return next((j for j in jobs if j is not None and j.key == key), None)

    def _add(self, fn: Callable[[], Any], key: Optional[str]) -> _Job:
        if self._thread is None or not self._thread.is_alive():
            # daemon: a hung driver must not keep the process from ending
            thread = threading.Thread(target=self._run, name="nvml", daemon=True)
            thread.start()
            self._thread = thread
        job = _Job(fn, key)
        self._jobs.append(job)
        self._changed.notify()
        return job

    def _run(self) -> None:
        while True:
            with self._changed:
                while not self._jobs:
                    self._changed.wait()
                job = self._running = self._jobs.popleft()
                self._since = time.monotonic()
            try:
                job.value = job.fn()
            except BaseException as e:      # the caller's to handle; the thread goes on
                job.error = e
            with self._changed:
                self._running = None
                job.done.set()


_nvml = NvmlThread()
call = _nvml.call
