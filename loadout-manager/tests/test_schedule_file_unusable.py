"""A schedule file that cannot be used stops every scheduled switch: the Activity
feed and a metric say so, not only the log."""

import json

import pytest

from test_keep_unreadable_files import _entry, _fail_reads, _FixedDatetime, _StopLoop, schedule  # noqa: F401
from test_prometheus_metrics import _parse


def _feed(schedule):
    """The feed's lines about the schedule file, oldest first."""
    events = schedule.client.get("/api/activity?n=500").json()["events"]
    return [e["detail"] for e in reversed(events)
            if e["detail"].startswith("the switch schedule file ")]


def _usable(schedule):
    [(_, value)] = _parse(schedule.client.get("/metrics").text)["loadout_schedule_file_usable"]
    return value


def _restart(schedule):
    """What a new process has: the feed from disk, no schedule state."""
    from api import activity
    schedule.main.schedule, schedule.main._schedule_unreadable = [], False
    activity.load(activity.ACTIVITY_LOG_PATH)
    schedule.main.load_schedule()


@pytest.mark.parametrize("content, why", [
    ('[{"id": "secret-name",', "it is not a list of schedule entries"),
    ('{"profile": "secret-name"}', "it is not a list of schedule entries"),
    ('[' + json.dumps(_entry()) + ', {"profile": "secret-name"}]', "entry number 2 cannot be used"),
    ('[{"id": "a", "profile": "secret-name", "time": "03:00", "x": NaN}]',
     "entry number 1 cannot be used"),
])
def test_unusable_file_is_in_the_feed_once_and_in_the_metric(schedule, content, why):
    assert _usable(schedule) == 1
    schedule.path.write_text(content)
    schedule.main.load_schedule()
    for _ in range(3):
        assert schedule.client.get("/schedule").status_code == 503
    assert _feed(schedule) == [
        f"the switch schedule file cannot be used ({why}): no scheduled switch runs "
        "until it is fixed, and it is not changed"]
    assert _usable(schedule) == 0
    assert "secret-name" not in schedule.client.get("/metrics").text


def test_a_file_that_cannot_be_read(schedule, monkeypatch):
    schedule.path.write_text("[]")
    _fail_reads(monkeypatch, schedule.path, 1)
    schedule.main.load_schedule()
    assert "(it cannot be read)" in _feed(schedule)[0]


def test_restarts_add_nothing_and_the_repair_is_reported_once(schedule):
    schedule.path.write_text("[{")
    schedule.main.load_schedule()
    _restart(schedule)
    _restart(schedule)
    assert len(_feed(schedule)) == 1
    assert _usable(schedule) == 0
    schedule.path.write_text(f"[{json.dumps(_entry())}]")
    assert schedule.client.get("/schedule").status_code == 200
    _restart(schedule)
    assert _feed(schedule)[1:] == [
        "the switch schedule file can be used again: 1 scheduled switch(es) loaded"]
    assert _usable(schedule) == 1
    # A new trouble is a new report.
    schedule.path.write_text("[{")
    schedule.main.load_schedule()
    assert len(_feed(schedule)) == 3


def test_repaired_while_the_manager_was_down(schedule):
    schedule.path.write_text("[{")
    schedule.main.load_schedule()
    schedule.path.write_text("[]")
    _restart(schedule)
    assert _feed(schedule)[1:] == [
        "the switch schedule file can be used again: 0 scheduled switch(es) loaded"]


def test_the_repair_is_reported_after_the_trouble_left_the_feed(schedule):
    from api import activity
    schedule.path.write_text("[{")
    schedule.main.load_schedule()
    activity.activity_log.clear()
    schedule.path.write_text("[]")
    assert schedule.client.get("/schedule").status_code == 200
    assert len(_feed(schedule)) == 1


def test_a_file_that_is_moved_away(schedule):
    schedule.path.write_text("[{")
    schedule.main.load_schedule()
    schedule.path.unlink()
    assert schedule.client.get("/schedule").status_code == 200
    _restart(schedule)
    assert _feed(schedule)[1:] == ["the switch schedule file is gone: no switch is scheduled"]
    assert _usable(schedule) == 1


def test_another_source_cannot_pose_as_the_report(schedule):
    from api.activity import log_event
    log_event("alert", "the switch schedule file cannot be used")
    schedule.path.write_text("[]")
    schedule.main.load_schedule()
    assert _feed(schedule) == ["the switch schedule file cannot be used"]


@pytest.mark.parametrize("content", ["", " \n"])
def test_an_emptied_file_that_held_switches(schedule, content):
    from api import schedule_missed
    schedule.path.write_text(f"[{json.dumps(_entry())}]")
    _restart(schedule)
    schedule_missed.check(schedule.main.schedule, _FixedDatetime.now(), schedule.path,
                          schedule.main.save_schedule)
    schedule.path.write_text(content)
    _restart(schedule)
    assert _feed(schedule) == [
        "the switch schedule file is empty, although switches were scheduled: none runs "
        "now; add them again or restore the file"]


@pytest.mark.parametrize("content, seen", [("", None), ("", "{}"), ("[]", '{"a": "x"}')])
def test_an_empty_schedule_that_lost_nothing_is_quiet(schedule, content, seen):
    if seen:
        schedule.path.with_name("schedule-checked.json").write_text(
            f'{{"checked": 0, "entries": {seen}}}')
    schedule.path.write_text(content)
    schedule.main.load_schedule()
    assert _feed(schedule) == []


def _bad_at(*bad, length=4):
    """A list of `length` entries, unusable at the (1-based) positions in `bad`."""
    return json.dumps([{"profile": "x"} if n in bad else _entry() for n in range(1, length + 1)])


def _whys(schedule):
    return [line.split("(", 1)[1].split("):")[0] for line in _feed(schedule)]


@pytest.mark.parametrize("restart", [False, True])
def test_a_changed_reason_is_reported(schedule, restart):
    schedule.path.write_text(_bad_at(2, 4))
    schedule.main.load_schedule()
    schedule.path.write_text(_bad_at(3, length=3))
    if restart:
        _restart(schedule)
    for _ in range(3):
        assert schedule.client.get("/schedule").status_code == 503
    assert _whys(schedule) == ["entry number 2 cannot be used", "entry number 3 cannot be used"]


def test_alternating_reasons_do_not_fill_the_feed(schedule, monkeypatch):
    import time
    start, later = time.time(), [0]
    monkeypatch.setattr(time, "time", lambda: start + later[0])

    def passes(*positions):
        for position in positions:
            schedule.path.write_text(_bad_at(position))
            schedule.main.load_schedule()

    passes(2, 3, 2, 3, 2, 3)
    assert len(_feed(schedule)) == 2
    later[0] = 3700             # the older reason is news again, once
    passes(2, 2, 3, 2, 3)
    assert _whys(schedule)[2:] == ["entry number 2 cannot be used", "entry number 3 cannot be used"]


def test_the_same_reason_is_not_repeated_after_hours(schedule, monkeypatch):
    import time
    schedule.path.write_text("[{")
    schedule.main.load_schedule()
    later = time.time() + 86400
    monkeypatch.setattr(time, "time", lambda: later)
    schedule.main.load_schedule()
    assert len(_feed(schedule)) == 1


def test_a_new_trouble_is_reported_within_the_hour(schedule):
    for content in ("[{", "[]", "[{"):
        schedule.path.write_text(content)
        schedule.main.load_schedule()
    assert len(_feed(schedule)) == 3


@pytest.mark.parametrize("feed", ["unwritable", "full"])
def test_passes_do_not_pile_up_entries(schedule, monkeypatch, tmp_path, feed):
    from api import activity
    if feed == "unwritable":
        monkeypatch.setattr(activity, "ACTIVITY_LOG_PATH", tmp_path)    # a folder
    schedule.path.write_text("[{")
    schedule.main.load_schedule()
    if feed == "full":
        for n in range(activity.MAX_ENTRIES):
            activity.log_event("loadout", f"other {n}")
    for _ in range(5):
        assert schedule.client.get("/schedule").status_code == 503
    assert len(_feed(schedule)) == 1


def test_a_damaged_file_that_is_then_emptied_gives_one_line(schedule):
    schedule.path.with_name("schedule-checked.json").write_text(
        '{"checked": 0, "entries": {"a": "x"}}')
    schedule.path.write_text("[{")
    schedule.main.load_schedule()
    schedule.path.write_text("")
    assert schedule.client.get("/schedule").status_code == 200
    lines = _feed(schedule)[1:]
    assert len(lines) == 1 and "is empty" in lines[0], lines
