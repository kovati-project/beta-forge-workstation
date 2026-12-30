"""The control loop: one runner per task, all sharing one OpenHands instance.

Tasks run one at a time, in the order they were submitted: every OpenHands
conversation mounts the same /workspace, so two concurrent runs would edit the
same files and each one's git changes (and verdict) would include the other's."""

import asyncio
import difflib
import logging
import sqlite3
import time
from contextlib import suppress
from functools import partial
from typing import Callable

import httpx
from anthropic import BetaFallbackState

from .config import Config
from .digest import (IDLE_STATES, Signals, mask_private_keys, one_line, redact, render, scan,
                     visible)
from .openhands import UnusableAnswer
from .store import Store
from .supervisor import Decision, ReviewInput

log = logging.getLogger("overseer")

AGENT_INSTRUCTIONS = (
    "An automated reviewer reads this session's log and may send you corrective "
    "messages; follow them. Work only inside /workspace. Do not push to git remotes, "
    "open pull requests or publish anything. Verify your work (run the tests or the "
    "code) before you finish, and end with a short summary of what you changed and "
    "how you verified it."
)
NUDGE = "You have not finished the task yet. Continue working on it."
MAX_SUPERVISOR_FAILURES = 3
SUPERVISOR_RETRY_SECONDS = 60  # times the failure count: 60 s, then 120 s
START_TIMEOUT = 180  # seconds for a new conversation to reach RUNNING
# OpenHands errors (timeouts, restarts, 5xx) while watching: back off, and fail
# the task only after this many polls in a row have failed.
MAX_OPENHANDS_ERRORS = 5
OPENHANDS_BACKOFF_MAX = 300  # seconds between polls at most while OpenHands is failing
# Starting a task's conversation while OpenHands is down (restart, 5xx, 429,
# connection refused): retry with exponential backoff instead of failing the
# task, so an outage doesn't fail every queued task in turn. Give up after
# this many attempts or this long, whichever comes first.
CREATE_ATTEMPTS = 6
CREATE_BACKOFF = 10       # seconds before the 2nd attempt; doubles each time
CREATE_BACKOFF_MAX = 300
CREATE_DEADLINE = 1200    # seconds from the first attempt
SHUTDOWN_SECONDS = 8      # for that cleanup; Docker kills the container after 10
STOP_CHECK_SECONDS = 3    # a stop takes effect within this long during a backoff
# The database cannot be used (disk full, locked, read-only): the call that failed is
# tried again after this many seconds, doubling.
DB_BACKOFF = 1
DB_BACKOFF_MAX = 30
STOP_ANSWER_SECONDS = 2   # a stop of a queued task is answered by then, recorded or not
# A settings swap for escalation in progress: recorded before OpenHands' saved
# settings change, so a crash in the middle is undone on the next start.
SWAP_KEY = "settings_swap"
# Conversations of ended tasks that could not be stopped. They still work in the
# shared /workspace, so none is started until each of these is stopped.
UNSTOPPED_KEY = "unstopped_conversations"
# A request to start a conversation that has no answer yet. Without one (a timeout, a
# dropped connection, a 5xx, a crash of the overseer) OpenHands may have started the
# conversation all the same, and its ID is unknown. Nothing new starts until that is
# settled: see settle_start.
START_KEY = "unanswered_start"
START_APPEARS = 60  # seconds after the request in which such a conversation gets listed


class StopRequested(Exception):
    """The operator stopped the task while its conversation was starting."""


class StaleDecision(Exception):
    """A decision that does not match what its reviewer can have seen."""


class StartUnsettled(httpx.HTTPError):
    """Not known yet whether an unanswered start request started a conversation. Handled
    like OpenHands being unavailable: try again later."""


def is_transient(e: BaseException) -> bool:
    """An OpenHands error worth retrying: no connection, a timeout, a 5xx, a 429 or an
    unusable answer."""
    if isinstance(e, (httpx.TransportError, StartUnsettled, UnusableAnswer)):
        return True
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        return code >= 500 or code == 429
    return False


def cause(e: BaseException) -> str:
    """An exception as the recorded reason of a failure, redacted. Never empty: its type
    stands for a missing text, and goes with one that may say nothing alone (a bare key)."""
    text = redact(e).strip()
    if text and isinstance(e, (RuntimeError, UnusableAnswer)):  # written as sentences
        return text
    name = type(e).__name__
    return f"{name}: {text}" if text else name


class Overseer:
    """Owns the runners. `slot` lets one task run at a time (asyncio locks
    are FIFO, so queued tasks start in submission order). `lock` serializes
    conversation creation with the settings swap used for escalation and with
    its crash recovery, so no conversation starts on the wrong model."""

    def __init__(self, cfg: Config, store: Store, oh, supervisor, mint_token: Callable[[], str],
                 clock: Callable[[], float] = time.time, sleep=asyncio.sleep):
        self.cfg, self.store, self.oh, self.supervisor = cfg, store, oh, supervisor
        self.mint_token, self.clock, self.sleep = mint_token, clock, sleep
        self.lock = asyncio.Lock()
        self.slot = asyncio.Lock()
        self.runs: dict[str, "TaskRun"] = {}
        self._recovery: asyncio.Task | None = None
        self._cleanup: asyncio.Task | None = None
        self.db_waiting = 0   # calls that are waiting for the database now
        self.db_waited = 0.0  # seconds spent waiting for it so far
        self._guard: asyncio.Task | None = None
        self._late: set[asyncio.Task] = set()  # records nobody waits for
        self.unrecorded = False  # the end of a task was lost to a damaged database
        self.saving = asyncio.Lock()  # one change of OpenHands' settings at a time
        self.unrestored: dict | None = None  # a swap whose local settings are not back yet

    async def db(self, call, *args, **kw):
        """A database call of a runner or a background loop, waiting out a database that
        cannot be used. Only this call is tried again, so nothing that was done before it
        is done twice. A cancelled task gets one try."""
        delay, failed = DB_BACKOFF, False
        try:
            while True:
                try:
                    result = call(*args, **kw)
                    if failed:
                        log.info("the database can be used again")
                    return result
                except sqlite3.OperationalError as e:
                    if asyncio.current_task().cancelling():
                        raise
                    if not failed:
                        failed = True
                        self.db_waiting += 1
                        log.error("the database cannot be used, trying again: %s", e)
                        if self._guard is None or self._guard.done():
                            self._guard = asyncio.create_task(self._guard_runs(), name="database-guard")
                self.db_waited += delay
                await self.sleep(delay)
                delay = min(delay * 2, DB_BACKOFF_MAX)
        finally:
            if failed:
                self.db_waiting -= 1

    async def _guard_runs(self) -> None:
        """While the database fails, runs stand still and their agents are unwatched:
        stop the one whose run has to end. And put the local model back if that failed:
        recovery waits for `lock`, whose holder may be waiting for the database."""
        while self.db_waiting:
            if self.unrestored and not self.saving.locked():
                with suppress(Exception):  # tried again at the next turn
                    await self._save_local_settings(self.unrestored)
                    log.info("restored OpenHands' local model settings")
            for run in list(self.runs.values()):
                await run.stop_if_due()
            await self.sleep(STOP_CHECK_SECONDS)

    def submit(self, task: str, repository: str | None = None, branch: str | None = None) -> str:
        tid = self.store.create_task(task, repository, branch)
        self._start(tid)
        return tid

    async def resume(self) -> None:
        """After a restart: undo an escalation settings swap that a crash left
        in place, then keep watching tasks that were running and queue the rest."""
        if self.store.get_meta(SWAP_KEY):
            self.recover_settings_later()
        if self.store.get_meta(UNSTOPPED_KEY) or self.store.get_meta(START_KEY):
            self.stop_leftovers_later()
        tasks = self.store.tasks_with_status("queued", "running")
        # Running tasks (they own a live conversation) go to the front of the queue.
        for t in sorted(tasks, key=lambda t: t["status"] != "running"):
            log.info("resuming task %s (%s)", t["id"], t["status"])
            self._start(t["id"])
            if t["status"] == "running":
                run = self.runs[t["id"]]
                run.live, run.started = t["conversation"], run._started(t)

    def _start(self, tid: str) -> None:
        run = TaskRun(self, tid)
        self.runs[tid] = run
        run.handle = asyncio.create_task(run.run(), name=f"task-{tid}")

    async def stop_task(self, tid: str, reason: str = "stopped by operator") -> bool:
        run = self.runs.get(tid)
        if not run or not run.handle or run.handle.done() or run.ended:
            return False
        run.stop_reason = reason
        run.stop_event.set()
        if run.phase == "queued":
            # Still waiting for its turn: end it now. Recording that becomes the run's job,
            # so a database that cannot be written neither loses the stop nor holds the caller.
            run.handle.cancel()
            run.phase = "ending"
            run.handle = asyncio.create_task(run._end_stopped(), name=f"task-{tid}")
            done, _ = await asyncio.wait({run.handle}, timeout=STOP_ANSWER_SECONDS)
            for ended in done:
                ended.result()
        # Otherwise a starting conversation is stopped within one status poll
        # (_wait_running) and a watched one at the next poll (_poll).
        return True

    async def message(self, tid: str, text: str) -> bool:
        t = self.store.task(tid)
        if not t or t["status"] != "running" or not t["conversation"]:
            return False
        if self.db_waiting or not self.store.writable():
            raise sqlite3.OperationalError("not sent: it could not be recorded")
        await self.oh.send_message(t["conversation"], text)
        run = self.runs.get(tid)
        if run:  # the agent's idle state is stale until it picks the message up
            run.grace_until = self.clock() + run.grace_seconds()
        record = partial(self.store.add_decision, tid, t["conversation"], "operator", "steer", message=text)
        try:
            record()
        except sqlite3.OperationalError:  # it is sent: an error now would have it sent again
            late = asyncio.create_task(self.db(record))
            self._late.add(late)
            late.add_done_callback(self._late.discard)
        return True

    # ── escalation settings swap: restore and crash recovery ────────────────

    async def restore_settings(self, swap: dict) -> bool:
        """Put the local model and key back. Never raises; False if it failed."""
        try:
            await self._save_local_settings(swap)
            return True
        except Exception:  # noqa: BLE001
            log.exception("could not restore OpenHands' local model settings")
            return False

    async def _save_local_settings(self, swap: dict) -> None:
        async with self.saving:
            self.unrestored = swap
            await self.oh.save_settings({"llm_model": swap.get("llm_model"),
                                         # null would keep Bedrock's URL
                                         "llm_base_url": swap.get("llm_base_url") or "",
                                         "llm_api_key": self.cfg.local_llm_api_key})
            self.unrestored = None

    def recover_settings_later(self) -> None:
        if self._recovery is None or self._recovery.done():
            self._recovery = asyncio.create_task(self._recover_swap(), name="settings-recovery")

    async def _recover_swap(self) -> None:
        """Retry recover_swap until it works. `lock` is held only for each attempt, so
        a task that wants to start makes its own attempt and can report the failure."""
        delay = 5.0
        while True:
            try:
                async with self.lock:
                    await self.recover_swap()
                return
            except Exception as e:  # noqa: BLE001
                log.error("OpenHands still has the cloud model saved; next attempt in %ss: %s",
                          delay, redact(repr(e)))
            await self.sleep(delay)
            delay = min(delay * 2, OPENHANDS_BACKOFF_MAX)

    async def recover_swap(self) -> None:
        """Restore the settings a recorded swap replaced and stop an escalated
        conversation that no task ever recorded. Raises if the restore fails.
        Call it with `lock` held."""
        swap = await self.db(self.store.get_meta, SWAP_KEY)
        if not swap:
            return
        await self._save_local_settings(swap)
        orphan = swap.get("conversation")
        task = await self.db(self.store.task, swap.get("task") or "")
        if orphan and (not task or task["conversation"] != orphan):
            await self.db(self.remember_unstopped, orphan)
        await self.db(self.store.delete_meta, SWAP_KEY)
        log.info("restored OpenHands' local model settings after an interrupted escalation")
        if orphan:
            self.stop_leftovers_later()

    # ── conversations that could not be stopped ─────────────────────────────

    def remember_unstopped(self, cid: str) -> None:
        cids = self.store.get_meta(UNSTOPPED_KEY) or []
        if cid not in cids:
            self.store.set_meta(UNSTOPPED_KEY, [*cids, cid])

    async def stop_leftovers(self) -> None:
        """Stop every remembered conversation; raises if one cannot be stopped.
        Call it with `lock` held."""
        await self.settle_start()
        for cid in await self.db(self.store.get_meta, UNSTOPPED_KEY) or []:
            try:
                await self.oh.stop(cid)
            except httpx.HTTPStatusError as e:
                if e.response.status_code not in (404, 410):  # gone is as good as stopped
                    raise
            await self.db(self._forget_unstopped, cid)
            log.info("stopped leftover conversation %s", cid)

    def _forget_unstopped(self, cid: str) -> None:
        left = [c for c in self.store.get_meta(UNSTOPPED_KEY) or [] if c != cid]
        if left:
            self.store.set_meta(UNSTOPPED_KEY, left)
        else:
            self.store.delete_meta(UNSTOPPED_KEY)

    async def record_start(self, message: str, task: str | None = None) -> dict:
        """Record a request to start a conversation before it is sent, so that one that
        gets no answer can be settled. `task` is the task that will take the ID, where
        the record stays until it has. Call it with `lock` held, after stop_leftovers."""
        known = [c["conversation_id"] for c in await self.oh.conversations()]
        start = {"message": message, "known": known, "appears": START_APPEARS, "task": task}

        def record():
            start["sent"] = self.clock()  # of the request, not of a wait for the database before it
            self.store.set_meta(START_KEY, start)

        await self.db(record)
        return start

    async def start_conversation(self, message: str, repository: str | None = None,
                                 branch: str | None = None, start: dict | None = None,
                                 write=None, created: Callable[[str], None] | None = None,
                                 stopped: Callable[[], object] | None = None) -> str:
        """Start a conversation. Call it with `lock` held, after stop_leftovers.
        With `start` (record_start) the caller has recorded the request, and drops the
        record itself once the ID is on disk; `write` then makes the other records
        without waiting. `created` is told the ID as soon as there is one, and
        `stopped` says whether it is still wanted once the request is recorded."""
        write = write or self.db
        owned = start is None
        if owned:
            start = await self.record_start(message)
            if stopped and stopped():
                await write(self.store.delete_meta, START_KEY)
                raise StopRequested()
        else:
            start["sent"] = self.clock()  # it goes out now
            await write(self.store.set_meta, START_KEY, start)
        try:
            cid = await self.oh.create_conversation(message, AGENT_INSTRUCTIONS, repository, branch)
        except (httpx.ConnectError, httpx.ConnectTimeout):  # never reached OpenHands
            await write(self.store.delete_meta, START_KEY)
            raise
        except httpx.HTTPStatusError as e:
            if e.response.status_code < 500:  # refused
                await write(self.store.delete_meta, START_KEY)
            else:  # OpenHands is done with the request: what it started is listed by now
                await write(self.store.set_meta, START_KEY, {**start, "appears": 0})
                self.stop_leftovers_later()
            raise
        except Exception:
            self.stop_leftovers_later()  # also when nothing else is started after this
            raise
        if created:
            created(cid)
        if owned:
            await write(self.store.delete_meta, START_KEY)
        return cid

    async def settle_start(self) -> None:
        """Find the conversation of a start request that got no answer, and have it
        stopped. It is new since the request and begins with the same message; others,
        such as one a person opened meanwhile, are left alone. Raises StartUnsettled
        while that cannot be told. Call it with `lock` held."""
        start = await self.db(self.store.get_meta, START_KEY)
        if not start:
            return
        age = self.clock() - start["sent"]
        unclear = age < start["appears"]
        task = await self.db(self.store.task, start.get("task") or "")
        for c in await self.oh.conversations():
            cid = c["conversation_id"]
            if cid in start["known"] or c.get("status") not in ("STARTING", "RUNNING"):
                continue
            if task and cid == task["conversation"]:  # recorded after all: nothing to stop
                unclear = False
                break
            first = await self.oh.first_message(cid)
            if first is None:  # OpenHands adds the message once the sandbox is up
                unclear = unclear or age < START_TIMEOUT
            elif first.strip() == start["message"].strip():
                log.warning("conversation %s was started by a request that got no answer; stopping it", cid)
                await self.db(self.remember_unstopped, cid)
                unclear = False
                break
        if unclear:
            raise StartUnsettled("waiting to see whether an unanswered request started a conversation")
        await self.db(self.store.delete_meta, START_KEY)

    def stop_leftovers_later(self) -> None:
        if self._cleanup is None or self._cleanup.done():
            self._cleanup = asyncio.create_task(self._stop_leftovers_loop(), name="stop-leftovers")

    async def _stop_leftovers_loop(self) -> None:
        delay = 5.0
        while True:
            try:
                async with self.lock:
                    await self.stop_leftovers()
                return
            except Exception as e:  # noqa: BLE001
                left = None
                with suppress(sqlite3.Error):  # a damaged database must not end the loop
                    left = await self.db(self.store.get_meta, UNSTOPPED_KEY)
                if left:
                    log.error("conversation of an ended task still running (%s); next attempt in %ss: %s",
                              ", ".join(left), delay, redact(repr(e)))
                else:
                    log.warning("a start request got no answer; looking for its conversation again in %ss: %s",
                                delay, redact(repr(e)))
            await self.sleep(delay)
            delay = min(delay * 2, OPENHANDS_BACKOFF_MAX)

    def problems(self) -> list[str]:
        """What keeps new tasks from starting, for /health."""
        try:
            swap, unstopped = self.store.get_meta(SWAP_KEY), self.store.get_meta(UNSTOPPED_KEY)
        except sqlite3.Error:
            return ["the overseer's database cannot be read"]
        out = []
        if self.db_waiting or self.unrecorded or not self.store.writable():
            out.append("the overseer's database cannot be written")
        if swap and not self.lock.locked():
            out.append("OpenHands' local model settings are not restored after an escalation")
        if unstopped:
            out.append("a conversation of an ended task could not be stopped")
        return out

    async def decide(self, tid: str, action: str, reason: str, message: str = "",
                     notes: str = "", cursor: str | None = None) -> bool | None:
        """An external decision. Returns whether the run ended, or None if the
        task is not running here. `cursor` is the one of the digest it is based on
        (not needed to stop); raises StaleDecision if it does not fit."""
        if self.db_waiting:  # it could not be recorded, and the run stands still meanwhile
            raise sqlite3.OperationalError("the database cannot be used")
        run, t = self.runs.get(tid), self.store.task(tid)
        if not run or not t or t["status"] != "running":
            return None
        d = Decision(action=action, reason=reason, message_to_agent=message,
                     progress_summary=notes or t["notes"], risk_flags=[])
        return await run.decide(d, cursor)

    async def digest(self, tid: str, wait: float = 0) -> dict | None:
        """The activity since the last decision. With `wait`, block up to that
        many seconds until a review is due or the run ends."""
        t = self.store.task(tid)
        if not t:
            return None
        run = self.runs.get(tid)
        if run and not run.ended and wait and not run.due_reasons:
            try:
                await asyncio.wait_for(run.due_event.wait(), wait)
            except asyncio.TimeoutError:
                pass
        if not run or run.ended:
            t = self.store.task(tid)  # the run may have ended during the wait
            return {"id": tid, "status": t["status"], "task": redact(t["task"]), "review_due": False,
                    "due_reasons": [], "outcome": t["outcome"] and redact(t["outcome"]), "notes": redact(t["notes"])}
        return await run.digest()

    async def shutdown(self) -> None:
        """Cancel the runners and wait for them: one that is starting a conversation
        still has to stop it, which needs the HTTP client the caller closes next."""
        tasks = [run.handle for run in self.runs.values() if run.handle]
        tasks = [t for t in (*tasks, self._recovery, self._cleanup, self._guard, *self._late)
                 if t and not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=SHUTDOWN_SECONDS)


class TaskRun:
    def __init__(self, ov: Overseer, tid: str):
        self.ov, self.tid = ov, tid
        self.cfg, self.oh, self.store = ov.cfg, ov.oh, ov.store
        self.handle: asyncio.Task | None = None
        self.phase = "queued"  # queued -> starting -> watching
        self.stop_reason: str | None = None
        self.stop_event = asyncio.Event()  # set with stop_reason
        # The conversation the agent may be working in and the start of the run, also kept
        # here: it can then be stopped while the database cannot be read.
        self.live: str | None = None
        self.started: float | None = None
        self.stopped: str | None = None  # the conversation of this run that was last stopped
        self.stopping = asyncio.Lock()
        self.halted: tuple[str, str] | None = None  # (reason, source) of a stop made meanwhile
        self.fallback_state = BetaFallbackState()
        # Loop state, shared with decide() and digest(); `busy` keeps a poll
        # and an external decision from interleaving.
        self.busy = asyncio.Lock()
        self.ended = False
        self.sig = Signals()
        self.pending: list[dict] = []
        # Events up to `seen_id` have been fetched; the store's last_event_id is
        # the last one a review covered. A resumed run rebuilds `sig` and
        # `pending` from the conversation's events before its first poll.
        self.seen_id = -1
        self.rebuild = False
        self.failures = 0     # supervisor failures in a row
        self.oh_errors = 0    # OpenHands errors in a row
        self.reviewed_state: str | None = None
        self.last_review = self.last_activity = 0.0
        # After a message to the agent, its state flips back to running a few
        # seconds later; don't treat the stale idle state as a new stop.
        self.grace_until = 0.0
        self.retry_after = 0.0  # after a failed review, wait before trying again
        self.due_reasons: list[str] = []
        self.due_event = asyncio.Event()  # set when a review is due or the run ends

    # ── lifecycle ────────────────────────────────────────────────────────────

    async def run(self) -> None:
        # The slot is held until the end is recorded: a conversation that could not be
        # stopped must be on record before the next task looks for one.
        async with self.ov.slot:  # wait for our turn (FIFO)
            try:
                self.phase = "starting"
                t = await self.ov.db(self.store.task, self.tid)
                # A queued task can already have a conversation: one the overseer was
                # still starting when it died. _create_once stops it.
                queued = t["status"] == "queued"
                self.started = self._started(t)
                if not t["started"] and queued:  # queue time doesn't count against limits
                    def begin():
                        self.started = self.ov.clock()
                        self.store.update(self.tid, started=self.started)

                    await self.ov.db(begin)
                if queued:
                    cid = await self._create(t["task"], t["repository"], t["branch"])
                    await self.ov.db(self.store.update, self.tid, status="running", conversation=cid,
                                     conversations=[cid])
                else:  # resumed after a restart
                    self.live = t["conversation"]
                    self.seen_id, self.rebuild = t["last_event_id"], True
                self.phase = "watching"
                await self._watch()
            except asyncio.CancelledError:
                raise
            except StopRequested:
                await self._end_stopped()
            except Exception as e:  # noqa: BLE001 - a runner must always record why it ended
                log.exception("task %s failed", self.tid)
                await self._end("failed", f"overseer error: {cause(e)}", source="limit", stop_conversation=True)

    async def _end_stopped(self) -> None:
        """End as stopped: by the operator, or by what stopped the agent while the
        database failed."""
        reason, source = self.halted or (self.stop_reason or "stopped by operator", "operator")
        await self._end("stopped", reason, source, stop_conversation=True)

    async def stop_if_due(self) -> None:
        """For a run that may be waiting for the database: stop its conversation on the
        operator's stop or at the runtime limit. The run records that once it can."""
        cid = self.live
        if self.ended or not cid or cid == self.stopped:
            return
        if not self.halted:
            if self.stop_reason:
                self.halted = (self.stop_reason, "operator")
            elif self.ov.clock() - self.started > self.cfg.max_runtime_minutes * 60:
                self.halted = (f"runtime limit ({self.cfg.max_runtime_minutes} min)", "limit")
            else:
                return
        await self._stop_once(cid)

    async def _stop_once(self, cid: str) -> bool:
        """_stop_quietly, unless it has already been stopped: the runner and the watch over
        a failing database can both come to it."""
        async with self.stopping:
            if cid != self.stopped and await self._stop_quietly(cid):
                self.stopped = cid
            return cid == self.stopped

    @staticmethod
    def _started(t: dict) -> float:
        return t["started"] or t["created"]  # tasks resumed from before #276 have no start time

    def grace_seconds(self) -> float:
        return max(2 * self.cfg.poll_seconds, 30)

    async def _stop_quietly(self, cid: str) -> bool:
        try:
            await self.oh.stop(cid)
            return True
        except Exception:  # noqa: BLE001
            log.warning("could not stop conversation %s", cid)
            return False

    async def _create(self, message: str, repository=None, branch=None) -> str:
        """Start the task's conversation, retrying while OpenHands is unavailable.
        The task keeps its place (the slot) and stays `queued`; `lock` is held
        only for each attempt, not across the backoff."""
        deadline = self.ov.clock() + CREATE_DEADLINE
        waited = self.ov.db_waited
        delay = CREATE_BACKOFF
        for attempt in range(1, CREATE_ATTEMPTS + 1):
            if self.stop_reason or self.halted:
                raise StopRequested()
            try:
                return await self._create_once(message, repository, branch)
            except httpx.HTTPError as e:
                if not is_transient(e):
                    raise
                # time spent waiting for the database is not held against OpenHands
                out_of_time = self.ov.clock() + delay > deadline + self.ov.db_waited - waited
                if attempt == CREATE_ATTEMPTS or out_of_time:
                    raise RuntimeError(
                        f"OpenHands unavailable: could not start a conversation after {attempt} "
                        f"attempts over {self.ov.clock() - (deadline - CREATE_DEADLINE):.0f}s "
                        f"(last error: {redact(repr(e))})") from e
                log.warning("task %s: OpenHands unavailable (attempt %d/%d), retrying in %ss: %s",
                            self.tid, attempt, CREATE_ATTEMPTS, delay, redact(repr(e)))
                await self.ov.db(self.store.add_decision, self.tid, None, "error", "start_retry",
                                 reason=redact(f"attempt {attempt}: {e!r}")[:500])
                await self._sleep_unless_stopped(delay)
                delay = min(delay * 2, CREATE_BACKOFF_MAX)
        raise AssertionError("unreachable")

    async def _create_once(self, message: str, repository=None, branch=None) -> str:
        async with self.ov.lock:
            # If either fails, _create tries again and says why: never start on the
            # cloud model, and never put two agents in the same /workspace.
            await self.ov.recover_swap()
            leftover = (await self.ov.db(self.store.task, self.tid))["conversation"]
            if leftover:
                await self.ov.db(self.ov.remember_unstopped, leftover)
                await self.ov.db(self.store.update, self.tid, conversation=None)
                self.live = None
            await self.ov.stop_leftovers()
            if self.stop_reason or self.halted:  # perhaps while the database was waited for
                raise StopRequested()
            cid = await self.ov.start_conversation(message, repository, branch,
                                                   created=partial(setattr, self, "live"),
                                                   stopped=lambda: self.stop_reason or self.halted)
            try:
                # Recorded before it runs, so a crash from here on does not leak it.
                await self.ov.db(self.store.update, self.tid, conversation=cid)
                await self._wait_running(cid)
            except BaseException:  # failed, timed out, stopped or cancelled: don't leak it
                if await self._stop_once(cid):
                    self.live = None
                    with suppress(sqlite3.OperationalError):  # only when cancelled
                        await self.ov.db(self.store.update, self.tid, conversation=None)
                raise
        return cid

    async def _sleep_unless_stopped(self, seconds: float) -> None:
        end = self.ov.clock() + seconds
        while (left := end - self.ov.clock()) > 0:
            if self.stop_reason:
                raise StopRequested()
            await self.ov.sleep(min(STOP_CHECK_SECONDS, left))
        if self.stop_reason:
            raise StopRequested()

    async def _wait_running(self, cid: str) -> None:
        deadline = self.ov.clock() + START_TIMEOUT
        while self.ov.clock() < deadline:
            if self.stop_reason or self.halted:
                raise StopRequested()
            info = await self.oh.conversation(cid) or {}
            status = info.get("status")
            if status == "RUNNING":
                return
            if status == "ERROR":
                raise RuntimeError(f"conversation {cid} failed to start")
            await self.ov.sleep(3)
        raise RuntimeError(f"conversation {cid} did not start within {START_TIMEOUT}s")

    async def _end(self, status: str, reason: str, source: str, stop_conversation: bool,
                   report: str | None = None) -> None:
        db = self.ov.db
        try:
            # From memory where possible: the agent is stopped before the database is needed.
            cid = self.live or (await db(self.store.task, self.tid))["conversation"]
            if stop_conversation and cid and not await self._stop_once(cid):
                await db(self.ov.remember_unstopped, cid)
                self.ov.stop_leftovers_later()
                reason += "; its conversation could not be stopped yet, retrying"
            recorded = (await db(self.store.task, self.tid))["conversation"]
            await db(self.store.add_decision, self.tid, recorded, source, "end", reason=f"{status}: {reason}")
            await db(self.store.update, self.tid, status=status, outcome=reason, report=report)
        except sqlite3.OperationalError:  # passing, and waited out: raised only when cancelled
            raise
        except sqlite3.DatabaseError as e:  # a damaged file: waiting does not help
            self.ov.unrecorded = True
            log.error("task %s: its end cannot be recorded, the database is damaged: %s", self.tid, e)
        self.ended = True
        self.due_event.set()  # wake anyone waiting on a digest
        log.info("task %s ended: %s (%s)", self.tid, status, one_line(redact(reason)))

    # ── the loop ─────────────────────────────────────────────────────────────

    async def _watch(self) -> None:
        cfg, ov = self.cfg, self.ov
        self.last_review = self.last_activity = ov.clock()
        delay = cfg.poll_seconds

        while True:
            await ov.sleep(delay)
            if self.ended:  # an external decision ended the run
                return
            try:
                async with self.busy:
                    if self.ended:
                        return
                    if await self._poll():
                        return
            except httpx.HTTPError as e:
                # OpenHands restarting, slow or briefly failing: try again later.
                self.oh_errors += 1
                if self.oh_errors >= MAX_OPENHANDS_ERRORS:
                    raise
                delay = min(cfg.poll_seconds * 2 ** self.oh_errors, OPENHANDS_BACKOFF_MAX)
                log.warning("task %s: OpenHands error %d/%d, next poll in %ss: %s",
                            self.tid, self.oh_errors, MAX_OPENHANDS_ERRORS, delay, redact(repr(e)))
                continue
            self.oh_errors, delay = 0, cfg.poll_seconds

    async def _rebuild(self, cid: str, reviewed_id: int, now: float) -> None:
        """A resumed run: replay the conversation's events. Those up to the last
        reviewed one only restore the signals (agent state, counters); the rest
        are still to be reviewed."""
        events = await self.oh.events_since(cid, -1)
        reviewed = [e for e in events if e["id"] <= reviewed_id]
        unreviewed = [e for e in events if e["id"] > reviewed_id]
        self.sig = scan(reviewed, Signals())
        self.sig.risky = []  # flagged in a review that already happened
        self.reviewed_state = self.sig.agent_state if reviewed else None
        scan(unreviewed, self.sig)
        self.pending = unreviewed
        self.seen_id = max([reviewed_id] + [e["id"] for e in events])
        if unreviewed:
            self.last_activity = now

    async def _fetch(self, t: dict, now: float) -> None:
        """Read the conversation's new events."""
        cid = t["conversation"]
        if self.rebuild:
            await self._rebuild(cid, t["last_event_id"], now)
            self.rebuild = False
        new = await self.oh.events_since(cid, self.seen_id)
        if new:
            scan(new, self.sig)
            self.pending.extend(new)
            self.last_activity = now
            self.seen_id = new[-1]["id"]

    def _state_at(self, event_id: int) -> str | None:
        """The agent's state as a reviewer who saw events up to `event_id` knows it."""
        covered = scan([e for e in self.pending if e["id"] <= event_id])
        return covered.agent_state or self.reviewed_state

    async def _poll(self) -> bool:
        """One look at the conversation. Returns True when the run has ended."""
        cfg, ov = self.cfg, self.ov
        t = await ov.db(self.store.task, self.tid)
        cid = t["conversation"]
        now = ov.clock()

        if self.stop_reason or self.halted:
            await self._end_stopped()
            return True

        await self._fetch(t, now)

        if now - self._started(t) > cfg.max_runtime_minutes * 60:
            await self._end("stopped", f"runtime limit ({cfg.max_runtime_minutes} min)",
                            "limit", stop_conversation=True)
            return True

        idle = self.sig.agent_state in IDLE_STATES
        reasons = self._due(now, idle)
        if not reasons:
            return False

        # The review limit holds for both supervisors: an external reviewer's
        # decisions count as reviews too.
        if t["reviews"] >= cfg.max_reviews:
            await self._end("stopped", f"review limit ({cfg.max_reviews})", "limit",
                            stop_conversation=True)
            return True

        if ov.supervisor is None:
            # External supervisor: flag the run and wait for a decision
            # through the API. It stays flagged until one arrives.
            if not self.due_reasons:
                log.info("task %s needs a review: %s", self.tid, "; ".join(reasons))
            self.due_reasons = reasons
            self.due_event.set()
            return False

        review = ReviewInput(
            task=t["task"],
            elapsed_minutes=(now - self._started(t)) / 60,
            agent_state=self.sig.agent_state,
            notes=t["notes"],
            log=render(self.pending, cfg.digest_chars),
            changed_files=await self._changed_files(cid),
            steers_used=t["steers"],
            steers_left=max(cfg.max_steers - t["steers"], 0),
            escalated=bool(t["escalated"]),
            escalation_available=self._can_escalate(t),
            risky=list(self.sig.risky),
            error_streak=self.sig.error_streak,
        )
        try:
            result = await self._review(review)
        except Exception as e:  # noqa: BLE001 - SupervisorError, API, auth and network errors alike
            self.failures += 1
            waited = ov.db_waited
            await ov.db(self.store.add_decision, self.tid, cid, "error", "review_failed", reason=cause(e)[:500])
            log.warning("task %s review failed (%d): %s", self.tid, self.failures, one_line(redact(e)))
            if self.failures >= MAX_SUPERVISOR_FAILURES:
                await self._end("failed", f"supervisor unavailable: {cause(e)}", "limit",
                                stop_conversation=True)
                return True
            self.retry_after = self._unless_waited(now, waited) + SUPERVISOR_RETRY_SECONDS * self.failures
            return False
        if self.stop_reason or self.halted:
            if result:
                who = "by the operator " if self.stop_reason else ""
                await self._discard(*result, f"stopped {who}during the review")
            await self._end_stopped()
            return True
        self.failures = 0
        decision, usage = result
        upto = self.seen_id
        if decision.action == "done":  # not if the agent went on during the review
            await self._fetch(t, now)
            if visible([e for e in self.pending if e["id"] > upto]):
                await self._discard(decision, usage, "the agent did more during the review")
                await ov.db(self.store.update, self.tid, reviews=t["reviews"] + 1)
                return False
        return await self._take(decision, usage, "supervisor", now, upto)

    async def _review(self, review: ReviewInput) -> tuple[Decision, dict] | None:
        """Ask the supervisor, in a thread. None if the operator stops the task first."""
        call = asyncio.ensure_future(asyncio.to_thread(self.ov.supervisor.review, review, self.fallback_state))
        stop = asyncio.ensure_future(self.stop_event.wait())
        try:
            await asyncio.wait({call, stop}, return_when=asyncio.FIRST_COMPLETED)
            if call.done():
                return call.result()
            # The thread cannot be interrupted; its answer is not used.
            call.add_done_callback(lambda c: c.cancelled() or c.exception())
            return None
        finally:
            stop.cancel()

    async def _discard(self, d: Decision, usage: dict | None, why: str) -> None:
        cid = (await self.ov.db(self.store.task, self.tid))["conversation"]
        await self.ov.db(self.store.add_decision, self.tid, cid, "supervisor", "discarded",
                         f"{d.action} not applied, {why}: {d.reason}", risk_flags=d.risk_flags, usage=usage)

    def _due(self, now: float, idle: bool) -> list[str]:
        """Why a review is due now (empty: not due)."""
        if now < self.retry_after:
            return []
        cfg, sig, reasons = self.cfg, self.sig, []
        if idle and now >= self.grace_until and (self.pending or sig.agent_state != self.reviewed_state):
            reasons.append(f"agent is {sig.agent_state}")
        if sig.risky:
            reasons.append("risky command")
        if sig.error_streak >= 3 and self.pending:
            reasons.append(f"{sig.error_streak} failures in a row")
        if self.pending and now - self.last_review >= cfg.review_seconds:
            reasons.append("review interval")
        if (now - self.last_activity >= cfg.idle_review_seconds
                and now - self.last_review >= cfg.idle_review_seconds):
            reasons.append("no agent activity")
        return reasons

    def _unless_waited(self, now: float, waited: float) -> float:
        """`now`, or the time it is if the database has been waited for since: what
        counts from here must not count the wait."""
        return now if self.ov.db_waited == waited else self.ov.clock()

    async def _take(self, d: Decision, usage: dict | None, source: str, now: float, upto: int) -> bool:
        """Record a decision and carry it out. Returns True when the run has ended.

        `upto` is the last event the reviewer saw. Anything after it stays unreviewed.

        If OpenHands fails meanwhile, what was to be reviewed stays unreviewed: the
        run is reviewed again (or the caller, who gets the error, decides again)."""
        waited = self.ov.db_waited
        t = await self.ov.db(self.store.task, self.tid)
        reviewed_state = self._state_at(upto)
        # An agent that stopped after the reviewer looked is not nudged on: that stop
        # still has to be reviewed.
        idle = self.sig.agent_state in IDLE_STATES and reviewed_state in IDLE_STATES
        record = partial(self.store.add_decision, self.tid, t["conversation"], source, d.action, d.reason,
                         d.message_to_agent, d.progress_summary, d.risk_flags, usage)
        if source == "operator":
            record()  # nothing is done yet: the caller gets the error and can decide again
        else:
            await self.ov.db(record)  # the review is paid for
        try:
            ended = await self._apply(d, idle, source)
        except httpx.HTTPError as e:
            await self.ov.db(self.store.add_decision, self.tid, t["conversation"], "error", "apply_failed",
                             reason=redact(f"{d.action}: {e!r}")[:500])
            await self.ov.db(self.store.update, self.tid, reviews=t["reviews"] + 1)  # it still cost a review
            raise
        if d.action == "escalate" and not ended:  # a new conversation, nothing seen yet
            upto, self.pending = -1, []
        # What the reviewer saw is now reviewed; a restart resumes after it.
        await self.ov.db(self.store.update, self.tid, reviews=t["reviews"] + 1, notes=d.progress_summary,
                         last_event_id=upto)
        if ended:
            return True
        self.pending = [e for e in self.pending if e["id"] > upto]
        self.sig.risky = scan(self.pending).risky
        now = self._unless_waited(now, waited)
        self.last_review, self.reviewed_state = now, reviewed_state
        self.due_reasons = []
        self.due_event.clear()

        if d.action == "escalate":  # a new conversation: start its signals afresh
            self.sig, self.reviewed_state = Signals(), None
        if d.action in ("steer", "escalate") or (d.action == "continue" and idle):
            self.grace_until = now + self.grace_seconds()
        return False

    # ── external supervisor (an operator or Claude Code, through the API) ────

    async def decide(self, d: Decision, cursor: str | None) -> bool | None:
        """Apply a decision from outside. None if the run is not being watched."""
        async with self.busy:
            # Not before the run is watching: a resumed task still waiting for
            # its turn has not read its events yet.
            if self.ended or self.phase != "watching":
                return None
            now, upto = self.ov.clock(), self.seen_id
            if d.action != "stop":  # a stop is right whatever has happened since
                t = self.store.task(self.tid)
                upto = self._cursor_event(t, cursor)
                await self._fetch(t, now)
                if not t["last_event_id"] <= upto <= self.seen_id:
                    raise StaleDecision("another decision already covered that digest; read the digest again")
                if d.action == "done" and visible([e for e in self.pending if e["id"] > upto]):
                    raise StaleDecision("the agent did more after that digest; read the digest again")
                if d.action != "done" and t["reviews"] >= self.cfg.max_reviews:
                    await self._end("stopped", f"review limit ({self.cfg.max_reviews})", "limit",
                                    stop_conversation=True)
                    return True
            return await self._take(d, None, "operator", now, upto)

    @staticmethod
    def _cursor_event(t: dict, cursor: str | None) -> int:
        cid, _, event = (cursor or "").rpartition(":")
        if not cid or not event.removeprefix("-").isdecimal():
            raise StaleDecision("send the `cursor` of the digest this decision is based on")
        if cid != t["conversation"]:
            raise StaleDecision("that digest is of an earlier conversation; read the digest again")
        return int(event)

    async def digest(self) -> dict:
        """What a reviewer needs: the activity since the last decision."""
        t = self.store.task(self.tid)
        sig, cid = self.sig, t["conversation"]
        # Everything up to the await is one moment: `cursor` names exactly what `log` shows.
        out = {
            "id": self.tid, "status": t["status"], "task": redact(t["task"]),
            "review_due": bool(self.due_reasons), "due_reasons": list(self.due_reasons),
            "agent_state": sig.agent_state,
            "elapsed_minutes": round((self.ov.clock() - self._started(t)) / 60, 1),
            "steers_used": t["steers"], "steers_left": max(self.cfg.max_steers - t["steers"], 0),
            "error_streak": sig.error_streak, "risky": list(sig.risky), "notes": redact(t["notes"]),
            "last_agent_message": redact(sig.last_agent_message),
            "log": render(self.pending, self.cfg.digest_chars),
            "cursor": f"{cid}:{self.seen_id}" if cid else None,
        }
        out["changed_files"] = await self._changed_files(cid) if cid else []
        return out

    async def _changed_files(self, cid: str) -> list[str]:
        # one line each, whatever characters a file name holds
        return [redact(one_line(f"{c.get('status', '?')} {c.get('path', '')}"))
                for c in await self.oh.git_changes(cid)]

    def _can_escalate(self, t: dict) -> bool:
        return bool(self.cfg.escalation_llm_model) and t["escalations"] < self.cfg.max_escalations

    async def _apply(self, d: Decision, idle: bool, source: str = "supervisor") -> bool:
        """Carry out a decision. Returns True when the run has ended."""
        t = await self.ov.db(self.store.task, self.tid)
        cid = t["conversation"]
        action = d.action
        # Stopped while the decision was being recorded: nothing more is carried out.
        if action != "stop" and (self.stop_reason or self.halted):
            await self._end_stopped()
            return True
        if action == "continue" and idle:
            action = "steer"  # an idle agent never continues on its own

        if action == "continue":
            return False
        if action == "steer":
            if t["steers"] >= self.cfg.max_steers:
                await self._end("stopped", f"steer limit ({self.cfg.max_steers}); last reason: {d.reason}",
                                "limit", stop_conversation=True)
                return True
            await self.oh.send_message(cid, d.message_to_agent.strip() or NUDGE)
            await self.ov.db(self.store.update, self.tid, steers=t["steers"] + 1)
            return False
        if action == "done":
            report = await self._report(t, d)
            await self._end("done", d.reason, source, stop_conversation=True, report=report)
            return True
        if action == "stop":
            report = await self._report(t, d)
            await self._end("stopped", d.reason, source, stop_conversation=True, report=report)
            return True
        if action == "escalate":
            if not self._can_escalate(t):
                await self._end("stopped", f"escalation requested but unavailable: {d.reason}",
                                "limit", stop_conversation=True, report=await self._report(t, d))
                return True
            await self._escalate(t, d)
            return False
        raise ValueError(f"unknown action {action}")

    async def _escalate(self, t: dict, d: Decision) -> None:
        """Restart the task on the cloud model in the same workspace.

        The old conversation is stopped before the new one starts, on purpose:
        both would work in the same /workspace. If the new one does not reach
        RUNNING it is stopped too, and the task fails."""
        old = t["conversation"]
        await self.oh.stop(old)
        token = await asyncio.to_thread(self.ov.mint_token)
        handoff = (
            f"{d.message_to_agent.strip()}\n\n"
            f"Original task:\n{t['task']}\n\n"
            f"Notes from the previous attempt:\n{d.progress_summary}\n\n"
            "The previous attempt's files are still in /workspace; inspect them before changing anything."
        )
        async with self.ov.lock:
            if self.stop_reason or self.halted:
                raise StopRequested()
            await self.ov.recover_swap()  # an earlier swap: else its settings would be lost
            await self.ov.stop_leftovers()  # of an earlier attempt to escalate
            original = await self.oh.settings()
            # Recorded before the cloud model is saved: no conversation is started that
            # nothing on disk can find, and nothing waits for the database with that model saved.
            start = await self.ov.record_start(handoff, self.tid)
            # Record the swap before making it: if the overseer dies before the
            # restore below, resume() restores these settings.
            swap = {"task": self.tid, "llm_model": original.get("llm_model"),
                    "llm_base_url": original.get("llm_base_url"), "conversation": None}
            await self.ov.db(self.store.set_meta, SWAP_KEY, swap)
            if self.stop_reason or self.halted:  # while that was being written
                await self.ov.db(self.store.delete_meta, START_KEY)
                await self.ov.db(self.store.delete_meta, SWAP_KEY)
                raise StopRequested()

            # While the cloud model is saved nothing waits for the database: what cannot
            # be written now follows, in order, once the local model is back.
            later = []

            async def record(call, *args):
                if not later:
                    try:
                        return call(*args)
                    except sqlite3.OperationalError as e:
                        log.error("task %s: the database cannot be used: %s", self.tid, e)
                later.append((call, args))

            new, requested, started, taken = None, False, False, False
            try:
                try:
                    # The URL has to be explicit: OpenHands 0.59 reads null as "keep the saved
                    # one", which would send the prompt and this token to the local LLM. It also
                    # names the region the token was minted for.
                    async with self.ov.saving:
                        await self.oh.save_settings({
                            "llm_model": self.cfg.escalation_llm_model,
                            "llm_base_url": f"https://bedrock-runtime.{self.cfg.aws_region}.amazonaws.com",
                            "llm_api_key": token})
                    requested = True
                    new = await self.ov.start_conversation(handoff, start=start, write=record)
                    await record(self.store.set_meta, SWAP_KEY, {**swap, "conversation": new})
                    await self._wait_running(new)
                    started = True
                finally:
                    if new and not started and not await self._stop_quietly(new):
                        await record(self.ov.remember_unstopped, new)
                        self.ov.stop_leftovers_later()
                    # A conversation keeps the model it started with; restore the
                    # local model for everything that starts after it.
                    restored = await self.ov.restore_settings(swap)
                    if not restored:
                        self.ov.recover_settings_later()  # retries; holds `lock` meanwhile
                    if started:
                        self.live = new
                    with suppress(sqlite3.OperationalError):  # only when cancelled
                        for call, args in later:
                            await self.ov.db(call, *args)
                        # Not needed if nothing was asked for, or if what was started is dealt with.
                        if not started and (new or not requested):
                            await self.ov.db(self.store.delete_meta, START_KEY)
                        if restored and not started:
                            await self.ov.db(self.store.delete_meta, SWAP_KEY)
                # Still under `lock`: recovery would stop `new` until the task records it.
                await self.ov.db(self.store.update, self.tid, conversation=new,
                                 conversations=t["conversations"] + [new], last_event_id=-1,
                                 escalated=1, escalations=t["escalations"] + 1)
                taken = True
                self.seen_id = -1
                await self.ov.db(self.store.delete_meta, START_KEY)
                if restored:  # only now: until the task records `new`, recovery would stop it
                    await self.ov.db(self.store.delete_meta, SWAP_KEY)
            finally:
                if started and not taken:  # the task does not have it: nothing would watch it
                    await self._stop_quietly(new)
        await self.ov.db(self.store.add_decision, self.tid, new, "supervisor", "escalated",
                         reason=f"restarted on {self.cfg.escalation_llm_model}", message=handoff)

    async def _report(self, t: dict, d: Decision, max_chars: int = 40000) -> str:
        cid = t["conversation"]
        # Redacted piece by piece: a cut-off private key in one must not blank the next.
        parts = [f"# Task {self.tid}: {d.action}", "", redact(d.reason), "", "## Supervisor notes",
                 redact(d.progress_summary), "", "## Changed files"]
        changes = await self.oh.git_changes(cid)
        parts += [redact(one_line(f"- {c.get('status', '?')} {c.get('path', '')}"))
                  for c in changes] or ["(none)"]
        used = sum(len(p) for p in parts)
        for c in changes:
            path = c.get("path", "")  # as OpenHands knows it: for git_diff only
            shown = redact(one_line(path))
            try:
                diff = await self.oh.git_diff(cid, path)
            except Exception:  # noqa: BLE001
                continue
            original, modified = mask_private_keys(diff.get("original") or "", diff.get("modified") or "")
            text = redact("".join(difflib.unified_diff(
                original.splitlines(keepends=True), modified.splitlines(keepends=True),
                fromfile=f"a/{shown}", tofile=f"b/{shown}")))
            if used + len(text) > max_chars:
                parts.append(f"\n(diffs truncated at {max_chars} characters)")
                break
            parts += ["", f"## {shown}", "```diff", text, "```"]
            used += len(text)
        return "\n".join(parts)
