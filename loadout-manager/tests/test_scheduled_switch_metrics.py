"""
What /metrics says about scheduled switches: loadout_scheduled_switches_total
{result="success"|"failure"} and the time of the last failure, which the
ScheduledSwitchFailed alert (configs/prometheus/alerts.yml) reads.

The counters live as long as the process and the module is shared between tests,
so each test compares against what it read before. The clock is fixed at Monday
03:00 and the loop is run pass by pass (see test_scheduled_switch_refusals.py).
A run interrupted by a restart is counted once /metrics has served the count
without it for a while (_INTERRUPTED_COUNT_DELAY), so Prometheus sees the step.
Not proven here: a real Prometheus scrape; promtool checks the alert rule.
"""

import asyncio
import json

import pytest

from test_keep_unreadable_files import _entry, _FixedDatetime, _StopLoop, schedule  # noqa: F401
from test_prometheus_metrics import _parse


def _load(schedule, *entries):
    schedule.path.write_text(json.dumps(list(entries)))
    schedule.main.load_schedule()


async def _metrics(schedule):
    r = await asyncio.to_thread(schedule.client.get, "/metrics")
    assert r.status_code == 200, r.text
    return r.text, _parse(r.text)


def _results(m):
    return {lbl["result"]: v for lbl, v in m["loadout_scheduled_switches_total"]}


def _failure_time(m):
    series = m.get("loadout_scheduled_switch_last_failure_timestamp_seconds", [])
    assert all(labels == {} for labels, _ in series)
    return series[0][1] if series else None


def _assert_new_failure_time(before, after):
    stamp = _failure_time(after)
    assert stamp and stamp >= (_failure_time(before) or 0) and stamp > 1e9


@pytest.mark.anyio
async def test_both_results_are_exported_as_a_counter_before_any_run(schedule):
    text, m = await _metrics(schedule)

    assert "# TYPE loadout_scheduled_switches_total counter" in text
    assert set(_results(m)) == {"success", "failure"}       # no other label values
    assert all(set(lbl) == {"result"} for lbl, _ in m["loadout_scheduled_switches_total"])


@pytest.mark.anyio
async def test_a_failed_scheduled_switch_counts_as_a_failure(schedule):
    _, before = await _metrics(schedule)
    _load(schedule, _entry(profile="deleted-since"))

    await schedule.run()

    _, after = await _metrics(schedule)
    assert _results(after)["failure"] == _results(before)["failure"] + 1
    assert _results(after)["success"] == _results(before)["success"]
    _assert_new_failure_time(before, after)


@pytest.mark.anyio
async def test_a_refused_switch_counts_as_a_failure(schedule):
    _, before = await _metrics(schedule)
    _load(schedule, _entry(profile="image-studio"))
    schedule.lm.state["rotating"] = True        # holds the switch slot

    await schedule.run()

    _, after = await _metrics(schedule)
    assert _results(after)["failure"] == _results(before)["failure"] + 1
    _assert_new_failure_time(before, after)


@pytest.mark.anyio
async def test_a_switch_that_does_not_complete_counts_as_a_failure(schedule, monkeypatch):
    _, before = await _metrics(schedule)
    _load(schedule, _entry(profile="image-studio"))
    main = schedule.main

    async def broken_switch(profile):
        main.state["last_error"] = "compose up failed"
        main.state["switching"] = False
    monkeypatch.setattr(main, "do_switch", broken_switch)

    await schedule.run()

    assert main.schedule[0]["last_status"] == "failed"
    _, after = await _metrics(schedule)
    assert _results(after)["failure"] == _results(before)["failure"] + 1
    assert _results(after)["success"] == _results(before)["success"]
    _assert_new_failure_time(before, after)


@pytest.mark.anyio
async def test_a_switch_that_cannot_be_started_counts_as_a_failure(schedule, monkeypatch):
    _, before = await _metrics(schedule)
    _load(schedule, _entry(profile="image-studio"))

    def broken(profile):
        raise ValueError("cannot start")
    monkeypatch.setattr(schedule.main, "do_switch", broken)

    await schedule.run()

    assert schedule.main.schedule[0]["last_status"] == "failed"
    _, after = await _metrics(schedule)
    assert _results(after)["failure"] == _results(before)["failure"] + 1
    assert _results(after)["success"] == _results(before)["success"]
    _assert_new_failure_time(before, after)


@pytest.mark.anyio
async def test_a_successful_scheduled_switch_is_not_a_failure(schedule):
    _, before = await _metrics(schedule)
    _load(schedule, _entry(profile="image-studio"))

    await schedule.run()
    await schedule.run()            # the same minute again: not a second run

    assert schedule.main.schedule[0]["last_status"] == "fired"
    _, after = await _metrics(schedule)
    assert _results(after)["success"] == _results(before)["success"] + 1
    assert _results(after)["failure"] == _results(before)["failure"]
    assert (after.get("loadout_scheduled_switch_last_failure_timestamp_seconds")
            == before.get("loadout_scheduled_switch_last_failure_timestamp_seconds"))


@pytest.mark.anyio
async def test_an_entry_that_is_not_due_counts_nothing(schedule):
    _, before = await _metrics(schedule)
    _load(schedule, _entry(profile="image-studio", enabled=False))

    await schedule.run()

    _, after = await _metrics(schedule)
    assert _results(after) == _results(before)


# ── a switch interrupted by a restart ────────────────────────────────────────

def _restart_with_a_running_entry(schedule, monkeypatch, delay):
    """loadout-manager starts and finds a run it was doing: its /metrics has not
    been served yet."""
    main = schedule.main
    monkeypatch.setattr(main, "_INTERRUPTED_COUNT_DELAY", delay)
    monkeypatch.setattr(main, "_metrics_first_served", None)
    monkeypatch.setattr(main, "_scheduled_switch_interrupted", 0)
    _load(schedule, _entry(profile="image-studio", last_status="running"),
          _entry(id="sch-2", profile="image-studio", last_status="fired"))


@pytest.mark.anyio
# A hard kill (OOM, SIGKILL): the entry is left "running" in the file.
async def test_an_interrupted_run_is_saved_as_failed_and_counted_after_the_first_scrape(
        schedule, monkeypatch):
    before = dict(_results(_parse(schedule.main.render_metrics())))
    _restart_with_a_running_entry(schedule, monkeypatch, delay=0)

    saved = {e["id"]: e for e in json.loads(schedule.path.read_text())}
    assert saved["sch-1"]["last_status"] == "failed"
    assert saved["sch-1"]["last_error"].startswith("interrupted")
    assert saved["sch-2"]["last_status"] == "fired"

    # The first scrape still shows the count without it, so Prometheus sees 0 -> 1.
    _, first = await _metrics(schedule)
    assert _results(first) == before
    _, second = await _metrics(schedule)
    assert _results(second)["failure"] == before["failure"] + 1
    assert _results(second)["success"] == before["success"]
    assert _failure_time(second) > 1e9
    _, third = await _metrics(schedule)
    assert _results(third) == _results(second)

    # Another start reads the saved "failed": nothing is counted twice.
    schedule.main.load_schedule()
    _, fourth = await _metrics(schedule)
    assert _results(fourth) == _results(second)


@pytest.mark.anyio
async def test_an_interrupted_run_waits_until_prometheus_has_had_time_to_scrape(
        schedule, monkeypatch):
    _restart_with_a_running_entry(schedule, monkeypatch, delay=3600)

    _, first = await _metrics(schedule)
    _, second = await _metrics(schedule)

    assert _results(second) == _results(first)
    assert schedule.main._scheduled_switch_interrupted == 1


@pytest.mark.anyio
async def test_an_interrupted_run_is_counted_once_when_it_cannot_be_saved(
        schedule, monkeypatch):
    main = schedule.main

    def cannot_save(entries):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(main, "save_schedule", cannot_save)
    _, before = await _metrics(schedule)
    _restart_with_a_running_entry(schedule, monkeypatch, delay=0)

    await _metrics(schedule)
    _, after = await _metrics(schedule)

    assert main.schedule[0]["last_status"] == "failed"
    assert _results(after)["failure"] == _results(before)["failure"] + 1


@pytest.mark.anyio
async def test_a_switch_cancelled_by_a_normal_restart_is_counted_once_by_the_next_start(
        schedule, monkeypatch):
    """docker restart, a deploy or a reboot: the switch task is cancelled while the
    process ends. It must not record or count the failure then (that count would
    die with the process); the next start counts it."""
    main = schedule.main
    _load(schedule, _entry(profile="image-studio"))
    entry = main.schedule[0]
    switching = asyncio.Event()

    async def slow_switch(profile):
        try:
            switching.set()
            await asyncio.Event().wait()
        finally:
            main.state["switching"] = False
    monkeypatch.setattr(main, "do_switch", slow_switch)
    _, before = await _metrics(schedule)

    await main._run_due_entry(entry)
    await asyncio.wait_for(switching.wait(), 5)
    [task] = list(main._switch_tasks)
    task.cancel()                       # what shutdown does to a pending task
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)              # let the done-callbacks run

    assert entry["last_status"] == "running"
    assert json.loads(schedule.path.read_text())[0]["last_status"] == "running"
    _, ending = await _metrics(schedule)
    assert _results(ending) == _results(before)
    assert _failure_time(ending) == _failure_time(before)

    # The next start.
    monkeypatch.setattr(main, "_INTERRUPTED_COUNT_DELAY", 0)
    monkeypatch.setattr(main, "_metrics_first_served", None)
    monkeypatch.setattr(main, "_scheduled_switch_interrupted", 0)
    main.load_schedule()
    assert main.schedule[0]["last_status"] == "failed"
    assert main.schedule[0]["last_error"].startswith("interrupted")
    _, first = await _metrics(schedule)
    assert _results(first) == _results(before)
    _, second = await _metrics(schedule)
    assert _results(second)["failure"] == _results(before)["failure"] + 1
    assert _results(second)["success"] == _results(before)["success"]
    _assert_new_failure_time(before, second)
