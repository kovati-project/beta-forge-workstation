"""
A switch, /status and /metrics when something they read is broken (#682): the
image pre-pull that never returns, and profiles that cannot be read or that
assign GPUs wrongly while a loadout is active. Failed starts and teardowns are in
test_switch_rollback.py and test_switch_teardown.py.

docker compose is a recorder. Not proven here: how a real pull times out.
"""

import subprocess

import pytest


def test_a_pre_pull_that_times_out_does_not_stop_the_switch(lm, caplog):
    lm.docker.raise_on("pull", subprocess.TimeoutExpired("docker compose pull", 1))

    assert lm.activate("image-studio").status_code == 200

    assert lm.docker.pulls and lm.docker.starts
    assert lm.state["active_profile"] == "image-studio" and lm.state["last_error"] is None
    assert "Pre-pull" in caplog.text


def _unreadable():
    raise ValueError("bad yaml")


def _bad_indices(lm):
    profiles = dict(lm.profiles)
    profiles["image-studio"] = {**profiles["image-studio"], "gpu_assignment": {"comfyui": ["one"]}}
    return lambda: profiles


@pytest.mark.parametrize("broken,logged", [
    ("unreadable", "Could not load profiles for GPU annotation"),
    ("bad-indices", "Malformed GPU assignment in profile image-studio"),
])
def test_status_still_answers_and_claims_nothing(lm, monkeypatch, caplog, broken, logged):
    lm.make_active("image-studio")
    monkeypatch.setattr(lm.main, "load_profiles",
                        _unreadable if broken == "unreadable" else _bad_indices(lm))

    r = lm.client.get("/status")

    assert r.status_code == 200, r.text
    gpus = r.json()["gpus"]
    assert len(gpus) == 4
    assert {(g["claimed_by_profile"], g["active_service"]) for g in gpus} == {(None, None)}
    assert logged in caplog.text


def test_metrics_still_answer_and_expect_no_service_of_unreadable_loadouts(lm, monkeypatch):
    lm.make_active("image-studio")
    monkeypatch.setattr(lm.main, "load_profiles", _unreadable)

    r = lm.client.get("/metrics")

    assert r.status_code == 200, r.text
    assert 'loadout_active_profile_info{profile="image-studio"} 1' in r.text
    assert "\nloadout_service_expected{" not in r.text
