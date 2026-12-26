"""
What /metrics says about scheduled switches: loadout_scheduled_switches_total
{result="success"|"failure"} and the time of the last failure, which the
ScheduledSwitchFailed alert (configs/prometheus/alerts.yml) reads.

The counters live as long as the process and the module is shared between tests,
so each test compares against what it read before. The clock is fixed at Monday
03:00 and the loop is run pass by pass (see test_scheduled_switch_refusals.py).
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
    [(labels, stamp)] = after["loadout_scheduled_switch_last_failure_timestamp_seconds"]
    assert labels == {} and stamp > 0


@pytest.mark.anyio
async def test_a_refused_switch_counts_as_a_failure(schedule):
    _, before = await _metrics(schedule)
    _load(schedule, _entry(profile="image-studio"))
    schedule.lm.state["rotating"] = True        # holds the switch slot

    await schedule.run()

    _, after = await _metrics(schedule)
    assert _results(after)["failure"] == _results(before)["failure"] + 1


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
