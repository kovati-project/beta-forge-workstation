"""Issue #276: decisions keep their notes and are indexed by task."""


def test_decisions_include_notes_and_are_indexed():
    from overseer.store import Store
    s = Store(":memory:")
    tid = s.create_task("Some task text here.", None, None)
    s.add_decision(tid, "c1", "supervisor", "continue", notes="progress so far")
    assert s.decisions(tid)[0]["notes"] == "progress so far"
    plan = " ".join(str(r[-1]) for r in s._db.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM decisions WHERE task_id = ? ORDER BY seq", (tid,)))
    assert "decisions_task" in plan


def test_an_older_database_gets_the_newer_columns(tmp_path):
    import sqlite3

    from overseer.store import Store
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE tasks (id TEXT PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL, "
                     "status TEXT NOT NULL, task TEXT NOT NULL, repository TEXT, branch TEXT, "
                     "conversations TEXT NOT NULL DEFAULT '[]', conversation TEXT, "
                     "last_event_id INTEGER NOT NULL DEFAULT -1, escalated INTEGER NOT NULL DEFAULT 0, "
                     "reviews INTEGER NOT NULL DEFAULT 0, steers INTEGER NOT NULL DEFAULT 0, "
                     "escalations INTEGER NOT NULL DEFAULT 0, notes TEXT NOT NULL DEFAULT '', "
                     "outcome TEXT, report TEXT);"
                     "INSERT INTO tasks (id, created, updated, status, task) VALUES ('a', 1, 1, 'running', 'x');")
    db.commit()
    db.close()
    s = Store(str(path))
    t = s.task("a")
    assert t["started"] is None and t["unreviewed_since"] is None and t["paused_since"] is None
    assert t["paused_total"] == 0
    s.update("a", started=5.0, unreviewed_since=6.0, paused_since=7.0, paused_total=8.0)
    t = s.task("a")
    assert [t[k] for k in ("started", "unreviewed_since", "paused_since", "paused_total")] == [5, 6, 7, 8]
    s._db.close()


def test_a_new_database_is_readable_by_its_owner_only(tmp_path):
    import stat

    from overseer.store import Store
    path = tmp_path / "data" / "overseer.db"
    Store(str(path)).create_task("Some task text here.", None, None)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
