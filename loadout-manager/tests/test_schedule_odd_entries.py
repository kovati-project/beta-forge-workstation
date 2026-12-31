"""
GET /schedule names, in ``problems``, an entry that cannot run as written or
whose loadout is not there. The entry itself is left as it is. Deleting a loadout
and POST /schedule take turns, so no entry is added for a loadout on its way out.

Nothing from ``api`` is imported at module level.
"""

import asyncio
import json
import threading

import pytest
from fastapi import HTTPException

from test_custom_loadouts import PAIR_B_COMFY
from test_keep_unreadable_files import schedule  # noqa: F401

NEVER_TIME = "time is not HH:MM (24h), so it never runs"
NEVER_DAY = "days names no day (0 = Monday to 6 = Sunday), so it never runs"
TWIN = "an entry above has the same id and time, so this one is not run when both are due"


def _entry(**over):
    return {"id": "sch-1", "profile": "image-studio", "time": "03:00", "days": None,
            "enabled": True, **over}


def _load(schedule, *entries):
    schedule.path.write_text(json.dumps(list(entries)))
    schedule.main.load_schedule()


def _listed(schedule):
    r = schedule.client.get("/schedule")
    assert r.status_code == 200, r.text
    return r.json()["schedule"]


def _create(lm, name="mine"):
    r = lm.client.post("/loadouts", json={"name": name, **PAIR_B_COMFY})
    assert r.status_code == 201, r.text


# -- entries that can never run -----------------------------------------------

@pytest.mark.anyio
@pytest.mark.parametrize("change, problem", [
    ({"time": "25:00"}, NEVER_TIME), ({"time": "soon"}, NEVER_TIME),
    ({"time": "03:00:00"}, NEVER_TIME),
    ({"days": ["mon"]}, NEVER_DAY), ({"days": [7]}, NEVER_DAY), ({"days": ["0"]}, NEVER_DAY),
    ({"days": [None, {}]}, NEVER_DAY),
], ids=["hour-25", "word", "seconds", "day-name", "day-7", "day-text", "day-null"])
async def test_an_entry_that_can_never_run_is_named_and_left_as_it_is(schedule, change, problem):
    entry = _entry(**change)
    _load(schedule, entry)
    content = schedule.path.read_text()

    assert _listed(schedule) == [{**entry, "problems": [problem]}]
    await schedule.run()                        # a Monday, 03:00

    assert not schedule.lm.docker.starts        # as it says
    assert schedule.path.read_text() == content


@pytest.mark.parametrize("change", [
    {}, {"time": "7:00"}, {"days": []}, {"days": [0]}, {"days": [7, 1]}, {"enabled": False},
], ids=["daily", "short-time", "empty-days", "monday", "one-good-day", "off"])
def test_an_entry_that_can_run_has_no_problems(schedule, change):
    _load(schedule, _entry(**change))

    (listed,) = _listed(schedule)

    assert listed == schedule.main.schedule[0] and "problems" not in listed


@pytest.mark.parametrize("first, second, named", [
    ({}, {}, True),
    ({"days": [0, 1]}, {"days": [1, 2]}, True),
    ({}, {"profile": "idle"}, True),
    ({"days": [0, 1]}, {"days": [2]}, False),
    ({}, {"time": "04:00"}, False),
    ({"enabled": False}, {}, False),
    ({}, {"enabled": False}, False),
    ({}, {"id": "sch-2"}, False),
], ids=["twins", "a-day-shared", "other-loadout", "no-day-shared", "other-time", "first-off",
        "second-off", "other-id"])
def test_the_second_of_two_with_one_id_and_time_is_named(schedule, first, second, named):
    _load(schedule, _entry(**first), _entry(**second))

    found = [e.get("problems") for e in _listed(schedule)]

    assert found == [None, [TWIN] if named else None]


@pytest.mark.anyio
async def test_the_scheduler_indeed_skips_that_one(schedule):
    _load(schedule, _entry(profile="idle"), _entry())

    await schedule.run()

    assert [e.get("last_status") for e in schedule.main.schedule] == ["fired", None]


# -- entries that point to no loadout ------------------------------------------

def test_an_unknown_loadout_is_named(schedule):
    _load(schedule, _entry(profile="dual-stack", time="25:00"), _entry(id="sch-2"))
    content = schedule.path.read_text()

    first, second = _listed(schedule)

    assert first["problems"] == [NEVER_TIME, "there is no loadout 'dual-stack'"]
    assert "problems" not in second
    assert schedule.path.read_text() == content


def test_a_custom_loadout_that_is_left_out_is_named_with_the_reason(schedule):
    _create(schedule)
    _load(schedule, _entry(profile="mine"))
    assert "problems" not in _listed(schedule)[0]
    path = schedule.main.custom_loadouts.CUSTOM_PATH
    path.write_text(path.read_text().replace("comfyui", "renamed-since"))

    (problem,) = _listed(schedule)[0]["problems"]

    assert problem.startswith("loadout 'mine' cannot be used: ")
    assert "renamed-since" in problem


def test_with_the_custom_file_unreadable_it_is_not_called_unknown(schedule):
    _load(schedule, _entry(profile="mine"), _entry(id="sch-2"))
    schedule.main.custom_loadouts.CUSTOM_PATH.write_text("loadouts: [")

    first, second = _listed(schedule)

    (problem,) = first["problems"]
    assert problem.startswith("loadout 'mine' cannot be used: ")
    assert "custom-profiles.yaml" in problem or "custom loadouts file" in problem
    assert "problems" not in second


def test_with_the_compose_files_unreadable_it_is_not_called_unknown(schedule, monkeypatch):
    _create(schedule)
    _load(schedule, _entry(profile="mine"))

    def unreadable(*args):
        raise OSError("no compose files")
    custom = schedule.main.custom_loadouts
    monkeypatch.setattr(custom, "compose_catalog", unreadable)
    monkeypatch.setattr(schedule.main, "_profiles_cache",
                        type(schedule.main._profiles_cache)())

    assert _listed(schedule)[0]["problems"] == [
        f"loadout 'mine' cannot be used: {custom.UNREADABLE_COMPOSE}"]


def test_the_list_is_given_when_no_loadout_can_be_read(schedule, monkeypatch):
    _load(schedule, _entry(profile="gone", time="25:00"))

    def unreadable():
        raise HTTPException(503, "profiles.yaml cannot be read")
    monkeypatch.setattr(schedule.main, "load_profiles", unreadable)

    assert _listed(schedule)[0]["problems"] == [NEVER_TIME]


def test_problems_are_not_saved_with_the_schedule(schedule):
    _load(schedule, _entry(profile="gone"))
    assert _listed(schedule)[0]["problems"]

    r = schedule.client.post("/schedule", json={"profile": "idle", "time": "04:00"})
    assert r.status_code == 200, r.text

    assert "problems" not in schedule.path.read_text()
    assert schedule.client.delete("/schedule/sch-1").status_code == 200


# -- delete and add take turns --------------------------------------------------

ADD = {"profile": "mine", "time": "04:00"}


@pytest.fixture
def real_sleep(lm):
    """main's asyncio.sleep sleeps, so that a wait in it lets the test run."""
    lm.sleep_hook = asyncio.sleep


@pytest.mark.anyio
@pytest.mark.parametrize("actor", ["user", "assistant"])
async def test_an_entry_added_during_a_delete_waits_and_is_refused(
        schedule, real_sleep, monkeypatch, actor):
    """The delete is held after it has seen that no entry names the loadout."""
    main = schedule.main
    _create(schedule)
    _load(schedule)
    inside, go_on = threading.Event(), threading.Event()
    write = main.custom_loadouts.write

    def held(*args, **kwargs):
        inside.set()
        assert go_on.wait(10)
        return write(*args, **kwargs)
    monkeypatch.setattr(main.custom_loadouts, "write", held)

    delete = asyncio.create_task(asyncio.to_thread(
        main._write_loadout, "delete", "mine", None, actor))
    add = None
    try:
        assert await asyncio.to_thread(inside.wait, 10)
        add = asyncio.create_task(main.add_schedule(dict(ADD)))
        await asyncio.sleep(0.2)        # the loop goes on while the add waits
        assert not add.done()
    finally:
        go_on.set()
    await delete

    with pytest.raises(HTTPException) as refused:
        await add
    assert refused.value.status_code == 422
    assert refused.value.detail == "Unknown profile 'mine'"
    assert main.schedule == []


def test_a_delete_that_starts_during_an_add_waits_and_is_refused(schedule, monkeypatch):
    """The add is held as it saves; the loadout exists and the list is not yet longer."""
    main = schedule.main
    _create(schedule)
    _load(schedule)
    save = main.save_schedule
    answer, waited = [], []

    def delete():
        try:
            answer.append(main.delete_loadout("mine"))
        except HTTPException as e:
            answer.append(e)
    other = threading.Thread(target=delete)

    def held(entries):
        other.start()
        other.join(1)
        waited.append(other.is_alive())     # not asserted here: the route answers 500
        save(entries)
    monkeypatch.setattr(main, "save_schedule", held)

    r = schedule.client.post("/schedule", json=ADD)
    other.join(10)

    assert waited == [True], answer         # the delete waited for the add
    assert r.status_code == 200, r.text
    assert answer[0].status_code == 409 and "schedule entries" in answer[0].detail
    assert "mine" in main.load_profiles()


def test_a_refusal_on_either_side_holds_nothing_up(schedule):
    _create(schedule)
    _load(schedule)
    assert schedule.client.post("/schedule", json={**ADD, "time": "x"}).status_code == 400
    assert schedule.client.post("/schedule", json=ADD).status_code == 200
    assert schedule.client.delete("/loadouts/mine").status_code == 409
    entry = schedule.main.schedule[0]["id"]
    assert schedule.client.delete(f"/schedule/{entry}").status_code == 200
    assert schedule.client.delete("/loadouts/mine").status_code == 200
    assert not schedule.main._schedule_loadout_lock.locked()


def test_an_unreadable_schedule_refuses_both_without_hanging(schedule):
    _create(schedule)
    schedule.path.write_text("[{")
    schedule.main.load_schedule()

    assert schedule.client.delete("/loadouts/mine").status_code == 503
    assert schedule.client.post("/schedule", json=ADD).status_code == 503
    assert schedule.client.delete("/loadouts/mine").status_code == 503
