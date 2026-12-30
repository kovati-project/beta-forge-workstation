"""
/status keeps last_error until the next switch or stop, so the UI cannot tell from
the text whether a failure is new: the same text comes back when the same thing
fails again, also between two polls. last_error_at is when it was set: None
without a failure, and unchanged when the text is only reworded.
"""

import subprocess

import pytest


def _said(lm):
    status = lm.client.get("/status").json()
    event = lm.main._state_event()
    assert (event["last_error"], event["last_error_at"]) == \
        (status["last_error"], status["last_error_at"])
    return status["last_error"], status["last_error_at"]


def _fail_up(lm):
    lm.docker.rules.append(lambda c: subprocess.CompletedProcess(c.cmd, 1, "", "boom")
                           if c.verb == "up" else None)


def test_no_failure_no_time(lm):
    assert _said(lm) == (None, None)


def test_the_same_failure_again_has_a_later_time(lm, main_module, monkeypatch):
    clock = iter(range(1000, 2000))
    monkeypatch.setattr(main_module.time, "time", lambda: float(next(clock)))
    _fail_up(lm)
    assert lm.activate("image-studio").status_code == 200
    text, at = _said(lm)
    assert text and at is not None

    assert lm.activate("image-studio").status_code == 200
    again, later = _said(lm)
    assert again == text and later > at


@pytest.mark.parametrize("how", ["exception", "teardown"])
def test_a_failed_stop_has_a_time(lm, main_module, monkeypatch, how):
    async def stop_all_services():
        if how == "exception":
            raise OSError("boom")
        return ["compose.inference.yml: exit 1"]

    monkeypatch.setattr(main_module.switch_steps, "stop_all_services", stop_all_services)
    assert lm.client.post("/stop").status_code == 200
    text, at = _said(lm)
    assert text.startswith("Stop failed: ") and at > 0


@pytest.mark.anyio
async def test_a_switch_that_cannot_finish_has_a_time(lm, main_module, monkeypatch):
    def broken(*args):
        raise OSError("boom")

    monkeypatch.setattr(main_module, "_disabled_services", broken)
    assert main_module._claim_switch()
    await main_module.do_switch("idle")
    text, at = _said(lm)
    assert text.startswith("Switch to 'idle' failed during preparation") and at > 0


@pytest.mark.parametrize("next_action", ["activate", "stop"])
def test_the_next_switch_or_stop_clears_it(lm, monkeypatch, next_action):
    main = lm.main
    main._set_last_error("Stop failed: earlier")
    stop, during = main.switch_steps.stop_all_services, []

    async def stop_all_services(*args, **kwargs):
        during.append((main.state["last_error"], main.state["last_error_at"]))
        return await stop(*args, **kwargs)

    monkeypatch.setattr(main.switch_steps, "stop_all_services", stop_all_services)
    if next_action == "activate":
        assert lm.activate("idle").status_code == 200
    else:
        assert lm.client.post("/stop").status_code == 200
    assert during and set(during) == {(None, None)}     # when it begins, not only at its end
    assert _said(lm) == (None, None)


def test_rewording_keeps_the_time(lm, main_module, monkeypatch):
    main_module._set_last_error(f"Not restarted, {main_module._ROLLBACK_PENDING}; see the log")
    at = main_module.state["last_error_at"]
    monkeypatch.setattr(main_module.switch_steps, "_env_write_pending_state", lambda: None)
    text, after = _said(lm)
    assert "resolved since" in text and after == at


def test_it_is_not_reworded_while_the_write_cannot_be_looked_for(lm, main_module, monkeypatch):
    """docker/.env's folder cannot be read: whether the write is over is not known."""
    main_module._set_last_error(f"Not restarted, {main_module._ROLLBACK_PENDING}; see the log")
    said = main_module.state["last_error"]
    monkeypatch.setattr(main_module.switch_steps, "_env_write_pending_state", lambda: None)
    monkeypatch.setattr(main_module.switch_steps, "_env_write_unchecked", lambda: True)
    assert _said(lm)[0] == said


def test_it_is_not_persisted(lm, main_module):
    main_module._set_last_error("Stop failed: earlier")
    main_module.save_state()
    assert "last_error" not in main_module.STATE_PATH.read_text()
