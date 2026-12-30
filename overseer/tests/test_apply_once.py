"""A decision is carried out once: a restart does not send a message twice, a delivery that
fails is tried again without a new review, and what a damaged database, a failed database or
a run that ends early used to leave behind."""

import asyncio
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from overseer.api import create_app
from overseer.digest import is_sent_message
from overseer.runner import (MAX_OPENHANDS_ERRORS, MODEL_KEY, RESUME, START_KEY, SWAP_KEY, UNSTOPPED_KEY,
                             Overseer)
from overseer.store import Store
from overseer.supervisor import ModelRefused

from conftest import FakeSupervisor, decision, ev, make_config, run_task, state
from test_keeps_going import (LOCAL, READS, WRITES, Disk, actions, after, finish, restart, until,
                              watch_creates)
from test_review_wait import UNREACHABLE, Model, paused, spin, stop

TASK = "Create hello.py that prints hello, with a test."
TEXT = "Add a test."
WORK = [state(1, "running"), ev(2, "run", args={"command": "python hello.py"}),
        ev(3, "obs:run", extras={"metadata": {"exit_code": 0}}, content="hello")]
ASK = [ev(4, "message", args={"content": "Should I add tests?"}), state(5, "awaiting_user_input")]
PUSH = [ev(8, "run", args={"command": "git push origin main"})]
RESUMED = [state(6, "running"), ev(7, "run", args={"command": "pytest"})]
FINISH = [ev(9, "finish", args={"final_thought": "Done."}), state(10, "finished")]
ASKED = [WORK, ASK, [], [], RESUMED, FINISH]  # asks, waits, goes on


def status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://oh")
    return httpx.HTTPStatusError(str(code), request=request, response=httpx.Response(code, request=request))


def sends_fail(oh, error, times=10**9, taken=False):
    """The next `times` messages raise; with `taken`, OpenHands has them all the same."""
    send, tried = oh.send_message, []

    async def failing(cid, text):
        if len(tried) < times:
            tried.append(text)
            if taken:
                await send(cid, text)
            raise error
        await send(cid, text)

    oh.send_message = failing
    return tried


def cut_off_send(oh, taken: bool) -> asyncio.Event:
    """The next message never gets its answer: OpenHands has it (`taken`) or not."""
    send, reached = oh.send_message, asyncio.Event()

    async def hanging(cid, text):
        oh.send_message = send
        if taken:
            await send(cid, text)
        reached.set()
        await asyncio.Event().wait()

    oh.send_message = hanging
    return reached


async def cut_off_at(ov, oh, where):
    """Have the next message's way stop `where`; returns a wait for getting there."""
    if where in ("not-taken", "taken"):
        reached = cut_off_send(oh, where == "taken")
        return reached.wait
    update, send, sent, hit = ov.store.update, oh.send_message, [], []

    async def sending(cid, text):
        await send(cid, text)
        sent.append(text)

    def failing(tid, **fields):
        # "before": the record of the message to be sent. "unrecorded": that it was sent.
        if (where == "before" and fields.get("delivery")) or (where == "unrecorded" and sent):
            hit.append(fields)
            raise sqlite3.OperationalError("database or disk is full")
        return update(tid, **fields)

    oh.send_message, ov.store.update = sending, failing

    async def there():
        await until(lambda: hit and ov.db_waiting)
        ov.store.update = update

    return there


WHERE = ["before", "not-taken", "taken", "unrecorded"]


# ── O6: a restart while a message is being sent ─────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("where", WHERE)
async def test_a_restart_sends_a_steer_once(harness, where):
    ov, oh, _, _ = harness([decision("steer", TEXT)], scripts=[ASKED])
    there = await cut_off_at(ov, oh, where)
    tid = ov.submit(TASK)
    await asyncio.wait_for(there(), timeout=5)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["status"] == "done" and t["delivery"] is None and actions(again, tid).count("end") == 1
    if where == "before":  # nothing on disk says there is a message: the run is reviewed again
        assert oh.messages == [] and t["steers"] == 0 and len(again.supervisor.reviews) >= 1
        return
    assert oh.messages == [("c1", TEXT)] and t["steers"] == 1
    assert actions(again, tid)[:2] == ["steer", "retry" if where == "not-taken" else "delivered"]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", WHERE)
async def test_a_restart_sends_the_message_that_ends_a_pause_once(harness, where):
    ov, oh, _, clock = harness([], scripts=[[WORK, PUSH]])
    ov.supervisor = model = Model(clock)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    there = await cut_off_at(ov, oh, where)
    model.error = None
    await asyncio.wait_for(there(), timeout=5)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    again = restart(ov, oh)
    again.supervisor = model
    await again.resume()
    await until(lambda: ov.store.task(tid)["delivery"] is None and ov.store.task(tid)["paused_since"] is None)
    await spin()
    t = ov.store.task(tid)
    assert oh.messages == [("c1", RESUME)] and t["steers"] == 0 and t["status"] == "running"
    assert t["paused_total"] > 0 and "resumed" in actions(again, tid)
    await stop(again, tid)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["not-taken", "taken", "unrecorded"])
async def test_a_restart_sends_an_operators_message_once(harness, where):
    ov, oh, _, clock = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit(TASK)
    d = await ov.digest(tid, wait=5)
    there = await cut_off_at(ov, oh, where)
    request = asyncio.create_task(ov.decide(tid, "steer", "it asked", TEXT, cursor=d["cursor"]))
    await asyncio.wait_for(there(), timeout=5)
    request.cancel()  # the request dies with the process
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    again = Overseer(ov.cfg, ov.store, oh, None, ov.mint_token, clock=clock, sleep=clock.sleep)
    await again.resume()
    await until(lambda: ov.store.task(tid)["delivery"] is None)
    t = ov.store.task(tid)
    assert oh.messages == [("c1", TEXT)] and t["steers"] == 1 and t["reviews"] == 1
    await stop(again, tid)


@pytest.mark.asyncio
async def test_a_restart_at_any_store_call_counts_what_was_sent(harness):
    """The database fails for good from each call in turn; then a restart."""
    for at in range(60):
        ov, oh, _, _ = harness([decision("steer", TEXT), decision("done")], scripts=[ASKED])
        disk = Disk(ov.store, WRITES + READS)
        tid = ov.submit(TASK)
        disk.fail(skip=at)
        await until(lambda ov=ov, tid=tid: ov.db_waiting or ov.runs[tid].handle.done())
        await asyncio.wait_for(ov.shutdown(), timeout=5)
        disk.free()
        if ov.store.task(tid)["status"] not in ("queued", "running"):
            break  # past the last call of the run
        again = restart(ov, oh)
        await again.resume()
        [t] = await finish(again, tid)
        sent = [m for _, m in oh.messages]
        assert sent in ([], [TEXT]) and t["steers"] == len(sent), f"failing from call {at} on"
    assert at > 10


@pytest.mark.asyncio
async def test_a_message_not_found_after_more_activity_is_reviewed_again(harness):
    ov, oh, _, _ = harness([decision("steer", TEXT)], scripts=[[WORK]])
    reached = cut_off_send(oh, taken=False)
    tid = ov.submit(TASK)
    await asyncio.wait_for(reached.wait(), timeout=5)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    oh.scripts["c1"] = [[ev(20, "run", args={"command": "echo while-the-overseer-was-away"})]]
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert oh.messages == [] and t["steers"] == 0 and t["status"] == "done"
    assert actions(again, tid)[:2] == ["steer", "discarded"]
    assert "while-the-overseer-was-away" in again.supervisor.reviews[0].log


@pytest.mark.asyncio
async def test_a_message_with_a_secret_openhands_hid_is_recognised(harness):
    ov, oh, _, _ = harness([decision("steer", "Use made-up-value-123 in the test.")], scripts=[ASKED])
    send = oh.send_message

    async def hides_and_hangs(cid, text):
        await send(cid, text)
        oh.served[cid][-1]["args"] = {"content": text.replace("made-up-value-123", "<secret_hidden>")}
        reached.set()
        await asyncio.Event().wait()

    reached, oh.send_message = asyncio.Event(), hides_and_hangs
    tid = ov.submit(TASK)
    await asyncio.wait_for(reached.wait(), timeout=5)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    oh.send_message = send
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert len(oh.messages) == 1 and t["steers"] == 1 and "delivered" in actions(again, tid)


def message(text, source="user", kind="message"):
    return ev(7, kind, source=source, args={"content": text})


@pytest.mark.parametrize("event, sent", [
    (message(TEXT), True),
    (message("a <secret_hidden> b <secret_hidden> c"), True),
    (message("<secret_hidden>"), True),
    (message("a <secret_hidden> x <secret_hidden> c"), False),
    (message("z <secret_hidden> c"), False),
    (message(TEXT + " Now."), False),
    (message(TEXT, source="agent"), False),
    (message(TEXT, kind="think"), False),
    (ev(7, "message", source="user"), False),
])
def test_how_a_sent_message_is_recognised(event, sent):
    text = "a 1 b 2 c" if "secret" in str(event) else TEXT
    assert is_sent_message(event, text) is sent


@pytest.mark.asyncio
async def test_an_earlier_message_with_the_same_text_does_not_count(harness):
    ov, oh, _, _ = harness([decision("steer", TEXT), decision("steer", TEXT), decision("done")],
                           scripts=[[WORK, ASK, [], [], [state(6, "running")], [],
                                     [state(7, "awaiting_user_input")]]])
    send, count = oh.send_message, []

    async def second_fails_once(cid, text):
        count.append(text)
        if len(count) == 2:
            raise httpx.ConnectError("refused")
        await send(cid, text)

    oh.send_message = second_fails_once
    _, t = await run_task(ov, TASK)
    assert [m for _, m in oh.messages] == [TEXT, TEXT] and t["steers"] == 2 and len(count) == 3


def test_an_older_database_gets_the_column(tmp_path):
    path = tmp_path / "overseer.db"
    old = Store(str(path))
    tid = old.create_task(TASK, None, None)
    old._db.execute("ALTER TABLE tasks DROP COLUMN delivery")
    old._db.commit()
    old._db.close()
    store = Store(str(path))
    assert store.task(tid)["delivery"] is None
    store.update(tid, delivery={"text": TEXT})
    assert store.task(tid)["delivery"] == {"text": TEXT}
    store.update(tid, delivery=None)
    assert store.task(tid)["delivery"] is None


def test_the_record_of_a_delivery_is_not_part_of_the_api(harness):
    ov, *_ = harness(None)
    tid = ov.store.create_task(TASK, None, None)
    ov.store.update(tid, status="stopped", delivery={"text": TEXT})
    with TestClient(create_app(lambda: (ov, "t" * 32))) as client:
        r = client.get(f"/tasks/{tid}", headers={"Authorization": "Bearer " + "t" * 32})
    assert r.status_code == 200 and "delivery" not in r.json()


# ── O8: a delivery that fails ───────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), status_error(500), status_error(408),
                                   status_error(425), status_error(429)],
                         ids=["timeout", "500", "408", "425", "429"])
async def test_a_passing_failure_is_tried_again_with_one_review(harness, error):
    ov, oh, sup, _ = harness([decision("steer", TEXT), decision("done")],
                             scripts=[[WORK, ASK, *[[]] * 20, RESUMED, FINISH]])
    tried = sends_fail(oh, error, times=3)
    tid, t = await run_task(ov, TASK)
    assert len(tried) == 3 and oh.messages == [("c1", TEXT)] and len(sup.reviews) == 2
    assert t["status"] == "done" and t["steers"] == 1 and t["delivery"] is None


@pytest.mark.asyncio
async def test_a_message_whose_answer_was_lost_is_not_sent_again(harness):
    ov, oh, sup, _ = harness([decision("steer", TEXT), decision("done")], scripts=[ASKED])
    tried = sends_fail(oh, httpx.ReadTimeout("slow"), taken=True)
    tid, t = await run_task(ov, TASK)
    assert len(tried) == 1 and oh.messages == [("c1", TEXT)] and t["steers"] == 1
    assert actions(ov, tid)[:3] == ["steer", "apply_failed", "delivered"] and t["status"] == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [400, 401, 404, 413])
async def test_a_refused_message_to_a_waiting_agent_ends_the_task_at_once(harness, code):
    ov, oh, sup, _ = harness([decision("steer", TEXT)], scripts=[[WORK, ASK]])
    tried = sends_fail(oh, status_error(code))
    tid, t = await run_task(ov, TASK)
    assert len(tried) == 1 and len(sup.reviews) == 1
    assert t["status"] == "failed" and t["outcome"].startswith("OpenHands refused the message to the agent")
    assert str(code) in t["outcome"] and t["steers"] == 0 and t["delivery"] is None
    assert actions(ov, tid) == ["steer", "apply_failed", "undeliverable", "end"]


@pytest.mark.asyncio
async def test_a_refused_message_to_a_working_agent_is_left_and_the_run_goes_on(harness):
    ov, oh, sup, _ = harness([decision("steer", TEXT), decision("done")],
                             scripts=[[[*WORK, *PUSH], [], [], FINISH]])
    tried = sends_fail(oh, status_error(400))
    tid, t = await run_task(ov, TASK)
    assert len(tried) == 1 and t["status"] == "done" and t["steers"] == 0 and t["reviews"] == 2
    assert "git push" in sup.reviews[0].log and "git push" not in sup.reviews[1].log
    assert "did not reach it" in sup.reviews[1].notes
    assert actions(ov, tid) == ["steer", "apply_failed", "undeliverable", "done", "end"]


@pytest.mark.asyncio
async def test_messages_refused_one_after_another_end_the_task(harness):
    batches = [[ev(100 + n, "run", args={"command": "git push origin main"})] for n in range(30)]
    ov, oh, sup, _ = harness([decision("steer", TEXT)] * 9, scripts=[[WORK, *batches]])
    tried = sends_fail(oh, status_error(400))
    _, t = await run_task(ov, TASK)
    assert len(tried) == len(sup.reviews) == MAX_OPENHANDS_ERRORS and t["status"] == "failed"


@pytest.mark.asyncio
async def test_a_refused_escalation_ends_the_task(harness):
    ov, oh, sup, _ = harness([decision("escalate", "Fix it.")], scripts=[[WORK, ASK]])
    oh.create_conversation, create, calls = None, oh.create_conversation, []

    async def refused(message, *a, **kw):
        calls.append(message)
        if len(calls) > 1:
            raise status_error(400)
        return await create(message, *a, **kw)

    oh.create_conversation = refused
    tid, t = await run_task(ov, TASK)
    assert len(calls) == 2 and len(sup.reviews) == 1
    assert t["status"] == "failed" and t["outcome"].startswith("OpenHands refused the escalation")
    assert oh.current_settings["llm_model"] == LOCAL and ov.store.get_meta(SWAP_KEY) is None


async def held(harness, decisions=(), **cfg):
    """A task with a steer that OpenHands does not take: it is being tried again."""
    ov, oh, sup, clock = harness([decision("steer", TEXT), *decisions], cfg=make_config(**cfg),
                                 scripts=[[WORK, ASK]])
    tried = sends_fail(oh, httpx.ConnectError("refused"))
    tid = ov.submit(TASK)
    await until(lambda: tried)
    return ov, oh, sup, clock, tried, tid


@pytest.mark.asyncio
async def test_stop_works_while_a_message_is_tried_again(harness):
    ov, oh, sup, clock, tried, tid = await held(harness)
    at = clock()
    assert await ov.stop_task(tid)
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and clock() - at <= 15 and t["delivery"] is None and t["steers"] == 0
    assert actions(ov, tid)[-2:] == ["discarded", "end"] and oh.stopped == ["c1"]


@pytest.mark.asyncio
async def test_the_runtime_limit_holds_while_a_message_is_tried_again(harness):
    ov, _, sup, _, tried, tid = await held(harness, max_runtime_minutes=2)
    [t] = await finish(ov, tid)
    assert t["outcome"] == "runtime limit (2 min)" and len(sup.reviews) == 1 and 1 < len(tried) < 5


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["stop", "done", "steer"])
async def test_an_operators_decision_takes_the_place_of_a_kept_one(harness, action):
    ov, oh, sup, _, tried, tid = await held(harness)
    send = oh.send_message
    oh.send_message = type(oh).send_message.__get__(oh)  # OpenHands takes messages again
    cursor = (await ov.digest(tid))["cursor"]
    await ov.decide(tid, action, "I decide", "Do this instead.", cursor=cursor)
    assert ov.store.task(tid)["delivery"] is None
    assert [m for _, m in oh.messages] == (["Do this instead."] if action == "steer" else [])
    assert [x for x in actions(ov, tid) if x != "apply_failed"][:3] == ["steer", action, "discarded"]
    oh.send_message = send
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_activity_while_a_message_waits_is_reviewed_instead(harness):
    ov, oh, sup, _, tried, tid = await held(harness, [decision("done")])
    oh.scripts["c1"] = [[ev(20, "run", args={"command": "echo went-on-by-itself"})],
                        [ev(21, "finish", args={}), state(22, "finished")]]
    [t] = await finish(ov, tid)
    assert len(tried) == 1 and t["status"] == "done" and len(sup.reviews) == 2
    assert "went-on-by-itself" in sup.reviews[1].log and "discarded" in actions(ov, tid)


@pytest.mark.asyncio
async def test_a_restart_keeps_the_count_of_failed_tries(harness):
    ov, oh, sup, clock, tried, tid = await held(harness)
    await until(lambda: ov.store.task(tid)["delivery"]["tries"] == 3)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["status"] == "failed" and len(tried) == MAX_OPENHANDS_ERRORS and not again.supervisor.reviews


@pytest.mark.asyncio
@pytest.mark.parametrize("error, taken, steers", [
    (httpx.ReadTimeout("slow"), True, 1), (httpx.ReadTimeout("slow"), False, 0),
    (httpx.ConnectError("refused"), False, 0), (status_error(400), False, 0),
], ids=["lost-answer", "timed-out", "unreachable", "refused"])
async def test_an_operators_failed_message_is_counted_if_it_arrived_and_not_sent_again(
        harness, error, taken, steers):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit(TASK)
    d = await ov.digest(tid, wait=5)
    tried = sends_fail(oh, error, taken=taken)
    with pytest.raises(type(error)):
        await ov.decide(tid, "steer", "it asked", TEXT, cursor=d["cursor"])
    await until(lambda: ov.store.task(tid)["delivery"] is None)
    await spin()
    t = ov.store.task(tid)
    assert len(tried) == 1 and t["steers"] == steers and t["reviews"] == 1 and t["status"] == "running"
    await stop(ov, tid)


# ── O13: what a kill or a damaged database left behind ──────────────────────

@pytest.mark.asyncio
async def test_a_kill_before_the_id_is_saved_leaves_no_unknown_conversation(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    disk, seen = Disk(ov.store, ("update",)), watch_creates(oh)
    after(oh, "create_conversation", disk.fail)
    stop_ = oh.stop

    async def gone(cid):
        raise httpx.ConnectError("refused")

    tid = ov.submit(TASK)
    await until(lambda: ov.db_waiting)
    oh.stop = gone  # killed: nothing is stopped on the way out
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    assert ov.store.task(tid)["conversation"] is None and ov.store.get_meta(START_KEY)
    oh.stop = stop_
    disk.free()
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["status"] == "done" and [running for running, _ in seen] == [[], []]
    assert set(oh.stopped) == {"c1", "c2"} and ov.store.get_meta(START_KEY) is None


def damage(store):
    """From now on the database file is damaged; returns a repair."""
    real = {n: getattr(store, n) for n in WRITES + READS}

    def broken(*a, **kw):
        raise sqlite3.DatabaseError("database disk image is malformed")

    for name in real:
        setattr(store, name, broken)
    return lambda: [setattr(store, n, f) for n, f in real.items()]


@pytest.mark.asyncio
async def test_a_stop_that_fails_with_a_damaged_database_is_tried_again(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK]])
    tid = ov.submit(TASK)
    await until(lambda: ov.runs[tid].phase == "watching")
    stop_, failed = oh.stop, []

    async def fails_twice(cid):
        if len(failed) < 2:
            failed.append(cid)
            raise httpx.ConnectError("refused")
        await stop_(cid)

    oh.stop = fails_twice
    damage(ov.store)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    await until(lambda: oh.stopped)
    assert failed == ["c1", "c1"] and oh.stopped == ["c1"] and not ov.unstopped


@pytest.mark.asyncio
async def test_a_settings_restore_that_fails_with_a_damaged_database_is_tried_again(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it.")], scripts=[[WORK, ASK], [[state(1, "running")]]])

    def both():
        damage(ov.store)
        oh.fail_settings = 2

    after(oh, "create_conversation", both, nth=2)
    tid = ov.submit(TASK)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    await until(lambda: oh.current_settings["llm_model"] == LOCAL and "c2" in oh.stopped)
    await asyncio.wait_for(ov._recovery, timeout=5)
    assert ov.unrestored is None


@pytest.mark.asyncio
async def test_the_cleanup_stops_what_is_added_while_it_runs(harness):
    ov, oh, _, _ = harness([])
    ov.remember_unstopped("conv-first")
    stop_ = oh.stop

    async def another(cid):
        if cid == "conv-first":
            ov.remember_unstopped("conv-second")
        await stop_(cid)

    oh.stop = another
    ov.stop_leftovers_later()
    await asyncio.wait_for(ov._cleanup, timeout=5)
    assert oh.stopped == ["conv-first", "conv-second"] and ov.store.get_meta(UNSTOPPED_KEY) is None


# ── O14: a pause, a failed database, a review nobody collected ──────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [decision("steer", TEXT), decision("escalate", "Fix it.")],
                         ids=["steer", "escalate"])
async def test_the_pause_is_over_as_soon_as_the_message_is_out(harness, answer):
    ov, oh, _, clock = harness([], scripts=[[WORK, PUSH], [[state(1, "running")]]])
    ov.supervisor = model = Model(clock)
    model.error = UNREACHABLE
    tid = ov.submit(TASK)
    await paused(ov, tid)
    disk = Disk(ov.store, ("update", "delete_meta"))
    if answer.action == "steer":
        after(oh, "send_message", disk.fail)
    else:  # the handoff is out, and nothing about it can be written
        conversation = oh.conversation

        async def running(cid):
            if cid == "c2":
                disk.fail()
            return await conversation(cid)

        oh.conversation = running
    model.error, model.answers = None, [answer]
    await until(lambda: ov.db_waiting)
    run = ov.runs[tid]
    assert run.paused_since is None and run.paused_total > 0
    since = clock.t
    await until(lambda: run.paused_since is not None or oh.stopped[-1:] == ["c2"])
    assert run.paused_since - since >= 15 * 60 - 1  # a new pause, counted from the failure
    disk.free()
    await stop(ov, tid)


@pytest.mark.asyncio
async def test_a_short_database_failure_does_not_pause_with_a_long_review_interval(harness):
    ov, oh, _, clock = harness([], cfg=make_config(review_seconds=3600, idle_review_seconds=7200),
                               scripts=[[WORK]])
    ov.supervisor = model = Model(clock)
    tid = ov.submit(TASK)
    await until(lambda: ov.runs[tid].phase == "watching")
    begun = clock.t
    await until(lambda: clock.t >= begun + 20 * 60)  # as configured: no review yet
    disk = Disk(ov.store, WRITES + READS)
    disk.fail(8)
    await until(lambda: disk.failed and not ov.db_waiting)
    await spin()
    assert oh.pauses == [] and not model.reviews and ov.runs[tid].paused_since is None
    await until(lambda: ov.runs[tid].db_failed is None)  # a poll got through since
    failed = clock.t
    disk.fail()  # for good: the pause comes the limit after this failure began
    await until(lambda: oh.pauses)
    assert 15 * 60 <= ov.runs[tid].paused_since - failed < 16 * 60
    disk.free()
    await stop(ov, tid)


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["operator", "guard"])
async def test_a_review_that_failed_and_was_not_collected_still_counts(setup_refused, by):
    ov, oh, model = setup_refused(by)
    first, second = ov.submit(TASK), ov.submit("Second task: create bye.py.")
    await finish(ov, first)
    assert ov.store.get_meta(MODEL_KEY) == "refused" and "review_failed" in actions(ov, first)
    await until(lambda: ov.runs[second].waiting_for_model)
    assert len(oh.created) == 1
    model.error, model.default = None, decision("done")
    oh.scripts["c2"] = []
    await until(lambda: len(oh.created) == 2)
    assert model.probes >= 1
    await stop(ov, second)


@pytest.fixture
def setup_refused(harness):
    """A review that fails in the turn in which the operator, or the guard, ends the run."""
    def build(by):
        ov, oh, _, clock = harness([], scripts=[[WORK, ASK]])
        ov.supervisor = model = Model(clock)
        review = model.review

        async def refused(r, s):
            if model.reviews:
                return await review(r, s)
            model.reviews.append(r)
            tid, run = next(iter(ov.runs.items()))
            model.error = ModelRefused("AuthenticationError: 401 wrong key", free=True)
            if by == "operator":
                await ov.stop_task(tid)
            else:
                run.halted = (f"paused for {ov.cfg.max_pause_minutes} min without a review", "limit")
            raise model.error

        model.review = refused
        return ov, oh, model

    return build


# ── a conversation that is not running takes no message ──────────────────────

def closes_on_stop(oh, status="STOPPED", code=500):
    """As OpenHands 0.59: a stopped conversation is reported so and takes no message.
    Returns the messages that were turned down."""
    send, conversation, refused = oh.send_message, oh.conversation, []

    async def closed_send(cid, text):
        if cid in oh.stopped:
            refused.append((cid, text))
            raise status_error(code)
        await send(cid, text)

    async def closed_conversation(cid):
        if cid in oh.stopped:
            return None if status is None else {"conversation_id": cid, "status": status}
        return await conversation(cid)

    oh.send_message, oh.conversation = closed_send, closed_conversation
    return refused


def hang_after_stop(oh) -> asyncio.Event:
    """The next stop takes effect and its answer never comes."""
    real, reached = oh.stop, asyncio.Event()

    async def hanging(cid):
        oh.stop = real
        await real(cid)
        reached.set()
        await asyncio.Event().wait()

    oh.stop = hanging
    return reached


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["steer", "continue"])  # the agent is idle: both send it a message
@pytest.mark.parametrize("first", ["done", "escalate"])
async def test_a_restart_during_a_stop_still_reaches_the_end(harness, first, then):
    ov, oh, _, _ = harness([decision(first, "Fix it.")],
                           scripts=[[WORK, ASK], [[state(1, "running")], [], FINISH]])
    refused = closes_on_stop(oh)
    reached = hang_after_stop(oh)
    tid = ov.submit(TASK)
    await asyncio.wait_for(reached.wait(), timeout=5)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    again = restart(ov, oh)
    again.supervisor = model = FakeSupervisor([decision(then, TEXT), decision(first, "Fix it.")]
                                              + [decision("done")] * 3)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["status"] == "done" and t["delivery"] is None and t["steers"] == 0
    assert len(refused) == 1 and oh.messages == [] and actions(again, tid).count("end") == 1
    [dropped] = [d for d in again.store.decisions(tid) if d["action"] == "discarded"]
    assert "the conversation is STOPPED" in dropped["reason"]
    assert len(oh.created) == (2 if first == "escalate" else 1)  # never beside a live one
    assert oh.stopped[0] == "c1" and len(model.reviews) == (3 if first == "escalate" else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("status, code", [("STOPPED", 500), ("ARCHIVED", 500), ("ERROR", 500),
                                          ("STOPPED", 404), (None, 404)])
async def test_messages_to_a_closed_conversation_do_not_go_on_for_ever(harness, status, code):
    ov, oh, sup, _ = harness([decision("steer", TEXT)] * 20, scripts=[[WORK, ASK]])
    refused = closes_on_stop(oh, status, code)
    after(oh, "events_since", lambda: oh.stopped.append("c1"), nth=2)  # closed from elsewhere
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "failed" and "takes no message" in t["outcome"] and t["steers"] == 0
    assert len(refused) == MAX_OPENHANDS_ERRORS == len(sup.reviews)  # each sent once
    assert actions(ov, tid).count("end") == 1 and "retry" not in actions(ov, tid)


@pytest.mark.asyncio
async def test_a_kept_message_for_a_conversation_closed_meanwhile_is_dropped(harness):
    ov, oh, _, _ = harness([decision("steer", TEXT)], scripts=[[WORK, ASK]])
    refused = closes_on_stop(oh)
    reached = cut_off_send(oh, taken=False)
    tid = ov.submit(TASK)
    await asyncio.wait_for(reached.wait(), timeout=5)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    oh.stopped.append("c1")  # OpenHands was restarted too
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["status"] == "done" and t["delivery"] is None and t["steers"] == 0
    assert len(refused) == 1 and oh.messages == []
    assert actions(again, tid) == ["steer", "retry", "apply_failed", "discarded", "done", "end"]


@pytest.mark.asyncio
async def test_a_message_taken_just_before_the_conversation_closed_is_counted(harness):
    ov, oh, _, _ = harness([decision("steer", TEXT), decision("done")], scripts=[[WORK, ASK]])
    closes_on_stop(oh)

    def close():
        oh.stopped.append("c1")

    send = oh.send_message

    async def taken_then_closed(cid, text):
        await send(cid, text)
        close()
        raise status_error(500)

    oh.send_message = taken_then_closed
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "done" and t["steers"] == 1 and oh.messages == [("c1", TEXT)]
    assert "delivered" in actions(ov, tid) and "discarded" not in actions(ov, tid)


@pytest.mark.asyncio
async def test_a_status_that_cannot_be_read_leaves_the_message_to_be_tried_again(harness):
    ov, oh, sup, _ = harness([decision("steer", TEXT)], scripts=[[WORK, ASK]])
    tried = sends_fail(oh, status_error(500))

    async def unreadable(cid):
        raise status_error(500)

    after(oh, "events_since", lambda: setattr(oh, "conversation", unreadable))
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    assert t["status"] == "failed" and len(tried) == MAX_OPENHANDS_ERRORS and len(sup.reviews) == 1


# ── the end is one write ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_kill_while_the_end_is_written_leaves_one_end(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    update, end, failed = ov.store.update, ov.store.end, []

    def no_status(tid, **fields):
        if fields.get("status") == "done":
            failed.append(tid)
            raise sqlite3.OperationalError("database or disk is full")
        update(tid, **fields)

    def no_end(*a, **kw):
        failed.append(a)
        raise sqlite3.OperationalError("database or disk is full")

    ov.store.update, ov.store.end = no_status, no_end
    tid = ov.submit(TASK)
    await until(lambda: failed and ov.db_waiting)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    ov.store.update, ov.store.end = update, end
    assert "end" not in actions(ov, tid) and ov.store.task(tid)["status"] == "running"
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["status"] == "done" and actions(again, tid).count("end") == 1


def test_the_end_record_and_the_status_are_written_together():
    store = Store(":memory:")
    tid = store.create_task(TASK, None, None)
    with pytest.raises(ValueError):  # the second of the two fails
        store.end(tid, "c1", "supervisor", "done", "ok", nonsense=1)
    assert store.decisions(tid) == [] and store.task(tid)["status"] == "queued"
    store.end(tid, "c1", "supervisor", "done", "ok", report="r")
    t = store.task(tid)
    assert (t["status"], t["outcome"], t["report"]) == ("done", "ok", "r")
    assert [(d["action"], d["reason"]) for d in store.decisions(tid)] == [("end", "done: ok")]


@pytest.mark.asyncio
async def test_no_end_as_done_stands_beside_a_failed_task(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    update = ov.store._update

    def refused(tid, fields):  # the second half of the write that ends the task
        if fields.get("status") == "done":
            raise ValueError("refused")
        update(tid, fields)

    ov.store._update = refused
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)
    ends = [d["reason"] for d in ov.store.decisions(tid) if d["action"] == "end"]
    assert t["status"] == "failed" and len(ends) == 1 and ends[0].startswith("failed: ")


async def shut_down_while_watching(harness):
    ov, oh, sup, _ = harness([], scripts=[[WORK]])
    tid = ov.submit(TASK)
    await until(lambda: ov.runs[tid].phase == "watching")
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    return ov, oh, tid


@pytest.mark.asyncio
async def test_an_end_that_an_older_version_left_without_a_status_is_completed(harness):
    ov, oh, tid = await shut_down_while_watching(harness)
    ov.store.add_decision(tid, "c1", "supervisor", "end", reason="done: tests pass: all of them")
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert (t["status"], t["outcome"]) == ("done", "tests pass: all of them")
    assert actions(again, tid) == ["end"] and not again.supervisor.reviews and oh.messages == []


@pytest.mark.asyncio
async def test_a_record_that_was_reviewed_past_is_not_sent(harness):
    ov, oh, _, _ = harness([decision("steer", TEXT)], scripts=[[WORK, ASK]])
    reached = cut_off_send(oh, taken=False)
    tid = ov.submit(TASK)
    await asyncio.wait_for(reached.wait(), timeout=5)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    # An older version, which does not know the column, reviews on and leaves it.
    ov.store.update(tid, last_event_id=ov.store.task(tid)["delivery"]["after"] + 1)
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    assert t["status"] == "done" and t["delivery"] is None and t["steers"] == 0 and oh.messages == []
    assert actions(again, tid) == ["steer", "discarded", "done", "end"]
    assert "reviewed past it" in again.store.decisions(tid)[1]["reason"]
