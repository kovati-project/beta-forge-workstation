"""#578: a failed, overdue or missing nightly backup is reported.

api/backup.py health() reads the runs backup.sh left on disk; GET /metrics (the
alerts, and scripts/healthcheck.sh) and GET /api/backup/config (the Backups page)
report it. Runs are built by test_backup_api's _make_run; ages come from file times,
set here with os.utime.
"""

import os
import re
import sys
import time

import pytest
from test_backup_api import _locked_as_by_backup_sh, _make_run

HOUR = 3600
NOW = 1_800_000_000


def _run(api, run_id, hours_ago, now=NOW, **kw):
    run = _make_run(api, run_id, **kw)
    at = now - hours_ago * HOUR
    for path in [*run.iterdir(), run]:
        os.utime(path, (at, at))
    return run


def _health(api):
    return api.backup.health(now=NOW)


def _metrics(api):
    lines = api.client.get("/metrics").text.splitlines()
    return {l.split()[0]: float(l.split()[1]) for l in lines if l.startswith("loadout_backup_")}


def test_no_runs_is_no_data_not_a_pass(api):
    h = _health(api)
    assert h["data_available"] is False
    assert h["last_run_status"] is h["last_run_age_seconds"] is h["last_success_age_seconds"] is None
    assert _metrics(api) == {"loadout_backup_data_available": 0}


def test_a_missing_backup_root_is_no_data(api, monkeypatch):
    monkeypatch.setattr(api.backup, "BACKUP_ROOT", api.tmp / "nowhere")
    assert _health(api)["data_available"] is False


def test_unreadable_runs_are_no_data_and_do_not_break_the_scrape(api, monkeypatch, caplog):
    _run(api, "20261001-020000", 1)

    def denied(run):
        raise PermissionError(13, "Permission denied", str(run))

    monkeypatch.setattr(api.backup, "_describe", denied)
    assert _health(api)["data_available"] is False
    text = api.client.get("/metrics")
    assert text.status_code == 200 and "loadout_manager_up 1" in text.text
    assert _metrics(api) == {"loadout_backup_data_available": 0}
    assert "Cannot read the backup runs" in caplog.text


def test_a_run_deleted_while_being_read_is_skipped(api, monkeypatch):
    _run(api, "20261001-020000", 30)
    _run(api, "20261002-020000", 1)
    describe = api.backup._describe

    def gone(run):
        if run.name == "20261002-020000":
            raise FileNotFoundError(run)
        return describe(run)

    monkeypatch.setattr(api.backup, "_describe", gone)
    assert _health(api)["last_run_age_seconds"] == 30 * HOUR


def test_a_directory_named_like_a_run_but_no_date_is_skipped(api):
    _run(api, "20261001-020000", 1)
    (api.backups / "99999999-999999").mkdir()
    assert _health(api)["last_run_status"] == "success"


def test_a_recent_success(api):
    _run(api, "20261001-020000", 2)
    h = _health(api)
    assert (h["failed"], h["overdue"]) == (False, False)
    assert h["last_run_age_seconds"] == h["last_success_age_seconds"] == 2 * HOUR


def test_a_failed_run_after_a_success(api):
    _run(api, "20261001-020000", 25)
    _run(api, "20261002-020000", 1, failed=["qdrant"])
    h = _health(api)
    assert (h["last_run_status"], h["failed"], h["overdue"]) == ("fail", True, False)
    assert h["last_success_age_seconds"] == 25 * HOUR


def test_overdue_after_26_hours_and_not_at_26(api):
    run = _run(api, "20261001-020000", 26)
    assert _health(api)["overdue"] is False
    os.utime(run / "MANIFEST.txt", (NOW - 26 * HOUR - 1,) * 2)
    assert _health(api)["overdue"] is True


def test_runs_that_never_succeeded_are_overdue(api):
    _run(api, "20261001-020000", 1, failed=["qdrant"])
    h = _health(api)
    assert (h["data_available"], h["failed"], h["overdue"]) == (True, True, True)
    assert h["last_success_age_seconds"] is None
    assert "loadout_backup_last_success_age_seconds" not in _metrics(api)


def test_a_run_in_progress_leaves_the_previous_result(api):
    _run(api, "20261001-020000", 25, failed=["qdrant"])
    _run(api, "20261002-020000", 0, manifest=False)
    h = _health(api)
    assert (h["last_run_status"], h["last_run_age_seconds"]) == ("fail", 25 * HOUR)


def test_the_first_run_in_progress_is_no_data_yet(api):
    _run(api, "20261001-020000", 0, manifest=False)
    assert _health(api)["data_available"] is False


def test_a_run_that_stopped_writing_without_a_manifest_failed(api):
    _run(api, "20261001-020000", 30)
    _run(api, "20261002-020000", 7, manifest=False)
    h = _health(api)
    assert (h["last_run_status"], h["failed"]) == ("incomplete", True)
    assert h["last_run_age_seconds"] == 7 * HOUR
    assert h["last_success_age_seconds"] == 30 * HOUR


def test_a_long_run_still_writing_an_archive_is_running(api):
    run = _run(api, "20261001-020000", 8, manifest=False)
    os.utime(run / "open-webui.tar.gz", (NOW - 60,) * 2)
    assert _health(api)["data_available"] is False


@pytest.mark.skipif(sys.platform == "win32", reason="no flock on Windows")
def test_a_quiet_run_backup_sh_still_holds_has_not_died(api):
    _run(api, "20261001-020000", 30)
    run = _run(api, "20261002-020000", 7, manifest=False)
    with _locked_as_by_backup_sh(run):
        h = _health(api)
    assert (h["last_run_status"], h["failed"]) == ("success", False)
    assert _health(api)["last_run_status"] == "incomplete"


def test_a_half_written_manifest_is_not_a_success(api):
    """A full disk can leave MANIFEST.txt empty or cut off before "## FAILED"."""
    _run(api, "20261001-020000", 30)
    run = _run(api, "20261002-020000", 7)
    for text in ("", "# Backup Manifest\nMode: all\n\n## Files\n"):
        (run / "MANIFEST.txt").write_text(text)
        os.utime(run / "MANIFEST.txt", (NOW - 7 * HOUR,) * 2)
        h = _health(api)
        assert (h["last_run_status"], h["failed"]) == ("incomplete", True)
        assert h["last_success_age_seconds"] == 30 * HOUR
    history = api.client.get("/api/backup/history").json()["backups"]
    assert history[0]["status"] == "incomplete"


def test_the_latest_run_is_the_one_that_ended_last_not_the_highest_name(api):
    """A run started from the API is named in UTC, the timer's in the host's time."""
    _run(api, "20261002-040000", 8)                     # from the API, evening before
    _run(api, "20261002-033000", 1, failed=["qdrant"])  # the nightly one after it
    assert _health(api)["failed"] is True


def test_metrics_and_config_report_the_same_verdict(api):
    now = int(time.time())
    _run(api, "20261001-020000", 30, now=now)
    _run(api, "20261002-020000", 1, now=now, failed=["qdrant"])
    m = _metrics(api)
    assert m["loadout_backup_data_available"] == 1
    assert m["loadout_backup_last_run_success"] == 0
    assert 1 * HOUR <= m["loadout_backup_last_run_age_seconds"] < HOUR + 60
    assert 30 * HOUR <= m["loadout_backup_last_success_age_seconds"] < 30 * HOUR + 60
    h = api.client.get("/api/backup/config").json()["health"]
    assert (h["data_available"], h["failed"], h["overdue"]) == (True, True, True)
    assert h["overdue_after_seconds"] == 26 * HOUR


def test_metrics_of_a_success(api):
    _run(api, "20261001-020000", 1, now=int(time.time()))
    assert _metrics(api)["loadout_backup_last_run_success"] == 1


def test_metric_lines_have_the_form_healthcheck_sh_reads(api):
    _run(api, "20261001-020000", 1, now=int(time.time()))
    text = api.client.get("/metrics").text
    for name in ("data_available", "last_run_success", "last_run_age_seconds",
                 "last_success_age_seconds"):
        assert re.search(rf"^loadout_backup_{name} [0-9]+$", text, re.M), name


def _deny(api, monkeypatch, *run_ids):
    describe = api.backup._describe

    def denied(run):
        if run.name in run_ids:
            raise PermissionError(13, "Permission denied", str(run))
        return describe(run)

    monkeypatch.setattr(api.backup, "_describe", denied)


def test_an_unreadable_old_run_does_not_hide_the_last_failure(api, monkeypatch, caplog):
    _run(api, "20261001-020000", 49)
    _run(api, "20261002-020000", 25)
    _run(api, "20261003-020000", 1, failed=["qdrant"])
    _deny(api, monkeypatch, "20261001-020000")
    h = _health(api)
    assert (h["data_available"], h["last_run_status"], h["failed"]) == (True, "fail", True)
    assert h["last_success_age_seconds"] == 25 * HOUR
    assert h["unreadable_runs"] == 1
    assert "1 skipped" in caplog.text


def test_a_run_that_cannot_be_stat_ed_is_counted_and_the_rest_judged(api, monkeypatch):
    _run(api, "20261001-020000", 30)
    _run(api, "20261002-020000", 1, failed=["qdrant"])
    is_dir = type(api.backups).is_dir

    def denied(path, **kw):
        if path.name == "20261001-020000":
            raise PermissionError(13, "Permission denied", str(path))
        return is_dir(path, **kw)

    monkeypatch.setattr(type(api.backups), "is_dir", denied)
    _deny(api, monkeypatch, "20261001-020000")
    h = _health(api)
    assert (h["failed"], h["unreadable_runs"]) == (True, 1)


def test_an_unreadable_run_is_listed_as_such_and_does_not_break_the_page(api, monkeypatch):
    now = int(time.time())
    _run(api, "20261001-020000", 30, now=now)
    _run(api, "20261002-020000", 1, now=now)
    _deny(api, monkeypatch, "20261001-020000")
    cfg = api.client.get("/api/backup/config")
    assert cfg.status_code == 200 and cfg.json()["last_backup"]["status"] == "success"
    history = api.client.get("/api/backup/history")
    assert history.status_code == 200
    assert [r["status"] for r in history.json()["backups"]] == ["success", "unreadable"]


def test_a_run_deleted_while_listing_is_left_out(api, monkeypatch):
    _run(api, "20261001-020000", 30)
    _run(api, "20261002-020000", 1)
    describe = api.backup._describe

    def gone(run):
        if run.name == "20261002-020000":
            raise FileNotFoundError(run)
        return describe(run)

    monkeypatch.setattr(api.backup, "_describe", gone)
    history = api.client.get("/api/backup/history")
    assert [r["id"] for r in history.json()["backups"]] == ["20261001-020000"]


def test_last_backup_and_history_go_by_when_runs_ran_not_by_name(api):
    """A run started from the API is named in UTC, the timer's in the host's time."""
    now = int(time.time())
    _run(api, "20261002-040000", 8, now=now)                     # from the API, evening before
    _run(api, "20261002-033000", 1, now=now, failed=["qdrant"])  # the nightly one after it
    assert api.client.get("/api/backup/config").json()["last_backup"]["status"] == "fail"
    history = api.client.get("/api/backup/history?n=1").json()["backups"]
    assert [r["id"] for r in history] == ["20261002-033000"]
