"""A conversation that stops without saying so: an OpenHands that is killed writes no last
event, and afterwards reads the conversation as STOPPED. A working agent that is quiet is
asked after, and its run ends when the conversation reads closed a second time with nothing
new in between."""

import asyncio

import httpx
import pytest

from overseer import runner
from overseer.supervisor import render_review

from conftest import decision, ev, make_config, state
from test_keeps_going import actions, after, finish, restart, until
from test_report_always import CLOSED, OLDER, PUSH, TASK, section, status_error, watch_git, watching
from test_review_wait import UNREACHABLE, Model

CLOSED_REASON = "OpenHands closed the conversation"
# A command that has not come back: the log ends with the agent running it.
BUSY = [state(1, "running"), ev(2, "run", args={"command": "make test"})]


class Conversation:
    """What OpenHands answers about a conversation's status, and when it was asked."""

    def __init__(self, oh, clock, *answers):
        self.answers, self.asked, self.clock = list(answers), [], clock
        oh.conversation = self.ask
        self.running = True  # until the overseer watches: a start waits for RUNNING

    async def ask(self, cid):
        if self.running:
            return {"conversation_id": cid, "status": "RUNNING"}
        self.asked.append(self.clock())
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if answer in (404, 410, 500):
            raise status_error(answer)
        if isinstance(answer, Exception):
            raise answer
        if answer == "null":
            return None
        if answer == "no status":
            return {"conversation_id": cid}
        return {"conversation_id": cid, "status": answer}


async def start(harness, *answers, decisions=None, scripts=(BUSY,), cfg=None):
    """A run that is being watched; from then on its status reads as `answers`, the last of
    which stays."""
    ov, oh, sup, clock = harness(decisions, cfg=make_config(**(cfg or {})), scripts=[list(scripts)])
    status = Conversation(oh, clock, *answers)
    tid = ov.submit(TASK)
    await watching(ov, tid)
    status.running = False
    return ov, oh, sup, clock, status, tid


def apart(times):
    return all(later - earlier >= 60 for earlier, later in zip(times, times[1:]))


async def still_running(ov, tid, clock, seconds=1000):
    until_then = clock() + seconds
    await until(lambda: clock() >= until_then or ov.runs[tid].ended)
    assert not ov.runs[tid].ended, ov.store.task(tid)["outcome"]


async def stop(ov, tid):
    assert await ov.stop_task(tid)
    [t] = await finish(ov, tid)
    assert t["outcome"] == "stopped by operator"
    return t


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["STOPPED", "ARCHIVED", "ERROR", 404, 410])
@pytest.mark.parametrize("external", [False, True], ids=["bedrock", "external"])
async def test_a_conversation_that_stopped_silently_ends_the_run(harness, external, answer):
    decisions = None if external else [decision("continue")] * 5
    ov, oh, _, clock, status, tid = await start(harness, answer, decisions=decisions)
    order, began = watch_git(oh), clock()
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and t["outcome"] == CLOSED_REASON
    assert clock() - began < 200 and len(status.asked) == 2 and apart(status.asked)
    assert actions(ov, tid).count("end") == 1 and oh.messages == [] and len(oh.created) == 1
    assert oh.stopped == ["c1"] and not [o for o in order if o[0] == "git"]
    assert section(t["report"], "Changed files") == CLOSED


@pytest.mark.asyncio
async def test_the_report_of_a_silent_stop_has_the_list_of_the_last_review(harness):
    ov, oh, sup, clock, status, tid = await start(
        harness, "STOPPED", decisions=[decision("continue")], scripts=(BUSY + PUSH,))
    [t] = await finish(ov, tid)
    assert t["outcome"] == CLOSED_REASON and len(sup.reviews) == 1
    assert section(t["report"], "Changed files") == f"{CLOSED}\n{OLDER}\n- A hello.py"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["RUNNING", "STARTING", "null", "no status", None])
async def test_a_quiet_agent_whose_conversation_is_not_closed_goes_on(harness, answer):
    """RUNNING is a long command; null is also what OpenHands answers when it fails."""
    ov, oh, _, clock, status, tid = await start(harness, answer)
    await still_running(ov, tid, clock)
    assert len(status.asked) >= 10 and apart(status.asked)
    await stop(ov, tid)


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["RUNNING", "STARTING", "null"])
async def test_closed_once_is_not_closed(harness, then):
    ov, oh, _, clock, status, tid = await start(harness, "STOPPED", then, "STOPPED", then)
    await still_running(ov, tid, clock)
    assert len(status.asked) >= 4
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_failed_request_neither_confirms_nor_denies_closed(harness):
    ov, oh, _, _, status, tid = await start(harness, "STOPPED", 500, "STOPPED")
    [t] = await finish(ov, tid)
    assert t["outcome"] == CLOSED_REASON and len(status.asked) == 3 and apart(status.asked)


def late_event(oh, cid):
    oh.served[cid].append(ev(3, "obs:run", extras={"metadata": {"exit_code": 0}}, content="ok"))


@pytest.mark.asyncio
async def test_an_event_between_the_two_checks_starts_the_count_again(harness):
    ov, oh, _, clock, status, tid = await start(harness, "STOPPED")
    events, written = oh.events_since, []

    async def with_a_late_event(cid, after_id):
        if status.asked and not written and clock() >= status.asked[0] + 30:
            written.append(late_event(oh, cid))
        return await events(cid, after_id)

    oh.events_since = with_a_late_event
    [t] = await finish(ov, tid)
    assert t["outcome"] == CLOSED_REASON and written and len(status.asked) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("request_number", [1, 2])
async def test_the_events_are_read_again_after_a_closed_answer(harness, request_number):
    """One written while the status was asked for is seen before anything is made of it."""
    ov, oh, _, _, status, tid = await start(harness, "STOPPED")
    ask = status.ask

    async def writes_while_asked(cid):
        answer = await ask(cid)
        if len(status.asked) == request_number:
            late_event(oh, cid)
        return answer

    oh.conversation = writes_while_asked
    [t] = await finish(ov, tid)
    assert t["outcome"] == CLOSED_REASON and len(status.asked) == request_number + 2


@pytest.mark.asyncio
async def test_events_keep_a_working_agent_from_being_asked_after(harness):
    steps = [[ev(n, "run", args={"command": f"step {n}"})] for n in range(3, 60)]
    ov, oh, _, clock, status, tid = await start(harness, "STOPPED", scripts=(BUSY, *steps))
    await still_running(ov, tid, clock, 500)  # an event every 15 s
    assert status.asked == []
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_an_idle_agent_is_left_to_its_review(harness):
    ov, oh, _, clock, status, tid = await start(
        harness, "STOPPED", scripts=(BUSY + [state(3, "awaiting_user_input")],))
    await still_running(ov, tid, clock)
    assert status.asked == []
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_no_review_is_bought_for_a_conversation_that_reads_closed(harness):
    ov, oh, sup, _, _, tid = await start(harness, "STOPPED", decisions=[decision("continue")] * 5,
                                         cfg={"review_seconds": 90})
    [t] = await finish(ov, tid)
    assert t["outcome"] == CLOSED_REASON and sup.reviews == []


@pytest.mark.asyncio
async def test_the_review_that_is_out_is_cancelled(harness):
    ov, oh, _, clock = harness([], scripts=[[BUSY + PUSH]])
    ov.supervisor = model = Model(clock)
    model.hang = True
    status = Conversation(oh, clock, "STOPPED")
    tid = ov.submit(TASK)
    await watching(ov, tid)
    status.running = False
    [t] = await finish(ov, tid)
    assert t["outcome"] == CLOSED_REASON and len(model.reviews) == model.cancelled == 1
    assert actions(ov, tid).count("end") == 1


@pytest.mark.asyncio
async def test_an_operators_decision_still_wins(harness):
    ov, oh, _, _, status, tid = await start(harness, "STOPPED")
    await until(lambda: status.asked)
    assert await asyncio.wait_for(ov.decide(tid, "stop", "enough"), timeout=5) is True
    [t] = await finish(ov, tid)
    assert t["outcome"] == "enough" and actions(ov, tid).count("end") == 1
    assert section(t["report"], "Changed files") == CLOSED  # it was seen closed: not read


@pytest.mark.asyncio
async def test_a_run_resumed_after_both_were_restarted_is_ended(harness):
    ov, oh, _, _ = harness(None, scripts=[[BUSY]])
    tid = ov.submit(TASK)
    await watching(ov, tid)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    oh.status["c1"] = "STOPPED"
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["outcome"] == CLOSED_REASON and len(oh.created) == 1 and oh.messages == []


@pytest.mark.asyncio
async def test_a_message_that_is_being_delivered_is_not_cut_short(harness):
    ov, oh, sup, _ = harness([decision("steer", "Do not push."), decision("done")], scripts=[[BUSY + PUSH]])
    status = Conversation(oh, ov.clock, "STOPPED")
    oh.message_errors = 4  # tried again for 7 minutes, the agent quiet all the while
    before = []

    def arrived():
        before.extend(status.asked)
        status.answers = ["RUNNING"]

    after(oh, "send_message", arrived)
    tid = ov.submit(TASK)
    await watching(ov, tid)
    status.running = False
    await until(lambda: oh.messages)
    assert before == [] and not ov.runs[tid].ended
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_run_the_overseer_paused_is_not_ended_as_closed_while_quiet(harness):
    """Its pause is not reported, and a message was refused by the closed conversation and
    dropped: the run ends for its pause, not as one OpenHands closed while it was quiet."""
    ov, oh, _, clock = harness([], scripts=[[BUSY + PUSH]])
    ov.supervisor = model = Model(clock)
    model.error, model.answers = UNREACHABLE, [UNREACHABLE, decision("steer", "Do not push.")]
    oh.pause_works = False

    async def refused(cid, text):
        oh.status[cid] = "STOPPED"
        raise status_error(500)

    oh.send_message = refused
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert "discarded" in actions(ov, tid) and oh.status["c1"] == "STOPPED"  # it was refused
    assert t["outcome"] != CLOSED_REASON


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["RUNNING", "STARTING"])
async def test_a_closed_conversation_that_runs_again_is_read_again(harness, then):
    ov, oh, _, _, status, tid = await start(harness, "STOPPED", then)
    order = watch_git(oh)
    await until(lambda: len(status.asked) >= 2)
    t = await stop(ov, tid)
    assert ("git", "c1") in order
    assert section(t["report"], "Changed files") == "- A hello.py"


@pytest.mark.asyncio
async def test_a_closed_conversation_that_takes_a_message_is_read_again(harness):
    ov, oh, _, _, status, tid = await start(harness, "STOPPED", "null")  # null says neither
    order = watch_git(oh)
    await until(lambda: status.asked)
    assert ov.runs[tid].closed == "c1"
    cursor = (await ov.digest(tid))["cursor"]
    assert await ov.decide(tid, "steer", "go on", "Add a test.", cursor=cursor) is False
    assert oh.messages == [("c1", "Add a test.")]
    t = await stop(ov, tid)
    assert ("git", "c1") in order
    assert section(t["report"], "Changed files") == "- A hello.py"


# ── the changed files of a digest or review ─────────────────────────────────

NOT_READ = [CLOSED]  # the one entry without an earlier list


async def closed_with(harness, older, then="null"):
    """A watched run whose conversation reads closed once; `older` was read of it before."""
    ov, oh, _, clock, status, tid = await start(harness, "STOPPED", then)
    if older is not None:
        oh.changes = older
        await ov.digest(tid)
    await until(lambda: status.asked)
    assert ov.runs[tid].closed == "c1"
    return ov, oh, clock, status, tid


@pytest.mark.asyncio
@pytest.mark.parametrize("older, entries", [
    (None, NOT_READ),
    ([{"status": "A", "path": "hello.py"}], [CLOSED, OLDER, "A hello.py"]),
    ([], [CLOSED, OLDER, "(it was empty then)"]),
], ids=["none-read", "older-list", "older-empty"])
async def test_a_digest_does_not_read_a_closed_conversation(harness, older, entries):
    ov, oh, _, _, tid = await closed_with(harness, older)
    order = watch_git(oh)
    assert (await ov.digest(tid))["changed_files"] == entries
    assert (await ov.digest(tid, wait=0.01))["changed_files"] == entries
    assert order == []
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_digest_does_not_show_the_list_of_another_conversation(harness):
    ov, _, _, _, tid = await closed_with(harness, None)
    ov.runs[tid].seen_files = ("c0", ["- A other.py"])
    assert (await ov.digest(tid))["changed_files"] == NOT_READ
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_digest_reads_a_conversation_that_runs_again(harness):
    ov, oh, _, status, tid = await closed_with(harness, None, then="RUNNING")
    order = watch_git(oh)
    await until(lambda: len(status.asked) >= 2)
    assert (await ov.digest(tid))["changed_files"] == ["A hello.py"] and order == [("git", "c1")]
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_conversation_that_takes_an_operators_message_is_read_again(harness):
    ov, oh, _, _, tid = await closed_with(harness, None)
    order = watch_git(oh)
    assert await ov.message(tid, "go on")
    assert (await ov.digest(tid))["changed_files"] == ["A hello.py"] and order == [("git", "c1")]
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_review_of_a_closed_conversation_says_that_its_files_were_not_read(harness):
    ov, oh, sup, _, status, tid = await start(
        harness, "STOPPED", "null", decisions=[decision("continue")] * 40, cfg={"review_seconds": 30})
    order = watch_git(oh)
    await until(lambda: status.asked)
    read, reviews = len(order), len(sup.reviews)
    assert sup.reviews[0].changed_files == ["A hello.py"]
    await until(lambda: len(sup.reviews) > reviews)
    assert len(order) == read
    files = sup.reviews[-1].changed_files
    assert files == [CLOSED, OLDER, "A hello.py"]
    assert f"<changed_files>\n- {CLOSED}\n- {OLDER}\n- A hello.py\n</changed_files>" in render_review(sup.reviews[-1])
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_refused_message_does_not_make_a_closed_conversation_read_again(harness):
    ov, oh, _, _, tid = await closed_with(harness, None)

    async def refused(cid, text):
        raise status_error(500)

    oh.send_message = refused
    order = watch_git(oh)
    with pytest.raises(httpx.HTTPStatusError):
        await ov.message(tid, "go on")
    assert (await ov.digest(tid))["changed_files"] == NOT_READ and order == []
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_message_to_another_conversation_leaves_the_closed_one_closed(harness):
    ov, _, _, _, tid = await closed_with(harness, None)
    ov.runs[tid].closed = "c0"  # an earlier one of the task; the message goes to c1
    assert await ov.message(tid, "go on") and ov.runs[tid].closed == "c0"
    await stop(ov, tid)


@pytest.mark.asyncio
@pytest.mark.parametrize("total, name", [(1000, "f{}.py"), (300, "x" * 190 + "{}.py")],
                         ids=["by-number", "by-length"])
async def test_a_review_counts_every_file_hidden_of_an_older_list_that_was_cut(harness, total, name):
    ov, oh, sup, _, status, tid = await start(
        harness, "STOPPED", "null", decisions=[decision("continue")] * 40, cfg={"review_seconds": 30})
    oh.changes = [{"status": "A", "path": name.format(n)} for n in range(total)]
    await until(lambda: status.asked)
    reviews = len(sup.reviews)
    await until(lambda: len(sup.reviews) > reviews)
    prompt = render_review(sup.reviews[-1])
    assert OLDER in prompt
    # 60 entries are kept: the note, the heading and 58 files
    assert f"\nand {total - 58} more\n</changed_files>" in prompt
    await stop(ov, tid)


# ── the status that cannot be had ───────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("error", [500, httpx.ConnectError("OpenHands is restarting")], ids=["500", "no connection"])
@pytest.mark.parametrize("poll", [15, 120], ids=["poll-15", "every-poll-asks"])
async def test_a_status_that_cannot_be_read_does_not_end_the_run(harness, error, poll):
    ov, oh, _, clock, status, tid = await start(harness, error, cfg={"poll_seconds": poll})
    await still_running(ov, tid, clock, 3000)
    assert len(status.asked) > runner.MAX_OPENHANDS_ERRORS
    await stop(ov, tid)


@pytest.mark.asyncio
@pytest.mark.parametrize("poll", [15, 45, 120])
async def test_a_status_that_fails_does_not_keep_the_reviews_from_being_made(harness, poll):
    ov, oh, sup, clock, status, tid = await start(
        harness, 500, decisions=[decision("continue")] * 20,
        cfg={"poll_seconds": poll, "review_seconds": 400})
    await still_running(ov, tid, clock, 3000)
    assert status.asked and sup.reviews
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_failing_status_does_not_add_to_earlier_failures(harness):
    ov, oh, _, clock, status, tid = await start(harness, httpx.ConnectError("refused"))
    oh.event_errors = runner.MAX_OPENHANDS_ERRORS - 1
    await until(lambda: status.asked or ov.runs[tid].ended)
    await still_running(ov, tid, clock, 300)
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_status_that_does_not_come_does_not_hold_up_a_stop(harness, monkeypatch):
    monkeypatch.setattr(runner, "STATUS_TIMEOUT", 0.05, raising=False)
    ov, oh, _, clock, status, tid = await start(harness, "RUNNING")
    asked = []

    async def never(cid):
        asked.append(cid)
        await asyncio.Event().wait()

    oh.conversation = never
    await until(lambda: asked)
    t = await stop(ov, tid)
    assert t["status"] == "stopped" and oh.stopped == ["c1"]
