"""
When a scheduled switch must not run, what GET /schedule then says, and what
happens when the schedule file cannot be written (#682). The VRAM and
compatibility gates are in test_vram_gate.py, an unreadable file in
test_keep_unreadable_files.py.

Also what one due entry's error costs the others, and what a change of the
schedule answers when it cannot be saved.

The clock is fixed at Monday 03:00 and the loop is run pass by pass. Not proven
here: the real 30 s cadence, or time zone behaviour.
"""

import asyncio
import json
import os

import pytest

from test_keep_unreadable_files import _entry, _FixedDatetime, _StopLoop, schedule  # noqa: F401

SECRET = "hf_not-for-the-answer"
NOT_STARTED = "not started (ValueError); see the loadout-manager log"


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
    assert _listed(schedule)["sch-1"]["last_error"] == "refused: A secret rotation is in progress"
    assert schedule.lm.state["switching"] is False


BUSY = "refused: another loadout switch or a Stop is in progress"


@pytest.mark.anyio
async def test_an_entry_due_during_a_stop_says_so_and_not_incompatible(schedule):
    """The loadout that is being stopped is still the active one then."""
    lm = schedule.lm
    lm.state["active_profile"] = "inference-pair-a"
    profiles = schedule.main.load_profiles()
    assert "incompatible" in schedule.main.validate_activation(
        "image-studio", profiles, await schedule.main._read_gpu_telemetry(profiles["image-studio"]))
    schedule.main._claim_stop()
    _load(schedule, _entry(profile="image-studio"))

    await schedule.run()

    assert lm.docker.writes == []
    assert _listed(schedule)["sch-1"]["last_error"] == BUSY
    assert lm.state["switching"] is True        # still the Stop's


@pytest.mark.anyio
async def test_a_stop_that_starts_during_the_gpu_read_is_named_too(schedule, monkeypatch):
    schedule.lm.state["active_profile"] = "inference-pair-a"
    read = schedule.main._read_gpu_telemetry

    async def stop_comes_first(profile):
        telemetry = await read(profile)
        schedule.main._claim_stop()
        return telemetry

    monkeypatch.setattr(schedule.main, "_read_gpu_telemetry", stop_comes_first)
    _load(schedule, _entry(profile="image-studio"))

    await schedule.run()

    assert schedule.lm.docker.writes == []
    assert _listed(schedule)["sch-1"]["last_error"] == BUSY


@pytest.mark.anyio
async def test_activate_names_a_stop_that_starts_during_the_gpu_read(schedule, monkeypatch):
    schedule.lm.state["active_profile"] = "inference-pair-a"
    read = schedule.main._read_gpu_telemetry

    async def stop_comes_first(profile):
        telemetry = await read(profile)
        schedule.main._claim_stop()
        return telemetry

    monkeypatch.setattr(schedule.main, "_read_gpu_telemetry", stop_comes_first)

    with pytest.raises(schedule.main.HTTPException) as refused:
        await schedule.main._claim_activation("image-studio")

    assert refused.value.status_code == 409
    assert refused.value.detail["code"] == "busy"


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
async def test_a_due_entry_lost_to_an_error_is_recorded(schedule, monkeypatch):
    _load(schedule, _entry(profile="image-studio"))

    def broken():
        raise ValueError("bad yaml")
    monkeypatch.setattr(schedule.main, "load_profiles", broken)

    await schedule.run()

    assert _listed(schedule)["sch-1"].get("last_status") == "failed"


def _fail_once(monkeypatch, target, name):
    """The first call of target.name raises, later ones go through."""
    real, calls = getattr(target, name), []

    def once(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise ValueError(f"line 3: HF_TOKEN: {SECRET}")
        return real(*args, **kwargs)
    monkeypatch.setattr(target, name, once)


@pytest.mark.anyio
@pytest.mark.parametrize("step", ["load_profiles", "_gate_telemetry", "validate_activation",
                                  "_claim_switch", "do_switch"])
async def test_one_entry_that_raises_does_not_cost_the_next_its_run(schedule, monkeypatch, step):
    # do_switch raises where it is called, after the switch slot was claimed
    _load(schedule, _entry(profile="image-studio"),
          _entry(id="sch-2", profile="image-studio"))
    _fail_once(monkeypatch, schedule.main, step)

    await schedule.run(times=2)         # the same minute twice: no second try

    first, second = _listed(schedule)["sch-1"], _listed(schedule)["sch-2"]
    assert (first["last_status"], first["last_error"]) == ("failed", NOT_STARTED)
    assert second["last_status"] == "fired", second
    assert _started_once(schedule)
    assert schedule.lm.state["switching"] is False
    r = await asyncio.to_thread(schedule.client.get, "/schedule")
    assert SECRET not in r.text
    assert SECRET not in schedule.path.read_text()


@pytest.mark.anyio
async def test_the_claim_is_released_when_the_switch_cannot_be_started(schedule, monkeypatch):
    _load(schedule, _entry(profile="image-studio"))
    _fail_once(monkeypatch, schedule.main, "do_switch")

    await schedule.run()

    assert schedule.lm.state["switching"] is False
    assert schedule.lm.docker.writes == []


@pytest.mark.anyio
async def test_cancelling_stops_the_loop_and_is_not_a_failed_run(schedule, monkeypatch):
    _load(schedule, _entry(profile="image-studio"),
          _entry(id="sch-2", profile="image-studio"))
    main = schedule.main
    reading = asyncio.Event()

    async def never(profile=None):
        reading.set()
        await asyncio.Event().wait()

    async def stop(delay):
        raise _StopLoop()           # reached only if the cancel was swallowed
    monkeypatch.setattr(main, "_read_gpu_telemetry", never)
    monkeypatch.setattr(main, "datetime", _FixedDatetime)     # 03:00
    schedule.lm.sleep_hook = stop

    task = asyncio.create_task(main.scheduler_loop())
    await asyncio.wait_for(reading.wait(), 5)
    task.cancel()
    await asyncio.wait({task}, timeout=5)

    assert task.cancelled()
    assert schedule.lm.state["switching"] is False
    assert not any("last_status" in e for e in main.schedule)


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


CHANGES = [
    ("post", "/schedule", {"profile": "idle", "time": "04:00"}, "the entry was not added"),
    ("delete", "/schedule/sch-1", None, "the entry was not deleted"),
]


def _not_saved(not_done, disk_full):
    from api.errors import DISK_FULL_ADVICE
    why = f". {DISK_FULL_ADVICE}" if disk_full else "; see the loadout-manager log"
    return {"detail": {"message": f"Could not save the switch schedule, so {not_done}{why}"}}


def _fail_half_way(monkeypatch, schedule):
    def fsync(fd):                                      # written, not on disk
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(schedule.main.state_files.os, "fsync", fsync)


def _fail_open(monkeypatch, schedule):
    schedule.path.with_suffix(".json.tmp").mkdir()      # also cannot be removed


@pytest.mark.parametrize("broken", [_cannot_replace, _fail_half_way, _fail_open])
@pytest.mark.parametrize("method,url,body,not_done", CHANGES, ids=["add", "delete"])
def test_a_change_that_cannot_be_saved_is_refused_and_not_made(schedule, monkeypatch,
                                                               method, url, body, not_done,
                                                               broken):
    _load(schedule, _entry(), _entry(id="sch-2"))
    main = schedule.main
    main._last_fired.update({"sch-1": "2026-01-05 03:00"})
    before, listed = schedule.path.read_bytes(), json.dumps(main.schedule)
    with monkeypatch.context() as m:
        broken(m, schedule)

        r = schedule.client.request(method.upper(), url, json=body)

    full = broken is not _fail_open
    assert (r.status_code, r.json()) == (500, _not_saved(not_done, full)), r.text
    assert json.dumps(main.schedule) == listed
    assert main._last_fired == {"sch-1": "2026-01-05 03:00"}
    assert schedule.path.read_bytes() == before
    tmp = schedule.path.with_suffix(".json.tmp")
    assert tmp.is_dir() if broken is _fail_open else not tmp.exists()

    if broken is _fail_open:
        tmp.rmdir()
    r = schedule.client.request(method.upper(), url, json=body)     # it can be saved again

    assert r.status_code == 200, r.text
    assert json.loads(schedule.path.read_text()) == main.schedule
    assert len(main.schedule) == (3 if method == "post" else 1)


@pytest.mark.anyio
async def test_a_result_that_could_not_be_saved_outlives_a_refused_change(schedule, monkeypatch):
    _load(schedule, _entry(profile="image-studio"))
    with monkeypatch.context() as m:
        _cannot_replace(m, schedule)
        await schedule.run()
        r = await asyncio.to_thread(schedule.client.delete, "/schedule/sch-1")
    assert r.status_code == 500, r.text

    r = await asyncio.to_thread(schedule.client.post, "/schedule",
                                json={"profile": "idle", "time": "04:00"})

    assert r.status_code == 200, r.text
    saved = json.loads(schedule.path.read_text())
    assert [e.get("last_status") for e in saved] == ["fired", None]
