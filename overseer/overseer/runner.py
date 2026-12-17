"""The control loop: one runner per task, all sharing one OpenHands instance."""

import asyncio
import difflib
import logging
import time
from typing import Callable

from anthropic import BetaFallbackState

from .config import Config
from .digest import IDLE_STATES, Signals, render, scan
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


class Overseer:
    """Owns the runners. `lock` serializes conversation creation with the
    settings swap used for escalation, so no conversation starts on the wrong
    model while the swap is in place."""

    def __init__(self, cfg: Config, store: Store, oh, supervisor, mint_token: Callable[[], str],
                 clock: Callable[[], float] = time.time, sleep=asyncio.sleep):
        self.cfg, self.store, self.oh, self.supervisor = cfg, store, oh, supervisor
        self.mint_token, self.clock, self.sleep = mint_token, clock, sleep
        self.lock = asyncio.Lock()
        self.runs: dict[str, "TaskRun"] = {}

    def submit(self, task: str, repository: str | None = None, branch: str | None = None) -> str:
        tid = self.store.create_task(task, repository, branch)
        self._start(tid)
        return tid

    def resume(self) -> None:
        """After a restart, keep watching tasks that were still running."""
        for t in self.store.tasks_with_status("queued", "running"):
            log.info("resuming task %s", t["id"])
            self._start(t["id"])

    def _start(self, tid: str) -> None:
        run = TaskRun(self, tid)
        self.runs[tid] = run
        run.handle = asyncio.create_task(run.run(), name=f"task-{tid}")

    async def stop_task(self, tid: str, reason: str = "stopped by operator") -> bool:
        run = self.runs.get(tid)
        if run and run.handle and not run.handle.done():
            run.stop_reason = reason
            return True
        return False

    async def message(self, tid: str, text: str) -> bool:
        t = self.store.task(tid)
        if not t or t["status"] != "running" or not t["conversation"]:
            return False
        await self.oh.send_message(t["conversation"], text)
        self.store.add_decision(tid, t["conversation"], "operator", "steer", message=text)
        return True

    async def decide(self, tid: str, action: str, reason: str, message: str = "",
                     notes: str = "") -> bool | None:
        """An external decision. Returns whether the run ended, or None if the
        task is not running here."""
        run, t = self.runs.get(tid), self.store.task(tid)
        if not run or not t or t["status"] != "running":
            return None
        d = Decision(action=action, reason=reason, message_to_agent=message,
                     progress_summary=notes or t["notes"], risk_flags=[])
        return await run.decide(d)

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
            return {"id": tid, "status": t["status"], "task": t["task"], "review_due": False,
                    "due_reasons": [], "outcome": t["outcome"], "notes": t["notes"]}
        return await run.digest()

    async def shutdown(self) -> None:
        for run in self.runs.values():
            if run.handle and not run.handle.done():
                run.handle.cancel()


class TaskRun:
    def __init__(self, ov: Overseer, tid: str):
        self.ov, self.tid = ov, tid
        self.cfg, self.oh, self.store = ov.cfg, ov.oh, ov.store
        self.handle: asyncio.Task | None = None
        self.stop_reason: str | None = None
        self.fallback_state = BetaFallbackState()
        # Loop state, shared with decide() and digest(); `busy` keeps a poll
        # and an external decision from interleaving.
        self.busy = asyncio.Lock()
        self.ended = False
        self.sig = Signals()
        self.pending: list[dict] = []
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
        t = self.store.task(self.tid)
        try:
            if not t["conversation"]:
                cid = await self._create(t["task"], t["repository"], t["branch"])
                self.store.update(self.tid, status="running", conversation=cid, conversations=[cid])
            await self._watch()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - a runner must always record why it ended
            log.exception("task %s failed", self.tid)
            await self._end("failed", f"overseer error: {e}", source="limit", stop_conversation=True)

    async def _create(self, message: str, repository=None, branch=None) -> str:
        async with self.ov.lock:
            cid = await self.oh.create_conversation(message, AGENT_INSTRUCTIONS, repository, branch)
            await self._wait_running(cid)
        return cid

    async def _wait_running(self, cid: str) -> None:
        deadline = self.ov.clock() + START_TIMEOUT
        while self.ov.clock() < deadline:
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
        t = self.store.task(self.tid)
        cid = t["conversation"]
        if stop_conversation and cid:
            try:
                await self.oh.stop(cid)
            except Exception:  # noqa: BLE001
                log.warning("could not stop conversation %s", cid)
        self.store.add_decision(self.tid, cid, source, "end", reason=f"{status}: {reason}")
        self.store.update(self.tid, status=status, outcome=reason, report=report)
        self.ended = True
        self.due_event.set()  # wake anyone waiting on a digest
        log.info("task %s ended: %s (%s)", self.tid, status, reason)

    # ── the loop ─────────────────────────────────────────────────────────────

    async def _watch(self) -> None:
        cfg, ov = self.cfg, self.ov
        self.last_review = self.last_activity = ov.clock()
        failures = 0

        while True:
            await ov.sleep(cfg.poll_seconds)
            if self.ended:  # an external decision ended the run
                return
            async with self.busy:
                if self.ended:
                    return
                t = self.store.task(self.tid)
                cid = t["conversation"]
                now = ov.clock()

                if self.stop_reason:
                    await self._end("stopped", self.stop_reason, "operator", stop_conversation=True)
                    return

                new = await self.oh.events_since(cid, t["last_event_id"])
                if new:
                    scan(new, self.sig)
                    self.pending.extend(new)
                    self.last_activity = now
                    self.store.update(self.tid, last_event_id=new[-1]["id"])

                if now - t["created"] > cfg.max_runtime_minutes * 60:
                    await self._end("stopped", f"runtime limit ({cfg.max_runtime_minutes} min)",
                                    "limit", stop_conversation=True)
                    return

                idle = self.sig.agent_state in IDLE_STATES
                reasons = self._due(now, idle)
                if not reasons:
                    continue

                if ov.supervisor is None:
                    # External supervisor: flag the run and wait for a decision
                    # through the API. It stays flagged until one arrives.
                    if not self.due_reasons:
                        log.info("task %s needs a review: %s", self.tid, "; ".join(reasons))
                    self.due_reasons = reasons
                    self.due_event.set()
                    continue

                if t["reviews"] >= cfg.max_reviews:
                    await self._end("stopped", f"review limit ({cfg.max_reviews})", "limit",
                                    stop_conversation=True)
                    return

                review = ReviewInput(
                    task=t["task"],
                    elapsed_minutes=(now - t["created"]) / 60,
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
                    decision, usage = await asyncio.to_thread(ov.supervisor.review, review, self.fallback_state)
                except Exception as e:  # noqa: BLE001 - SupervisorError, API, auth and network errors alike
                    failures += 1
                    self.store.add_decision(self.tid, cid, "error", "review_failed", reason=str(e)[:500])
                    log.warning("task %s review failed (%d): %s", self.tid, failures, e)
                    if failures >= MAX_SUPERVISOR_FAILURES:
                        await self._end("failed", f"supervisor unavailable: {e}", "limit",
                                        stop_conversation=True)
                        return
                    self.retry_after = now + SUPERVISOR_RETRY_SECONDS * failures
                    continue
                failures = 0
                if await self._take(decision, usage, "supervisor", now, idle):
                    return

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

    async def _take(self, d: Decision, usage: dict | None, source: str, now: float, idle: bool) -> bool:
        """Record a decision and carry it out. Returns True when the run has ended."""
        t = self.store.task(self.tid)
        self.store.add_decision(self.tid, t["conversation"], source, d.action, d.reason,
                                d.message_to_agent, d.progress_summary, d.risk_flags, usage)
        self.store.update(self.tid, reviews=t["reviews"] + 1, notes=d.progress_summary)
        self.pending, self.sig.risky = [], []
        self.last_review, self.reviewed_state = now, self.sig.agent_state
        self.due_reasons = []
        self.due_event.clear()

        if await self._apply(d, idle, source):
            return True
        if d.action == "escalate":  # a new conversation: start its signals afresh
            self.sig, self.reviewed_state = Signals(), None
        if d.action in ("steer", "escalate") or (d.action == "continue" and idle):
            self.grace_until = now + max(2 * self.cfg.poll_seconds, 30)
        return False

    # ── external supervisor (an operator or Claude Code, through the API) ────

    async def decide(self, d: Decision) -> bool | None:
        """Apply a decision from outside. None if the run is not being watched."""
        async with self.busy:
            if self.ended or not self.store.task(self.tid)["conversation"]:
                return None
            idle = self.sig.agent_state in IDLE_STATES
            return await self._take(d, None, "operator", self.ov.clock(), idle)

    async def digest(self) -> dict:
        """What a reviewer needs: the activity since the last decision."""
        t = self.store.task(self.tid)
        sig = self.sig
        return {
            "id": self.tid, "status": t["status"], "task": t["task"],
            "review_due": bool(self.due_reasons), "due_reasons": list(self.due_reasons),
            "agent_state": sig.agent_state,
            "elapsed_minutes": round((self.ov.clock() - t["created"]) / 60, 1),
            "steers_used": t["steers"], "steers_left": max(self.cfg.max_steers - t["steers"], 0),
            "error_streak": sig.error_streak, "risky": list(sig.risky), "notes": t["notes"],
            "last_agent_message": sig.last_agent_message,
            "changed_files": await self._changed_files(t["conversation"]) if t["conversation"] else [],
            "log": render(self.pending, self.cfg.digest_chars),
        }

    async def _changed_files(self, cid: str) -> list[str]:
        return [f"{c.get('status', '?')} {c.get('path', '')}" for c in await self.oh.git_changes(cid)]

    def _can_escalate(self, t: dict) -> bool:
        return bool(self.cfg.escalation_llm_model) and t["escalations"] < self.cfg.max_escalations

    async def _apply(self, d: Decision, idle: bool, source: str = "supervisor") -> bool:
        """Carry out a decision. Returns True when the run has ended."""
        t = self.store.task(self.tid)
        cid = t["conversation"]
        action = d.action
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
            self.store.update(self.tid, steers=t["steers"] + 1)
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
        """Restart the task on the cloud model in the same workspace."""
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
            original = await self.oh.settings()
            try:
                await self.oh.save_settings({"llm_model": self.cfg.escalation_llm_model,
                                             "llm_base_url": None, "llm_api_key": token})
                new = await self.oh.create_conversation(handoff, AGENT_INSTRUCTIONS)
                await self._wait_running(new)
            finally:
                # A conversation keeps the model it started with; restore the
                # local model for everything that starts after it.
                await self.oh.save_settings({"llm_model": original.get("llm_model"),
                                             "llm_base_url": original.get("llm_base_url"),
                                             "llm_api_key": self.cfg.local_llm_api_key})
        self.store.update(self.tid, conversation=new, conversations=t["conversations"] + [new],
                          last_event_id=-1, escalated=1, escalations=t["escalations"] + 1)
        self.store.add_decision(self.tid, new, "supervisor", "escalated",
                                reason=f"restarted on {self.cfg.escalation_llm_model}", message=handoff)

    async def _report(self, t: dict, d: Decision, max_chars: int = 40000) -> str:
        cid = t["conversation"]
        parts = [f"# Task {self.tid}: {d.action}", "", d.reason, "", "## Supervisor notes",
                 d.progress_summary, "", "## Changed files"]
        changes = await self.oh.git_changes(cid)
        parts += [f"- {c.get('status', '?')} {c.get('path', '')}" for c in changes] or ["(none)"]
        used = sum(len(p) for p in parts)
        for c in changes:
            path = c.get("path", "")
            try:
                diff = await self.oh.git_diff(cid, path)
            except Exception:  # noqa: BLE001
                continue
            text = "".join(difflib.unified_diff(
                (diff.get("original") or "").splitlines(keepends=True),
                (diff.get("modified") or "").splitlines(keepends=True),
                fromfile=f"a/{path}", tofile=f"b/{path}"))
            if used + len(text) > max_chars:
                parts.append(f"\n(diffs truncated at {max_chars} characters)")
                break
            parts += ["", f"## {path}", "```diff", text, "```"]
            used += len(text)
        return "\n".join(parts)
