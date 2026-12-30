"""Every run that ends has a report, what could not be read is said to be so, the list of
flagged commands stays short, and nothing is left unstopped with nobody trying."""

import asyncio
import difflib
import re

import httpx
import pytest

from overseer import report, runner
from overseer.digest import mask_private_keys, redact
from overseer.openhands import OpenHands
from overseer.report import Changes, _diff_text, compose, file_line, read_changes
from overseer.runner import START_KEY, UNSTOPPED_KEY
from overseer.supervisor import ReviewInput, SupervisorError, render_review

from conftest import decision, ev, make_config, state
from test_apply_once import closes_on_stop
from test_keeps_going import READS, WRITES, Disk, actions, after, finish, restart, until
from test_review_wait import UNREACHABLE, Model

TASK = "Create hello.py that prints hello, with a test."
UNREAD = "(could not be read)"
OLDER = "Older list, from the last review; it may be out of date:"
CLOSED = "(could not be read: the conversation was closed, and reading it can start its sandbox again)"
NOT_READ = "(could not be read: the run ended before its events were read)"
MISSED = "(what was run in the last seconds may be missing)"
WORK = [state(1, "running"), ev(2, "run", args={"command": "python hello.py"}),
        ev(3, "obs:run", extras={"metadata": {"exit_code": 0}}, content="hello")]
ASK = [ev(4, "message", args={"content": "Should I add tests?"}), state(5, "awaiting_user_input")]
PUSH = [ev(4, "run", args={"command": "git push origin main"})]
PUSH_AGAIN = [ev(6, "run", args={"command": "git push origin other"})]
ASK_LATER = [ev(7, "message", args={"content": "Should I add tests?"}), state(8, "awaiting_user_input")]
FINISH = [ev(100, "finish", args={"final_thought": "Done."}), state(101, "finished")]


def status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://oh")
    return httpx.HTTPStatusError(str(code), request=request, response=httpx.Response(code, request=request))


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    """A git call that hangs is given up after real seconds: few of them here."""
    monkeypatch.setattr(runner, "REPORT_SECONDS", 0.05, raising=False)
    monkeypatch.setattr(runner, "REPORT_DONE_SECONDS", 0.1, raising=False)


def watch_git(oh, mode="answers"):
    """How OpenHands answers about the changes. Returns the order of git calls and stops."""
    order, changes, diff, stop = [], oh.git_changes, oh.git_diff, oh.stop

    async def answer(call, *args):
        order.append(("git", args[0]))
        if mode == "fails":
            raise httpx.ConnectError("OpenHands is restarting")
        if mode == "hangs":  # until the client's own timeout, long after the report's
            await asyncio.sleep(0.3)
            raise httpx.ReadTimeout("no answer")
        if mode == "error" and call is changes:
            return None  # what the client makes of an error status
        return await call(*args)

    async def stopping(cid):
        order.append(("stop", cid))
        await stop(cid)

    oh.git_changes = lambda cid: answer(changes, cid)
    oh.git_diff = lambda cid, path: answer(diff, cid, path)
    oh.stop = stopping
    return order


def nothing_read_after_the_stop(order):
    for i, (what, cid) in enumerate(order):
        if what == "stop":
            assert ("git", cid) not in order[i:], order


def section(report: str, title: str) -> str:
    return report.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0].strip()


# ── every way a run ends ────────────────────────────────────────────────────

class Way:
    """One way for a run to end: how it is set up, and what brings the end about."""

    def __init__(self, status, outcome, decisions=(), scripts=(WORK, ASK), external=False, model=False,
                 drive=None, prepare=None, **cfg):
        self.status, self.outcome, self.drive, self.prepare = status, outcome, drive, prepare
        self.decisions = None if external else list(decisions)
        self.scripts, self.model, self.cfg = list(scripts), model, cfg


async def watching(ov, tid):
    await until(lambda: ov.runs[tid].phase == "watching" and ov.runs[tid].seen_id >= 0)


async def stopped_by_operator(ov, oh, tid):
    await watching(ov, tid)
    assert await ov.stop_task(tid)


async def decided_by_operator(ov, oh, tid):
    await asyncio.wait_for(ov.runs[tid].due_event.wait(), timeout=5)
    assert await asyncio.wait_for(ov.decide(tid, "stop", "enough"), timeout=5) is True  # no cursor needed


async def openhands_lost(ov, oh, tid):
    await watching(ov, tid)
    oh.event_errors = 10**9


async def overseer_crashes(ov, oh, tid):
    await watching(ov, tid)

    async def broken():
        raise RuntimeError("boom")

    ov.runs[tid]._poll = broken


def refuses_messages(ov, oh, model):
    async def refuse(cid, text):
        raise status_error(400)

    oh.send_message = refuse


def ignores_pauses(ov, oh, model):
    oh.pause_works = False
    model.error = UNREACHABLE


def unreachable_model(ov, oh, model):
    model.error = UNREACHABLE


WAYS = {
    "done": Way("done", "because done", [decision("done")], scripts=(WORK, FINISH)),
    "stop-decision": Way("stopped", "because stop", [decision("stop")]),
    "operator-decision": Way("stopped", "enough", external=True, drive=decided_by_operator),
    "operator-stop": Way("stopped", "stopped by operator", external=True, drive=stopped_by_operator,
                         scripts=(WORK,)),
    "runtime-limit": Way("stopped", "runtime limit (5 min)", external=True, max_runtime_minutes=5),
    "review-limit": Way("stopped", "review limit (1)", [decision("continue")] * 3,
                        scripts=(WORK + PUSH, [], PUSH_AGAIN), max_reviews=1),
    "steer-limit": Way("stopped", "steer limit (0)", [decision("steer", "again")], max_steers=0),
    "no-escalation": Way("stopped", "escalation requested but unavailable", [decision("escalate", "retry")],
                         escalation_llm_model=""),
    "reviewer-fails": Way("failed", "supervisor unavailable", [SupervisorError("unusable")] * 3),
    "openhands-lost": Way("failed", "ConnectError", external=True, drive=openhands_lost, scripts=(WORK,)),
    "crash": Way("failed", "overseer error: boom", external=True, drive=overseer_crashes, scripts=(WORK,)),
    "refused-message": Way("failed", "OpenHands refused", [decision("steer", "Add a test.")],
                           prepare=refuses_messages),
    "pause-maximum": Way("stopped", "paused for 20 min", model=True, scripts=(WORK,), prepare=unreachable_model,
                         max_pause_minutes=20),
    "pause-ignored": Way("stopped", "did not pause", model=True, scripts=(WORK, PUSH), prepare=ignores_pauses),
}


def set_up(harness, way):
    # A copy of the script: the fake serves it by taking the batches off.
    ov, oh, _, clock = harness(way.decisions, cfg=make_config(**way.cfg), scripts=[list(way.scripts)])
    model = None
    if way.model:
        ov.supervisor = model = Model(clock)
    if way.prepare:
        way.prepare(ov, oh, model)
    return ov, oh


@pytest.mark.asyncio
@pytest.mark.parametrize("disk", [False, True], ids=["database-works", "database-fails"])
@pytest.mark.parametrize("mode", ["answers", "fails", "error", "hangs"])
@pytest.mark.parametrize("name", WAYS)
async def test_every_way_of_ending_leaves_a_report(harness, name, mode, disk):
    way = WAYS[name]
    ov, oh = set_up(harness, way)
    order = watch_git(oh, mode)
    if disk:  # fails once the agent is stopped: the end waits, and is written afterwards
        broken = Disk(ov.store, WRITES + READS)
        after(oh, "stop", lambda: broken.fail(6))
    tid = ov.submit(TASK)
    if way.drive:
        await way.drive(ov, oh, tid)
    [t] = await finish(ov, tid)
    assert t["status"] == way.status and way.outcome in t["outcome"]
    assert actions(ov, tid).count("end") == 1 and oh.stopped == ["c1"]
    nothing_read_after_the_stop(order)
    if disk:
        assert broken.failed
    report = t["report"]
    assert report.startswith(f"# Task {tid}: {way.status}\n\n") and t["outcome"] in report
    for title in ("Supervisor notes", "Last review", "Steers", "Flagged commands", "Changed files"):
        assert section(report, title)
    if mode == "answers":
        assert section(report, "Changed files") == "- A hello.py" and "+print('hello')" in report
    elif mode == "hangs":  # given up on by the overseer's own limit, before the client's
        assert section(report, "Changed files") == "(could not be read: no answer in time)"
    else:
        assert section(report, "Changed files").startswith("(could not be read: ")


@pytest.mark.asyncio
async def test_the_report_has_the_last_review_the_steers_and_every_flag(harness):
    ov, oh, _, _ = harness([decision("continue", notes="first look"), decision("steer", "Add a test."),
                            decision("done", notes="tested")],
                           scripts=[[WORK + PUSH, ASK_LATER, [], FINISH]])
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    report = t["report"]
    assert section(report, "Supervisor notes") == "tested"
    assert section(report, "Last review") == "supervisor, done: because done"
    assert section(report, "Steers") == "1 of 8 sent\n- decided: because steer"
    # Flagged before the first review, which covered it long ago
    assert section(report, "Flagged commands") == "- #4 git push: git push origin main"


@pytest.mark.asyncio
async def test_a_resumed_run_has_the_flags_of_before_the_restart(harness):
    ov, oh, _, _ = harness([decision("continue")] * 3, scripts=[[WORK + PUSH]])
    tid = ov.submit(TASK)
    await until(lambda: ov.store.task(tid)["last_event_id"] >= 4)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["status"] == "done" and "git push origin main" in section(t["report"], "Flagged commands")


@pytest.mark.asyncio
async def test_a_queued_task_that_is_stopped_has_a_report(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK]])
    first, second = ov.submit(TASK), ov.submit("Second task: create bye.py.")
    await watching(ov, first)
    assert await ov.stop_task(second)
    [t] = await finish(ov, second)
    assert section(t["report"], "Changed files") == "(could not be read: no conversation was running)"
    assert "stopped by operator" in t["report"] and len(oh.created) == 1
    await stopped_by_operator(ov, oh, first)
    await finish(ov, first)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["fails", "is stopped"])
async def test_a_task_whose_conversation_never_ran_has_a_report(harness, how):
    ov, oh, _, _ = harness(None)
    if how == "fails":
        oh.fail_create = True
    else:
        oh.status["c1"] = "STARTING"
    order = watch_git(oh)
    tid = ov.submit(TASK)
    if how == "is stopped":
        await until(lambda: oh.created)
        assert await ov.stop_task(tid)
    [t] = await finish(ov, tid)
    assert t["status"] == ("failed" if how == "fails" else "stopped")
    assert t["outcome"] in t["report"] and "no conversation was running" in t["report"]
    assert not [o for o in order if o[0] == "git"]  # a stop is not held up to read an empty start


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [True, False])
async def test_an_escalation_that_fails_reports_what_was_read_before_the_old_stop(harness, answers):
    ov, oh, _, _ = harness([decision("escalate", "Fix it.")], scripts=[[WORK, ASK]])
    order = watch_git(oh, "answers" if answers else "fails")
    create = oh.create_conversation

    async def once(*a, **kw):
        if oh.created:
            raise RuntimeError("create failed")
        return await create(*a, **kw)

    oh.create_conversation = once
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "failed"
    nothing_read_after_the_stop(order)
    files = section(t["report"], "Changed files")
    assert files == "- A hello.py" if answers else files.startswith("(could not be read")


@pytest.mark.asyncio
async def test_an_end_left_without_a_status_gets_a_short_report(harness):
    ov, oh, _, _ = harness([], scripts=[[WORK]])
    tid = ov.submit(TASK)
    await watching(ov, tid)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    ov.store.add_decision(tid, "c1", "supervisor", "end", reason="done: tests pass")
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["report"].startswith(f"# Task {tid}: done\n\ntests pass\n\n")
    assert "completed at a restart" in t["report"] and "was not read" in t["report"]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["operator", "runtime"])
async def test_the_watch_over_a_failing_database_reads_before_it_stops(harness, why):
    ov, oh, _, clock = harness(None, cfg=make_config(max_runtime_minutes=5), scripts=[[WORK]])
    order = watch_git(oh)
    tid = ov.submit(TASK)
    await watching(ov, tid)
    disk = Disk(ov.store, WRITES + READS)
    disk.fail()
    await until(lambda: ov.db_waiting)
    if why == "operator":
        assert await ov.stop_task(tid)
    await until(lambda: oh.stopped)
    assert ov.db_waiting
    disk.free()
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and section(t["report"], "Changed files") == "- A hello.py"
    assert "+print('hello')" in t["report"] and oh.stopped == ["c1"]
    nothing_read_after_the_stop(order)


@pytest.mark.asyncio
async def test_a_stop_cuts_the_longer_reading_after_done_short(harness, monkeypatch):
    monkeypatch.setattr(runner, "REPORT_DONE_SECONDS", 600, raising=False)
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    changes, asked = oh.git_changes, []

    async def answers_once(cid):  # for the review; then never, and no timeout of its own
        asked.append(cid)
        if len(asked) > 1:
            await asyncio.Event().wait()
        return await changes(cid)

    oh.git_changes = answers_once
    tid = ov.submit(TASK)
    await until(lambda: len(asked) == 2)
    assert oh.stopped == []  # the report of `done` is being read
    assert await ov.stop_task(tid)
    [t] = await finish(ov, tid)
    assert t["status"] == "done" and oh.stopped == ["c1"]
    assert section(t["report"], "Changed files") == f"(could not be read: no answer in time)\n{OLDER}\n- A hello.py"


@pytest.mark.asyncio
async def test_a_diff_that_does_not_come_leaves_the_list(harness):
    ov, oh, _, _ = harness([decision("stop")], scripts=[[WORK, ASK]])
    oh.changes = [{"status": "M", "path": f"f{n}.py"} for n in range(5)]
    asked = []

    async def diff(cid, path):
        asked.append(path)
        raise httpx.ReadError("cut off")

    oh.git_diff = diff
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert len(asked) == 3 and "(5 of 5 diffs could not be read)" in t["report"]
    assert section(t["report"], "Changed files").startswith("- M f0.py\n- M f1.py")


@pytest.mark.asyncio
async def test_a_diff_that_hangs_leaves_what_was_read(harness):
    ov, oh, _, _ = harness([decision("stop")], scripts=[[WORK, ASK]])
    oh.changes = [{"status": "M", "path": "a.py"}, {"status": "M", "path": "b.py"}]
    diff = oh.git_diff

    async def second_hangs(cid, path):
        if path == "b.py":
            await asyncio.Event().wait()
        return await diff(cid, path)

    oh.git_diff = second_hangs
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert "\n## a.py\n" in t["report"] and "(1 of 2 diffs could not be read)" in t["report"]


@pytest.mark.asyncio
async def test_long_lists_and_large_files_keep_the_report_short(harness):
    ov, oh, _, _ = harness([decision("stop")], scripts=[[WORK, ASK]])
    oh.changes = [{"status": "A", "path": f"f{n}.txt"} for n in range(2000)]

    async def large(cid, path):
        return {"original": "", "modified": "x\n" * 300_000}

    oh.git_diff = large
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert "\n- A f499.txt\nand 1500 more" in t["report"] and "- A f500.txt" not in t["report"]
    assert "(too large to compare here)" in t["report"] and len(t["report"]) < 60_000


@pytest.mark.asyncio
async def test_what_cannot_be_stored_does_not_fail_the_end(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])

    async def unstorable(cid, path):  # a lone surrogate, which JSON allows and SQLite does not
        return {"original": "", "modified": "x\udcff"}

    oh.git_diff = unstorable
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "done" and "+x?" in t["report"]


@pytest.mark.asyncio
async def test_a_report_that_cannot_be_made_does_not_fail_the_end(harness, monkeypatch):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])

    def broken(*args, **kw):
        raise ValueError("unexpected")

    monkeypatch.setattr(runner, "compose", broken, raising=False)
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "done" and "could not be made" in (t["report"] or "")


# ── a list that could not be read is not "none" ─────────────────────────────

def review_prompt(files):
    return render_review(ReviewInput(task=TASK, elapsed_minutes=1, agent_state="running", notes="", log="x",
                                     changed_files=files, steers_used=0, steers_left=1, escalated=False,
                                     escalation_available=False, risky=[], error_streak=0))


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [404, 500, "null", "page", "no connection"])
async def test_an_unread_list_of_files_is_not_none(harness, answer):
    def handler(request):
        if answer == "no connection":
            raise httpx.ConnectError("refused", request=request)
        if answer == "page":
            return httpx.Response(200, text="<html>")
        # `json=None` would send no body at all, which is another case
        return httpx.Response(200, content=b"null") if answer == "null" else httpx.Response(answer, json={})

    real = OpenHands("http://oh", transport=httpx.MockTransport(handler), retry_delays=(0, 0))
    ov, oh, sup, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    oh.git_changes = real.git_changes
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert sup.reviews[0].changed_files is None
    prompt = review_prompt(sup.reviews[0].changed_files)
    assert f"<changed_files>\n{UNREAD}\n</changed_files>" in prompt
    assert t["status"] == "done" and section(t["report"], "Changed files").startswith("(could not be read: ")
    if answer == "null":  # an answer without a list, not one that is retried as unusable
        assert section(t["report"], "Changed files") == "(could not be read: OpenHands answered with an error)"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["error", "fails", "empty"])
async def test_the_digest_says_when_the_files_could_not_be_read(harness, answer):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    if answer == "empty":
        oh.changes = []
    else:
        watch_git(oh, answer)
    tid = ov.submit(TASK)
    await asyncio.wait_for(ov.runs[tid].due_event.wait(), timeout=5)
    digest = await ov.digest(tid)
    assert digest["changed_files"] == ([] if answer == "empty" else [UNREAD])
    await ov.decide(tid, "stop", "ok")
    [t] = await finish(ov, tid)
    files = section(t["report"], "Changed files")
    assert files == "(none)" if answer == "empty" else files.startswith("(could not be read")


def test_a_read_empty_list_is_still_none():
    assert "<changed_files>\n(none reported)\n</changed_files>" in review_prompt([])


# ── the list of flagged commands ────────────────────────────────────────────

def counted(listed):
    """How many flags a list stands for, those it does not name included."""
    total = 0
    for line in listed:
        if line.startswith("not listed: "):
            total += int(line.split()[2])
        else:
            head = line.split(": ", 1)[0]
            total += int(head.rsplit("(x", 1)[1].rstrip(")")) if "(x" in head else 1
    return total


def runs(commands, first=1):
    return [ev(first + n, "run", args={"command": c}) for n, c in enumerate(commands)]


@pytest.mark.asyncio
async def test_thousands_of_flags_are_listed_briefly_and_all_counted(harness):
    commands = ["git push origin main"] + [f"docker run image-{n} " + "a\n" * 100 for n in range(5000)]
    commands += ["reboot"] * 12
    ov, oh, _, _ = harness(None, scripts=[[[state(1, "running")] + runs(commands, 2)]])
    tid = ov.submit(TASK)
    await asyncio.wait_for(ov.runs[tid].due_event.wait(), timeout=5)
    digest = await ov.digest(tid)
    listed = digest["risky"]
    assert len(listed) <= 31 and sum(map(len, listed)) < 7000 and digest["review_due"]
    assert counted(listed) == len(ov.runs[tid].sig.risky) >= 5013
    assert listed[0] == f"#{len(commands) + 1} system command (x12): reboot"  # the newest
    assert "docker run image-4999" in listed[1]
    assert any(line.endswith("git push: git push origin main") for line in listed)  # not crowded out
    assert listed[-1].startswith("not listed: ") and "docker command: " in listed[-1]
    assert len(review_prompt_with(listed)) < 10_000
    await ov.decide(tid, "stop", "ok")
    [t] = await finish(ov, tid)
    flagged = section(t["report"], "Flagged commands")
    assert "system command (x12): reboot" in flagged and "not listed: " in flagged and len(flagged) < 8000


def review_prompt_with(risky):
    return render_review(ReviewInput(task=TASK, elapsed_minutes=1, agent_state="running", notes="", log="x",
                                     changed_files=[], steers_used=0, steers_left=1, escalated=False,
                                     escalation_available=False, risky=risky, error_streak=0))


def test_flags_stay_small_and_repeats_are_counted():
    from overseer.digest import FLAGS_LISTED, Flags

    flags = Flags()
    for n in range(20_000):
        flags.add([f"#{n} docker command: docker run {n}", f"#{n} system command: reboot"])
    assert all(len(kept) <= FLAGS_LISTED for kept in flags._kept.values())
    assert counted(flags.listed()) == 40_000
    assert Flags(["#1 git push: git push", "#2 git push: git push"]).listed() == ["#2 git push (x2): git push"]
    assert Flags(["#1 git push: a: b"]).listed() == ["#1 git push: a: b"] and Flags().listed() == []


# ── nothing is left unstopped with nobody trying ────────────────────────────

def cannot_stop(oh):
    real = oh.stop

    async def refused(cid):
        raise httpx.ConnectError("OpenHands is restarting")

    oh.stop = refused
    return lambda: setattr(oh, "stop", real)


@pytest.mark.asyncio
@pytest.mark.parametrize("given_up", ["out of tries", "operator stop"])
async def test_a_start_that_is_given_up_leaves_somebody_trying_to_stop_it(harness, given_up):
    ov, oh, _, _ = harness(None)
    works = cannot_stop(oh)

    async def gone(cid):  # OpenHands went away once it had started the conversation
        raise httpx.ConnectError("OpenHands is restarting")

    oh.conversation = gone
    tid = ov.submit(TASK)
    if given_up == "operator stop":
        await until(lambda: ov.store.get_meta(UNSTOPPED_KEY))
        assert await ov.stop_task(tid)
    [t] = await finish(ov, tid)
    assert t["status"] == ("failed" if given_up == "out of tries" else "stopped")
    assert oh.stopped == [] and ov.store.get_meta(UNSTOPPED_KEY) == ["c1"]
    works()
    await until(lambda: oh.stopped)
    assert oh.stopped == ["c1"]
    await until(lambda: not ov.store.get_meta(UNSTOPPED_KEY))


@pytest.mark.asyncio
async def test_a_start_without_an_answer_is_looked_for_after_the_last_task(harness):
    ov, oh, _, _ = harness(None)
    works = cannot_stop(oh)
    create = oh.create_conversation

    async def lost(*a, **kw):
        await create(*a, **kw)
        raise httpx.ReadTimeout("no answer")

    oh.create_conversation = lost
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "failed" and ov.store.get_meta(UNSTOPPED_KEY) == ["c1"]
    works()
    await until(lambda: oh.stopped)
    assert oh.stopped == ["c1"]
    await until(lambda: not ov.store.get_meta(UNSTOPPED_KEY) and not ov.store.get_meta(START_KEY))


# ── a busy agent: the list an earlier review was given ──────────────────────

async def review_is_due(ov, tid):
    await asyncio.wait_for(ov.runs[tid].due_event.wait(), timeout=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["hangs", "fails", "error"])
@pytest.mark.parametrize("files, listed", [([{"status": "A", "path": "hello.py"}], "- A hello.py"),
                                           ([], "(it was empty then)")])
async def test_an_older_list_is_shown_as_older(harness, mode, files, listed):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    oh.changes = files
    tid = ov.submit(TASK)
    await review_is_due(ov, tid)
    await ov.digest(tid)
    watch_git(oh, mode)
    assert await ov.stop_task(tid)
    [t] = await finish(ov, tid)
    why, *older = section(t["report"], "Changed files").split("\n")
    assert why.startswith("(could not be read: ") and older == [OLDER, listed]


@pytest.mark.asyncio
async def test_an_ended_run_keeps_no_list_also_from_a_digest_that_answers_late(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit(TASK)
    await review_is_due(ov, tid)
    changes, asked, answer = oh.git_changes, [], asyncio.Event()

    async def first_is_slow(cid):
        asked.append(cid)
        if len(asked) > 1:
            raise httpx.ConnectError("busy")
        await answer.wait()
        return await changes(cid)

    oh.git_changes = first_is_slow
    run = ov.runs[tid]
    digest = asyncio.create_task(ov.digest(tid))
    await until(lambda: asked)
    assert await ov.stop_task(tid)
    await finish(ov, tid)
    answer.set()
    assert (await digest)["changed_files"] == ["A hello.py"]
    assert run.seen_files is None and run.changes is None


@pytest.mark.asyncio
async def test_the_list_a_model_review_was_given_is_kept(harness):
    ov, oh, _, _ = harness([decision("stop")], scripts=[[WORK, ASK]])
    changes, asked = oh.git_changes, []

    async def once(cid):
        asked.append(cid)
        if len(asked) > 1:
            raise httpx.ConnectError("busy")
        return await changes(cid)

    oh.git_changes = once
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert section(t["report"], "Changed files") == (
        f"(could not be read: ConnectError)\n{OLDER}\n- A hello.py")


@pytest.mark.asyncio
async def test_the_list_of_an_earlier_conversation_is_not_shown(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it."), decision("stop")],
                           scripts=[[WORK, ASK], [[state(1, "running")], FINISH]])
    changes = oh.git_changes

    async def first_only(cid):
        if cid != "c1":
            raise httpx.ConnectError("busy")
        return await changes(cid)

    oh.git_changes = first_only
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert len(oh.created) == 2
    assert section(t["report"], "Changed files") == "(could not be read: ConnectError)"


@pytest.mark.asyncio
async def test_a_worse_second_reading_keeps_the_first_marked_older(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it.")], scripts=[[WORK, ASK]])
    changes, diff, stop, asked = oh.git_changes, oh.git_diff, oh.stop, []

    async def twice(cid):  # for the review, and before the first try to stop it
        asked.append(cid)
        if len(asked) > 2:
            raise httpx.ConnectError("busy")
        return await changes(cid)

    async def refused(cid):
        raise httpx.ConnectError("OpenHands is restarting")

    oh.git_changes, oh.git_diff, oh.stop = twice, diff, refused
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    oh.stop = stop
    await until(lambda: not ov.store.get_meta(UNSTOPPED_KEY))
    assert t["status"] == "failed" and len(asked) > 2
    files = section(t["report"], "Changed files")
    assert files == ("(could not be read: ConnectError)\nOlder, read at an earlier try to stop it; "
                     "the list and the diffs below may be out of date:\n- A hello.py")
    assert "+print('hello')" in t["report"]


@pytest.mark.asyncio
async def test_a_later_reading_replaces_an_earlier_one_and_is_not_marked_older(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it.")], scripts=[[WORK, ASK]])
    stop, asked = oh.stop, []

    async def numbered(cid):
        asked.append(cid)
        return [{"status": "A", "path": f"read{len(asked)}.py"}]

    async def refused(cid):
        raise httpx.ConnectError("OpenHands is restarting")

    oh.git_changes, oh.stop = numbered, refused
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    oh.stop = stop
    await until(lambda: not ov.store.get_meta(UNSTOPPED_KEY))
    assert t["status"] == "failed" and len(asked) > 2
    assert section(t["report"], "Changed files") == f"- A read{len(asked)}.py"


@pytest.mark.asyncio
async def test_a_reading_from_before_the_conversation_closed_is_marked_older(harness):
    """The first try to stop it for an escalation reads it and fails; it is closed then."""
    ov, oh, _, clock = harness([], scripts=[[WORK + PUSH]])
    ov.supervisor = model = Model(clock)
    model.error, model.answers = UNREACHABLE, [UNREACHABLE, decision("escalate", "Fix it.")]
    order, stop = watch_git(oh), oh.stop

    async def refused(cid):
        order.append(("stop", cid))
        oh.status[cid] = "STOPPED"
        raise httpx.ConnectError("OpenHands is restarting")

    oh.stop = refused
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    oh.stop = stop
    await until(lambda: not ov.store.get_meta(UNSTOPPED_KEY))
    assert t["status"] == "failed"
    nothing_read_after_the_stop(order)  # it was closed from the first try on
    assert section(t["report"], "Changed files") == (
        f"{CLOSED}\nOlder, read at an earlier try to stop it; "
        "the list and the diffs below may be out of date:\n- A hello.py")
    assert "+print('hello')" in t["report"]


# ── a conversation known to be closed is not read ───────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["STOPPED", "ERROR", 404, None])
async def test_a_paused_task_whose_conversation_closed_is_not_read(harness, answer):
    ov, oh, _, clock = harness([], scripts=[[WORK]])
    ov.supervisor = model = Model(clock)
    model.error = UNREACHABLE
    order, conversation, closed = watch_git(oh), oh.conversation, []

    async def closes(cid):
        if not closed:
            return await conversation(cid)
        if answer == 404:
            raise status_error(404)
        return None if answer is None else {"conversation_id": cid, "status": answer}

    oh.conversation = closes
    tid = ov.submit(TASK)
    await until(lambda: ov.runs[tid].pause_recorded)
    read = [o for o in order if o[0] == "git"]
    assert read  # for the review that could not be had
    closed.append(True)
    [t] = await finish(ov, tid)
    assert t["outcome"] == "OpenHands closed the conversation while the task was paused"
    later = [o for o in order if o[0] == "git"][len(read):]
    files = section(t["report"], "Changed files")
    if answer is None:  # OpenHands failed to say: not known to be closed, so it is asked
        assert later and files == "- A hello.py"
    else:
        assert not later and files == f"{CLOSED}\n{OLDER}\n- A hello.py"


@pytest.mark.asyncio
async def test_a_conversation_that_takes_no_message_is_not_read_at_the_end(harness):
    ov, oh, sup, _ = harness([decision("steer", "Add a test."), decision("done")], scripts=[[WORK, ASK]])
    order = watch_git(oh)
    refused = closes_on_stop(oh)
    after(oh, "events_since", lambda: oh.stopped.append("c1"), nth=2)  # closed from elsewhere
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "done" and len(refused) == 1
    # One read for the first review; none for the second, after the refusal, or for the report
    assert len([o for o in order if o[0] == "git" and o[1] == "c1"]) == 1 and len(sup.reviews) == 2
    assert sup.reviews[1].changed_files == [CLOSED, OLDER, "A hello.py"]
    assert section(t["report"], "Changed files") == f"{CLOSED}\n{OLDER}\n- A hello.py"


# ── what the agent did last ─────────────────────────────────────────────────

LATE = ev(200, "run", args={"command": "git push origin main"})


def then_after_stop(oh, *events):
    """What the agent still did when it was stopped: no poll has seen it."""
    stop = oh.stop

    async def stopping(cid):
        await stop(cid)
        if cid == "c1" and oh.stopped.count(cid) == 1:
            oh.served[cid].extend(events)

    oh.stop = stopping


@pytest.mark.asyncio
async def test_the_report_flags_what_was_run_up_to_the_stop(harness):
    ov, oh, _, _ = harness([decision("stop")], scripts=[[WORK, ASK]])
    then_after_stop(oh, LATE)
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert section(t["report"], "Flagged commands") == "- #200 git push: git push origin main"
    assert MISSED not in t["report"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["fails", "hangs", "stop fails"])
async def test_the_report_says_when_the_last_seconds_may_be_missing(harness, monkeypatch, how):
    monkeypatch.setattr(runner, "LAST_EVENTS_SECONDS", 0.05, raising=False)
    ov, oh, _, _ = harness([decision("stop")], scripts=[[WORK, ASK]])
    works = None
    if how == "stop fails":
        works = cannot_stop(oh)
    else:
        async def lost(cid, after_id):
            if how == "hangs":
                await asyncio.Event().wait()
            raise httpx.ConnectError("OpenHands is restarting")

        after(oh, "stop", lambda: setattr(oh, "events_since", lost))
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and t["outcome"].startswith("because stop")
    assert section(t["report"], "Flagged commands") == f"(none seen)\n{MISSED}"
    if works:
        works()
        await until(lambda: not ov.store.get_meta(UNSTOPPED_KEY))


@pytest.mark.asyncio
@pytest.mark.parametrize("starts", [True, False])
async def test_an_escalation_flags_what_the_old_agent_ran_up_to_the_stop(harness, starts):
    ov, oh, _, _ = harness([decision("escalate", "Fix it."), decision("stop")],
                           scripts=[[WORK, ASK], [[state(1, "running")], FINISH]])
    then_after_stop(oh, LATE)
    if not starts:
        create = oh.create_conversation

        async def once(*a, **kw):
            if oh.created:
                raise RuntimeError("create failed")
            return await create(*a, **kw)

        oh.create_conversation = once
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == ("stopped" if starts else "failed")
    assert section(t["report"], "Flagged commands") == "- #200 git push: git push origin main"  # once


# ── a run that is resumed ───────────────────────────────────────────────────

async def left_running(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK + PUSH]])
    tid = ov.submit(TASK)
    await watching(ov, tid)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    return ov, oh, tid


@pytest.mark.asyncio
async def test_a_resumed_run_stopped_before_its_events_are_read_does_not_say_none(harness):
    ov, oh, tid = await left_running(harness)
    oh.event_errors = 10**9
    again = restart(ov, oh)
    await again.resume()
    assert await again.stop_task(tid)  # before the run had its turn
    [t] = await finish(again, tid)
    assert section(t["report"], "Flagged commands") == NOT_READ


@pytest.mark.asyncio
async def test_a_resumed_run_says_that_flags_of_earlier_conversations_are_not_listed(harness):
    ov, oh, tid = await left_running(harness)
    ov.store.update(tid, conversations=["c0", "c1"])  # it had been escalated
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert section(t["report"], "Flagged commands").endswith(
        "\n(those of conversations before a restart are not listed)")


# ── the report stays small ──────────────────────────────────────────────────

LIMIT = 100_000  # what a report stays below, whatever goes into it


@pytest.mark.asyncio
async def test_long_names_and_reasons_leave_the_diffs_their_room(harness, monkeypatch):
    monkeypatch.setattr(runner, "REPORT_SECONDS", 5, raising=False)
    long = decision("stop", notes="n" * 200_000).model_copy(update={"reason": "r" * 100_000})
    ov, oh, _, _ = harness([long], scripts=[[WORK, ASK]])
    oh.changes = [{"status": "A", "path": f"{'d' * 4000}/{n}.txt"} for n in range(500)]

    async def diff(cid, path):
        return {"original": "", "modified": "x\n" * 1000}

    oh.git_diff = diff
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    report = t["report"]
    assert len(report) < LIMIT
    assert report.count("\n```diff\n") >= 10 and "(diffs truncated at 40000 characters)" in report
    files = section(report, "Changed files").split("\n")
    assert all(len(line) < 250 for line in files) and "characters left out ...]" in files[0]
    assert files[0].endswith("/0.txt")  # the end of a name is kept
    listed = len(files) - 1
    assert files[-1] == f"and {500 - listed} more"
    for title in ("Supervisor notes", "Last review"):
        assert "characters left out ...]" in section(report, title)
    assert "r" * 2100 not in report and "n" * 10_100 not in report


@pytest.mark.asyncio
async def test_thousands_of_empty_diffs_do_not_fill_the_report_with_headings(harness, monkeypatch):
    monkeypatch.setattr(runner, "REPORT_SECONDS", 5, raising=False)
    ov, oh, _, _ = harness([decision("stop")], scripts=[[WORK, ASK]])
    oh.changes = [{"status": "M", "path": f"f{n}.bin"} for n in range(5000)]

    async def empty(cid, path):
        return {"original": "", "modified": ""}

    oh.git_diff = empty
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert len(t["report"]) < LIMIT and "(diffs truncated at 40000 characters)" in t["report"]


# ── masked first, shortened afterwards ──────────────────────────────────────

FAKE = "Zx9" * 8


@pytest.mark.parametrize("between", [0, 1, 2, 3])
@pytest.mark.parametrize("form", ["yaml-block", "netrc"])
def test_a_diff_is_masked_by_the_whole_file_not_by_the_lines_around_a_change(form, between):
    """The change is `between` lines below the value."""
    head = {"yaml-block": "password: |\n" + "  first\n" * 5 + f"  {FAKE}\n",
            "netrc": f"machine host.example.com\nlogin me\npassword {FAKE}\n"}[form]
    old = head + "  same\n" * between + "before: 1\n"
    new = head + "  same\n" * between + "after: 1\n"
    diff = _diff_text({"original": old, "modified": new}, "f")
    assert "Zx9" not in diff and "\n-before: 1\n+after: 1\n" in diff


@pytest.mark.parametrize("options", [2, 3, 6])
def test_a_diff_is_masked_by_lines_that_follow_it_too(options):
    command = (f"echo {FAKE} |\n  docker login -u me \\\n" + "  -q \\\n" * options
               + "  --password-stdin\n")
    diff = _diff_text({"original": "# before\n" + command, "modified": "# after\n" + command}, "f")
    assert "Zx9" not in diff and "\n-# before\n+# after\n echo [redacted] |\n" in diff


def test_a_changed_value_shows_as_a_change_without_the_value():
    old, new = f"password: |\n  {FAKE}old\n", f"password: |\n  {FAKE}new\n"
    diff = _diff_text({"original": old, "modified": new}, "f")
    assert "Zx9" not in diff and "\n-  [redacted]\n+  [redacted]\n" in diff


def test_a_context_line_is_masked_if_only_the_new_file_masks_it():
    rest = "  first\n" * 5 + f"  {FAKE}\nbefore: 1\n"
    new = "password: |\n" + rest.replace("before", "after")
    diff = _diff_text({"original": "notes: |\n" + rest, "modified": new}, "f")
    assert "Zx9" not in diff and "\n   [redacted]\n-before: 1\n+after: 1\n" in diff


def test_the_first_line_of_a_file_is_masked_as_any_other():
    old = f"--password {FAKE}\nbefore\n"
    diff = _diff_text({"original": old, "modified": old.replace("before", "after")}, "f")
    assert "Zx9" not in diff and " --password [redacted]\n-before\n+after\n" in diff


def test_a_masked_line_of_a_diff_keeps_what_stands_behind_the_value():
    new = f'a = {{"api_key": "{FAKE}"}}\n'
    assert '\n+a = {"api_key": [redacted]}\n' in _diff_text({"original": "", "modified": new}, "f")


@pytest.mark.parametrize("separator", ["\u2028", "\x0c", "\r"])
def test_a_masked_line_break_within_a_value_does_not_shift_the_diff(separator):
    head = f'a = 1\npassword="{FAKE}{separator}{FAKE}"\n'
    diff = _diff_text({"original": head + "end = 1\n", "modified": head + "end = 2\n"}, "f")
    assert "Zx9" not in diff and "\n-end = 1\n+end = 2\n" in diff


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [f"a\npassword: |\n  {FAKE}", f"a\npass: {FAKE}", f"password:\n{FAKE}"],
                         ids=["by-the-line-above", "by-its-line-start", "by-one-line-only"])
async def test_a_file_name_is_masked_before_and_after_it_is_put_on_one_line(path):
    class OH:
        async def git_changes(self, cid):
            return [{"status": "A", "path": path}]

        async def git_diff(self, cid, p):
            return {"original": "", "modified": "x = 1\n"}

    got = Changes("c1")
    await read_changes(OH(), got)
    [(shown, diff)] = got.diffs
    line = file_line(got.files[0])
    assert "Zx9" not in shown + diff + line and "[redacted]" in shown and "[redacted]" in line
    assert "\n" not in shown + line


def steers_of(reason: str) -> str:
    records = [{"source": "supervisor", "action": "steer", "reason": reason, "notes": ""}]
    report = compose("t1", "done", "ok", {"steers": 1, "notes": ""}, records, 8, [], "", None, "not read", None)
    return section(report, "Steers")


# The line keeps the first 200 and the last 100 characters of a long reason
@pytest.mark.parametrize("before, after", [(180, 600), (190, 600), (285, 600), (295, 600),
                                           (600, 70), (600, 85), (600, 95)])
def test_a_long_reason_of_a_steer_is_masked_and_says_that_it_was_cut(before, after):
    line = steers_of("r" * before + f" token={FAKE} " + "s" * after)
    assert "Zx9" not in line and "characters left out ...]" in line and len(line) < 400


def test_a_short_reason_of_a_steer_is_whole():
    assert steers_of("r" * 300).endswith("\n- decided: " + "r" * 300)


def changed_lines(diff: str) -> list[str]:
    return [line for line in diff.splitlines()[2:] if line[:1] in "+-"]


# One line that the two files mask in two ways, or one masks and one does not
ONE_LINE = [f"token=abc {FAKE}", f"api_key=q {FAKE}", f"https://u:pw@h.example {FAKE}"]


@pytest.mark.parametrize("line", ONE_LINE)
@pytest.mark.parametrize("plain, key", [("other:", "password: |"), ("notes: |", "secret: |"), ("x: |", "password: |"),
                                        (None, "password: |")])
@pytest.mark.parametrize("backwards", [False, True])
def test_an_unchanged_line_shows_no_more_than_either_file_does(line, plain, key, backwards):
    sides = [f"{plain}\n  {line}\n" if plain else f"  {line}\n", f"{key}\n  {line}\n"]
    original, modified = sides[::-1] if backwards else sides
    diff = _diff_text({"original": original, "modified": modified}, "f")
    assert "Zx9" not in diff and "\n   [redacted]\n" in diff and changed_lines(diff)


@pytest.mark.parametrize("separator", ["\x0c", "\r", "\u2028", "\x0b", "\x1c", "\x85"])
@pytest.mark.parametrize("backwards", [False, True])
def test_a_line_that_stands_in_both_files_shows_the_same_in_each(separator, backwards):
    sides = [f"  {FAKE}\nq: 1\n", f'password: |\n  {FAKE}\nq: 2\npassword="x1x1x1x1{separator}y"\n']
    original, modified = sides[::-1] if backwards else sides
    assert "Zx9" not in _diff_text({"original": original, "modified": modified}, "f")


@pytest.mark.parametrize("backwards", [False, True])
def test_a_moved_line_shows_the_same_where_it_was_and_where_it_is(backwards):
    sides = [f"  {FAKE}\nq: 1\nr: 2\ns: 3\nt: 4\n", f"q: 1\nr: 2\ns: 3\nt: 4\npassword: |\n  {FAKE}\n"]
    original, modified = sides[::-1] if backwards else sides
    diff = _diff_text({"original": original, "modified": modified}, "f")
    assert "Zx9" not in diff and {line[0] for line in changed_lines(diff)} == {"-", "+"}


@pytest.mark.parametrize("separator", ["\x0c", "\r", "\u2028", " "])
@pytest.mark.parametrize("old, new", [("Zx9a{s}Zx9b", "Zx9c{s}Zx9b"), ("Zx9a{s}Zx9b", "Zx9a{s}Zx9c")])
def test_a_change_within_a_masked_value_shows_as_a_change(separator, old, new):
    old, new = (f'password="{value.format(s=separator) * 3}"\n' for value in (old, new))
    diff = _diff_text({"original": old, "modified": new}, "f")
    assert "Zx9" not in diff and {line[0] for line in changed_lines(diff)} == {"-", "+"}


def test_a_blank_line_of_a_diff_stays_blank():
    """Also one between form feeds, in a line whose other parts are blanked."""
    old = 'password="x1x1\x0c\x0cx2x2"\nq: 1\n\n'
    diff = _diff_text({"original": old, "modified": old.replace("q: 1", "q: 2")}, "f")
    assert "\n [redacted]\x0c \x0c [redacted]\n-q: 1\n+q: 2\n \n" in diff


def test_an_added_first_line_is_masked_as_any_other():
    diff = _diff_text({"original": "a\n", "modified": f"--password {FAKE}\na\n"}, "f")
    assert "\n+--password [redacted]\n" in diff


def test_a_diff_whose_lines_no_longer_match_is_left_out(monkeypatch):
    monkeypatch.setattr(report, "redact", lambda text: text.replace("\n", "", 1))
    with pytest.raises(ValueError):
        _diff_text({"original": "a\nb\n", "modified": "a\nc\n"}, "f")


# Every kind of value the masking knows, "@" standing for the value
FORMS = [
    "https://u:@@h.example/x", "git clone https://@@h.example/r", "Authorization: Bearer @",
    "authorization: token @", "Cookie: sid=@; a=1", "machine h.example.com login u password @",
    "machine h.example.com\nlogin u\npassword @", "login u\npassword @",
    "echo @ |\n docker login -u u \\\n  -q \\\n  --password-stdin", "docker login --password-stdin <<< @",
    "docker login -u u -p @", "redis-cli -a @ ping", "REDISCLI_AUTH=@ redis-cli", "openssl x -passin pass:@",
    "t eyJ@.@.@", "ghp_@", "API_KEY=@", "password: @", '{"client_secret": "@"}', "PASS=@", "pass: @",
    "sshpass -p @ ssh h", "--password @", "curl -u me:@ h", "mysql -p@ db", "password: |\n  @\n  more",
    "-----BEGIN PRIVATE KEY-----\n@@\n-----END PRIVATE KEY-----", "token=abc @",
    'echo "-----BEGIN PRIVATE KEY-----"\necho @@ >> key', "x basic @", "Set-Cookie: sid=@; Path=/",
    "machine h.example.com password @", "machine host password @", "echo @ | docker login -u u --password-stdin",
    "redis-cli --pass @", 'openssl x -passin "pass:@"', "openssl x -passout 'pass:@'", "sk-@", '"pass": "@"',
    's = "{\\"token\\": \\"@\\"}"',
]


def generated():
    """Each form added, removed, near a change, under a key that changes, beside a second
    value, and with other line breaks."""
    for form in FORMS:
        whole = form.replace("@", FAKE)
        block = "".join(f"  {line}\n" for line in whole.split("\n"))
        for text in (whole, *(f"c{s}{whole}{s}c" for s in "\x0c\r\u2028"), whole.replace("\n", "\x0c"),
                     form.replace("@", f'"{FAKE}\x0c{FAKE}"', 1).replace("@", FAKE), whole.replace("\n", "\r\n")):
            yield "a: 1\n", f"a: 1\n{text}\n"
            yield f"a: 1\n{text}\n", "a: 1\n"
            for gap in ("", "c\nc\n"):
                yield f"{text}\n{gap}before\n", f"{text}\n{gap}after\n"
                yield f"before\n{gap}{text}\n", f"after\n{gap}{text}\n"
        for plain, key in (("other:", "password: |"), ("notes: |", "secret: |")):
            yield f"{plain}\n{block}z: 1\n", f"{key}\n{block}z: 2\n"
            yield f"{key}\n{block}z: 1\n", f"{plain}\n{block}z: 2\n"
        yield f"  {whole}\nq\n", f"q\npassword: |\n  {whole}\n"
        yield "a\n" + whole, "b\n" + whole
        for line in (f"  {whole} {FAKE}\n", f"  {FAKE} {whole}\n"):
            yield line, "password: |\n" + line
            yield "secret: |\n" + line, line


def masked_as_one_text(original: str, modified: str) -> str:
    original, modified = mask_private_keys(original, modified)
    return redact("".join(difflib.unified_diff(original.splitlines(keepends=True), modified.splitlines(keepends=True),
                                               fromfile="a/f", tofile="b/f")))


def test_a_diff_shows_nothing_that_masking_it_as_one_text_hides():
    for original, modified in generated():
        diff = _diff_text({"original": original, "modified": modified}, "f")
        allowed = [line.lstrip(" +-\t").rstrip() for line in masked_as_one_text(original, modified).splitlines()]
        for line in diff.splitlines()[2:]:
            if "Zx9" not in line:
                continue
            # what is shown of the line is in the other form too, mask for mask or in the clear
            parts = re.split(r"\[redacted[^\]]*\]", line.lstrip(" +-\t").rstrip())
            assert any(re.fullmatch(".*?".join(map(re.escape, parts)), other) for other in allowed), (
                original, modified, line)
        assert changed_lines(diff), (original, modified)
