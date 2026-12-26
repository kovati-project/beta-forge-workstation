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

logger = logging.getLogger(__name__)

_tasks: Set["asyncio.Task"] = set()   # strong references: the loop keeps only weak ones

# Most log lines GET /api/backup/job and /api/setup/provision/job return (``n``).
# These runs print a few hundred; the whole output is on the job's /stream.
MAX_DESCRIBE_LINES = 5000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Job:
    """One run: its status and its output lines.

    ``status`` is running | success | fail. The last line says how the run ended
    ("✓ ..." or "✗ ..."), so a stream's last event is its result.
    """

    def __init__(self):
        self.started = _now()
        self.finished: Optional[str] = None
        self.status = "running"
        self.rc: Optional[int] = None
        self.lines: List[str] = []       # the whole output; these runs print a few hundred lines
        self._changed = asyncio.Event()

    @property
    def running(self) -> bool:
        return self.status == "running"

    def add(self, text: str) -> None:
        # One SSE event per line: a newline inside would split it.
        self.lines.append(text.replace("\r", " ").replace("\n", " "))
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
        return {
            "status": self.status,
            "started": self.started,
            "finished": self.finished,
            "rc": self.rc,
            # How it ended ("✓ ..." or "✗ ..."); None while running.
            "result": self.lines[-1] if not self.running and self.lines else None,
            "lines": len(self.lines),
            "log": self.lines[-n:] if n > 0 else [],
        }

    async def follow(self):
        """SSE events: every line so far, then each new one until the run ends."""
        i = 0
        while True:
            changed = self._changed
            while i < len(self.lines):
                yield f"data: {self.lines[i]}\n\n"
                i += 1
            if not self.running:
                return
            await changed.wait()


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
            job.finish("fail", f"✗ Error: {type(e).__name__}; see the loadout-manager log")
        finally:
            job.finish("fail", "✗ The run ended without a result")   # no-op if it finished
            if on_exit is not None:
                on_exit()

    task = asyncio.create_task(runner())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task
