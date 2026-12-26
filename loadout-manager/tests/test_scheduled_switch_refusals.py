"""
When a scheduled switch must not run, what GET /schedule then says, and what
happens when the schedule file cannot be written (#682). The VRAM and
compatibility gates are in test_vram_gate.py, an unreadable file in
test_keep_unreadable_files.py.

The clock is fixed at Monday 03:00 and the loop is run pass by pass. Not proven
here: the real 30 s cadence, or time zone behaviour.
"""

import json
import os

import pytest

from test_keep_unreadable_files import _entry, schedule  # noqa: F401  (schedule is a fixture)


def _load(schedule, *entries):
    schedule.path.write_text(json.dumps(list(entries)))
    schedule.main.load_schedule()


def _started_once(schedule):
    """One switch: compose started something, and nothing twice."""
    ups = [tuple(c.cmd) for c in schedule.lm.docker.starts]
    return bool(ups) and len(ups) == len(set(ups))


def _listed(schedule):
    return {e["id"]: e for e in schedule.main.schedule}


@pytest.mark.anyio
@pytest.mark.parametrize("over", [{"enabled": False}, {"days": [1, 2]}, {"time": "03:01"}],
                         ids=["disabled", "another-day", "another-minute"])
async def test_an_entry_that_is_not_due_does_nothing(schedule, over):
    _load(schedule, _entry(profile="image-studio", **over))

    await schedule.run()

    assert schedule.lm.docker.writes == []
    assert "last_status" not in _listed(schedule)["sch-1"]


@pytest.mark.anyio
async def test_an_entry_for_today_runs_once_in_its_minute(schedule):
    _load(schedule, _entry(profile="image-studio", days=[0]))

    await schedule.run()            # the switch has finished when this returns
    await schedule.run()            # the same minute again

    assert _started_once(schedule)
    assert _listed(schedule)["sch-1"]["last_status"] == "fired"


@pytest.mark.anyio
async def test_a_missing_loadout_is_recorded_and_the_next_entry_still_runs(schedule):
    _load(schedule, _entry(profile="deleted-since"), _entry(id="sch-2", profile="image-studio"))

    await schedule.run()

    first, second = _listed(schedule)["sch-1"], _listed(schedule)["sch-2"]
    assert first["last_status"] == "failed"
    assert first["last_error"] == "unknown profile 'deleted-since'"
    assert second["last_status"] == "fired"


@pytest.mark.anyio
async def test_nothing_is_switched_while_a_rotation_holds_the_slot(schedule):
    _load(schedule, _entry(profile="image-studio"))
    schedule.lm.state["rotating"] = True

    await schedule.run()

    assert schedule.lm.docker.writes == []
    assert _listed(schedule)["sch-1"]["last_error"] == "refused: switch already in progress"
    assert schedule.lm.state["switching"] is False


@pytest.mark.anyio
async def test_the_loop_outlives_a_pass_that_fails(schedule, monkeypatch, caplog):
    _load(schedule, _entry(profile="image-studio"))
    main = schedule.main
    real, calls = main._schedule_now, []

    def now():
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("one bad pass")
        return real()
    monkeypatch.setattr(main, "_schedule_now", now)

    await schedule.run(times=2)

    assert "Scheduler iteration failed" in caplog.text
    assert _started_once(schedule)


@pytest.mark.anyio
@pytest.mark.xfail(strict=True, reason="#682: a due entry that cannot be started is not "
                                       "recorded as failed")
async def test_a_due_entry_lost_to_an_error_is_recorded(schedule, monkeypatch):
    _load(schedule, _entry(profile="image-studio"))

    def broken():
        raise ValueError("bad yaml")
    monkeypatch.setattr(schedule.main, "load_profiles", broken)

    await schedule.run()

    assert _listed(schedule)["sch-1"].get("last_status") == "failed"


# ── the file cannot be written ───────────────────────────────────────────────

def _cannot_replace(monkeypatch, schedule):
    real = os.replace

    def replace(src, dst):
        if dst == schedule.path:
            raise OSError(28, "No space left on device")
        return real(src, dst)
    monkeypatch.setattr(os, "replace", replace)


@pytest.mark.anyio
async def test_a_switch_still_runs_and_the_file_survives_a_failed_save(schedule, monkeypatch, caplog):
    _load(schedule, _entry(profile="image-studio"))
    before = schedule.path.read_text()
    _cannot_replace(monkeypatch, schedule)

    await schedule.run()

    assert _started_once(schedule)
    assert schedule.path.read_text() == before
    assert "Could not persist schedule" in caplog.text


@pytest.mark.xfail(strict=True, reason="#682: a schedule change that cannot be saved is "
                                       "reported as done")
@pytest.mark.parametrize("method,url,body", [
    ("post", "/schedule", {"profile": "idle", "time": "04:00"}),
    ("delete", "/schedule/sch-1", None),
], ids=["add", "delete"])
def test_a_change_that_cannot_be_saved_is_not_reported_as_done(schedule, monkeypatch,
                                                               method, url, body):
    _load(schedule, _entry())
    _cannot_replace(monkeypatch, schedule)

    r = schedule.client.request(method.upper(), url, json=body)

    assert r.status_code >= 500, r.text
