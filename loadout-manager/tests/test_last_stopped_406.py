"""
#406: POST /stop clears active_profile but not last_switched, so a loadout recorded
for after a reboot could not tell that the operator had pressed Stop since. The
manager records the time of a Stop, except a script's stop around the reboot
(`?keep_resume=true`).
"""

import json


def test_a_stop_is_recorded_persisted_and_reported(lm, main_module):
    lm.make_active("inference-4gpu")
    assert lm.client.get("/status").json()["last_stopped"] is None
    assert lm.client.post("/stop").status_code == 200

    stopped = lm.client.get("/status").json()["last_stopped"]
    assert stopped > 0
    assert json.loads(main_module.STATE_PATH.read_text())["last_stopped"] == stopped


def test_a_stop_around_a_reboot_is_not_the_operators_stop(lm, main_module):
    lm.make_active("inference-4gpu")
    assert lm.client.post("/stop?keep_resume=true").status_code == 200

    status = lm.client.get("/status").json()
    assert status["active_profile"] is None          # it did stop
    assert status["last_stopped"] is None


def test_a_later_stop_with_nothing_active_is_recorded_too(lm, main_module):
    lm.make_active("inference-4gpu")
    lm.client.post("/stop?keep_resume=true")
    lm.client.post("/stop")
    assert lm.client.get("/status").json()["last_stopped"] > 0
