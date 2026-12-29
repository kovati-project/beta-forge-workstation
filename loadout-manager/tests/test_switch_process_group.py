"""
The switch's `docker compose` calls are stopped as a process group on timeout.

`docker compose` is a plugin process under `docker`: killing the CLI alone, as
subprocess.run does, left an `up` running after the switch had given it up. Real
/bin/sh processes stand in for the CLI and the plugin; nothing talks to Docker.
"""

import asyncio
import os
import subprocess

import pytest

from test_cancel_safe_apply import Child, child, linux, until   # noqa: F401 (fixture)

pytestmark = [pytest.mark.anyio, linux]

# long enough for the shells to be up before it runs out, also on a busy machine
TIMEOUT = 1.5


@pytest.fixture
def run_in_group(main_module):
    """The real runner. Request it before `lm`, which replaces it."""
    return main_module.switch_steps._run_in_group


@pytest.fixture
def grace(main_module, monkeypatch):
    monkeypatch.setattr(main_module.secrets_api, "STOP_GRACE", 1)


def sh(run, script, timeout=TIMEOUT, **kwargs):
    return run(["/bin/sh", "-c", script], capture_output=True, text=True,
               timeout=timeout, **kwargs)


@pytest.mark.parametrize("ignore_term", [False, True], ids=["term", "kill"])
def test_a_timed_out_command_takes_its_plugin_with_it(run_in_group, child, grace, ignore_term):
    c = child(ignore_term=ignore_term)
    with pytest.raises(subprocess.TimeoutExpired) as e:
        sh(run_in_group, c.script)
    assert c.started() and not c.alive() and not c.done.exists()
    # what the log says about it is as before
    assert e.value.cmd == ["/bin/sh", "-c", c.script] and e.value.timeout == TIMEOUT


def test_a_plugin_left_behind_by_an_exited_cli_is_stopped_too(run_in_group, child, grace):
    """The CLI is gone, the plugin still holds its pipes."""
    c = child()
    with pytest.raises(subprocess.TimeoutExpired):
        sh(run_in_group, c.script.removesuffix(" wait"))
    assert c.started() and not c.alive() and not c.done.exists()


def test_a_command_that_is_over_is_not_signalled(run_in_group, main_module, monkeypatch):
    """Its process group number may belong to something else by then. Reading the
    output can still fail after the command has been waited for."""
    signalled = []
    monkeypatch.setattr(main_module.secrets_api, "_signal_group", lambda *a: signalled.append(a))
    with pytest.raises(UnicodeDecodeError):
        sh(run_in_group, r"printf '\377'", timeout=60, encoding="utf-8")
    assert signalled == []


def test_output_cut_inside_a_character_is_still_a_timeout(run_in_group, grace):
    with pytest.raises(subprocess.TimeoutExpired):
        sh(run_in_group, r"printf '\342'; sleep 30")


def test_a_command_that_ends_in_time_is_returned_as_before(run_in_group):
    script = 'echo out; echo "$MARK" >&2; /usr/bin/python3 -c "import os; print(os.getsid(0))"; exit 3'
    done = sh(run_in_group, script, timeout=30, env={"MARK": "err"})
    assert (done.args, done.returncode, done.stderr) == (["/bin/sh", "-c", script], 3, "err\n")
    out, session = done.stdout.split()
    assert out == "out" and int(session) != os.getsid(0)


async def test_cancelling_the_caller_leaves_compose_to_finish(main_module, child):
    """As before: an `up` or `down` is not cut off half way by a cancellation."""
    c = child()
    task = asyncio.ensure_future(main_module.switch_steps._run_blocking(
        ["/bin/sh", "-c", c.script], capture_output=True, text=True, timeout=60))
    await until(c.started, "the command")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert c.alive()
    c.gate.touch()
    await until(c.done.exists, "the command to finish")


def test_a_timed_out_up_is_gone_before_the_cleanup_takes_the_stacks_down(
        run_in_group, lm, child, grace, monkeypatch):
    main, c, at_down, down_limits = lm.main, child(), [], []
    assert run_in_group is not lm.docker
    monkeypatch.setattr(main.switch_steps, "UP_TIMEOUT_S", TIMEOUT)

    def compose(cmd, **kwargs):
        if "up" in cmd:
            return run_in_group(["/bin/sh", "-c", c.script], **kwargs)
        if "down" in cmd:
            down_limits.append(kwargs.get("timeout"))
            if c.started():
                at_down.append(c.alive())
        return lm.docker(cmd, **kwargs)
    monkeypatch.setattr(main.switch_steps, "_run_in_group", compose)

    r = lm.activate("inference-pair-a")
    assert r.status_code == 200, r.text
    assert at_down and not any(at_down) and not c.done.exists()
    assert main.state["active_profile"] is None and not main.state["switching"]
    assert "docker compose up for " in main.state["last_error"]
    assert "timed out" in main.state["last_error"]
    # a `down` that hangs is given up on too (LOADOUT_DOWN_TIMEOUT)
    assert set(down_limits) == {main.switch_steps.DOWN_TIMEOUT_S}
