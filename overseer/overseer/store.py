"""SQLite persistence for tasks and supervisor decisions."""

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    created REAL NOT NULL,
    updated REAL NOT NULL,
    started REAL,                   -- when it left the queue; limits count from here
    status TEXT NOT NULL,           -- queued|running|done|stopped|failed
    task TEXT NOT NULL,
    repository TEXT,
    branch TEXT,
    conversations TEXT NOT NULL DEFAULT '[]',
    conversation TEXT,              -- the one being watched now
    last_event_id INTEGER NOT NULL DEFAULT -1,  -- last event a review has covered
    escalated INTEGER NOT NULL DEFAULT 0,
    reviews INTEGER NOT NULL DEFAULT 0,
    steers INTEGER NOT NULL DEFAULT 0,
    escalations INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    outcome TEXT,                   -- reason the run ended
    report TEXT,                    -- final summary + changed files + diffs
    unreviewed_since REAL,          -- start of the first review that failed since one worked
    paused_since REAL,              -- the agent is held until a review works
    paused_total REAL NOT NULL DEFAULT 0,  -- seconds of earlier pauses: not run time
    delivery TEXT                   -- a decision being carried out (runner.Delivery)
);
CREATE TABLE IF NOT EXISTS decisions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    ts REAL NOT NULL,
    conversation TEXT,
    source TEXT NOT NULL,           -- supervisor|limit|operator
    action TEXT NOT NULL,
    reason TEXT,
    message TEXT,
    notes TEXT,
    risk_flags TEXT,
    usage TEXT
);
CREATE INDEX IF NOT EXISTS decisions_task ON decisions (task_id, seq);
-- Small key/value records that must survive a crash (the escalation settings swap).
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Seconds a call waits for a lock while serving. It blocks the event loop meanwhile, and
# /health has 5 s in all, of which 3 may go to OpenHands.
BUSY_TIMEOUT = 0.5

TASK_FIELDS = {"status", "started", "conversations", "conversation", "last_event_id", "escalated", "reviews",
               "steers", "escalations", "notes", "outcome", "report",
               "unreviewed_since", "paused_since", "paused_total", "delivery"}


class Store:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        if path != ":memory:":  # task texts and diffs: for this service's user only
            Path(path).touch(mode=0o600)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(tasks)")}
            for name, kind in (("started", "REAL"),  # databases from before #276
                               ("unreviewed_since", "REAL"), ("paused_since", "REAL"),
                               ("paused_total", "REAL NOT NULL DEFAULT 0"), ("delivery", "TEXT")):
                if name not in cols:
                    self._db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {kind}")
            self._db.commit()
            self._db.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT * 1000)}")

    # Writes run in `with self._db`: it commits, or rolls back when that or the statement
    # fails. A transaction left open would keep its lock, against other connections too.

    def writable(self) -> bool:
        """Whether a write goes through now. It takes disk space, as any other write does."""
        try:
            self.set_meta("probe", time.time())
        except sqlite3.Error:  # a damaged file as much as a full disk
            return False
        return True

    def create_task(self, task: str, repository: str | None, branch: str | None) -> str:
        tid = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO tasks (id, created, updated, status, task, repository, branch) "
                "VALUES (?, ?, ?, 'queued', ?, ?, ?)", (tid, now, now, task, repository, branch))
        return tid

    def update(self, tid: str, **fields) -> None:
        with self._lock, self._db:
            self._update(tid, fields)

    def end(self, tid: str, conversation: str | None, source: str, status: str, reason: str, **fields) -> None:
        """The `end` record and the task's final state, in one transaction: a kill or a
        failed write leaves both or neither."""
        with self._lock, self._db:
            self._add_decision(tid, conversation, source, "end", reason=f"{status}: {reason}")
            self._update(tid, {"status": status, "outcome": reason, **fields})

    def _update(self, tid: str, fields: dict) -> None:
        bad = set(fields) - TASK_FIELDS
        if bad:
            raise ValueError(f"unknown task fields: {bad}")
        if "conversations" in fields and not isinstance(fields["conversations"], str):
            fields["conversations"] = json.dumps(fields["conversations"])
        if fields.get("delivery") is not None:
            fields["delivery"] = json.dumps(fields["delivery"])
        cols = ", ".join(f"{k} = ?" for k in fields)
        self._db.execute(f"UPDATE tasks SET {cols}, updated = ? WHERE id = ?",
                         (*fields.values(), time.time(), tid))

    def task(self, tid: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
        if not row:
            return None
        t = dict(row)
        t["conversations"] = json.loads(t["conversations"])
        t["delivery"] = json.loads(t["delivery"]) if t["delivery"] else None
        return t

    def tasks(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, created, updated, started, status, substr(task, 1, 4000) AS task, conversation, "
                "escalated, reviews, steers, outcome FROM tasks ORDER BY created DESC LIMIT ?",
                (limit,)).fetchall()
        return [dict(r) for r in rows]

    def tasks_with_status(self, *statuses: str) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        with self._lock:
            ids = [r[0] for r in self._db.execute(
                f"SELECT id FROM tasks WHERE status IN ({marks}) ORDER BY created", statuses).fetchall()]
        return [self.task(i) for i in ids]

    def add_decision(self, tid: str, conversation: str | None, source: str, action: str,
                     reason: str = "", message: str = "", notes: str = "",
                     risk_flags: list[str] | None = None, usage: dict | None = None) -> None:
        with self._lock, self._db:
            self._add_decision(tid, conversation, source, action, reason, message, notes, risk_flags, usage)

    def _add_decision(self, tid: str, conversation: str | None, source: str, action: str,
                      reason: str = "", message: str = "", notes: str = "",
                      risk_flags: list[str] | None = None, usage: dict | None = None) -> None:
        self._db.execute(
            "INSERT INTO decisions (task_id, ts, conversation, source, action, reason, message, "
            "notes, risk_flags, usage) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (tid, time.time(), conversation, source, action, reason, message, notes,
             json.dumps(risk_flags or []), json.dumps(usage) if usage else None))

    def decisions(self, tid: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, conversation, source, action, reason, message, notes, risk_flags, usage "
                "FROM decisions WHERE task_id = ? ORDER BY seq", (tid,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["risk_flags"] = json.loads(d["risk_flags"] or "[]")
            d["usage"] = json.loads(d["usage"]) if d["usage"] else None
            out.append(d)
        return out

    def get_meta(self, key: str):
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_meta(self, key: str, value) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))

    def delete_meta(self, key: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM meta WHERE key = ?", (key,))
