"""Nothing waits for the reviewing model, an outage pauses the agent instead of letting it
work unreviewed or failing the queue, and MAX_REVIEWS counts what can cost money."""

import asyncio
from functools import partial

import httpx
import pytest
from fastapi.testclient import TestClient

from overseer.api import create_app
from overseer.runner import MODEL_KEY, RESUME, TaskPaused
from overseer.supervisor import REVIEW_TIMEOUT, ModelRefused, ModelUnreachable, SupervisorError

from conftest import FakeSupervisor, decision, ev, make_config, state
from test_keeps_going import (READS, WRITES, Disk, actions, after, finish, restart, settled, until,
                              watch_creates)

TASK = "Create hello.py that prints hello, with a test."
UNREACHABLE = ModelUnreachable("APIStatusError: 429 slow down", free=True)
REFUSED = ModelRefused("AuthenticationError: 401 wrong key", free=True)
UNUSABLE = SupervisorError("unparseable decision")

WORK = [state(1, "running"), ev(2, "run", args={"command": "python hello.py"}),
        ev(3, "obs:run", extras={"metadata": {"exit_code": 0}}, content="hello")]
ASK = [ev(4, "message", args={"content": "Should I add tests?"}), state(5, "awaiting_user_input")]
MORE = [ev(6, "run", args={"command": "echo during-the-outage"})]
PUSH = [ev(8, "run", args={"command": "git push origin main"})]
# ids of what the agent does once it goes on: above the state events of a pause
FINISH = [ev(100, "finish", args={"final_thought": "Done."}), state(101, "finished")]


class Model(FakeSupervisor):
    """The reviewing model: `error` while it fails, `hang` while it does not answer."""

    def __init__(self, clock):
        super().__init__([])
        self.clock, self.error, self.hang, self.cancelled = clock, None, False, 0
        self.answers, self.default, self.times = [], decision("continue"), []

    async def probe(self):
        self.probes += 1
        if self.error:
            raise self.error

    async def review(self, review, state):
        self.reviews.append(review)
        self.times.append(self.clock())
        if self.hang:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        answer = self.answers.pop(0) if self.answers else (self.error or self.default)
        if isinstance(answer, Exception):
            raise answer
        return answer, {"model": "anthropic.claude-opus-5-5", "input_tokens": 1, "output_tokens": 1}


@pytest.fixture
def setup(harness):
    def build(*batches, **cfg):
        ov, oh, _, clock = harness([], cfg=make_config(**cfg), scripts=[list(batches)])
        ov.supervisor = Model(clock)
        return ov, oh, ov.supervisor, clock

    return build


def again_on(ov, oh, model):
    """The overseer after a restart, with the same store, OpenHands and model."""
    new = restart(ov, oh)
    new.supervisor = model
    return new


async def spin(n=200):
    for _ in range(n):
        await asyncio.sleep(0)


async def passed(clock, seconds):
    end = clock.t + seconds
    await until(lambda: clock.t >= end)


async def paused(ov, tid):
    await until(lambda: ov.store.task(tid)["paused_since"] is not None)


def row(ov, tid):
    return ov.store.task(tid)


async def stop(ov, *tids):
    for tid in tids:
        await ov.stop_task(tid)
    await finish(ov, *tids)


# ── nothing waits for the model ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_runtime_limit_and_new_events_get_through_a_hanging_review(setup):
    ov, oh, model, clock = setup(WORK, ASK, [], PUSH, max_runtime_minutes=5)
    model.hang = True
    tid = ov.submit(TASK)
    await until(lambda: any("push" in r for r in ov.runs[tid].sig.risky))
    assert len(model.reviews) == 1 and not ov.runs[tid].busy.locked()
    [t] = await finish(ov, tid)
    assert t["outcome"] == "runtime limit (5 min)" and oh.stopped == ["c1"]
    assert model.cancelled == 1 and len(model.reviews) == 1 and t["reviews"] == 1
    assert actions(ov, tid) == ["discarded", "end"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["steer", "done", "stop"])
async def test_an_operators_decision_during_a_review_is_applied_once(setup, action):
    ov, oh, model, _ = setup(WORK, ASK)
    model.hang = True
    tid = ov.submit(TASK)
    await until(lambda: model.reviews)
    cursor = (await ov.digest(tid))["cursor"]
    ended = await ov.decide(tid, action, "I decide", "Add a test.", cursor=cursor)
    assert ended is (action != "steer") and model.cancelled == 1
    assert [m for _, m in oh.messages] == (["Add a test."] if action == "steer" else [])
    assert actions(ov, tid)[:2] == [action, "discarded"]
    assert [d["source"] for d in ov.store.decisions(tid)][:2] == ["operator", "supervisor"]
    assert row(ov, tid)["reviews"] == 2  # the call that was out, and the decision
    model.hang = False
    if action == "steer":
        await stop(ov, tid)
    else:
        await finish(ov, tid)


@pytest.mark.asyncio
async def test_a_stop_ends_a_hanging_review(setup):
    ov, oh, model, clock = setup(WORK, ASK)
    model.hang = True
    tid = ov.submit(TASK)
    await until(lambda: model.reviews)
    started = clock.t
    assert await ov.stop_task(tid)
    [t] = await finish(ov, tid)
    assert t["outcome"] == "stopped by operator" and model.cancelled == 1 and oh.messages == []
    assert clock.t - started <= 15  # at once: not after the next poll or the review


@pytest.mark.asyncio
async def test_a_review_ends_at_its_total_limit(setup):
    ov, oh, model, clock = setup(WORK, ASK, max_unreviewed_minutes=600)
    model.hang = True
    tid = ov.submit(TASK)
    await until(lambda: "review_failed" in actions(ov, tid))
    assert clock.t - model.times[0] == REVIEW_TIMEOUT and model.cancelled == 1
    assert "no answer within 600 s" in ov.store.decisions(tid)[0]["reason"]
    assert row(ov, tid)["reviews"] == 1  # it may have cost something
    model.hang, model.default = False, decision("done")
    [t] = await finish(ov, tid)
    assert t["status"] == "done" and t["reviews"] == 2


@pytest.mark.asyncio
async def test_shutdown_cancels_a_review_and_a_restart_counts_it(setup):
    ov, oh, model, _ = setup(WORK, ASK)
    model.hang = True
    tid = ov.submit(TASK)
    await until(lambda: model.reviews)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    assert model.cancelled == 1 and row(ov, tid)["reviews"] == 1
    model.hang, model.default = False, decision("done")
    new = again_on(ov, oh, model)
    await new.resume()
    [t] = await finish(new, tid)
    assert t["status"] == "done" and t["reviews"] == 2


async def turns_of_the_loop(n):
    for _ in range(n):
        await asyncio.sleep(0)


def slow_openhands(oh):
    """Reading takes OpenHands a while, and a stopped conversation has no sandbox to show."""
    slow, polls = {"events": 20}, []
    events, changes, diff = oh.events_since, oh.git_changes, oh.git_diff

    async def events_since(cid, after):
        polls.append(cid)
        await turns_of_the_loop(slow["events"])
        return await events(cid, after)

    async def of_the_sandbox(call, *args):
        await turns_of_the_loop(20)
        if oh.stopped:
            raise httpx.ReadError("the sandbox is gone")
        return await call(*args)

    oh.events_since = events_since
    oh.git_changes, oh.git_diff = partial(of_the_sandbox, changes), partial(of_the_sandbox, diff)
    return slow, polls


async def in_a_poll(polls):
    seen = len(polls)
    await until(lambda: len(polls) > seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["stop", "continue", "steer"])
async def test_a_decision_that_gets_in_as_the_loop_goes_to_sleep(setup, caplog, action):
    ov, oh, model, _ = setup(WORK)
    model.hang = True
    slow, polls = slow_openhands(oh)
    tid = ov.submit(TASK)
    run = ov.runs[tid]
    await until(lambda: run.review)
    cursor = (await ov.digest(tid))["cursor"]
    await in_a_poll(polls)  # the decision waits for it, and comes in as the loop goes to sleep
    if action != "stop":
        slow["events"] = 0  # for the decision: nothing to wait for before it drops the review
    ended = await ov.decide(tid, action, "enough", "Add a test.", cursor=cursor)
    assert ended is (action == "stop")
    await spin()
    assert not [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    if action == "stop":
        [t] = await finish(ov, tid)
        assert t["status"] == "stopped" and "hello.py" in t["report"]
        assert actions(ov, tid) == ["stop", "discarded", "end"]
    else:
        assert not run.handle.done() and row(ov, tid)["status"] == "running"
        assert actions(ov, tid) == [action, "discarded"]
        await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_run_that_fails_while_a_decision_waits_ends_once(setup):
    ov, oh, model, _ = setup(WORK)
    model.hang = True
    slow, polls = slow_openhands(oh)
    events, broken = oh.events_since, []

    async def events_since(cid, after):
        out = await events(cid, after)
        if broken:
            raise ValueError("unexpected")
        return out

    oh.events_since = events_since
    tid = ov.submit(TASK)
    await until(lambda: ov.runs[tid].review)
    await in_a_poll(polls)
    broken.append(True)
    assert await ov.decide(tid, "stop", "enough") is True
    await finish(ov, tid)
    assert actions(ov, tid).count("end") == 1


# ── an outage pauses the agent ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_paused_after_the_limit_and_the_first_review_covers_the_outage(setup):
    ov, oh, model, clock = setup(WORK, [], MORE, FINISH)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    oh.scripts.clear()
    await until(lambda: oh.scripts.get("c1") is not None)
    oh.scripts["c1"] = [WORK, [], MORE]
    await paused(ov, tid)
    first = model.times[0]
    assert row(ov, tid)["paused_since"] - first == 15 * 60 and oh.pauses == ["c1"]
    assert "the reviewing model cannot be reached" in ov.problems()
    assert "a task is paused until the reviewing model answers" in ov.problems()
    await passed(clock, 12 * 60)
    assert [t - first for t in model.times[:6]] == [0, 60, 180, 420, 900, 1500]  # 1, 2, 4, 8, 10 min
    oh.scripts["c1"] = [FINISH]
    model.error = None
    await until(lambda: oh.messages)
    t = row(ov, tid)
    assert oh.messages == [("c1", RESUME)] and t["steers"] == 0 and t["paused_since"] is None
    assert t["paused_total"] > 0 and t["reviews"] == 1  # the 429s reached no model
    log = model.reviews[-1].log
    assert "python hello.py" in log and "during-the-outage" in log and "paused" not in log
    assert model.reviews[-1].agent_state.startswith("paused (by the overseer")
    model.default = decision("done")
    [t] = await finish(ov, tid)
    assert t["status"] == "done" and ov.problems() == []
    assert [a for a in actions(ov, tid) if a != "review_failed"] == [
        "paused", "continue", "resumed", "done", "end"]


@pytest.mark.asyncio
@pytest.mark.parametrize("later", [False, True], ids=["at-the-first-try", "during-the-outage"])
async def test_a_flagged_command_nobody_has_seen_pauses_at_once(setup, later):
    batches = [WORK, *[[]] * 13, PUSH] if later else [WORK, PUSH]
    ov, oh, model, clock = setup(*batches)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    since = row(ov, tid)["paused_since"]
    assert since - model.times[0] < 60 and oh.pauses == ["c1"]
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_never_paused_while_reviews_succeed(setup):
    ov, oh, model, clock = setup(WORK, PUSH, max_unreviewed_minutes=1, review_seconds=30)
    tid = ov.submit(TASK)
    for n in range(20):
        await passed(clock, 60)
        oh.scripts["c1"].append([ev(100 + n, "run", args={"command": "git push origin main"})])
    assert oh.pauses == [] and len(model.reviews) > 5 and row(ov, tid)["paused_since"] is None
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_paused_time_does_not_count_and_the_runtime_limit_stays(setup):
    ov, oh, model, clock = setup(WORK, max_runtime_minutes=30)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    await passed(clock, 25 * 60)  # well past 30 min of wall time
    assert row(ov, tid)["status"] == "running"
    assert (await ov.digest(tid))["elapsed_minutes"] < 20
    model.error = None
    await until(lambda: oh.messages)
    back = clock.t
    used = back - row(ov, tid)["started"] - row(ov, tid)["paused_total"]
    [t] = await finish(ov, tid)
    assert t["outcome"] == "runtime limit (30 min)"
    assert abs((clock.t - back) - (30 * 60 - used)) <= 45


@pytest.mark.asyncio
async def test_a_pause_at_its_maximum_stops_the_task_with_a_report(setup):
    ov, oh, model, clock = setup(WORK, max_pause_minutes=20)
    order, changes, stop_ = [], oh.git_changes, oh.stop

    async def git_changes(cid):
        order.append("report")
        return await changes(cid)

    async def stopping(cid):
        order.append("stop")
        await stop_(cid)

    oh.git_changes, oh.stop = git_changes, stopping
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    since = row(ov, tid)["paused_since"]
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and t["outcome"] == "paused for 20 min without a review"
    assert clock.t - since >= 20 * 60 and clock.t - since < 21 * 60
    assert "hello.py" in t["report"] and order[-1] == "stop" and order[-2] == "report"
    assert oh.messages == [] and t["paused_since"] is None and t["paused_total"] >= 20 * 60


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["ignored", "refused"])
async def test_a_pause_that_is_not_confirmed_stops_the_task(setup, how):
    ov, oh, model, clock = setup(WORK, PUSH)
    if how == "ignored":
        oh.pause_works = False
    else:
        async def refuse(cid):
            request = httpx.Request("POST", "http://oh")
            raise httpx.HTTPStatusError("500", request=request, response=httpx.Response(500, request=request))

        oh.pause = refuse
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and t["outcome"] == "the agent did not pause, and it cannot be reviewed"
    assert oh.stopped == ["c1"] and "hello.py" in t["report"]
    assert 180 <= clock.t - model.times[0] <= 210


@pytest.mark.asyncio
async def test_a_pause_that_is_reported_late_is_waited_for(setup):
    ov, oh, model, clock = setup(WORK, PUSH)
    asked, pause = [], oh.pause

    async def later(cid):
        asked.append(cid)  # queued behind the step the agent is in

    oh.pause = later
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await until(lambda: asked)
    await passed(clock, 150)
    await pause("c1")
    await paused(ov, tid)
    assert row(ov, tid)["status"] == "running" and oh.stopped == [] and asked == ["c1"]
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_an_agent_that_is_woken_during_a_pause_is_paused_again(setup):
    ov, oh, model, clock = setup(WORK, PUSH)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    await oh.send_message("c1", "go on")  # in the OpenHands UI, not through the overseer
    await until(lambda: len(oh.pauses) == 2)
    await spin()
    assert row(ov, tid)["status"] == "running" and "c1" in oh.paused
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_an_idle_agent_is_not_paused_in_openhands_but_the_clocks_hold(setup):
    ov, oh, model, clock = setup(WORK, ASK)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    assert row(ov, tid)["paused_since"] - model.times[0] == 15 * 60 and oh.pauses == []
    [t] = await finish(ov, tid)
    assert t["outcome"] == "paused for 45 min without a review" and "hello.py" in t["report"]


@pytest.mark.asyncio
async def test_an_idle_agent_is_nudged_once_the_review_works_again(setup):
    ov, oh, model, _ = setup(WORK, ASK)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    model.error = None
    await until(lambda: oh.messages)
    assert oh.messages[0][1] != RESUME and row(ov, tid)["steers"] == 1  # a correction, as ever
    await stop(ov, tid)


@pytest.mark.asyncio
@pytest.mark.parametrize("action, message, sent, steers", [
    ("continue", "", RESUME, 0), ("steer", "Add a test.", "Add a test.", 1)])
async def test_an_operators_decision_ends_a_pause(setup, action, message, sent, steers):
    ov, oh, model, _ = setup(WORK, PUSH)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    d = await ov.digest(tid)
    assert d["paused"]
    with pytest.raises(TaskPaused):
        await ov.message(tid, "wake up")
    assert oh.messages == []
    assert await ov.decide(tid, action, "seen", message, cursor=d["cursor"]) is False
    t = row(ov, tid)
    assert oh.messages == [("c1", sent)] and t["steers"] == steers and t["paused_since"] is None
    assert t["unreviewed_since"] is None and await ov.message(tid, "and this")
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_the_operator_can_call_a_paused_task_done(setup):
    ov, oh, model, _ = setup(WORK, PUSH)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    d = None
    await until(lambda: model.reviews)
    d = await ov.digest(tid)  # before the pause: its events do not count as more work
    await paused(ov, tid)
    assert await ov.decide(tid, "done", "verified", cursor=d["cursor"]) is True
    [t] = await finish(ov, tid)
    assert t["status"] == "done" and "hello.py" in t["report"]


def test_say_answers_409_during_a_pause(harness):
    ov, oh, _, clock = harness(None)

    async def never(_seconds):
        await asyncio.Event().wait()

    # The app's start-up takes the task up again, in a thread of its own. Its run stays in its
    # first wait: the fake clock would let it poll on to the end of the pause before the request.
    ov.sleep = never
    tid = ov.store.create_task(TASK, None, None)
    ov.store.update(tid, status="running", conversation="c1", conversations=["c1"], started=clock(),
                    paused_since=clock())
    oh.served["c1"] = []
    with TestClient(create_app(lambda: (ov, "t" * 32))) as client:
        r = client.post(f"/tasks/{tid}/message", json={"text": "hello"},
                        headers={"Authorization": "Bearer " + "t" * 32})
    assert r.status_code == 409 and "paused" in r.json()["detail"] and oh.messages == []
    assert row(ov, tid)["status"] == "running" and row(ov, tid)["paused_since"] == clock()


# ── a restart during a pause ────────────────────────────────────────────────

async def paused_then_shut_down(setup, **cfg):
    ov, oh, model, clock = setup(WORK, PUSH, **cfg)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    return ov, oh, model, clock, tid


@pytest.mark.asyncio
async def test_a_restart_keeps_the_pause_and_its_start(setup):
    ov, oh, model, clock, tid = await paused_then_shut_down(setup, max_runtime_minutes=20)
    since = row(ov, tid)["paused_since"]
    clock.t += 30 * 60  # longer than the runtime limit
    new = again_on(ov, oh, model)
    await new.resume()
    await spin()
    assert row(ov, tid)["paused_since"] == since and oh.messages == [] and "c1" in oh.paused
    [t] = await finish(new, tid)
    assert t["outcome"] == "paused for 45 min without a review" and clock.t - since < 46 * 60


@pytest.mark.asyncio
async def test_after_a_restart_only_a_review_lets_the_agent_go_on(setup):
    ov, oh, model, _, tid = await paused_then_shut_down(setup)
    new = again_on(ov, oh, model)
    await new.resume()
    await spin()
    assert oh.messages == [] and "c1" in oh.paused
    model.error = None
    await until(lambda: oh.messages)
    assert oh.messages == [("c1", RESUME)] and row(ov, tid)["steers"] == 0
    await stop(new, tid)


@pytest.mark.asyncio
async def test_a_restart_that_finds_the_agent_working_pauses_it(setup):
    ov, oh, model, _, tid = await paused_then_shut_down(setup)
    await oh.send_message("c1", "go on")
    new = again_on(ov, oh, model)
    await new.resume()
    await until(lambda: len(oh.pauses) == 2)
    assert "c1" in oh.paused
    await stop(new, tid)


@pytest.mark.asyncio
async def test_a_conversation_closed_during_a_restart_ends_the_paused_task(setup):
    ov, oh, model, _, tid = await paused_then_shut_down(setup)
    oh.status["c1"] = "STOPPED"
    new = again_on(ov, oh, model)
    await new.resume()
    [t] = await finish(new, tid)
    assert t["status"] == "stopped"
    assert t["outcome"] == "OpenHands closed the conversation while the task was paused"
    assert oh.messages == []


# ── queued tasks wait ───────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("error, first", [(UNREACHABLE, "stopped"), (REFUSED, "failed")],
                         ids=["outage", "refused-key"])
async def test_an_outage_loses_no_queued_task(setup, error, first):
    ov, oh, model, clock = setup(WORK)
    oh.next_scripts += [[WORK, ASK], [WORK, ASK]]
    model.error = error
    tids = [ov.submit(f"Task number {n}, made up.") for n in (1, 2, 3)]
    await finish(ov, tids[0])
    assert row(ov, tids[0])["status"] == first
    await passed(clock, 3 * 3600)
    assert [row(ov, t)["status"] for t in tids[1:]] == ["queued", "queued"] and len(oh.created) == 1
    assert "queued tasks wait for the reviewing model" in ov.problems() and model.probes > 10
    reason = "refuses" if error is REFUSED else "cannot be reached"
    assert any(reason in p for p in ov.problems())
    model.error, model.default = None, decision("done")
    two, three = await finish(ov, *tids[1:])
    assert two["status"] == three["status"] == "done" and len(oh.created) == 3
    assert ov.problems() == [] and ov.store.get_meta(MODEL_KEY) is None
    assert row(ov, tids[1])["started"] > model.times[0] + 3 * 3600  # the wait is not run time


@pytest.mark.asyncio
async def test_a_waiting_task_can_be_stopped_and_a_restart_waits_too(setup):
    ov, oh, model, clock = setup(WORK)
    model.error = REFUSED
    first, second, third = (ov.submit(f"Task number {n}, made up.") for n in (1, 2, 3))
    await finish(ov, first)
    await until(lambda: ov.runs[second].waiting_for_model)
    await ov.stop_task(second)
    [t] = await finish(ov, second)
    assert t["outcome"] == "stopped by operator"
    await until(lambda: ov.runs[third].waiting_for_model)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    new = again_on(ov, oh, model)
    await new.resume()
    await passed(clock, 3600)
    assert row(ov, third)["status"] == "queued" and len(oh.created) == 1
    model.error, model.default = None, decision("done")
    oh.next_scripts.append([WORK, ASK])
    [t] = await finish(new, third)
    assert t["status"] == "done"


@pytest.mark.asyncio
async def test_after_an_unusable_answer_the_next_task_starts(setup):
    ov, oh, model, _ = setup(WORK, ASK)
    oh.next_scripts.append([WORK, ASK])
    model.answers = [UNUSABLE] * 3
    model.default = decision("done")
    first, second = ov.submit(TASK), ov.submit("Second task: create bye.py.")
    one, two = await finish(ov, first, second)
    assert one["status"] == "failed" and two["status"] == "done" and model.probes == 0


# ── MAX_REVIEWS counts what can cost money ──────────────────────────────────

@pytest.mark.asyncio
async def test_unusable_answers_count_towards_the_review_limit(setup):
    ov, oh, model, _ = setup(WORK, ASK, max_reviews=4)
    model.answers = [UNUSABLE, UNUSABLE, decision("steer", "Go on.")] * 5
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["outcome"] == "review limit (4)" and len(model.reviews) == 4 and t["reviews"] == 4


@pytest.mark.asyncio
async def test_tries_that_reached_no_model_do_not_count(setup):
    ov, oh, model, _ = setup(WORK, ASK, max_reviews=1)
    model.answers = [UNREACHABLE] * 4 + [decision("steer", "Add a test.")]
    tid = ov.submit(TASK)
    await until(lambda: oh.messages)  # the decision for the last allowed review is applied
    assert len(model.reviews) == 5 and row(ov, tid)["reviews"] == 1
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_decision_that_is_never_taken_is_not_bought_for_ever(setup):
    ov, oh, model, clock = setup(WORK, ASK)
    model.default = decision("steer", "Add a test.")
    oh.message_errors = 10**9
    tried, send = [], oh.send_message

    async def timed(cid, text):
        tried.append(clock())
        await send(cid, text)

    oh.send_message = timed
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "failed" and "restarting" in t["outcome"] and len(model.reviews) == 1
    assert actions(ov, tid).count("apply_failed") == 5  # sent five times, reviewed once
    gaps = [b - a for a, b in zip(tried, tried[1:])]
    assert gaps == sorted(gaps) and gaps[-1] >= 240  # backed off as before


# ── a database that fails meanwhile ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_pause_does_not_wait_for_the_database(setup):
    ov, oh, model, clock = setup(WORK, max_runtime_minutes=20)
    disk = Disk(ov.store)
    model.error = UNREACHABLE
    review = model.review

    async def then_fail(r, s):
        if not model.reviews:
            disk.fail()
        return await review(r, s)

    model.review = then_fail
    tid = ov.submit(TASK)
    await until(lambda: oh.pauses)
    assert ov.db_waiting and 15 * 60 <= ov.runs[tid].paused_since - model.times[0] < 17 * 60
    await passed(clock, 30 * 60)  # the pause is not run time here either
    assert oh.stopped == []
    disk.free()
    await paused(ov, tid)
    assert row(ov, tid)["status"] == "running"
    await stop(ov, tid)




@pytest.mark.asyncio
@pytest.mark.parametrize("names", [WRITES, WRITES + READS], ids=["writes", "reads-too"])
@pytest.mark.parametrize("answer", ["hangs", "fails", "succeeds"])
async def test_a_review_that_is_out_when_the_database_fails(setup, names, answer):
    ov, oh, model, clock = setup(WORK)
    disk = Disk(ov.store, names)
    review = model.review

    async def then_fail(r, s):
        if not model.reviews:
            disk.fail()
            model.hang = answer == "hangs"
            model.error = UNREACHABLE if answer == "fails" else None
        return await review(r, s)

    model.review = then_fail
    tid = ov.submit(TASK)
    await until(lambda: oh.pauses)
    since = ov.runs[tid].paused_since
    assert ov.db_waiting and 15 * 60 <= since - model.times[0] < 16 * 60
    await until(lambda: oh.stopped)  # the database still fails, and the pause still ends
    assert 45 * 60 <= clock.t - since < 47 * 60 and ov.db_waiting and oh.messages == []
    disk.free()
    [t] = await finish(ov, tid)
    assert t["outcome"] == "paused for 45 min without a review" and "hello.py" in t["report"]


@pytest.mark.asyncio
async def test_a_database_that_fails_between_reviews_pauses_the_agent_too(setup):
    ov, oh, model, clock = setup(WORK)
    tid = ov.submit(TASK)
    await until(lambda: model.reviews and ov.runs[tid].review is None)
    disk = Disk(ov.store, WRITES + READS)
    disk.fail()
    await until(lambda: oh.pauses)
    assert ov.db_waiting and 15 * 60 <= ov.runs[tid].paused_since - model.times[0] < 16 * 60
    disk.free()
    await until(lambda: oh.messages)
    assert oh.messages == [("c1", RESUME)]
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_healthy_review_and_a_short_database_failure_do_not_pause(setup):
    ov, oh, model, clock = setup(WORK)
    disk = Disk(ov.store)
    review = model.review

    async def nine_minutes(r, s):
        out = await review(r, s)
        if len(model.reviews) == 1:
            clock.t += 9 * 60
            disk.fail(8)  # a few minutes more
        return out

    model.review = nine_minutes
    tid = ov.submit(TASK)
    await until(lambda: disk.failed and not ov.db_waiting and ov.runs[tid].review is None)
    await spin()
    assert oh.pauses == [] and ov.runs[tid].paused_since is None
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_pause_made_while_a_decision_is_carried_out_is_not_forgotten(setup):
    ov, oh, model, clock = setup(WORK)
    model.answers = [decision("steer", "Add a test.")]
    disk = Disk(ov.store)
    after(oh, "send_message", disk.fail)  # the message is out, its count cannot be written
    tid = ov.submit(TASK)
    await until(lambda: oh.pauses)
    disk.free()
    await until(lambda: len(oh.messages) == 2)
    assert oh.messages == [("c1", "Add a test."), ("c1", RESUME)] and row(ov, tid)["steers"] == 1
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_the_guard_leaves_a_pause_alone_that_the_run_has_moved_on_from(setup):
    ov, oh, model, clock = setup(WORK)
    model.hang = True
    tid = ov.submit(TASK)
    run = ov.runs[tid]
    await until(lambda: run.review)
    run.pause_asked = clock() - 600

    async def meanwhile(cid, after_id):
        run.pause_asked = clock()  # asked again while the guard was reading
        return []

    oh.events_since, events = meanwhile, oh.events_since
    await run._check_pause_unseen("c1", clock())
    assert run.halted is None and oh.stopped == []
    oh.events_since, run.pause_asked = events, None
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_after_a_delivered_decision_a_closed_conversation_is_noticed_again(setup):
    ov, oh, model, _ = setup(WORK, ASK)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    model.answers, oh.message_errors = [decision("steer", "Never delivered.")], 1
    await until(lambda: ov.runs[tid].undelivered)
    d = await ov.digest(tid)
    assert await ov.decide(tid, "steer", "seen", "Add a test.", cursor=d["cursor"]) is False
    assert ov.runs[tid].undelivered == 0 and row(ov, tid)["paused_since"] is None
    await paused(ov, tid)  # still no model
    oh.status["c1"] = "STOPPED"
    [t] = await finish(ov, tid)
    assert t["outcome"] == "OpenHands closed the conversation while the task was paused"


# ── every store call of a run with an outage ────────────────────────────────

def watch_the_pause(oh, model):
    """Every message that made a paused agent go on without a review since its pause."""
    reviewed, early = {}, []
    pause, send, review = oh.pause, oh.send_message, model.review

    async def pausing(cid):
        reviewed[cid] = False
        await pause(cid)

    async def answered(r, s):
        out = await review(r, s)
        reviewed.update(dict.fromkeys(reviewed, True))
        return out

    async def sending(cid, text):
        if cid in oh.paused and not reviewed.get(cid):
            early.append((cid, text))
        await send(cid, text)

    oh.pause, oh.send_message, model.review = pausing, sending, answered
    return early


def outage_run(setup, scenario):
    """One task through an outage, and a second behind it. "pause": the model is away while
    the agent runs a flagged command. "refused": the first task fails on a refused key, and
    the second waits for the model."""
    ov, oh, model, _ = setup()
    if scenario == "pause":
        oh.next_scripts = [[WORK, PUSH, FINISH], [WORK, ASK]]
        model.answers = [UNREACHABLE, UNREACHABLE, decision("continue")]
    else:
        oh.next_scripts = [[WORK, ASK], [WORK, ASK]]
        model.answers = [REFUSED] * 3
        model.probe_errors = [REFUSED]
    model.default = decision("done")
    disk, seen = Disk(ov.store, WRITES + READS), watch_creates(oh)
    return ov, oh, model, disk, seen, watch_the_pause(oh, model)


async def run_outage(setup, scenario, failures, at):
    ov, oh, model, disk, seen, early = outage_run(setup, scenario)
    tids = [ov.submit(TASK), ov.submit("Second task: create bye.py.")]
    disk.calls = 0
    disk.fail(failures, skip=at)
    statuses = await settled(ov, oh, disk, seen, tids)
    calls = disk.calls
    assert not early, early
    rows = [row(ov, t) for t in tids]
    assert all(t["paused_since"] is None for t in rows)
    return calls, (statuses, oh.messages, [c["cid"] for c in oh.created], oh.stopped, oh.pauses,
                   len(model.reviews), [t["reviews"] for t in rows], [actions(ov, t) for t in tids])


HEALTHY = {
    "pause": (["done", "done"], [("c1", RESUME)], ["c1"]),
    "refused": (["failed", "done"], [], []),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [1, 2, 6])
@pytest.mark.parametrize("scenario", ["pause", "refused"])
async def test_an_outage_with_failures_at_any_store_call(setup, scenario, failures):
    calls, healthy = await run_outage(setup, scenario, 0, 0)
    assert (healthy[0], healthy[1], healthy[4]) == HEALTHY[scenario] and calls > 30, healthy
    for at in range(calls):
        _, outcome = await run_outage(setup, scenario, failures, at)
        assert outcome == healthy, f"calls {at} to {at + failures - 1} failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["pause", "refused"])
async def test_an_outage_and_a_database_that_fails_for_good_then_a_restart(setup, scenario):
    calls, _ = await run_outage(setup, scenario, 0, 0)
    for at in range(calls):
        ov, oh, model, disk, seen, early = outage_run(setup, scenario)
        tids = [ov.submit(TASK), ov.submit("Second task: create bye.py.")]
        disk.fail(skip=at)
        await until(lambda ov=ov: ov.db_waiting or all(run.handle.done() for run in ov.runs.values()))
        await spin(100)
        await asyncio.wait_for(ov.shutdown(), timeout=5)
        disk.free()
        again = again_on(ov, oh, model)
        await again.resume()
        ended = [t for t in tids if row(ov, t)["status"] not in ("queued", "running")]
        try:
            await settled(again, oh, disk, seen, [t for t in tids if t not in ended])
            assert not early, early
        except (AssertionError, TimeoutError) as e:
            raise AssertionError(f"failing from call {at} on: {e!r}") from e


@pytest.mark.asyncio
async def test_an_agent_that_did_not_pause_is_stopped_while_the_database_fails(setup):
    ov, oh, model, _ = setup(WORK, PUSH)
    oh.pause_works = False
    model.error = UNREACHABLE
    disk, pause_ = Disk(ov.store), oh.pause

    async def then_fail(cid):  # the record of the outage is written, the end of the task is not
        await pause_(cid)
        disk.fail(skip=2)

    oh.pause = then_fail
    tid = ov.submit(TASK)
    await until(lambda: oh.stopped)
    assert row(ov, tid)["status"] == "running"
    disk.free()
    [t] = await finish(ov, tid)
    assert t["outcome"] == "the agent did not pause, and it cannot be reviewed" and t["report"]


@pytest.mark.asyncio
async def test_an_escalation_that_fails_during_a_pause_is_tried_again(setup):
    ov, oh, model, _ = setup(WORK, PUSH)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    stop_, create = oh.stop, oh.create_conversation

    async def stopping(cid):
        oh.status[cid] = "STOPPED"
        await stop_(cid)

    async def once(*a, **kw):
        oh.create_conversation = create
        raise httpx.ConnectError("OpenHands is restarting")

    oh.stop, oh.create_conversation = stopping, once
    oh.next_scripts = [[[state(1, "running")], FINISH]]
    model.answers, model.error = [decision("escalate", "Fix it.")], None  # asked for once
    model.default = decision("done")
    [t] = await finish(ov, tid)
    assert t["status"] == "done" and t["conversations"] == ["c1", "c2"] and t["paused_since"] is None
    assert actions(ov, tid).count("escalate") == 1


@pytest.mark.asyncio
async def test_a_pause_that_a_review_overtook_is_not_held_against_the_next_conversation(setup):
    ov, oh, model, clock = setup(WORK, PUSH)

    async def queued(cid):
        oh.pauses.append(cid)  # not reported: behind a step of the agent

    oh.pause = queued
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await until(lambda: oh.pauses)
    disk, create = Disk(ov.store), oh.create_conversation

    async def then_fail(*a, **kw):  # the database fails once the escalated agent runs
        cid = await create(*a, **kw)
        disk.fail()
        return cid

    oh.create_conversation = then_fail
    oh.next_scripts = [[[state(1, "running")], [], FINISH]]
    model.error, model.answers = None, [decision("escalate", "Fix it.")]
    model.default = decision("done")
    await until(lambda: ov.db_waiting)
    await passed(clock, 600)
    assert oh.stopped == ["c1"]
    disk.free()
    [t] = await finish(ov, tid)
    assert t["status"] == "done"


@pytest.mark.asyncio
async def test_a_conversation_left_by_a_dead_overseer_is_stopped_before_the_wait(setup):
    ov, oh, model, _ = setup()
    model.error = UNREACHABLE
    tid = ov.store.create_task(TASK, None, None)
    ov.store.update(tid, conversation="c9", conversations=["c9"])
    ov.store.set_meta(MODEL_KEY, "unreachable")
    await ov.resume()
    await until(lambda: oh.stopped)
    assert oh.stopped == ["c9"] and row(ov, tid)["status"] == "queued" and oh.created == []
    await stop(ov, tid)
