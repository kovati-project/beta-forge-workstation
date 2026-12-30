"""Long runs started from the API that outlive the request that started them.

A run (a backup, the setup wizard's image pull) used to live inside the SSE
generator of the request that started it: when the client went away the
generator was cancelled, but the subprocess it had started kept going, and the
API forgot about it. A ``Job`` is the run's state instead: an asyncio task does
the work and appends its output to the job; any number of streams follow the
job, and a client that disconnects stops only its own stream.
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Awaitable, Callable, Dict, List, Optional, Set

from .envfile import EnvUnreadableError

logger = logging.getLogger(__name__)

_tasks: Set["asyncio.Task"] = set()   # strong references: the loop keeps only weak ones

# Most log lines a job's GET returns (``n``): /api/backup/job, /api/setup/provision/job
# and /api/stack/update/job. A backup or setup run prints a few hundred; the whole
# output is on the job's /stream.
MAX_DESCRIBE_LINES = 5000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Job:
    """One run: its status and its output lines.

    ``status`` is running | success | fail. The last line says how the run ended
    ("✓ ..." or "✗ ..."; the stack update words its own), so a stream's last event
    is its result. With ``max_lines`` only that many of the latest lines are kept,
    and a reader of the older ones is told how many are gone.
    """

    def __init__(self, max_lines: Optional[int] = None):
        self.started = _now()
        self.finished: Optional[str] = None
        self.status = "running"
        self.rc: Optional[int] = None
        self.lines: List[str] = []       # the output, less the oldest ``dropped`` lines
        self.dropped = 0
        self.max_lines = max_lines
        self._changed = asyncio.Event()

    @property
    def running(self) -> bool:
        return self.status == "running"

    def add(self, text: str) -> None:
        # One SSE event per line: a newline inside would split it.
        self.lines.append(text.replace("\r", " ").replace("\n", " "))
        if self.max_lines and len(self.lines) > self.max_lines:
            del self.lines[0]
            self.dropped += 1
        self._changed.set()
        self._changed = asyncio.Event()

    def finish(self, status: str, line: str) -> None:
        if not self.running:
            return
        self.status = status
        self.finished = _now()
        self.add(line)

    def describe(self, n: int = 200) -> Dict:
        """Status and the last ``n`` lines; the routes bound ``n`` to
        0..MAX_DESCRIBE_LINES."""
        log = self.lines[-n:] if n > 0 else []
        if self.dropped and n > len(self.lines):
            log = [_not_kept(self.dropped), *log]
        return {
            "status": self.status,
            "started": self.started,
            "finished": self.finished,
            "rc": self.rc,
            # How it ended ("✓ ..." or "✗ ..."); None while running.
            "result": self.lines[-1] if not self.running and self.lines else None,
            "lines": self.dropped + len(self.lines),
            "log": log,
        }

    async def follow(self):
        """SSE events: every line so far, then each new one until the run ends."""
        i = 0   # counted from the run's first line, kept or not
        while True:
            changed = self._changed
            # ``dropped`` can grow during any yield
            while i < self.dropped + len(self.lines):
                if i < self.dropped:
                    gone, i = self.dropped - i, self.dropped
                    yield f"data: {_not_kept(gone)}\n\n"
                    continue
                line = self.lines[i - self.dropped]
                i += 1
                yield f"data: {line}\n\n"
            if not self.running:
                return
            await changed.wait()


def _not_kept(count: int) -> str:
    return f"({count} earlier line{'' if count == 1 else 's'} not kept)"


def launch(job: Job, work: Callable[[Job], Awaitable[None]],
           on_exit: Optional[Callable[[], None]] = None) -> "asyncio.Task":
    """Run ``work(job)`` as a task of its own. ``work`` ends the job with
    ``job.finish``; if it raises or returns without doing so, the job is ended as
    failed here. ``on_exit`` runs when the task ends, whatever happened."""

    async def runner():
        try:
            await work(job)
        except asyncio.CancelledError:
            job.finish("fail", "✗ Interrupted: the API stopped while it ran")
            raise
        except Exception as e:
            # The text can name paths (#364): log it, keep it out of the stream.
            logger.exception("Run failed")
            if isinstance(e, EnvUnreadableError):     # fixed text, nothing from the file
                job.finish("fail", f"✗ {e}")
            job.finish("fail", f"✗ Error: {type(e).__name__}; see the loadout-manager log")
        finally:
            job.finish("fail", "✗ The run ended without a result")   # no-op if it finished
            if on_exit is not None:
                on_exit()

    task = asyncio.create_task(runner())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task
