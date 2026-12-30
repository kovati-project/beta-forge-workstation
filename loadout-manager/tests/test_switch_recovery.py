"""
A switch or Stop that a restart of loadout-manager cut off (api/switch_recovery.py,
switch failure run S3 to S5).

A stand-in Docker keeps the containers: `up` and `down` change them, `docker ps`
and the SDK list read them. "Killing the manager" keeps the state file and the
containers of that instant; "restart" puts them back under a fresh state and runs
what a start runs. The clock of the two looks is the test's.

Not proven here: a real daemon, what restart policies bring back after a reboot,
or a real power cut.
"""

import asyncio
import copy
import errno
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from docker_fakes import listed

REPO = Path(__file__).resolve().parents[2]
A = "inference-4gpu"                    # vllm-4gpu, vllm-embed, whisper
LARGE = "inference-4gpu-large"          # vllm-4gpu, whisper
B = "training-unsloth"                  # unsloth
STUDIO = "image-studio"                 # comfyui, rembg (studio), vllm-pair-b (inference)
PAIR = "inference-pair-a"               # vllm-pair-a, vllm-embed
SHAPES = {"from": None, "to": None, "holds": None, "started": 5.0}


def _defined(compose_file):
    doc = yaml.safe_load((REPO / "docker" / compose_file).read_text(encoding="utf-8"))
    return set(doc["services"])


@pytest.fixture
def box(lm, monkeypatch):
    """The stand-in Docker, the clock of the looks, and a manager to kill."""
    from api import activity, runtime, switch_recovery

    main = lm.main
    fresh = copy.deepcopy(main.state)
    b = SimpleNamespace(lm=lm, main=main, mod=switch_recovery, containers={}, down=False,
                        now=1000.0, kills={}, snapshot=None, fails=set(), seen=0)

    def snapshot():
        text = main.STATE_PATH.read_text() if main.STATE_PATH.exists() else None
        b.snapshot = (text, dict(b.containers))

    def docker(call):
        if call.cmd[:2] == ["docker", "ps"]:
            out = "\n".join(n for n, s in b.containers.items() if s == "running")
            return subprocess.CompletedProcess(call.cmd, 0, out, "")
        if call.cmd[:2] != ["docker", "compose"]:
            return None
        verb = call.verb
        nth = sum(1 for c in lm.docker.calls[b.seen:call.seq + 1] if c.verb == verb)
        when = b.kills.get((verb, nth))
        if when == "before":
            snapshot()
        failed = (verb, nth) in b.fails
        if verb == "down" and not failed:
            for name in _defined(call.compose_files[0]):
                b.containers.pop(name, None)
        if verb == "up":
            names = call.cmd[call.cmd.index("-d") + 1:]
            for name in names[:1] if failed else names:     # a failed `up` got half way
                b.containers[name] = "running"
        if when == "after":
            snapshot()
        return subprocess.CompletedProcess(call.cmd, 1 if failed else 0, "",
                                           "boom" if failed else "")

    def client(**_options):
        if b.down:
            raise runtime.DockerUnavailable("unix:///var/run/docker.sock: no answer")
        found = [SimpleNamespace(id=n, name=n, status=s) for n, s in b.containers.items()]
        # no other method: anything that would change a container fails here
        return SimpleNamespace(close=lambda: None, containers=SimpleNamespace(
            list=lambda **kw: listed(found, **kw)))

    lm.docker.rules.append(docker)
    monkeypatch.setattr(runtime, "_client", client)
    monkeypatch.setattr(switch_recovery, "_now", lambda: b.now)
    activity.activity_log.clear()

    def runs(*names, status="running"):
        b.containers.update(dict.fromkeys(names, status))

    def active(name):
        """`name` recorded, saved, and all of it running."""
        lm.make_active(name)
        main.save_state()
        runs(*lm.profiles[name]["services"])

    def saved():
        return json.loads(main.STATE_PATH.read_text())

    async def switch(name):
        b.seen = len(lm.docker.calls)
        assert main._claim_switch()
        await main.do_switch(name)

    async def stop(keep_resume=False):
        b.seen = len(lm.docker.calls)
        main._claim_stop(keep_resume)
        await main.do_stop()

    def forget():
        """The process is gone: only the state file is left."""
        main.state.clear()
        main.state.update(copy.deepcopy(fresh))
        main._state_unread = main._state_save_tried = False
        switch_recovery._record_due = False
        switch_recovery._stop_looking()
        activity.activity_log.clear()

    async def start():
        """What a start of the manager runs; it must change no container."""
        forget()
        main.load_state()
        before, containers = len(lm.docker.calls), dict(b.containers)
        await switch_recovery.at_start()
        main.reconcile_state()
        changing = [c for c in lm.docker.calls[before:] if c.cmd[:2] != ["docker", "ps"]]
        assert changing == [] and b.containers == containers

    async def look(after=30):
        b.now += after
        before = len(lm.docker.calls)
        await switch_recovery.check()
        assert [c for c in lm.docker.calls[before:] if c.cmd[:2] != ["docker", "ps"]] == []

    async def decide():
        """Looks, 30 s apart, until nothing is left to decide."""
        for _ in range(10):
            mod = switch_recovery
            if not (mod.checking() or main.state["switch_in_progress"]):
                return
            await look()
        raise AssertionError("never decided")

    async def restart_from_snapshot():
        text, containers = b.snapshot
        main.STATE_PATH.write_text(text)
        b.containers = dict(containers)
        b.kills.clear()
        await start()

    def lines():
        return [e["detail"] for e in reversed(activity.activity_log)
                if "interrupted" in e["detail"]]

    def record():
        return main.state["active_profile"], main.state["running_services"]

    b.runs, b.active, b.saved, b.switch, b.stop = runs, active, saved, switch, stop
    b.start, b.look, b.decide, b.lines, b.record = start, look, decide, lines, record
    b.restart, b.forget, b.take = restart_from_snapshot, forget, snapshot
    return b


async def _killed(box, before, to, at, fails=()):
    """From `before`, a switch to `to` (None: a Stop) killed at `at`, then a start."""
    if before:
        box.active(before)
    box.kills[at[:2]] = at[2]
    box.fails = set(fails)
    await (box.switch(to) if to else box.stop())
    assert box.snapshot, "the kill point was never reached"
    await box.restart()
    await box.decide()


def _interrupted(box):
    record = box.main.state["switch_interrupted"]
    return record and (record["from"], record["to"], record["loadout"], record["not_running"])


@pytest.mark.anyio
@pytest.mark.parametrize("before,to,at,restore", [
    (A, B, ("down", 2, "before"), A),       # in the teardown: still on record
    (A, None, ("down", 2, "before"), A),    # a Stop's too
    (A, B, ("up", 1, "before"), None),      # later the record was already empty
    (B, STUDIO, ("up", 2, "before"), None),
], ids=["teardown", "stop", "start", "partly-started"])
async def test_what_a_boot_may_restore(box, before, to, at, restore):
    await _killed(box, before, to, at)

    assert box.saved()["switch_interrupted"]["boot_restore"] == restore
    await box.start()       # and the next start keeps it
    assert box.main.get_status()["switch_interrupted"]["boot_restore"] == restore


@pytest.mark.anyio
async def test_a_later_switch_that_fails_ends_what_a_boot_restores(box):
    await _killed(box, A, B, ("down", 2, "before"))
    box.fails = {("up", 1)}

    await box.switch(PAIR)

    left = box.saved()["switch_interrupted"]
    assert left["boot_restore"] is None and left["boot_services"] == []
    await box.start()       # still a usable record: the alert stays
    assert _interrupted(box) == (A, B, None, [])


@pytest.mark.anyio
async def test_a_stop_around_a_reboot_keeps_what_a_boot_restores(box):
    await _killed(box, A, B, ("down", 2, "before"))

    await box.stop(keep_resume=True)

    assert box.saved()["switch_interrupted"]["boot_restore"] == A


@pytest.mark.anyio
async def test_a_boot_restores_only_when_no_gpu_service_of_the_switch_runs(box):
    await _killed(box, A, B, ("down", 2, "before"))

    record = box.saved()["switch_interrupted"]
    assert record["boot_unless_running"] == ["unsloth", "vllm-4gpu", "vllm-embed"]
    assert record["boot_services"] == ["vllm-4gpu", "vllm-embed", "whisper"]


@pytest.mark.anyio
@pytest.mark.parametrize("listed,kept", [
    (["vllm-4gpu", "vllm-embed", "whisper"], True),     # it ran before: lost
    (["vllm-4gpu", "vllm-embed"], False),               # left out before: not lost
], ids=["whisper-was-on-record", "whisper-was-not"])
async def test_an_optional_service_that_was_on_record_counts_as_lost(box, listed, kept):
    box.active(A)
    box.main.state["running_services"] = listed
    box.containers.pop("whisper")
    box.mod.begin(B)

    await box.start()
    await box.decide()

    record = box.saved()["switch_interrupted"]
    assert bool(record) is kept
    assert not kept or record["boot_services"] == listed
    assert box.record() == (A, ["vllm-4gpu", "vllm-embed"])


# ── killed at each step ──────────────────────────────────────────────────────

@pytest.mark.anyio
@pytest.mark.parametrize("at", [("pull", 1, "before"), ("down", 1, "before")])
async def test_killed_before_anything_is_down_changes_nothing(box, at):
    await _killed(box, A, B, at)

    assert box.record() == (A, ["vllm-4gpu", "vllm-embed", "whisper"])
    assert box.lines() == [] and box.main.state["last_error"] is None
    assert _interrupted(box) is None
    assert box.saved()["switch_in_progress"] is None


@pytest.mark.anyio
@pytest.mark.parametrize("at", [("down", 2, "before"), ("down", 3, "after"), ("up", 1, "before")])
async def test_killed_with_the_old_one_down_records_that_nothing_runs(box, at):
    await _killed(box, A, B, at)

    assert box.record() == (None, [])
    said = (f"The switch from '{A}' to '{B}' was interrupted by a restart. No loadout is "
            f"running now; activate the one you want.")
    assert box.main.state["last_error"] == said
    assert box.lines() == [said]
    assert _interrupted(box) == (A, B, None, [])
    saved = box.saved()
    assert saved["active_profile"] is None and saved["switch_in_progress"] is None
    assert saved["switch_interrupted"]["from"] == A
    # newer than a resume marker of a driver update
    assert saved["last_switched"] == saved["switch_interrupted"]["started"] > 1000.0


@pytest.mark.anyio
async def test_killed_right_after_the_teardown_the_mark_holds_the_new_one(box):
    box.active(A)

    async def at_the_pause(_delay):
        box.take()
    box.lm.sleep_hook = at_the_pause
    await box.switch(B)

    mark = json.loads(box.snapshot[0])["switch_in_progress"]
    assert (mark["from"], mark["to"], mark["holds"]) == (A, B, B)
    await box.restart()
    await box.decide()
    assert box.record() == (None, []) and _interrupted(box) == (A, B, None, [])


@pytest.mark.anyio
async def test_killed_with_the_new_one_up_but_not_recorded(box):
    await _killed(box, A, B, ("up", 1, "after"))

    assert box.record() == (B, ["unsloth"])
    # it got there: nothing to stop or to do again
    assert box.main.state["last_error"] is None and box.lines() == []
    assert _interrupted(box) is None


@pytest.mark.anyio
async def test_a_second_switch_cut_off_when_it_was_up_ends_the_first_interruption(box):
    await _killed(box, A, B, ("down", 2, "before"))
    assert _interrupted(box)
    box.kills = {("up", 1): "after"}

    await box.switch(B)
    await box.restart()
    await box.decide()

    assert box.record() == (B, ["unsloth"]) and _interrupted(box) is None


@pytest.mark.anyio
async def test_killed_between_the_two_stacks_of_a_loadout_it_is_partly_running(box):
    await _killed(box, B, STUDIO, ("up", 2, "before"))

    assert box.record() == (STUDIO, ["comfyui", "rembg"])
    assert _interrupted(box) == (B, STUDIO, STUDIO, ["vllm-pair-b"])
    # the alert for a profile service that is down has something to watch again
    assert "vllm-pair-b" in box.main.expected_services()


@pytest.mark.anyio
async def test_a_loadout_without_its_embedder_is_not_taken_for_its_subset(box):
    """S4: inference-4gpu with only vllm-4gpu up used to read as inference-4gpu-large."""
    box.active(B)
    box.kills[("up", 1)] = "after"
    await box.switch(A)
    text, containers = box.snapshot
    box.snapshot = (text, {"vllm-4gpu": "running"})
    await box.restart()
    await box.decide()

    assert box.record() == (A, ["vllm-4gpu"])
    assert _interrupted(box) == (B, A, A, ["vllm-embed", "whisper"])


@pytest.mark.anyio
@pytest.mark.parametrize("at,expected,message", [
    (("down", 1, "before"), A, False),
    (("up", 1, "before"), None, True),
    (("up", 1, "after"), LARGE, False),
])
async def test_a_switch_to_a_subset_of_the_old_loadout(box, at, expected, message):
    await _killed(box, A, LARGE, at)

    assert box.record()[0] == expected
    assert bool(box.lines()) is message


@pytest.mark.anyio
async def test_killed_while_a_failed_start_is_cleaned_up(box):
    await _killed(box, A, STUDIO, ("down", 4, "before"), fails={("up", 2)})

    mark = json.loads(box.snapshot[0])["switch_in_progress"]
    assert mark["holds"] == STUDIO
    assert box.record() == (STUDIO, ["comfyui", "rembg", "vllm-pair-b"])


@pytest.mark.anyio
@pytest.mark.parametrize("when,expected,kept", [
    ("before", None, (A, B, None, [])),
    ("after", A, None),             # A runs again, all of it: nothing was lost
])
async def test_killed_while_the_old_one_is_rolled_back(box, when, expected, kept):
    await _killed(box, A, B, ("up", 2, when), fails={("up", 1)})

    mark = json.loads(box.snapshot[0])["switch_in_progress"]
    assert mark["holds"] == A
    assert box.record()[0] == expected
    assert _interrupted(box) == kept


@pytest.mark.anyio
@pytest.mark.parametrize("at,expected,said", [
    (("down", 1, "before"), A, None),
    (("down", 2, "before"), None,
     f"The Stop of '{A}' was interrupted by a restart. No loadout is running now; activate "
     f"the one you want."),
])
async def test_a_stop_killed(box, at, expected, said):
    await _killed(box, A, None, at)

    assert box.record()[0] == expected
    assert box.main.state["last_error"] == said
    # a Stop is not a newer choice than a resume marker: last_stopped says that it was one
    assert box.saved()["last_switched"] == 1000.0


@pytest.mark.anyio
async def test_a_stop_of_nothing_killed_says_nothing(box):
    await _killed(box, None, None, ("down", 2, "before"))

    assert box.lines() == [] and _interrupted(box) is None


@pytest.mark.anyio
async def test_a_task_cancelled_at_shutdown_leaves_the_mark(box):
    box.active(A)
    parked = asyncio.Event()

    async def park(_delay):
        parked.set()
        await asyncio.Future()
    box.lm.sleep_hook = park
    task = asyncio.create_task(box.switch(B))
    await parked.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    mark = box.saved()["switch_in_progress"]
    assert (mark["from"], mark["to"], mark["holds"]) == (A, B, B)


@pytest.mark.anyio
async def test_a_stop_cancelled_at_shutdown_leaves_the_mark(box, monkeypatch):
    from api import switch_steps
    box.active(A)

    async def cancelled():
        raise asyncio.CancelledError
    monkeypatch.setattr(switch_steps, "stop_all_services", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await box.stop()

    mark = box.saved()["switch_in_progress"]
    assert (mark["from"], mark["to"], mark["holds"]) == (A, None, A)


# ── the save that records a result drops the mark ────────────────────────────

@pytest.mark.anyio
@pytest.mark.parametrize("to,fails", [
    (B, ()),                            # worked
    (B, {("down", 2)}),                 # the teardown partly failed
    (B, {("up", 1)}),                   # rolled back
    (B, {("up", 1), ("up", 2)}),        # the rollback failed too
    (B, {("up", 1), ("down", 4)}),      # so did the cleanup
    (None, ()),                         # a Stop
    (None, {("down", 1)}),              # a failed Stop
], ids=["switched", "teardown", "rollback", "no-rollback", "no-cleanup", "stop", "stop-failed"])
async def test_every_result_is_saved_without_the_mark(box, to, fails):
    box.active(A)
    box.fails = set(fails)

    await (box.switch(to) if to else box.stop())

    saved = box.saved()
    assert saved["switch_in_progress"] is None
    assert saved["active_profile"] == box.main.state["active_profile"]


@pytest.mark.anyio
async def test_an_unexpected_error_leaves_no_mark(box, monkeypatch):
    async def broken():
        raise RuntimeError("boom")
    box.active(A)
    monkeypatch.setattr(box.main.switch_steps, "stop_all_services", broken)

    await box.switch(B)

    assert box.main.state["last_error"]
    assert box.saved()["switch_in_progress"] is None


@pytest.mark.anyio
async def test_a_mark_that_cannot_be_saved_does_not_stop_the_switch(box, monkeypatch):
    from api import state_files

    def full(*_a, **_kw):
        raise OSError(errno.ENOSPC, "No space left on device")
    box.active(A)
    monkeypatch.setattr(state_files, "replace_durably", full)

    await box.switch(B)

    assert box.record() == (B, ["unsloth"])
    assert "disk is full" in box.main.get_status()["state_not_saved"]


# ── how long it looks ────────────────────────────────────────────────────────

async def _marked(box, holds, to=B, record=None, docker_down=False):
    """A state file with a mark, as a killed switch from `holds` leaves it; then a start."""
    box.main.state.update(active_profile=record, running_services=[], switch_in_progress={
        "from": holds, "to": to, "holds": holds, "started": 2000.0})
    box.main.save_state()
    box.down = docker_down
    await box.start()


@pytest.mark.anyio
async def test_one_look_decides_nothing(box):
    box.runs("vllm-4gpu", "vllm-embed", "whisper")
    await _marked(box, A, record=A)

    assert box.mod.checking()
    await box.look(after=29)
    assert box.mod.checking() and box.saved()["switch_in_progress"]
    await box.look(after=1)
    assert not box.mod.checking() and box.saved()["switch_in_progress"] is None


@pytest.mark.anyio
async def test_two_looks_that_differ_start_over(box):
    box.runs("vllm-4gpu")
    await _marked(box, A, record=A)

    box.runs("vllm-embed")
    await box.look()
    assert box.mod.checking()
    await box.look()

    assert box.record() == (A, ["vllm-4gpu", "vllm-embed"])


@pytest.mark.anyio
async def test_containers_that_are_slow_after_a_reboot_are_waited_for(box):
    box.runs("vllm-4gpu", "vllm-embed", "whisper", status="created")
    await _marked(box, A, record=A)

    await box.look()
    await box.look()
    assert box.mod.checking()
    box.runs("vllm-4gpu", "vllm-embed", "whisper")
    await box.look()        # 90 s
    assert box.mod.checking()
    await box.look()

    assert box.record() == (A, ["vllm-4gpu", "vllm-embed", "whisper"])
    assert box.lines() == []


@pytest.mark.anyio
async def test_a_container_that_never_runs_is_waited_for_two_minutes(box):
    box.runs("vllm-4gpu", status="exited")
    await _marked(box, A, record=A)

    for _ in range(3):
        await box.look()
        assert box.mod.checking()
    await box.look()

    assert box.record() == (None, []) and not box.mod.checking()


@pytest.mark.anyio
async def test_a_restarting_container_counts_as_running(box):
    box.runs("vllm-4gpu", status="restarting")
    await _marked(box, A, record=A)
    await box.decide()

    assert box.record() == (A, ["vllm-4gpu"])


@pytest.mark.anyio
async def test_only_label_studio_running_is_nothing_active(box):
    box.runs("label-studio")
    await _marked(box, "training-lora-image", record="training-lora-image")
    await box.decide()

    assert box.record() == (None, [])
    assert _interrupted(box)[2] is None


@pytest.mark.anyio
async def test_an_old_mark_with_a_third_loadout_running_is_dropped(box):
    box.runs("unsloth")
    await _marked(box, PAIR, to="inference-pair-b", record=PAIR)
    assert box.saved()["switch_in_progress"] is None    # dropped at the first look
    await box.decide()

    assert box.record() == (B, ["unsloth"])
    assert box.lines() == [] and _interrupted(box) is None


@pytest.mark.anyio
@pytest.mark.parametrize("before,to", [(A, B), (None, B), (PAIR, A)],
                         ids=["other", "from-nothing", "shares-the-embedder"])
async def test_a_disk_that_fills_after_the_mark_was_saved(box, monkeypatch, before, to):
    """On disk the old loadout is still what can run, while the new one does."""
    from api import state_files
    if before:
        box.active(before)
    saves, real = [], state_files.replace_durably

    def fills(*args, **kwargs):
        saves.append(args)
        if len(saves) > 1:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(*args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(state_files, "replace_durably", fills)
        await box.switch(to)
    assert box.saved()["switch_in_progress"]["holds"] == before

    await box.start()
    await box.decide()

    assert box.record()[0] == to
    assert box.saved()["switch_in_progress"] is None


@pytest.mark.anyio
async def test_an_old_mark_shows_only_when_a_slow_container_is_back(box):
    """The disk filled during pair-a to 4gpu, then a reboot: the shared embedder is
    up first."""
    box.runs("vllm-embed", "whisper")
    box.runs("vllm-4gpu", status="exited")
    await _marked(box, PAIR, to=A, record=PAIR)
    await box.look()
    assert box.mod.checking() and box.record()[0] == PAIR

    box.runs("vllm-4gpu")
    await box.decide()

    assert box.record()[0] == A and _interrupted(box) is None


@pytest.mark.anyio
async def test_a_mark_of_a_loadout_that_is_no_longer_defined_is_dropped(box):
    await _marked(box, "gone", record=None)

    assert box.saved()["switch_in_progress"] is None and not box.mod.checking()


# ── Docker does not answer ───────────────────────────────────────────────────

@pytest.mark.anyio
async def test_docker_down_at_start_keeps_mark_and_record_and_refuses_nothing(box):
    await _marked(box, A, record=A, docker_down=True)

    await box.look()
    assert not box.mod.checking()
    assert box.record()[0] == A and box.saved()["switch_in_progress"]["holds"] == A
    assert box.main.get_status()["busy"] is None

    box.down = False
    await box.decide()
    assert box.record() == (None, [])


@pytest.mark.anyio
async def test_docker_gone_again_starts_the_looks_over(box):
    box.runs("vllm-4gpu")
    await _marked(box, A, record=A)

    box.down = True
    await box.look()
    assert not box.mod.checking()
    box.down = False
    await box.look()
    assert box.mod.checking() and box.saved()["switch_in_progress"]


@pytest.mark.anyio
async def test_a_switch_then_goes_back_to_what_the_mark_holds(box):
    """Killed during a rollback: nothing is recorded, `holds` is A."""
    box.runs("vllm-4gpu", "vllm-embed")
    await _marked(box, A, record=None, docker_down=True)
    box.fails = {("up", 1)}

    await box.switch(B)

    assert f"Rolled back to '{A}'" in box.main.state["last_error"]
    assert box.record()[0] == A and box.saved()["switch_in_progress"] is None


@pytest.mark.anyio
async def test_a_switch_refused_before_the_teardown_keeps_the_old_mark(box, monkeypatch):
    await _marked(box, A, record=A, docker_down=True)
    monkeypatch.setattr(box.main.optional_services, "unverifiable_reason", lambda *a: "no .env")

    await box.switch(B)

    assert box.saved()["switch_in_progress"]["holds"] == A



@pytest.mark.anyio
async def test_a_switch_that_breaks_before_the_teardown_keeps_the_old_mark(box, monkeypatch):
    """An unexpected error, not a refusal: the mark it did not save is not its to drop."""
    await _marked(box, A, record=A, docker_down=True)

    def broken(*_a):
        raise RuntimeError("boom")
    monkeypatch.setattr(box.main.optional_services, "unverifiable_reason", broken)

    await box.switch(B)

    assert "failed during" in box.main.state["last_error"]
    assert box.saved()["switch_in_progress"]["holds"] == A

# ── while it is undecided ────────────────────────────────────────────────────

@pytest.fixture
def undecided(box):
    box.runs("vllm-4gpu", "vllm-embed", "whisper")
    asyncio.run(_marked(box, A, record=A))
    assert box.mod.checking()
    return box


def test_status_says_it_is_busy_and_not_switching(undecided):
    status = undecided.lm.client.get("/status").json()

    assert status["busy"] == "a check of what an interrupted switch left"
    assert status["switching"] is False



@pytest.mark.parametrize("busy, said", [
    ({"rotating": True}, "A secret rotation is in progress"),
    ({"switching": True}, "Profile switch already in progress"),
])
def test_what_runs_besides_the_check_is_named_first(undecided, monkeypatch, busy, said):
    """The check names itself only when nothing else holds the slot."""
    for key, value in busy.items():
        monkeypatch.setitem(undecided.main.state, key, value)

    assert undecided.main._busy_detail() == said

@pytest.mark.parametrize("path", [f"/activate/{B}", "/api/services/vllm-4gpu/start"])
def test_activating_and_starting_a_gpu_service_are_refused(undecided, path):
    response = undecided.lm.client.post(path)

    assert response.status_code == 409, response.text
    assert "Still checking what an interrupted switch left" in response.text
    assert undecided.lm.docker.starts == []



def test_the_assistant_does_not_propose_a_switch(undecided):
    from api import assistant as assistant_api

    with pytest.raises(assistant_api.ToolRefused, match="Still checking what an interrupted"):
        asyncio.run(undecided.main._AssistantOps().propose_activate(B))

@pytest.mark.anyio
async def test_a_due_scheduled_switch_is_refused(box, monkeypatch):
    box.runs("vllm-4gpu")
    await _marked(box, A, record=A)
    ran = []
    monkeypatch.setattr(box.main, "_record_result", lambda *a: ran.append(a[1:]))

    await box.main._run_due_entry({"id": "s1", "profile": B})

    assert ran == [("failed", "refused: Still checking what an interrupted switch left")]
    assert box.lm.docker.starts == []


@pytest.mark.anyio
async def test_reconcile_waits(box):
    box.runs("unsloth")
    box.main.state["switch_in_progress"] = dict(SHAPES, holds=None)

    box.main.reconcile_state()

    assert box.main.state["active_profile"] is None


def test_a_stop_is_allowed_takes_over_and_removes_the_mark(undecided):
    response = undecided.lm.client.post("/stop")

    assert response.status_code == 200, response.text
    assert undecided.containers == {} and undecided.record() == (None, [])
    assert undecided.saved()["switch_in_progress"] is None
    assert not undecided.mod.checking()
    asyncio.run(undecided.look())
    assert undecided.lines() == []
    assert undecided.lm.client.post(f"/activate/{B}").status_code == 200


@pytest.mark.anyio
async def test_a_stop_that_fails_there_keeps_what_may_run_on_record(box):
    """Nothing is recorded (killed during a start); the Stop takes over and fails."""
    box.runs("unsloth")
    await _marked(box, A, to=B, record=None, docker_down=True)
    box.main.state["switch_in_progress"] = dict(box.main.state["switch_in_progress"], holds=B)
    box.fails = {("down", 2)}

    await box.stop()

    assert box.record() == (B, ["unsloth"])
    assert box.saved()["switch_in_progress"] is None



@pytest.mark.anyio
async def test_a_stop_names_the_loadout_an_undecided_mark_holds(box):
    """Nothing is recorded, the mark holds A: the Stop takes A over and stops it."""
    from api import activity
    box.runs("vllm-4gpu", "vllm-embed", "whisper")
    await _marked(box, A, record=None, docker_down=True)

    await box.stop()

    assert f"stopped loadout '{A}'" in [e["detail"] for e in activity.activity_log]


@pytest.mark.anyio
async def test_a_stop_that_breaks_leaves_no_mark(box, monkeypatch):
    async def broken():
        raise RuntimeError("boom")
    box.active(A)
    monkeypatch.setattr(box.main.switch_steps, "stop_all_services", broken)

    await box.stop()

    assert box.main.state["last_error"].startswith("Stop failed")
    assert box.saved()["switch_in_progress"] is None

@pytest.mark.anyio
async def test_a_stop_during_the_docker_read_wins(box, monkeypatch):
    box.runs("vllm-4gpu")
    await _marked(box, A, record=A)

    async def to_thread(read):
        found = read()
        await box.stop()
        return found
    with monkeypatch.context() as m:        # the check's read only
        m.setattr(box.mod, "asyncio", SimpleNamespace(to_thread=to_thread))
        box.now += 30
        await box.mod.check()

    assert box.record() == (None, []) and box.lines() == []


# ── how long the alert and /status keep it ───────────────────────────────────

def _metric(box):
    return [line for line in box.main.render_metrics().splitlines()
            if line.startswith("loadout_switch_interrupted ")]


@pytest.mark.anyio
async def test_it_stays_over_restarts_until_a_switch_works(box):
    await _killed(box, A, B, ("down", 2, "before"))
    assert _metric(box) == ["loadout_switch_interrupted 1"]

    await box.start()       # another restart
    assert _interrupted(box) == (A, B, None, [])
    assert box.main.get_status()["switch_interrupted"]["from"] == A

    box.fails = {("up", 1)}
    await box.switch(B)     # a switch that fails is not the end of it
    assert _metric(box) == ["loadout_switch_interrupted 1"]

    box.fails = set()
    await box.switch(B)
    assert _metric(box) == ["loadout_switch_interrupted 0"]
    assert box.saved()["switch_interrupted"] is None


@pytest.mark.anyio
@pytest.mark.parametrize("keep_resume,left", [(False, "0"), (True, "1")])
async def test_a_stop_ends_it_but_not_the_one_around_a_reboot(box, keep_resume, left):
    await _killed(box, A, B, ("down", 2, "before"))

    await box.stop(keep_resume)

    assert _metric(box) == [f"loadout_switch_interrupted {left}"]


# ── without a mark: the record could not be saved (S5) ───────────────────────

async def _recorded(box, name):
    box.main.state.update(active_profile=name, last_switched=1000.0,
                          running_services=list(box.lm.profiles[name]["services"]))
    box.main.save_state()
    await box.start()


@pytest.mark.anyio
@pytest.mark.parametrize("name,running,adopted", [
    (PAIR, ["vllm-4gpu", "vllm-embed"], A),             # they share vllm-embed
    (A, ["unsloth"], B),
    (B, ["vllm-4gpu", "vllm-embed", "whisper"], A),
])
async def test_a_record_that_does_not_fit_is_given_up(box, name, running, adopted):
    box.runs(*running)
    await _recorded(box, name)
    assert box.mod.checking() and box.record()[0] == name
    await box.decide()

    assert box.record()[0] == adopted
    assert box.saved()["active_profile"] == adopted
    assert box.main.state["last_error"] is None


@pytest.mark.anyio
async def test_given_up_with_nothing_that_matches_says_what_runs(box):
    box.runs("comfyui")
    await _recorded(box, A)
    await box.decide()

    assert box.record() == (None, [])
    assert box.saved()["active_profile"] is None
    assert box.main.state["last_error"] == (
        f"The saved loadout '{A}' is not what runs. These GPU services run and match no one "
        f"loadout: comfyui. Stop, then activate again.")


@pytest.mark.anyio
@pytest.mark.parametrize("containers", [
    {},                                             # a down before a reboot, or a full disk
    {"label-studio": "running"},                    # not a GPU service
    {"vllm-4gpu": "running"},                       # part of the recorded one, nothing else
    {"vllm-4gpu": "exited", "vllm-embed": "exited", "unsloth": "running"},   # it is all there
], ids=["nothing", "cpu", "partly", "all-there"])
async def test_a_record_is_kept_without_a_second_look(box, containers):
    box.containers = dict(containers)

    await _recorded(box, A)

    assert not box.mod.checking() and box.record()[0] == A


@pytest.mark.anyio
async def test_a_gpu_service_outside_it_that_does_not_run_yet_is_waited_for(box):
    box.runs("unsloth", status="created")
    await _recorded(box, A)
    assert box.mod.checking()

    box.runs("unsloth")
    await box.decide()

    assert box.record() == (B, ["unsloth"])


@pytest.mark.anyio
async def test_a_shared_service_that_is_still_coming_back_is_waited_for(box):
    """Else inference-4gpu without its embedder is taken for its subset."""
    box.runs("vllm-4gpu")
    box.runs("vllm-embed", status="exited")
    await _recorded(box, PAIR)
    await box.look()
    assert box.mod.checking() and box.record()[0] == PAIR

    box.runs("vllm-embed", "whisper")
    await box.decide()

    assert box.record()[0] == A


@pytest.mark.anyio
async def test_it_keeps_the_record_when_that_service_never_runs(box):
    box.runs("unsloth", status="exited")
    await _recorded(box, A)
    for _ in range(4):
        await box.look()

    assert not box.mod.checking() and box.record()[0] == A


@pytest.mark.anyio
async def test_docker_down_at_start_compares_the_record_later(box):
    box.runs("unsloth")
    box.down = True
    await _recorded(box, A)
    assert box.record()[0] == A and not box.mod.checking()

    box.down = False
    await box.look()
    await box.look()

    assert box.record() == (B, ["unsloth"])


@pytest.mark.anyio
async def test_after_a_full_disk_the_loadout_that_runs_is_recorded(box, monkeypatch):
    from api import state_files
    box.active(A)
    with monkeypatch.context() as m:
        def full(*_a, **_kw):
            raise OSError(errno.ENOSPC, "No space left on device")
        m.setattr(state_files, "replace_durably", full)
        await box.switch(B)

    await box.start()
    await box.decide()

    assert box.record() == (B, ["unsloth"])


@pytest.mark.anyio
async def test_the_scheduler_loop_looks_on_each_pass(box, monkeypatch):
    class Enough(BaseException):
        pass
    box.runs("vllm-4gpu")
    await _marked(box, A, record=A)
    passes = []

    async def sleep(_delay):
        passes.append(1)
        box.now += 30
        if len(passes) == 2:
            raise Enough
    monkeypatch.setattr(box.main.asyncio, "sleep", sleep)
    with pytest.raises(Enough):
        await box.main.scheduler_loop()

    assert box.saved()["switch_in_progress"] is None and box.record()[0] == A


@pytest.mark.anyio
async def test_the_startup_hook_takes_the_first_look(box):
    box.runs("vllm-4gpu")
    box.main.state.update(active_profile=A, switch_in_progress={
        "from": A, "to": B, "holds": A, "started": 2000.0})

    await box.main._start_scheduler()
    box.main._scheduler_task.cancel()

    assert box.mod.checking()


# ── the state file ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("key,value", [
    ("switch_in_progress", "yes"),
    ("switch_in_progress", {"from": A, "to": B, "holds": A}),
    ("switch_in_progress", dict(SHAPES, holds="neither")),
    ("switch_in_progress", dict(SHAPES, to=3)),
    ("switch_in_progress", dict(SHAPES, started="now")),
    ("switch_interrupted", []),
    ("switch_interrupted", {"from": A, "to": B, "started": 1, "loadout": None}),
    ("switch_interrupted", {"from": A, "to": B, "started": 1, "loadout": None,
                            "boot_restore": None, "boot_services": [],
                            "boot_unless_running": [], "not_running": [1]}),
])
def test_a_mark_of_the_wrong_shape_is_not_restored(box, key, value):
    box.main.STATE_PATH.write_text(json.dumps({"active_profile": A, key: value}))

    box.main.load_state()

    assert box.main.state[key] is None and box.main.state["active_profile"] == A
    assert box.main._state_unread


def test_the_version_before_reads_the_file_and_drops_the_mark(box, monkeypatch):
    box.main.state.update(active_profile=A, switch_in_progress=dict(SHAPES, holds=A, **{"from": A}))
    box.main.save_state()
    box.forget()
    for key in ("switch_in_progress", "switch_interrupted"):
        monkeypatch.delitem(box.main._PERSISTED_KEYS, key)

    box.main.load_state()
    box.main.save_state()

    assert box.saved()["active_profile"] == A
    assert "switch_in_progress" not in box.saved()


@pytest.mark.anyio
async def test_a_switch_during_the_docker_read_of_a_record_wins(box, monkeypatch):
    box.down = True
    await _recorded(box, A)
    box.down = False

    async def to_thread(read):
        found = {"unsloth": "running"}      # as it was before the switch
        await box.switch(LARGE)
        return found
    with monkeypatch.context() as m:
        m.setattr(box.mod, "asyncio", SimpleNamespace(to_thread=to_thread))
        await box.mod.check()

    assert box.record()[0] == LARGE and not box.mod.checking()


@pytest.mark.anyio
async def test_a_given_up_record_is_not_read_back_from_a_partly_unusable_file(box):
    box.runs("comfyui")
    box.main.STATE_PATH.write_text(json.dumps(
        {"active_profile": A, "running_services": ["vllm-4gpu"], "last_switched": "x"}))

    await box.start()
    await box.decide()

    assert box.record() == (None, []) and box.saved()["active_profile"] is None
