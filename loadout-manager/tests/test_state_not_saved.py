"""A state file that cannot be saved is reported by /status, with fixed text, and
saved again by the scheduler loop until it works."""

import errno
import json
import logging
import os

import pytest


class _StopLoop(BaseException):
    pass


def _fails(monkeypatch, code):
    def fsync(fd):      # where delayed allocation reports it
        raise OSError(code, os.strerror(code), "/data/loadout-manager/secret-name")
    monkeypatch.setattr(os, "fsync", fsync)


def _status(lm):
    r = lm.client.get("/status")
    assert r.status_code == 200
    return r.json()


async def _one_pass(lm):
    async def sleep(delay):
        raise _StopLoop()
    lm.sleep_hook = sleep
    with pytest.raises(_StopLoop):
        await lm.main.scheduler_loop()


def test_nothing_is_reported_while_saving_works(lm):
    lm.main.save_state()
    assert _status(lm)["state_not_saved"] is None


@pytest.mark.parametrize("code, said", [
    (errno.ENOSPC, "The disk is full; free some space on the host"),
    (errno.EDQUOT, "The disk is full; free some space on the host"),
    (errno.EIO, "The state file could not be written; see the loadout-manager log on the host"),
])
def test_a_failed_save_is_reported_without_the_error_or_a_path(lm, monkeypatch, code, said):
    _fails(monkeypatch, code)
    lm.main.save_state()
    assert _status(lm)["state_not_saved"] == said
    text = lm.client.get("/status").text
    assert "secret-name" not in text and str(lm.main.STATE_PATH.parent) not in text


def test_the_next_save_that_works_clears_it(lm, monkeypatch):
    with monkeypatch.context() as m:
        _fails(m, errno.ENOSPC)
        lm.main.save_state()
    lm.main.save_state()
    assert _status(lm)["state_not_saved"] is None


def test_a_switch_that_cannot_be_saved_is_reported(lm, monkeypatch):
    _fails(monkeypatch, errno.ENOSPC)
    assert lm.client.post("/activate/idle").status_code == 200
    body = _status(lm)
    assert body["active_profile"] == "idle" and body["last_error"] is None
    assert "disk is full" in body["state_not_saved"]


def test_status_does_not_write(lm, monkeypatch):
    saves = []
    with monkeypatch.context() as m:
        _fails(m, errno.ENOSPC)
        lm.main.save_state()
    monkeypatch.setattr(lm.main.state_files, "replace_durably", lambda *a, **k: saves.append(a))
    _status(lm)
    _status(lm)
    assert saves == []


@pytest.mark.anyio
async def test_the_scheduler_loop_saves_again_until_it_works(lm, monkeypatch, caplog):
    lm.main.state["active_profile"] = "idle"
    with caplog.at_level(logging.WARNING, logger="main"):
        with monkeypatch.context() as m:
            _fails(m, errno.ENOSPC)
            lm.main.save_state()
            await _one_pass(lm)
            assert _status(lm)["state_not_saved"]
        await _one_pass(lm)
    assert _status(lm)["state_not_saved"] is None
    assert json.loads(lm.main.STATE_PATH.read_text())["active_profile"] == "idle"
    # not a line every 30 s
    assert len([r for r in caplog.records if "Could not persist state" in r.getMessage()]) == 1


@pytest.mark.anyio
async def test_the_scheduler_loop_does_not_save_without_a_failure(lm, monkeypatch):
    saves = []
    monkeypatch.setattr(lm.main, "save_state", lambda: saves.append(1))
    await _one_pass(lm)
    assert saves == []
