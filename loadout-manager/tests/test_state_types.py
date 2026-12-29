"""Values of the wrong type in state.json and in the schedule file (a hand edit, a
damaged file): /health and /status keep answering, and a switch whose ``enabled`` is
not true or false does not run."""

import json
import logging

import pytest

GOOD = {"active_profile": "inference-4gpu", "last_switched": 1.5, "last_stopped": None,
        "running_services": ["vllm"], "skipped_services": [{"service": "whisper", "reason": "r"}]}
NOT_READ = "The state file could not be read; see the loadout-manager log on the host"


def _load(lm, text):
    lm.main.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    lm.main.STATE_PATH.write_text(text)
    lm.main.load_state()


def _status(lm):
    assert lm.client.get("/health").status_code == 200
    r = lm.client.get("/status")
    assert r.status_code == 200
    return r.json()


def test_a_good_file_is_read_whole(lm):
    _load(lm, json.dumps(GOOD))
    assert {k: lm.main.state[k] for k in GOOD} == GOOD
    assert _status(lm)["state_not_read"] is None


@pytest.mark.parametrize("key, bad", [
    ("active_profile", '["a"]'), ("active_profile", "7"), ("active_profile", r'"\ud800"'),
    ("last_switched", "NaN"), ("last_switched", "Infinity"), ("last_switched", '"now"'),
    ("last_switched", "true"), ("last_switched", "1" + "0" * 400),
    ("last_stopped", "NaN"), ("last_stopped", "[]"),
    ("running_services", "null"), ("running_services", '"vllm"'), ("running_services", "[1]"),
    ("skipped_services", "5"), ("skipped_services", '[{"service": 1}]'),
    ("skipped_services", '[{"service": "whisper", "reason": NaN}]'),
    ("skipped_services", '[{}]'),
    ("skipped_services", r'[{"service": "whisper", "\ud800": "x"}]'),
])
def test_a_wrong_value_is_left_out_and_the_rest_is_kept(lm, caplog, key, bad):
    before = lm.main.state[key]
    text = json.dumps({**GOOD, key: "@"}).replace('"@"', bad)
    with caplog.at_level(logging.WARNING):
        _load(lm, text)
    assert {k: lm.main.state[k] for k in GOOD} == {**GOOD, key: before}
    assert _status(lm)["state_not_read"] == NOT_READ
    assert key in caplog.text


def test_an_unreadable_file_is_said_until_a_loadout_is_saved(lm):
    _load(lm, "{ half a fi")
    body = _status(lm)
    assert (body["active_profile"], body["state_not_read"]) == (None, NOT_READ)
    assert str(lm.main.STATE_PATH) not in json.dumps(body)
    assert lm.client.post("/activate/idle").status_code == 200
    assert _status(lm)["state_not_read"] is None
    # the file that was not read is kept
    assert "{ half a fi" in [p.read_text() for p in lm.main.STATE_PATH.parent.iterdir()
                             if p.is_file() and p != lm.main.STATE_PATH]


def test_reading_it_again_does_not_fill_the_log(lm, caplog):
    _load(lm, json.dumps({**GOOD, "last_switched": "now"}))
    lm.main._state_save_tried = False
    with caplog.at_level(logging.INFO):
        for _ in range(5):
            lm.main._retry_state_read()
    assert caplog.text.count("Restored state") == 0


def test_no_file_yet_is_not_reported(lm):
    lm.main.STATE_PATH.unlink(missing_ok=True)
    lm.main.load_state()
    assert _status(lm)["state_not_read"] is None


# ── the schedule file ────────────────────────────────────────────────────────

ENTRY = {"id": "sch-1", "profile": "idle", "time": "07:00", "days": None, "enabled": True}


def _schedule(lm, text):
    lm.main.SCHEDULE_PATH.parent.mkdir(parents=True, exist_ok=True)
    lm.main.SCHEDULE_PATH.write_text(text)
    lm.main.load_schedule()
    return lm.client.get("/schedule")


@pytest.fixture
def due(lm):
    """Is the only entry due at its own time?"""
    from datetime import datetime
    return lambda: lm.main._entry_due(lm.main.schedule[0], datetime(2026, 1, 5, 7, 0))


@pytest.mark.parametrize("bad", ['"false"', '"true"', "1", "0", "null", "[]"])
def test_a_switch_with_an_unclear_enabled_does_not_run(lm, due, caplog, bad):
    with caplog.at_level(logging.WARNING):
        r = _schedule(lm, json.dumps([{**ENTRY, "enabled": "@"}]).replace('"@"', bad))
    assert r.status_code == 200 and r.json()["schedule"][0]["enabled"] is False
    assert not due()
    assert "sch-1" in caplog.text and "not true or false" in caplog.text


@pytest.mark.parametrize("entry, runs", [
    (ENTRY, True),
    ({**ENTRY, "enabled": False}, False),
    ({k: v for k, v in ENTRY.items() if k != "enabled"}, True),     # as before
])
def test_a_clear_enabled_is_followed(lm, due, entry, runs):
    assert _schedule(lm, json.dumps([entry])).status_code == 200
    assert due() is runs


@pytest.mark.parametrize("field", ["last_run", "last_missed"])
@pytest.mark.parametrize("bad", ["NaN", "-Infinity", '"x"'])
def test_a_wrong_time_of_the_last_run_is_dropped(lm, due, field, bad):
    r = _schedule(lm, json.dumps([{**ENTRY, field: "@"}]).replace('"@"', bad))
    assert r.status_code == 200 and field not in r.json()["schedule"][0]
    assert due()


@pytest.mark.parametrize("bad", [r'"last_error": "\ud800"', r'"profile": "\ud800"', '"days": [NaN]'])
def test_an_entry_that_cannot_be_sent_makes_the_file_unreadable(lm, bad):
    r = _schedule(lm, f"[{json.dumps(ENTRY)[:-1]}, {bad}}}]")
    assert r.status_code == 503 and lm.main.schedule == []
