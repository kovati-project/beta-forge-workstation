"""A backup run dated in the future does not count as the newest run.

A run that ended while the clock was ahead has a MANIFEST.txt time later than now.
Taken as the last run it read as a fresh success until real time caught up, so the
backup never read as overdue (health(), GET /api/backup/config and the
loadout_backup_* metrics BackupOverdue reads). It is left out of all three and
listed, flagged, in the history. Runs are built as in test_backup_health_578.
"""

import time

from test_backup_health_578 import HOUR, _metrics, _run


def test_a_future_dated_success_does_not_hide_an_overdue_backup(api):
    now = int(time.time())
    _run(api, "20261001-020000", 30, now=now)               # the last real success
    _run(api, "20261002-020000", -2, now=now)               # "ended" two hours from now
    h = api.backup.health(now=now)
    assert h["last_success_age_seconds"] == 30 * HOUR
    assert h["last_run_age_seconds"] == 30 * HOUR
    assert h["overdue"] is True
    assert h["future_dated_runs"] == 1

    m = _metrics(api)
    assert 30 * HOUR <= m["loadout_backup_last_success_age_seconds"] < 30 * HOUR + 60
    assert m["loadout_backup_last_run_success"] == 1

    config = api.client.get("/api/backup/config").json()
    assert config["health"]["overdue"] is True
    assert config["last_backup"]["date"] == "2026-10-01 02:00"


def test_only_future_dated_runs_are_no_data(api):
    now = int(time.time())
    _run(api, "20261002-020000", -2, now=now)
    h = api.backup.health(now=now)
    assert (h["data_available"], h["future_dated_runs"]) == (False, 1)
    assert _metrics(api) == {"loadout_backup_data_available": 0}
    assert api.client.get("/api/backup/config").json()["last_backup"] is None


def test_a_run_within_the_tolerance_still_counts(api):
    now = int(time.time())
    _run(api, "20261001-020000", 30, now=now)
    ahead = (api.backup.FUTURE_TOLERANCE_SECONDS - 60) / HOUR
    _run(api, "20261002-020000", -ahead, now=now)            # a minute inside it
    h = api.backup.health(now=now)
    assert (h["last_success_age_seconds"], h["overdue"], h["future_dated_runs"]) == (0, False, 0)
    config = api.client.get("/api/backup/config").json()
    assert config["last_backup"]["date"] == "2026-10-02 02:00"
    runs = api.client.get("/api/backup/history").json()["backups"]
    assert [r["future_dated"] for r in runs] == [False, False]


def test_the_future_dated_run_is_listed_with_the_flag(api):
    now = int(time.time())
    _run(api, "20261001-020000", 30, now=now)
    _run(api, "20261002-020000", -2, now=now)
    runs = api.client.get("/api/backup/history").json()["backups"]
    assert [(r["id"], r["future_dated"]) for r in runs] == [
        ("20261002-020000", True), ("20261001-020000", False)]
    assert runs[0]["future_note"] == api.backup.FUTURE_NOTE
    assert "future" in runs[0]["future_note"]
    assert runs[1]["future_note"] is None


def test_the_future_dated_runs_are_logged_once_while_they_stay_the_same(api, monkeypatch, caplog):
    monkeypatch.setattr(api.backup, "_future_logged", frozenset())
    now = int(time.time())
    _run(api, "20261001-020000", 1, now=now)
    _run(api, "20261002-020000", -2, now=now)
    for _ in range(3):
        api.backup.health(now=now)
    assert caplog.text.count("dated in the future, not counted: 20261002-020000") == 1
    _run(api, "20261003-020000", -3, now=now)
    api.backup.health(now=now)
    assert "not counted: 20261003-020000, 20261002-020000" in caplog.text


def test_a_future_dated_failure_does_not_count_either(api):
    now = int(time.time())
    _run(api, "20261001-020000", 1, now=now)
    _run(api, "20261002-020000", -2, now=now, failed=["qdrant"])
    h = api.backup.health(now=now)
    assert (h["failed"], h["last_run_status"], h["future_dated_runs"]) == (False, "success", 1)


def test_a_future_dated_run_without_a_manifest_counts_as_future_dated(api):
    """Not taken for a run in progress: it is in the future, and counted as such."""
    now = int(time.time())
    _run(api, "20261001-020000", 1, now=now)
    _run(api, "20261002-020000", -2, now=now, manifest=False)
    h = api.backup.health(now=now)
    assert (h["last_run_status"], h["future_dated_runs"]) == ("success", 1)
