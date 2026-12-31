"""
A scheduled switch whose minute passed while the scheduler did not look (the
manager was down, the machine slept) is reported once as missed, and not run
late (api/schedule_missed.py).

The clock is a number the test moves; the real loop is run one pass at a time.
A "restart" drops what a process holds in memory and reads the files again. Not
proven here: a real reboot or suspend.

Nothing from ``api`` is imported at module level.
"""

import asyncio
import datetime as _dt
import json
import logging
import sys
import time
from types import SimpleNamespace

import pytest

from test_keep_unreadable_files import schedule  # noqa: F401
from test_vram_gate import _StopLoop

UTC = _dt.timezone.utc


def _at(text):
    """Unix time of a UTC "MM-DD HH:MM[:SS]" in 2026."""
    text = f"2026-{text}" + (":00" if len(text) == 11 else "")
    return _dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp()


def _entry(**over):
    return {"id": "sch-1", "profile": "image-studio", "time": "03:00", "days": None,
            "enabled": True, **over}


@pytest.fixture
def clock(schedule, monkeypatch):
    main = schedule.main
    now = SimpleNamespace(t=_at("01-05 02:00"))        # a Monday

    class Clock(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(now.t, tz)

    monkeypatch.setenv("LOADOUT_SCHEDULE_TZ", "UTC")
    monkeypatch.setattr(main, "datetime", Clock)
    monkeypatch.setattr(main, "time",
                        SimpleNamespace(time=lambda: now.t, monotonic=time.monotonic))

    async def one_pass(at=None):
        if at is not None:
            now.t = _at(at) if isinstance(at, str) else at

        async def sleep(delay):
            if delay == 30:
                raise _StopLoop()
        schedule.lm.sleep_hook = sleep
        with pytest.raises(_StopLoop):
            await main.scheduler_loop()
        await asyncio.gather(*schedule.lm.tasks)

    def load(*entries):
        schedule.path.write_text(json.dumps(list(entries)))
        main.load_schedule()

    async def restart(at):
        """The process ends; a new one starts and makes its first pass at `at`."""
        module = sys.modules.get("api.schedule_missed")
        if module is not None:
            module._memory.clear()
        main._last_fired.clear()
        main.schedule = []
        main.load_schedule()
        await one_pass(at)

    def missed():
        from api.activity import activity_log
        return [e["detail"] for e in reversed(activity_log) if "missed" in e["detail"]]

    def listed(entry_id="sch-1"):
        r = schedule.client.get("/schedule")
        assert r.status_code == 200, r.text
        return {e["id"]: e for e in r.json()["schedule"]}[entry_id]

    return SimpleNamespace(run=one_pass, load=load, restart=restart, missed=missed,
                           listed=listed, now=now, path=schedule.path, main=main,
                           checked=schedule.path.with_name("schedule-checked.json"),
                           starts=lambda: schedule.lm.docker.starts, lm=schedule.lm,
                           client=schedule.client)


def _edit(clock, *entries):
    """The schedule file is edited by hand while the manager is down."""
    clock.path.write_text(json.dumps(list(entries)))


ONE = "scheduled switch to loadout 'image-studio' missed at 2026-01-05 03:00; it is not run late"


# ── reported ─────────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_a_run_missed_while_down_is_reported_and_not_run(clock, caplog):
    clock.load(_entry())
    await clock.run("01-05 02:59:30")

    with caplog.at_level(logging.WARNING):
        await clock.restart("01-05 03:04")

    assert clock.missed() == [ONE]
    assert f"Schedule sch-1: {ONE}" in caplog.text
    entry = clock.listed()
    assert (entry["last_missed"], entry["missed_count"]) == (_at("01-05 03:00"), 1)
    assert "last_status" not in entry and "last_run" not in entry
    assert clock.lm.docker.writes == []


@pytest.mark.anyio
async def test_it_is_reported_once_however_often_the_manager_restarts(clock):
    clock.load(_entry())
    await clock.run("01-05 02:59")
    await clock.restart("01-05 03:04")
    await clock.run("01-05 03:04:30")
    await clock.restart("01-05 03:05")
    await clock.restart("01-05 09:00")

    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_a_gap_in_a_running_process_is_reported(clock):
    """The machine slept: same process, the next pass comes an hour later."""
    clock.load(_entry())
    await clock.run("01-05 02:30")
    await clock.run("01-05 03:30")
    await clock.run("01-05 03:30:30")

    assert clock.missed() == [ONE]
    assert clock.lm.docker.writes == []


@pytest.mark.anyio
async def test_a_long_downtime_gives_one_line_per_entry(clock):
    clock.load(_entry(), _entry(id="sch-2", profile="idle", time="04:00", days=[0, 2]))
    await clock.run("01-05 02:00")

    await clock.restart("01-15 12:00")

    assert clock.missed() == [
        "11 scheduled switches to loadout 'image-studio' missed, the latest at "
        "2026-01-15 03:00; none is run late",
        "4 scheduled switches to loadout 'idle' missed, the latest at "
        "2026-01-14 04:00; none is run late",          # Mon 5, Wed 7, Mon 12, Wed 14
    ]
    assert clock.listed()["missed_count"] == 11
    assert clock.listed("sch-2")["last_missed"] == _at("01-14 04:00")


@pytest.mark.anyio
async def test_the_minute_the_process_stopped_in_counts_when_it_did_not_run(clock):
    """The last pass was in 02:59; the manager was back only after 03:00."""
    clock.load(_entry())
    await clock.run("01-05 02:59:59")

    await clock.restart("01-05 03:01")

    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_the_next_scheduled_time_runs_and_keeps_the_report(clock):
    clock.load(_entry())
    await clock.run("01-05 02:59")
    await clock.restart("01-05 03:04")

    await clock.run("01-06 02:59:45")
    await clock.run("01-06 03:00:15")

    entry = clock.listed()
    assert clock.starts() and entry["last_status"] == "fired"
    assert entry["last_missed"] == _at("01-05 03:00")
    assert clock.missed() == [ONE]


# ── not reported ─────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_the_first_start_reports_nothing(clock):
    clock.load(_entry())

    await clock.run("01-05 12:00")

    assert clock.missed() == []
    assert clock.checked.exists()


@pytest.mark.anyio
@pytest.mark.parametrize("stopped_at", ["01-05 02:56", "01-05 03:00:05"],
                         ids=["saved-before-the-run", "saved-in-the-run's-minute"])
async def test_a_run_that_did_happen_is_not_reported(clock, stopped_at):
    clock.load(_entry())
    await clock.run("01-05 02:56")          # saved now, and not again for 5 minutes
    await clock.run("01-05 02:59:35")
    await clock.run("01-05 03:00:05")
    assert clock.starts()
    if stopped_at == "01-05 02:56":         # the file may hold the older look
        assert json.loads(clock.checked.read_text())["checked"] == _at("01-05 02:56")

    await clock.restart("01-05 03:01")

    assert clock.missed() == []


@pytest.mark.anyio
async def test_passes_in_a_row_report_nothing(clock):
    clock.load(_entry())
    for second in range(0, 40 * 60, 30):
        await clock.run(_at("01-05 02:40") + second)

    assert clock.missed() == []
    assert clock.listed()["last_status"] == "fired"


@pytest.mark.anyio
@pytest.mark.parametrize("seen, now", [
    ([], [_entry()]),                                               # added
    ([_entry(time="23:00")], [_entry()]),                           # time changed
    ([_entry(days=[2])], [_entry(days=[0, 2])]),                    # days changed
    ([_entry(enabled=False)], [_entry()]),                          # enabled
    ([_entry(profile="idle")], [_entry()]),                         # another loadout
    ([_entry()], [_entry(enabled=False)]),                          # disabled
    ([_entry()], []),                                               # deleted
], ids=["added", "time", "days", "enabled", "profile", "disabled", "deleted"])
async def test_an_entry_that_changed_is_not_reported(clock, seen, now):
    clock.load(*seen)
    await clock.run("01-05 02:00")
    _edit(clock, *now)

    await clock.restart("01-05 09:00")

    assert clock.missed() == []


@pytest.mark.anyio
async def test_an_entry_added_after_its_time_is_not_reported(clock):
    clock.load()
    await clock.run("01-05 02:58")
    clock.now.t = _at("01-05 09:00")
    r = clock.client.post("/schedule", json={"profile": "idle", "time": "03:00"})
    assert r.status_code == 200, r.text

    await clock.run()
    await clock.restart("01-05 09:30")

    assert clock.missed() == []


@pytest.mark.anyio
async def test_a_time_zone_change_is_not_a_missed_run(clock, monkeypatch):
    clock.load(_entry())
    await clock.run("01-05 01:00")
    monkeypatch.setenv("LOADOUT_SCHEDULE_TZ", "Europe/Berlin")       # 03:00 is 02:00 UTC

    await clock.restart("01-05 02:30")

    assert clock.missed() == []


@pytest.mark.anyio
async def test_a_clock_that_jumps_back_and_returns_reports_nothing(clock):
    clock.load(_entry())
    await clock.run("01-05 02:59")
    await clock.run("01-05 03:00")
    await clock.run("01-05 03:10")

    await clock.run("01-05 01:00")
    await clock.restart("01-05 02:00")
    await clock.run("01-05 03:20")

    assert clock.missed() == []


@pytest.mark.anyio
async def test_a_clock_stepped_back_does_not_date_a_new_entry_earlier(clock):
    """Added at 03:05 for 03:00, so it has no run to show for that day."""
    clock.load()
    await clock.run("01-05 03:05")
    r = clock.client.post("/schedule", json={"profile": "idle", "time": "03:00"})
    assert r.status_code == 200, r.text

    await clock.run("01-05 01:00")
    await clock.run("01-05 03:20")

    assert clock.missed() == []


@pytest.mark.anyio
async def test_a_saved_time_far_in_the_future_is_replaced(clock):
    clock.load(_entry())
    await clock.run("03-01 02:00")          # the clock was two months ahead

    await clock.restart("01-05 02:00")
    await clock.restart("01-05 03:04")

    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_a_saved_time_older_than_a_year_is_not_believed(clock):
    clock.load(_entry())
    await clock.run(0.0)                    # a clock that was never set

    await clock.restart("01-05 09:00")

    assert clock.missed() == []


@pytest.mark.anyio
@pytest.mark.parametrize("field", ["last_run", "last_missed"])
async def test_a_time_from_a_clock_that_was_ahead_hides_nothing(clock, field):
    clock.load(_entry(**{field: _at("03-01 03:00")}))
    await clock.run("01-05 02:59")

    await clock.restart("01-05 03:04")

    assert clock.missed() == [ONE]
    assert clock.listed()["last_missed"] == _at("01-05 03:00")


@pytest.mark.anyio
async def test_a_switch_that_ended_in_this_minute_counts_as_run(clock):
    """last_run is then later than the gap looked at, which ends at 03:01:00."""
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    clock.main.schedule[0]["last_run"] = _at("01-05 03:01:05")

    await clock.run("01-05 03:01:15")

    assert clock.missed() == []


# ── what is saved, and when ──────────────────────────────────────────────────

@pytest.mark.anyio
async def test_an_added_entry_is_saved_at_once(clock):
    """Not only with the next 5 minute save: the manager may stop before it."""
    clock.load()
    await clock.run("01-05 02:00")
    r = clock.client.post("/schedule", json={"profile": "image-studio", "time": "03:00"})
    assert r.status_code == 200, r.text
    await clock.run("01-05 02:01")

    await clock.restart("01-05 03:04")

    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_the_report_is_made_before_the_entry_and_the_file_are_saved(clock, monkeypatch):
    """A crash in between then reports the run twice, not never."""
    from api import schedule_missed
    clock.load(_entry())
    await clock.run("01-05 02:59")
    order = []
    for owner, name, step in ((schedule_missed, "log_event", "feed"),
                              (clock.main, "save_schedule", "entry"),
                              (schedule_missed, "_write", "file")):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name,
                            lambda *a, real=real, step=step: order.append(step) or real(*a))

    await clock.restart("01-05 03:04")

    assert order == ["feed", "entry", "file"]


@pytest.mark.anyio
async def test_a_report_is_not_repeated_when_the_entry_cannot_be_saved(clock, monkeypatch):
    clock.load(_entry())
    await clock.run("01-05 02:59")

    def full(entries):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(clock.main, "save_schedule", full)

    await clock.restart("01-05 03:01")
    for at in ("01-05 03:01:30", "01-05 03:02", "01-05 03:02:30"):
        await clock.run(at)
    assert clock.missed() == [ONE]

    await clock.restart("01-05 03:03")          # sooner than the next 5 minute save
    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_due_entries_run_when_the_check_fails(clock, monkeypatch, caplog):
    clock.load(_entry())
    await clock.run("01-05 02:58")

    def broken(*args):
        raise RuntimeError("unexpected")
    monkeypatch.setattr("api.schedule_missed._missed_times", broken)
    with caplog.at_level(logging.WARNING):
        await clock.run("01-05 03:00")

    assert clock.starts()
    assert "Could not check for missed scheduled switches (RuntimeError)" in caplog.text


# ── a clock that was ahead ───────────────────────────────────────────────────

def _removed(when):
    return ("the clock now shows an earlier time than before: the note that the switch to "
            f"loadout 'image-studio' was missed at {when} is removed, as by this clock that "
            "time is still to come")


TAKEN_BACK = _removed("2026-01-05 03:00")
SKIPPED = ("scheduled switch to loadout 'image-studio' will not run at 2026-01-06 03:00: it "
           "already ran for that time, before the clock was set back. Delete the entry and add "
           "it again if it should run then")


def _lines(text):
    from api.activity import activity_log
    return [e["detail"] for e in reversed(activity_log) if text in e["detail"]]


@pytest.mark.anyio
async def test_a_miss_after_a_clock_that_was_ahead_is_reported(clock):
    clock.load(_entry())
    await clock.run("01-05 02:50")
    await clock.run("01-06 02:50")          # a day ahead: 01-05 03:00 looks missed
    await clock.run("01-05 02:50:30")       # corrected

    await clock.restart("01-05 03:04")

    assert clock.missed() == [ONE, TAKEN_BACK, ONE]
    assert clock.listed()["last_missed"] == _at("01-05 03:00")


@pytest.mark.anyio
async def test_the_report_for_a_time_still_to_come_is_taken_back_once(clock):
    clock.load(_entry())
    await clock.run("01-05 02:50")
    await clock.run("01-06 02:50")
    assert clock.listed()["missed_count"] == 1

    await clock.restart("01-05 02:51")
    await clock.restart("01-05 02:52")
    await clock.run("01-05 03:00:05")

    entry = clock.listed()
    assert "last_missed" not in entry and "missed_count" not in entry
    assert clock.starts() and entry["last_status"] == "fired"
    assert clock.missed() == [ONE, TAKEN_BACK]


@pytest.mark.anyio
async def test_a_correction_of_a_few_minutes_is_saved_at_once(clock):
    """Sooner than the 5 minute save: a restart must not start from the later minute."""
    clock.load(_entry())
    await clock.run("01-05 02:50")
    await clock.run("01-05 03:02")          # four minutes fast
    await clock.run("01-05 02:58")

    await clock.restart("01-05 03:04")

    assert clock.missed() == [ONE, TAKEN_BACK, ONE]


def _stamp(*when):
    return _dt.datetime(*when, tzinfo=UTC).timestamp()


def _missed(when):
    return f"scheduled switch to loadout 'image-studio' missed at {when}; it is not run late"


@pytest.mark.anyio
async def test_a_clock_behind_for_a_while_ends_with_the_miss_reported_again(clock):
    clock.load(_entry())
    await clock.run("01-05 02:59")
    await clock.restart("01-05 03:04")
    await clock.run("01-04 03:05")          # a day behind
    assert "last_missed" not in clock.listed()

    await clock.run("01-05 03:06")

    assert clock.missed() == [ONE, TAKEN_BACK, ONE]
    assert clock.listed()["last_missed"] == _at("01-05 03:00")


@pytest.mark.anyio
async def test_a_clock_never_set_takes_nothing_back(clock):
    clock.load(_entry())
    await clock.run("01-05 02:59")
    await clock.restart("01-05 03:04")

    await clock.restart(_stamp(1970, 1, 1, 0, 0, 30))
    assert clock.listed()["last_missed"] == _at("01-05 03:00")
    await clock.run("01-05 03:06")

    assert clock.missed() == [ONE]
    assert clock.listed()["last_missed"] == _at("01-05 03:00")


@pytest.mark.anyio
async def test_a_report_from_a_clock_years_ahead_hides_nothing_later(clock):
    clock.load(_entry())
    await clock.run("01-05 02:00")
    await clock.run(_stamp(2028, 3, 2, 2, 59))
    await clock.restart(_stamp(2028, 3, 2, 3, 4))       # reported on that clock
    await clock.run("01-05 02:01")                      # corrected
    assert "last_missed" not in clock.listed()

    await clock.restart(_stamp(2028, 3, 2, 2, 58))      # that day comes
    await clock.restart(_stamp(2028, 3, 2, 3, 4))

    assert clock.missed()[-2:] == [_removed("2028-03-02 03:00"), _missed("2028-03-02 03:00")]


@pytest.mark.anyio
async def test_a_week_ahead_the_report_for_next_week_goes_and_the_miss_is_told(clock):
    clock.load(_entry())
    await clock.run("03-02 02:00")
    await clock.run("03-09 03:30")
    await clock.run("03-02 02:01")

    await clock.restart("03-02 03:04")

    assert clock.missed()[1:] == [_removed("2026-03-09 03:00"), _missed("2026-03-02 03:00")]


@pytest.mark.anyio
async def test_a_week_behind_the_miss_is_told_again_once_the_clock_is_right(clock):
    clock.load(_entry())
    await clock.run("03-01 02:59:30")
    await clock.run("03-01 03:00:05")       # runs
    await clock.run("03-02 02:59")
    await clock.restart("03-02 03:04")
    await clock.run("02-23 03:05")

    await clock.run("03-02 03:06")

    one = _missed("2026-03-02 03:00")
    assert clock.missed() == [one, _removed("2026-03-02 03:00"), one]


@pytest.mark.anyio
async def test_a_report_for_a_time_that_has_passed_stays(clock):
    clock.load(_entry())
    await clock.run("01-05 02:50")
    await clock.run("01-05 04:00")

    await clock.run("01-05 03:30")

    assert clock.listed()["last_missed"] == _at("01-05 03:00")
    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_an_entry_added_after_the_clock_was_corrected_is_reported(clock):
    clock.load()
    await clock.run("01-06 02:00")          # ahead
    await clock.run("01-05 02:00")
    r = clock.client.post("/schedule", json={"profile": "image-studio", "time": "03:00"})
    assert r.status_code == 200, r.text
    await clock.run("01-05 02:01")

    await clock.restart("01-05 03:04")

    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_an_entry_first_seen_after_the_step_is_not_dated_earlier(clock):
    """As the entry added at 03:05 above, with the manager restarted in between."""
    clock.load()
    await clock.run("01-05 03:05")
    _edit(clock, _entry())
    await clock.restart("01-05 01:00")
    await clock.restart("01-05 01:30")

    await clock.restart("01-05 03:20")
    assert clock.missed() == []
    await clock.restart("01-06 03:20")

    assert clock.missed() == ["scheduled switch to loadout 'image-studio' missed at "
                              "2026-01-06 03:00; it is not run late"]


@pytest.mark.anyio
async def test_a_switch_run_while_the_clock_was_ahead_is_named_as_not_run_again(clock, caplog):
    clock.load(_entry())
    await clock.run("01-05 04:00")          # today's 03:00 is past
    await clock.run("01-06 03:00:05")       # set to tomorrow's: it runs
    ran = len(clock.starts())
    assert ran

    with caplog.at_level(logging.WARNING):
        await clock.run("01-05 04:01")      # corrected
    assert _lines("will not run") == [SKIPPED]
    assert f"Schedule sch-1: {SKIPPED}" in caplog.text

    await clock.restart("01-05 04:02")
    await clock.restart("01-06 03:00:05")
    await clock.run("01-06 03:00:35")

    assert len(clock.starts()) == ran       # as before: it is not run twice for one time
    assert _lines("will not run") == [SKIPPED]


@pytest.mark.anyio
async def test_it_is_named_once_however_often_the_clock_steps_back(clock):
    clock.load(_entry())
    await clock.run("01-05 04:00")
    await clock.run("01-06 03:00:05")
    await clock.run("01-05 04:01")
    await clock.run("01-05 04:20")
    await clock.run("01-05 04:10")
    await clock.restart("01-05 04:00")
    assert _lines("will not run") == [SKIPPED]

    await clock.run("01-07 03:00:05")       # ahead again: another time is taken
    await clock.run("01-06 04:00")

    assert _lines("will not run") == [SKIPPED, SKIPPED.replace("01-06", "01-07")]

    clock.load()                            # deleted: nothing is kept about it
    await clock.run("01-06 04:01")
    assert json.loads(clock.checked.read_text())["told"] == {}


@pytest.mark.anyio
async def test_a_weekly_entry_is_named_by_its_own_next_day(clock):
    clock.load(_entry(days=[1]))            # Tuesdays; 01-05 is a Monday
    await clock.run("01-05 02:00")
    await clock.run("01-06 03:00:05")

    await clock.run("01-05 02:00:30")

    assert _lines("will not run") == [SKIPPED]


@pytest.mark.anyio
async def test_it_is_named_when_a_miss_makes_that_time_the_next_one(clock):
    """Today's 03:00 comes first after the correction, and is missed."""
    clock.load(_entry())
    await clock.run("01-05 02:00")
    await clock.run("01-06 03:00:05")
    await clock.run("01-05 02:00:30")
    assert _lines("will not run") == []

    await clock.restart("01-05 03:04")

    assert clock.missed()[-1] == ONE
    assert _lines("will not run") == [SKIPPED]


@pytest.mark.anyio
async def test_nothing_is_named_when_an_earlier_time_runs_first(clock):
    clock.load(_entry())
    await clock.run("01-05 02:00")
    await clock.run("01-06 03:00:05")
    await clock.run("01-05 02:00:30")

    await clock.run("01-05 03:00:05")       # runs, and takes the place of the later time
    await clock.run("01-06 03:00:05")

    assert clock.listed()["last_due"] == "2026-01-06 03:00"
    assert _lines("will not run") == []


@pytest.mark.anyio
async def test_a_clock_put_back_a_few_seconds_after_a_run_names_nothing(clock):
    clock.load(_entry())
    await clock.run("01-05 02:59")
    await clock.run("01-05 03:00:05")

    await clock.run("01-05 02:59:55")

    assert _lines("set back") == []


# ── daylight saving ──────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_a_time_the_clock_skips_is_not_missed(clock, monkeypatch):
    """Europe/Berlin, 29 March 2026: 02:00 jumps to 03:00."""
    monkeypatch.setenv("LOADOUT_SCHEDULE_TZ", "Europe/Berlin")
    clock.load(_entry(time="02:30"))
    await clock.run("03-29 00:30")          # 01:30 local

    await clock.restart("03-29 02:00")      # 04:00 local

    assert clock.missed() == []


@pytest.mark.anyio
async def test_a_time_the_clock_repeats_is_missed_once(clock, monkeypatch):
    """Europe/Berlin, 25 October 2026: 02:30 is 00:30 and 01:30 UTC."""
    monkeypatch.setenv("LOADOUT_SCHEDULE_TZ", "Europe/Berlin")
    clock.load(_entry(time="02:30"))
    await clock.run("10-24 23:00")

    await clock.restart("10-25 03:00")

    assert clock.missed() == ["scheduled switch to loadout 'image-studio' missed at "
                              "2026-10-25 02:30; it is not run late"]
    assert clock.listed()["missed_count"] == 1


@pytest.mark.anyio
async def test_a_repeated_time_that_ran_the_first_time_is_not_missed(clock, monkeypatch):
    monkeypatch.setenv("LOADOUT_SCHEDULE_TZ", "Europe/Berlin")
    clock.load(_entry(time="02:30"))
    await clock.run("10-25 00:30")
    assert clock.starts()

    await clock.restart("10-25 03:00")

    assert clock.missed() == []


@pytest.mark.anyio
async def test_a_repeated_time_still_to_come_is_not_missed_yet(clock, monkeypatch):
    """Down over the first 02:30 only: the scheduler runs it at the second."""
    monkeypatch.setenv("LOADOUT_SCHEDULE_TZ", "Europe/Berlin")
    clock.load(_entry(time="02:30"))
    await clock.run("10-25 00:00")

    await clock.restart("10-25 01:00")
    await clock.run("10-25 01:30")
    await clock.run("10-25 01:32")

    assert clock.starts() and clock.missed() == []


# ── the files ────────────────────────────────────────────────────────────────

@pytest.mark.anyio
@pytest.mark.parametrize("content", [
    b"", b"[{", b"[]", b"{}", b'{"checked": "x", "entries": {}}',
    b'{"checked": NaN, "entries": {}}', b'{"checked": true, "entries": {}}',
    b'{"checked": 1, "entries": []}', b'{"checked": ' + b"9" * 5000 + b', "entries": {}}',
    b'{"checked": ' + b"9" * 400 + b', "entries": {}}', b"[" * 100_000, b"\xff\xfe\x00",
    b'{"checked": 1, "entries": {}, "since": []}',
    b'{"checked": 1, "entries": {}, "told": 7}',
], ids=["empty", "cut-off", "list", "no-keys", "text", "nan", "bool", "entries-list",
        "huge", "over-float", "deep", "binary", "since-list", "told-number"])
async def test_an_unusable_file_reports_nothing_and_is_replaced(clock, content):
    clock.load(_entry())
    clock.checked.write_bytes(content)

    await clock.run("01-05 02:00")
    assert clock.missed() == []
    assert json.loads(clock.checked.read_text())["checked"] == _at("01-05 02:00")

    await clock.restart("01-05 03:04")
    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_a_file_saved_without_first_seen_times_still_counts(clock):
    """As written by the version before."""
    clock.load(_entry())
    await clock.run("01-05 02:59")
    saved = json.loads(clock.checked.read_text())
    del saved["since"], saved["told"]
    clock.checked.write_text(json.dumps(saved))

    await clock.restart("01-05 03:04")

    assert clock.missed() == [ONE]


@pytest.mark.anyio
@pytest.mark.parametrize("value", ["x", None, float("nan")], ids=["text", "null", "nan"])
async def test_a_first_seen_time_that_is_not_a_number_drops_the_file(clock, value):
    clock.load(_entry())
    await clock.run("01-05 02:59")
    saved = json.loads(clock.checked.read_text())
    saved["since"] = {"sch-1": value}
    clock.checked.write_text(json.dumps(saved))

    await clock.restart("01-05 03:04")
    assert clock.missed() == []
    await clock.restart("01-06 03:04")

    assert clock.missed() == ["scheduled switch to loadout 'image-studio' missed at "
                              "2026-01-06 03:00; it is not run late"]


@pytest.mark.anyio
async def test_a_first_seen_time_far_ahead_does_not_silence_the_entry(clock):
    clock.load(_entry())
    await clock.run("01-05 02:00")
    saved = json.loads(clock.checked.read_text())
    saved["since"] = {"sch-1": 1e300}
    clock.checked.write_text(json.dumps(saved))
    await clock.restart("01-05 02:30")

    await clock.restart("01-05 03:04")

    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_due_entries_run_when_the_file_cannot_be_read_or_written(clock):
    clock.load(_entry())
    clock.checked.mkdir()

    await clock.run("01-05 03:00")

    assert clock.starts()
    assert clock.missed() == []


@pytest.mark.anyio
async def test_a_report_is_not_repeated_when_the_file_cannot_be_written(clock, monkeypatch):
    """The entry in the schedule file holds the report too."""
    clock.load(_entry())
    await clock.run("01-05 02:59")
    monkeypatch.setattr("api.schedule_missed._write", lambda path, look: False)

    await clock.restart("01-05 03:04")
    await clock.restart("01-05 03:05")

    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_the_file_is_not_written_on_every_pass(clock, monkeypatch):
    from api import schedule_missed
    writes, real = [], schedule_missed._write
    monkeypatch.setattr(schedule_missed, "_write",
                        lambda path, look: writes.append(look[0]) or real(path, look))
    clock.load(_entry(time="23:00"))

    for second in range(0, 3600, 30):
        await clock.run(_at("01-05 02:00") + second)

    assert writes == [_at("01-05 02:00") + minutes * 60 for minutes in range(0, 60, 5)]
    assert not clock.checked.with_suffix(".json.tmp").exists()


@pytest.mark.anyio
async def test_an_unreadable_schedule_leaves_the_saved_look(clock):
    """Nothing runs from it, so its runs are reported once it is readable again."""
    clock.load(_entry())
    await clock.run("01-05 02:59")
    good = clock.path.read_text()
    clock.path.write_text("[{")

    await clock.restart("01-05 03:04")
    assert clock.missed() == []
    clock.path.write_text(good)
    await clock.run("01-05 03:10")

    assert clock.missed() == [ONE]


@pytest.mark.anyio
async def test_only_entries_that_are_enabled_count_and_one_without_the_setting_is(clock):
    off = _entry(id="sch-0", enabled=False)
    unsaid = _entry(id="sch-2")
    del unsaid["enabled"]
    clock.load(off, _entry(id="sch-1"), unsaid)
    await clock.run("01-05 02:00")
    await clock.restart("01-05 04:00")
    assert len(clock.missed()) == 2
    assert not clock.listed("sch-0").get("missed_count")
    assert clock.listed("sch-1")["missed_count"] == clock.listed("sch-2")["missed_count"] == 1


@pytest.mark.anyio
async def test_a_state_file_of_the_wrong_shape_is_replaced(clock, schedule):
    path = schedule.path.with_name(schedule.path.stem + "-checked.json")
    path.write_text(json.dumps({"checked": _at("01-05 02:00"), "entries": []}))
    clock.load(_entry())
    await clock.restart("01-05 04:00")
    assert clock.missed() == []             # nothing is known about the time before
    await clock.restart("01-06 04:00")
    assert len(clock.missed()) == 1
