"""Activity that does not fit into one review: every command reaches a reviewer, one
digest at a time, and a decision on a part neither ends the run nor lets a paused agent go."""

import asyncio
import re

import pytest

from overseer.runner import RESUME, StaleDecision
from overseer.supervisor import ReviewInput, render_review

from conftest import FakeSupervisor, decision, ev, make_config, run_task, state
from test_keeps_going import actions, finish, until
from test_review_wait import UNREACHABLE, Model, again_on, paused, row, spin, stop

TASK = "Create hello.py that prints hello, with a test."
STEPS = 30
BUDGET = 1500  # holds a third of WORK and less


def steps(n=STEPS, first=2):
    events = []
    for i in range(n):
        events += [ev(first + 2 * i, "run", args={"command": f"step-{i:02}"}),
                   ev(first + 2 * i + 1, "obs:run", extras={"metadata": {"exit_code": 0}}, content="out " * 100)]
    return events


WORK = [state(1, "running"), *steps()]
ASK = [ev(90, "message", args={"content": "Should I add tests?"}), state(91, "awaiting_user_input")]
PUSH = [ev(92, "run", args={"command": "git push origin main"})]
FINISH = [ev(100, "finish", args={"final_thought": "Done."}), state(101, "finished")]


class Judge(FakeSupervisor):
    """Answers `part` while the log stops short and `whole` when it holds the rest."""

    def __init__(self, part, whole="done"):
        super().__init__([])
        self.part, self.whole = part, whole

    async def review(self, review, state):
        self.reviews.append(review)
        action = self.part if review.log_stops_short else self.whole
        return decision(action, "Add a test." if action == "steer" else ""), {}


def shown(logs) -> list[str]:
    return re.findall(r"RUN: (step-\d\d)", "\n".join(logs))


ALL = [f"step-{i:02}" for i in range(STEPS)]


@pytest.fixture
def small(harness):
    def build(reviewer, *batches, **cfg):
        ov, oh, _, clock = harness(None, cfg=make_config(**{"digest_chars": BUDGET, **cfg}),
                                   scripts=[list(batches)])
        ov.supervisor = reviewer
        return ov, oh, clock

    return build


# ── the reviewing model ─────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("part", ["continue", "done", "escalate"])
async def test_every_command_is_reviewed_before_the_task_is_done(small, part):
    model = Judge(part)
    ov, oh, clock = small(model, WORK + FINISH)
    began = clock()
    tid, t = await run_task(ov)
    n = len(model.reviews)
    assert n > 2 and t["status"] == "done" and t["reviews"] == n
    assert shown(r.log for r in model.reviews) == ALL  # each one once, the oldest first
    assert [r.log_stops_short for r in model.reviews] == [True] * (n - 1) + [False]
    assert clock() - began < ov.cfg.review_seconds  # the next review comes at once
    assert oh.messages == [] and oh.settings_log == [] and len(oh.created) == 1
    assert actions(ov, tid) == [part if part == "continue" else "discarded"] * (n - 1) + ["done", "end"]
    if part != "continue":
        first = ov.store.decisions(tid)[0]
        assert first["reason"].startswith(f"{part} not applied, newer activity was not shown yet")
    assert ov.runs[tid].unshown == -1


@pytest.mark.asyncio
async def test_an_idle_agent_is_nudged_only_after_the_rest_was_reviewed(small):
    model = Judge("continue", "continue")
    ov, oh, _ = small(model, WORK + ASK, [], [], [], [], FINISH)
    tid = ov.submit(TASK)
    await until(lambda: oh.messages)
    assert not model.reviews[-1].log_stops_short and "Should I add tests?" in model.reviews[-1].log
    assert len(oh.messages) == 1 and row(ov, tid)["steers"] == 1
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_command_longer_than_a_review_holds_is_flagged_and_passed(small):
    model = Judge("done")
    long = [state(1, "running"), ev(2, "run", args={"command": "echo " + "a" * 5000}), *steps(3, first=3)]
    ov, _, _ = small(model, long + FINISH)
    _, t = await run_task(ov)
    assert t["status"] == "done"
    [review] = [r for r in model.reviews if "RUN: echo" in r.log]
    assert "chars not shown" in review.log and review.risky[0].startswith("#2 not shown in full: echo")
    assert shown(r.log for r in model.reviews) == ALL[:3]


@pytest.mark.asyncio
async def test_the_review_limit_holds_for_the_parts(small):
    model = Judge("continue")
    ov, oh, _ = small(model, WORK + FINISH, max_reviews=2)
    _, t = await run_task(ov)
    assert t["outcome"] == "review limit (2)" and len(model.reviews) == 2 and oh.stopped == ["c1"]


def test_the_model_is_told_that_the_log_stops_short():
    values = dict(task="t", elapsed_minutes=1, agent_state="running", notes="", log="x", changed_files=[],
                  steers_used=0, steers_left=1, escalated=False, escalation_available=False, risky=[],
                  error_streak=0)
    assert "log_stops_short" not in render_review(ReviewInput(**values))
    assert "log_stops_short: yes\n</run_status>" in render_review(ReviewInput(**values, log_stops_short=True))


# ── an external reviewer ────────────────────────────────────────────────────

async def due(ov, tid):
    await asyncio.wait_for(ov.runs[tid].due_event.wait(), timeout=5)
    return await ov.digest(tid)


@pytest.mark.asyncio
async def test_an_external_reviewer_gets_every_command_and_cannot_call_it_done_early(small):
    ov, oh, clock = small(None, WORK + ASK)
    tid = ov.submit(TASK)
    seen = [await due(ov, tid)]
    assert seen[0]["log_stops_short"] and seen[0]["cursor"] != "c1:91"
    with pytest.raises(StaleDecision, match="stops short"):
        await ov.decide(tid, "done", "verified", cursor=seen[0]["cursor"])
    assert row(ov, tid)["reviews"] == 0 and ov.store.decisions(tid) == []
    began = clock()
    while seen[-1]["log_stops_short"]:
        assert await ov.decide(tid, "continue", "fine", cursor=seen[-1]["cursor"]) is False
        assert row(ov, tid)["last_event_id"] == int(seen[-1]["cursor"].split(":")[1])
        assert oh.messages == []  # idle, but not nudged before the rest was seen
        seen.append(await due(ov, tid))
        assert "more activity than one review shows" in seen[-1]["due_reasons"]
    assert clock() - began < ov.cfg.review_seconds
    assert shown(d["log"] for d in seen) == ALL and seen[-1]["cursor"] == "c1:91"
    assert await ov.decide(tid, "done", "verified", cursor=seen[-1]["cursor"]) is True
    await finish(ov, tid)


@pytest.mark.asyncio
async def test_a_part_can_be_steered(small):
    ov, oh, _ = small(None, WORK)
    tid = ov.submit(TASK)
    d = await due(ov, tid)
    assert await ov.decide(tid, "steer", "off track", "Add a test.", cursor=d["cursor"]) is False
    assert oh.messages == [("c1", "Add a test.")] and row(ov, tid)["steers"] == 1
    assert shown([(await due(ov, tid))["log"]])[0] > shown([d["log"]])[-1]
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_flagged_command_that_was_not_shown_yet_stays_flagged(small):
    ov, _, _ = small(None, WORK + PUSH)
    tid = ov.submit(TASK)
    d = await due(ov, tid)
    assert "git push" not in d["log"] and "git push" in d["risky"][0]
    while d["log_stops_short"]:
        await ov.decide(tid, "continue", "fine", cursor=d["cursor"])
        d = await due(ov, tid)
        assert "git push" in d["risky"][0] and "risky command" in d["due_reasons"]
    assert "RUN: git push origin main" in d["log"]
    await ov.decide(tid, "continue", "seen", cursor=d["cursor"])
    assert (await ov.digest(tid))["risky"] == []
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_restart_still_reviews_the_rest_at_once(small):
    ov, _, clock = small(None, WORK, review_seconds=10_000, idle_review_seconds=10_000,
                         max_runtime_minutes=10_000)
    tid = ov.submit(TASK)
    ov.runs[tid].last_review = clock()
    await until(lambda: ov.runs[tid].pending)
    first = await ov.digest(tid)
    await ov.decide(tid, "continue", "fine", cursor=first["cursor"])
    await ov.shutdown()
    ov._start(tid)
    began = clock()
    d = await due(ov, tid)
    assert d["due_reasons"] == ["more activity than one review shows"] and clock() - began < 100
    assert shown([d["log"]])[0] > shown([first["log"]])[-1]
    await stop(ov, tid)


# ── a paused agent ──────────────────────────────────────────────────────────

async def held_with_a_backlog(small, clock_and_model=None):
    model = Model(None)
    ov, oh, clock = small(model, WORK)
    model.clock, model.error = clock, UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    return ov, oh, model, tid


@pytest.mark.asyncio
async def test_a_paused_agent_is_held_until_the_whole_backlog_is_reviewed(small):
    ov, oh, model, tid = await held_with_a_backlog(small)
    failed, run = len(model.reviews), ov.runs[tid]
    held, review = [], model.review

    async def watched(r, s):
        held.append((r.log_stops_short, run.paused_since is not None, list(oh.messages)))
        return await review(r, s)

    model.review, model.error = watched, None
    await until(lambda: oh.messages)
    assert len(held) > 2 and held == [(True, True, [])] * (len(held) - 1) + [(False, True, [])]
    assert shown(r.log for r in model.reviews[failed:]) == ALL
    assert oh.messages == [("c1", RESUME)] and row(ov, tid)["paused_since"] is None
    assert actions(ov, tid).count("resumed") == 1
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_steering_a_paused_agent_on_a_part_lets_it_go_on(small):
    ov, oh, _, tid = await held_with_a_backlog(small)
    d = await ov.digest(tid)
    assert d["paused"] and d["log_stops_short"]
    await ov.decide(tid, "continue", "fine", cursor=d["cursor"])
    assert oh.messages == [] and row(ov, tid)["paused_since"] is not None
    d = await ov.digest(tid)
    await ov.decide(tid, "steer", "wrong way", "Add a test.", cursor=d["cursor"])
    assert oh.messages == [("c1", "Add a test.")] and row(ov, tid)["paused_since"] is None
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_restart_during_a_pause_keeps_the_rest_to_review(small):
    ov, oh, model, tid = await held_with_a_backlog(small)
    d = await ov.digest(tid)
    await ov.decide(tid, "continue", "fine", cursor=d["cursor"])
    await ov.shutdown()
    ov = again_on(ov, oh, model)
    await ov.resume()
    model.error = None
    await until(lambda: oh.messages)
    await spin()
    logs = [d["log"], *(r.log for r in model.reviews if "RUN: step-00" not in r.log)]
    assert shown(logs) == ALL and oh.messages == [("c1", RESUME)]
    await stop(ov, tid)
