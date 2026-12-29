"""
A restart in the minute a scheduled switch is due must not start it again. The
minute is saved on the entry (``last_due``) with the run's first result, which
for a switch is before it starts.

The clock, the loop and the "restart" are those of test_schedule_missed.py. A
process that dies during a switch is one whose result is never recorded; no
process is killed here, and no power cut is shown.

Nothing from ``api`` is imported at module level.
"""

import asyncio
import json
import logging

import pytest

from test_keep_unreadable_files import schedule  # noqa: F401
from test_schedule_missed import _at, _edit, _entry, clock  # noqa: F401

DUE = "2026-01-05 03:00"
INTERRUPTED = (f"scheduled switch to loadout 'image-studio' due {DUE} did not finish before "
               "loadout-manager restarted, or its result could not be saved; it is not run again, so "
               "check what is running")


def _writes(clock):
    """The docker commands that changed something."""
    return len(clock.lm.docker.writes)


def _interrupted():
    from api.activity import activity_log
    return [e["detail"] for e in reversed(activity_log) if "did not finish" in e["detail"]]


def _saved(clock):
    return {e["id"]: e for e in json.loads(clock.path.read_text())}


# ── not run again ────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_a_restart_in_the_due_minute_does_not_start_it_again(clock):
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    assert clock.starts()
    before = _writes(clock)

    await clock.restart("01-05 03:00:40")

    assert _writes(clock) == before
    assert clock.missed() == [] and _interrupted() == []
    assert clock.listed()["last_status"] == "fired"
    assert clock.listed()["last_due"] == DUE


@pytest.mark.anyio
async def test_the_next_scheduled_time_still_runs(clock):
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    await clock.restart("01-05 03:00:40")
    before = _writes(clock)

    await clock.run("01-06 03:00:05")

    assert _writes(clock) > before
    assert clock.listed()["last_due"] == "2026-01-06 03:00"


@pytest.mark.anyio
async def test_the_minute_is_saved_before_the_switch_starts_and_adds_no_write(clock, monkeypatch):
    clock.load(_entry())
    on_disk, writes, real = [], [], clock.main.save_schedule

    def at_start(call):
        if call.is_start:
            entry = _saved(clock)["sch-1"]
            on_disk.append((entry.get("last_status"), entry.get("last_due")))
    clock.lm.docker.rules.append(at_start)
    monkeypatch.setattr(clock.main, "save_schedule",
                        lambda entries: writes.append(clock.now.t) or real(entries))

    for at in ("01-05 02:59:30", "01-05 03:00:05", "01-05 03:00:35", "01-05 03:01:05"):
        await clock.run(at)

    assert on_disk and set(on_disk) == {("running", DUE)}
    assert writes == [_at("01-05 03:00:05")] * 2        # "running", then "fired"


@pytest.mark.anyio
async def test_a_refused_run_is_not_tried_again_after_a_restart(clock):
    clock.load(_entry(profile="training-lora-text"))
    clock.lm.set_free(1)
    await clock.run("01-05 03:00:05")
    assert clock.listed()["last_status"] == "failed"
    clock.lm.set_free(24)                               # it would pass the gate now

    await clock.restart("01-05 03:00:40")

    assert _writes(clock) == 0
    assert clock.listed()["last_error"].startswith("refused: ")


@pytest.mark.anyio
async def test_a_run_that_ended_in_this_minute_was_not_for_it(clock):
    """Started at 02:58, ended at 03:00:02, then the time was edited to 03:00."""
    clock.load(_entry(last_due="2026-01-05 02:58", last_run=_at("01-05 03:00:02"), last_status="fired"))
    await clock.run("01-05 03:00:30")
    assert clock.starts() and clock.listed()["last_due"] == DUE


# ── stopped part way ─────────────────────────────────────────────────────────

@pytest.mark.anyio
@pytest.mark.parametrize("stopped", ["before-the-switch-began", "during-the-switch"])
async def test_an_interrupted_run_is_shown_and_not_run_again(clock, monkeypatch, caplog, stopped):
    main = clock.main
    real_switch, real_outcome = main.do_switch, main._record_switch_outcome

    async def never_began(profile):
        main.state["switching"] = False                 # as a new process has it
    if stopped == "before-the-switch-began":
        monkeypatch.setattr(main, "do_switch", never_began)
    monkeypatch.setattr(main, "_record_switch_outcome", lambda *a, **kw: None)
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    assert _saved(clock)["sch-1"]["last_status"] == "running"
    before = _writes(clock)
    monkeypatch.setattr(main, "do_switch", real_switch)
    monkeypatch.setattr(main, "_record_switch_outcome", real_outcome)

    with caplog.at_level(logging.WARNING):
        await clock.restart("01-05 03:00:40")
    await clock.restart("01-05 03:04")

    assert _writes(clock) == before
    assert _interrupted() == [INTERRUPTED]
    assert f"Schedule sch-1: {INTERRUPTED}" in caplog.text
    assert clock.missed() == []
    entry = clock.listed()
    assert entry["last_status"] == "failed" and "interrupted" in entry["last_error"]
    assert "last_missed" not in entry


@pytest.mark.anyio
async def test_a_stop_before_the_minute_was_saved_leaves_it_to_run(clock, monkeypatch):
    """Nothing was started. Another save while the gates are read (a POST
    /schedule) must not take the minute with it."""
    main = clock.main
    real = main._read_gpu_telemetry

    async def dies(profile):
        main.save_schedule(main.schedule)
        raise asyncio.CancelledError
    monkeypatch.setattr(main, "_read_gpu_telemetry", dies)
    clock.load(_entry())
    with pytest.raises(asyncio.CancelledError):
        await clock.run("01-05 03:00:05")
    assert _writes(clock) == 0
    monkeypatch.setattr(main, "_read_gpu_telemetry", real)

    await clock.restart("01-05 03:00:40")

    assert clock.starts()


# ── more than one entry, edits, manual switches ──────────────────────────────

@pytest.mark.anyio
async def test_two_entries_of_one_minute_are_both_not_run_again(clock):
    clock.load(_entry(), _entry(id="sch-2", profile="idle"))
    await clock.run("01-05 03:00:05")
    assert [_saved(clock)[i].get("last_due") for i in ("sch-1", "sch-2")] == [DUE, DUE]
    before, active = _writes(clock), clock.lm.state["active_profile"]

    await clock.restart("01-05 03:00:40")

    assert (_writes(clock), clock.lm.state["active_profile"]) == (before, active)


@pytest.mark.anyio
async def test_one_entry_of_a_minute_does_not_hold_back_another(clock):
    """The manager stopped before it got to the second one."""
    clock.load(_entry(profile="idle", last_due=DUE, last_status="fired"),
               _entry(id="sch-2"))

    await clock.run("01-05 03:00:40")

    assert clock.starts()
    assert clock.listed("sch-2")["last_status"] == "fired"
    assert "last_run" not in clock.listed()


@pytest.mark.anyio
async def test_an_entry_moved_to_the_next_minute_runs_then(clock):
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    before = _writes(clock)
    _edit(clock, {**_saved(clock)["sch-1"], "time": "03:01"})

    await clock.restart("01-05 03:00:40")
    assert _writes(clock) == before
    await clock.run("01-05 03:01:05")

    assert _writes(clock) > before


@pytest.mark.anyio
async def test_another_loadout_put_on_an_entry_that_ran_waits_for_its_next_time(clock):
    """Edited by hand within the minute: the entry has had its run."""
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    before = _writes(clock)
    _edit(clock, {**_saved(clock)["sch-1"], "profile": "idle"})

    await clock.restart("01-05 03:00:40")

    assert _writes(clock) == before


@pytest.mark.anyio
async def test_an_entry_replaced_within_the_minute_is_a_new_one(clock):
    """Delete and add, as without a restart."""
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    await clock.restart("01-05 03:00:20")
    before = _writes(clock)
    assert clock.client.delete("/schedule/sch-1").status_code == 200
    r = clock.client.post("/schedule", json={"profile": "image-studio", "time": "03:00"})
    assert r.status_code == 200, r.text

    await clock.run("01-05 03:00:40")

    assert _writes(clock) > before


@pytest.mark.anyio
async def test_a_manual_switch_in_between_stands(clock):
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    assert clock.client.post("/activate/idle").status_code == 200
    assert clock.lm.state["active_profile"] == "idle"
    before = _writes(clock)

    await clock.restart("01-05 03:00:40")

    assert (_writes(clock), clock.lm.state["active_profile"]) == (before, "idle")


@pytest.mark.anyio
async def test_a_disabled_entry_keeps_no_minute(clock):
    """Enabled by hand within its minute, it runs."""
    clock.load(_entry(enabled=False))
    await clock.run("01-05 03:00:05")
    assert _writes(clock) == 0 and "last_due" not in _saved(clock)["sch-1"]
    _edit(clock, _entry())

    await clock.restart("01-05 03:00:40")

    assert clock.starts()


# ── the clock ────────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_a_clock_set_back_does_not_start_it_again(clock):
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    before = _writes(clock)

    await clock.restart("01-05 02:50")
    await clock.run("01-05 03:00:20")
    await clock.run("01-05 03:01:30")

    assert _writes(clock) == before
    assert clock.missed() == []


@pytest.mark.anyio
async def test_a_clock_set_back_by_days_runs_on_the_earlier_day(clock):
    """A minute saved by a clock that was ahead holds back only that minute."""
    clock.load(_entry())
    await clock.run("01-05 03:00:05")
    before = _writes(clock)

    await clock.restart("01-03 03:00:05")

    assert _writes(clock) > before


@pytest.mark.anyio
async def test_a_time_the_clock_repeats_runs_once_across_a_restart(clock, monkeypatch):
    """Europe/Berlin, 25 October 2026: 02:30 is 00:30 and 01:30 UTC. The switch
    ends in a later minute, so last_run alone would not tell."""
    monkeypatch.setenv("LOADOUT_SCHEDULE_TZ", "Europe/Berlin")

    def slow(call):
        if call.is_start and clock.now.t < _at("10-25 00:33"):
            clock.now.t = _at("10-25 00:33")
    clock.lm.docker.rules.append(slow)
    clock.load(_entry(time="02:30"))
    await clock.run("10-25 00:30")
    assert clock.listed()["last_run"] == _at("10-25 00:33")
    before = _writes(clock)

    await clock.restart("10-25 01:00")
    await clock.run("10-25 01:30")
    await clock.run("10-25 01:32")

    assert _writes(clock) == before
    assert clock.missed() == []


# ── the record ───────────────────────────────────────────────────────────────

@pytest.mark.anyio
@pytest.mark.parametrize("extra", [
    {},
    {"last_run": _at("01-04 03:00:05"), "last_status": "fired"},
    {"last_run": "yesterday"},
], ids=["never-ran", "ran-yesterday", "unusable-last-run"])
async def test_an_entry_saved_without_last_due_runs(clock, extra):
    clock.load(_entry(**extra))

    await clock.run("01-05 03:00:05")

    assert clock.starts()


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["fired", "failed", "running"])
async def test_a_run_saved_without_last_due_is_not_repeated_after_the_update(clock, status):
    clock.load(_entry(last_run=_at("01-05 03:00:05"), last_status=status))

    await clock.restart("01-05 03:00:40")

    assert _writes(clock) == 0
    assert clock.missed() == []
    assert _interrupted() == ([INTERRUPTED.replace(f" due {DUE}", "")]
                              if status == "running" else [])


def _full(entries):
    raise OSError(28, "No space left on device")


@pytest.mark.anyio
async def test_a_run_starts_when_it_cannot_be_saved_and_once(clock, monkeypatch):
    clock.load(_entry())
    monkeypatch.setattr(clock.main, "save_schedule", _full)

    await clock.run("01-05 03:00:05")
    started = _writes(clock)
    await clock.run("01-05 03:00:35")

    assert clock.starts() and _writes(clock) == started
    assert clock.listed()["last_status"] == "fired"


@pytest.mark.anyio
async def test_a_later_save_of_the_result_keeps_the_minute(clock, monkeypatch):
    """The disk was full only for the first of the two writes."""
    clock.load(_entry())
    real, failures = clock.main.save_schedule, [_full]
    monkeypatch.setattr(clock.main, "save_schedule",
                        lambda entries: (failures.pop() if failures else real)(entries))
    await clock.run("01-05 03:00:05")
    before = _writes(clock)

    await clock.restart("01-05 03:00:40")

    assert _writes(clock) == before
