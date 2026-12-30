"""A passing error loses no task and does not kill the queue: a database that cannot be
used for a while, unusable answers from OpenHands, and a cause for every failure."""

import asyncio
import sqlite3
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from overseer import runner
from overseer.api import create_app
from overseer.openhands import OpenHands, UnusableAnswer
from overseer.runner import START_KEY, SWAP_KEY, UNSTOPPED_KEY, Overseer
from overseer.store import Store
from overseer.supervisor import SupervisorError

from conftest import FakeOpenHands, decision, ev, make_config, run_task, state

TASK = "Create hello.py that prints hello, with a test."
LOCAL = "openai/qwen3.8-27b"
WORK = [state(1, "running"), ev(2, "run", args={"command": "python hello.py"}),
        ev(3, "obs:run", extras={"metadata": {"exit_code": 0}}, content="hello")]
FINISH = [ev(4, "finish", args={"final_thought": "Done."}), state(5, "finished")]
ASK = [ev(4, "message", args={"content": "Should I add tests?"}), state(5, "awaiting_user_input")]
RESUME = [state(6, "running"), ev(7, "run", args={"command": "pytest"})]
FINISH2 = [ev(9, "finish", args={"final_thought": "Done with tests."}), state(10, "finished")]
WRITES = ("create_task", "update", "add_decision", "set_meta", "delete_meta")
READS = ("task", "get_meta", "tasks", "decisions")


class Disk:
    """Makes store calls fail as on a full or locked database."""

    def __init__(self, store, names=WRITES):
        self.left, self.failed = 0, []
        for name in names:
            setattr(store, name, self._wrap(name, getattr(store, name)))

    def _wrap(self, name, real):
        def call(*a, **kw):
            if self.left:
                self.left -= 1
                self.failed.append(name)
                raise sqlite3.OperationalError("database or disk is full")
            return real(*a, **kw)
        return call

    def fail(self, times=-1):  # -1: until free()
        self.left = times

    def free(self):
        self.left = 0


def after(obj, name, then, nth=1):
    """Run `then` once the nth call of obj.name has had its effect."""
    real, calls = getattr(obj, name), []

    async def call(*a, **kw):
        out = await real(*a, **kw)
        calls.append(a)
        if len(calls) == nth:
            then()
        return out

    setattr(obj, name, call)


def after_review(sup, then):
    real, done = sup.review, []

    def review(r, s):
        out = real(r, s)
        if not done:
            done.append(then())
        return out

    sup.review = review


async def until(cond):
    async def poll():
        while not cond():
            await asyncio.sleep(0)

    await asyncio.wait_for(poll(), timeout=5)


async def finish(ov, *tids):
    for tid in tids:
        await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    return [ov.store.task(t) for t in tids]


def actions(ov, tid):
    return [d["action"] for d in ov.store.decisions(tid)]


# ── the database cannot be written ──────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("names", [WRITES, WRITES + READS], ids=["writes", "reads-too"])
@pytest.mark.parametrize("effect", ["create_conversation", "send_message", "review", "stop"])
async def test_the_run_waits_and_repeats_nothing(harness, effect, names):
    ov, oh, sup, _ = harness([decision("steer", "Add a test."), decision("done"), decision("done")],
                             scripts=[[WORK, ASK, [], RESUME, FINISH2], [WORK, FINISH]])
    disk = Disk(ov.store, names)
    if effect == "review":
        after_review(sup, lambda: disk.fail(4))
    else:
        after(oh, effect, lambda: disk.fail(4))
    first, second = ov.submit(TASK), ov.submit("Second task: create bye.py.")
    one, two = await finish(ov, first, second)
    assert disk.failed and not ov.db_waiting
    assert one["status"] == two["status"] == "done" and one["steers"] == 1 and one["reviews"] == 2
    assert [c["cid"] for c in oh.created] == ["c1", "c2"] and oh.stopped == ["c1", "c2"]
    assert oh.messages == [("c1", "Add a test.")] and len(sup.reviews) == 3
    assert actions(ov, first) == ["steer", "done", "end"]
    assert ov.store.get_meta(START_KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("effect", ["save_settings", "create_conversation", "restore"])
async def test_nothing_waits_while_the_cloud_model_is_saved(harness, effect):
    ov, oh, sup, _ = harness([decision("escalate", "Fix it."), decision("done")],
                             scripts=[[WORK, ASK], [[state(1, "running")], FINISH]])
    disk = Disk(ov.store)
    if effect == "restore":
        after(oh, "save_settings", lambda: disk.fail(4), nth=2)
    else:
        after(oh, effect, lambda: disk.fail(4), nth=2 if effect == "create_conversation" else 1)
    sleep, models = ov.sleep, []

    async def watch(seconds):
        if ov.db_waiting:
            models.append(oh.current_settings["llm_model"])
        await sleep(seconds)

    ov.sleep = watch
    tid, t = await run_task(ov, TASK)
    assert models and set(models) == {LOCAL}
    assert t["status"] == "done" and t["conversations"] == ["c1", "c2"] and len(oh.created) == 2
    assert len(oh.settings_log) == 2 and len(sup.reviews) == 2 and oh.stopped == ["c1", "c2"]
    assert ov.store.get_meta(SWAP_KEY) is None and ov.store.get_meta(START_KEY) is None
    assert actions(ov, tid) == ["escalate", "escalated", "done", "end"]


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [WRITES, WRITES + READS], ids=["writes", "reads-too"])
async def test_a_stop_reaches_the_agent_while_the_database_fails(harness, names):
    ov, oh, _, _ = harness([decision("steer", "Go on.")], scripts=[[WORK, ASK]])
    disk = Disk(ov.store, names)
    after(oh, "send_message", disk.fail)
    tid = ov.submit(TASK)
    await until(lambda: ov.db_waiting)
    assert await ov.stop_task(tid)
    await until(lambda: oh.stopped)
    assert not ov.runs[tid].handle.done()
    disk.free()
    assert ov.store.task(tid)["status"] == "running"  # the record follows
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and t["outcome"] == "stopped by operator"
    assert oh.stopped == ["c1"] and len(oh.messages) == 1 and t["steers"] == 1


@pytest.mark.asyncio
async def test_the_runtime_limit_holds_while_the_database_fails(harness):
    ov, oh, _, _ = harness([decision("steer", "Go on.")], cfg=make_config(max_runtime_minutes=10),
                           scripts=[[WORK, ASK]])
    disk = Disk(ov.store)
    after(oh, "send_message", disk.fail)
    tid = ov.submit(TASK)
    await until(lambda: oh.stopped)
    assert not ov.runs[tid].handle.done() and ov.db_waiting
    disk.free()
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and t["outcome"] == "runtime limit (10 min)"
    assert oh.stopped == ["c1"] and len(oh.messages) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["steer", "done", "escalate"])
async def test_a_stop_before_the_decision_is_recorded_wins(harness, action):
    ov, oh, sup, _ = harness([decision(action, "Do it.")], scripts=[[WORK, ASK]])
    disk = Disk(ov.store)
    after_review(sup, disk.fail)
    tid = ov.submit(TASK)
    await until(lambda: ov.db_waiting)
    assert await ov.stop_task(tid)
    await until(lambda: oh.stopped)
    disk.free()
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and t["outcome"] == "stopped by operator"
    assert oh.messages == [] and len(oh.created) == 1 and oh.stopped == ["c1"] and len(sup.reviews) == 1


@pytest.mark.asyncio
async def test_a_stop_while_the_swap_is_being_recorded_changes_no_settings(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it.")], scripts=[[WORK, ASK]])
    disk = Disk(ov.store)
    after(oh, "settings", disk.fail)
    tid = ov.submit(TASK)
    await until(lambda: ov.db_waiting)
    assert await ov.stop_task(tid)
    disk.free()
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and t["outcome"] == "stopped by operator"
    assert oh.settings_log == [] and len(oh.created) == 1 and ov.store.get_meta(SWAP_KEY) is None


@pytest.mark.asyncio
async def test_a_failed_review_is_recorded_once_writes_work(harness):
    ov, _, sup, _ = harness([SupervisorError("refused"), decision("done")], scripts=[[WORK, ASK]])
    disk = Disk(ov.store)
    review = sup.review

    def refuse(r, s):
        if not sup.reviews:
            disk.fail(3)
        return review(r, s)

    sup.review = refuse
    tid, t = await run_task(ov, TASK)
    assert t["status"] == "done" and len(sup.reviews) == 2
    assert actions(ov, tid) == ["review_failed", "done", "end"]


@pytest.mark.asyncio
async def test_shutdown_ends_a_waiting_run_quickly(harness):
    ov, oh, _, _ = harness([decision("steer", "Go on.")], scripts=[[WORK, ASK]])
    disk = Disk(ov.store)
    after(oh, "send_message", disk.fail)
    tid = ov.submit(TASK)
    await until(lambda: ov.db_waiting)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    assert ov.runs[tid].handle.cancelled() and ov._guard.done() and not ov.db_waiting
    disk.free()
    assert ov.store.task(tid)["status"] == "running"


@pytest.mark.asyncio
async def test_stopping_a_queued_task_is_not_lost_nor_waited_for(harness, monkeypatch):
    monkeypatch.setattr(runner, "STOP_ANSWER_SECONDS", 0.05, raising=False)
    ov, oh, _, _ = harness(None, scripts=[[WORK]])
    disk = Disk(ov.store)
    first, second = ov.submit(TASK), ov.submit("Second task: create bye.py.")
    await until(lambda: ov.runs[first].phase == "watching")
    disk.fail()
    assert await asyncio.wait_for(ov.stop_task(second), timeout=5)
    assert await ov.stop_task(second)  # still being recorded: no second record
    disk.free()
    [t] = await finish(ov, second)
    assert t["status"] == "stopped" and actions(ov, second) == ["end"] and len(oh.created) == 1
    await ov.shutdown()


@pytest.mark.asyncio
async def test_a_message_is_not_sent_when_it_could_not_be_recorded(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK]])
    disk = Disk(ov.store)
    tid = ov.submit(TASK)
    await until(lambda: ov.runs[tid].phase == "watching")
    disk.fail()
    with pytest.raises(sqlite3.OperationalError):
        await ov.message(tid, "Use the logger.")
    assert oh.messages == []
    disk.free()
    after(oh, "send_message", lambda: disk.fail(3))  # sent, then the record fails
    assert await ov.message(tid, "Use the logger.")
    await until(lambda: not ov._late)
    assert oh.messages == [("c1", "Use the logger.")] and actions(ov, tid) == ["steer"]
    await ov.shutdown()


@pytest.mark.asyncio
async def test_a_decision_that_cannot_be_recorded_does_nothing(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    disk = Disk(ov.store)
    tid = ov.submit(TASK)
    await asyncio.wait_for(ov.runs[tid].due_event.wait(), timeout=5)
    cursor = (await ov.digest(tid))["cursor"]
    disk.fail()
    with pytest.raises(sqlite3.OperationalError):
        await ov.decide(tid, "steer", "it asked", "Add a test.", cursor=cursor)
    assert oh.messages == [] and not ov.db_waiting
    disk.free()
    assert await ov.decide(tid, "steer", "it asked", "Add a test.", cursor=cursor) is False
    assert len(oh.messages) == 1
    await ov.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [WRITES, WRITES + READS], ids=["writes", "reads-too"])
async def test_the_cleanup_loops_survive(harness, names):
    ov, oh, _, _ = harness([])
    ov.remember_unstopped("conv-stuck")
    ov.store.set_meta(SWAP_KEY, {"task": None, "llm_model": LOCAL, "llm_base_url": None, "conversation": None})
    disk = Disk(ov.store, names)
    disk.fail()
    ov.recover_settings_later()
    ov.stop_leftovers_later()
    await until(lambda: ov.db_waiting)
    for _ in range(50):
        await asyncio.sleep(0)
    assert not ov._recovery.done() and not ov._cleanup.done()
    disk.free()
    await asyncio.wait_for(asyncio.gather(ov._recovery, ov._cleanup), timeout=5)
    assert oh.stopped == ["conv-stuck"] and len(oh.settings_log) == 1
    assert ov.store.get_meta(SWAP_KEY) is None and ov.store.get_meta(UNSTOPPED_KEY) is None


@pytest.mark.asyncio
async def test_the_cleanup_loop_survives_a_read_that_fails_while_it_reports(harness):
    ov, oh, _, _ = harness([])
    ov.remember_unstopped("conv-stuck")
    disk = Disk(ov.store, WRITES + READS)
    stop = oh.stop

    async def refused(cid):
        oh.stop = stop
        disk.fail(2)
        raise httpx.ConnectError("refused")

    oh.stop = refused
    ov.stop_leftovers_later()
    await asyncio.wait_for(ov._cleanup, timeout=5)
    assert oh.stopped == ["conv-stuck"]


# ── with a real database: another connection holds a lock ───────────────────

def file_store(tmp_path, busy_ms=None):
    store = Store(str(tmp_path / "overseer.db"))
    if busy_ms is not None:
        store._db.execute(f"PRAGMA busy_timeout = {busy_ms}")
    other = sqlite3.connect(tmp_path / "overseer.db", isolation_level=None, timeout=0)
    return store, other


@pytest.mark.parametrize("write", [
    lambda s, tid: s.create_task(TASK, None, None),
    lambda s, tid: s.update(tid, notes="x"),
    lambda s, tid: s.add_decision(tid, None, "operator", "steer"),
    lambda s, tid: s.set_meta("k", 2),
    lambda s, tid: s.delete_meta("k"),
], ids=["create", "update", "decision", "set", "delete"])
def test_a_failed_commit_leaves_no_transaction_and_no_lock(tmp_path, write):
    store, other = file_store(tmp_path, busy_ms=0)
    tid = store.create_task(TASK, None, None)
    store.set_meta("k", 1)
    other.execute("BEGIN")
    other.execute("SELECT * FROM tasks").fetchall()  # a reader: our COMMIT fails, not the INSERT
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        write(store, tid)
    assert not store._db.in_transaction
    other.execute("COMMIT")
    other.execute("BEGIN IMMEDIATE")  # would fail if we still held a lock
    other.execute("ROLLBACK")
    write(store, tid)
    other.close()


@pytest.mark.asyncio
async def test_a_task_outlasts_a_lock_held_by_another_connection(tmp_path):
    store, other = file_store(tmp_path, busy_ms=0)
    oh = FakeOpenHands()
    oh.next_scripts = [[WORK, FINISH], [WORK, FINISH]]
    ov = Overseer(make_config(supervisor="external"), store, oh, None, mint_token=str,
                  sleep=lambda _: asyncio.sleep(0.001))
    after(oh, "stop", lambda: other.execute("BEGIN IMMEDIATE"))
    first, second = ov.submit(TASK), ov.submit("Second task: create bye.py.")
    await asyncio.wait_for(ov.runs[first].due_event.wait(), timeout=5)
    d = await ov.digest(first)
    deciding = asyncio.create_task(ov.decide(first, "done", "ok", cursor=d["cursor"]))
    await until(lambda: ov.db_waiting)
    assert store.task(first)["status"] == "running" and store.task(second)["status"] == "queued"
    other.execute("ROLLBACK")
    assert await asyncio.wait_for(deciding, timeout=5) is True
    await asyncio.wait_for(ov.runs[second].due_event.wait(), timeout=5)
    assert store.task(first)["status"] == "done" and len(oh.created) == 2
    await ov.shutdown()
    other.close()


TOKEN = "s" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def service(tmp_path):
    store, other = file_store(tmp_path)  # the busy timeout the service runs with
    oh = FakeOpenHands()
    ov = Overseer(make_config(supervisor="external", poll_seconds=1000), store, oh, None, mint_token=str)
    with TestClient(create_app(lambda: (ov, TOKEN))) as client:
        yield client, ov, other
    other.close()


@pytest.mark.parametrize("lock, problem", [("IMMEDIATE", "cannot be written"), ("EXCLUSIVE", "cannot be read")])
def test_health_answers_in_time_and_names_a_locked_database(service, lock, problem):
    client, ov, other = service
    assert client.get("/health").json()["problems"] == []
    other.execute(f"BEGIN {lock}")
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["problems"] == [f"the overseer's database {problem}"]
    other.execute("ROLLBACK")
    assert client.get("/health").json()["problems"] == []


def test_health_does_not_wait_long_for_the_database(service):
    """The Docker healthcheck gives /health 5 s, 3 of which may go to OpenHands."""
    client, ov, _ = service
    assert ov.store._db.execute("PRAGMA busy_timeout").fetchone()[0] <= 500
    order, problems = [], ov.problems

    async def check():
        order.append("openhands")
        return True

    ov.oh.health = check
    ov.problems = lambda: order.append("database") or problems()
    assert client.get("/health").json()["openhands"] is True
    assert order == ["openhands", "database"]  # the waits overlap rather than add up


def test_health_names_a_full_disk(service):
    client, ov, _ = service
    Disk(ov.store).fail()
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["problems"] == ["the overseer's database cannot be written"]


def test_calls_that_need_the_database_answer_503(service):
    client, ov, other = service
    other.execute("BEGIN EXCLUSIVE")
    calls = [lambda: client.get("/tasks", headers=AUTH), lambda: client.get("/tasks/x", headers=AUTH),
             lambda: client.post("/tasks", headers=AUTH, json={"task": TASK}),
             lambda: client.get("/tasks/x/digest", headers=AUTH),
             lambda: client.post("/tasks/x/stop", headers=AUTH),
             lambda: client.post("/tasks/x/message", headers=AUTH, json={"text": "hi"}),
             lambda: client.post("/tasks/x/decision", headers=AUTH, json={"action": "stop", "reason": "r"})]
    for call in calls:
        r = call()
        assert r.status_code == 503
        assert r.json() == {"detail": "the overseer's database cannot be read or written at the moment"}
    other.execute("ROLLBACK")
    assert client.get("/tasks", headers=AUTH).json() == []  # the failed submit left nothing


def test_a_stop_is_taken_while_the_database_cannot_be_read(service):
    client, ov, other = service
    tid = client.post("/tasks", headers=AUTH, json={"task": TASK}).json()["id"]
    deadline = time.monotonic() + 5
    while ov.runs[tid].phase != "watching" and time.monotonic() < deadline:
        time.sleep(0.01)
    other.execute("BEGIN EXCLUSIVE")
    r = client.post(f"/tasks/{tid}/stop", headers=AUTH)
    assert r.status_code == 200 and r.json() == {"stopping": True}
    other.execute("ROLLBACK")


# ── unusable answers from OpenHands ─────────────────────────────────────────

BODY = "<html>gateway-marker</html>"
UNUSABLE = [httpx.Response(200, text=BODY), httpx.Response(200, content=b'{"events": [{"id"'),
            httpx.Response(200, content=b""), httpx.Response(200, json=["gateway-marker"]),
            httpx.Response(200, json={"detail": "gateway-marker"})]
UNUSABLE_IDS = ["html", "cut-off", "empty", "list", "object"]
GETS = {"events_since": ("c1", -1), "conversations": (), "first_message": ("c1",), "settings": (),
        "git_changes": ("c1",), "git_diff": ("c1", "a.py")}


def client_for(answer):
    calls = []

    def handler(request):
        calls.append(request)
        return answer(request)

    return OpenHands("http://oh", transport=httpx.MockTransport(handler), retry_delays=(0, 0)), calls


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", UNUSABLE, ids=UNUSABLE_IDS)
@pytest.mark.parametrize("method", GETS)
async def test_an_unusable_answer_gets_the_tries_of_a_500(method, answer):
    if method == "git_changes" and answer.content.startswith(b"["):
        answer = httpx.Response(200, json=["not a change"])
    oh, calls = client_for(lambda _: httpx.Response(200, content=answer.content))
    with pytest.raises(UnusableAnswer) as e:
        await getattr(oh, method)(*GETS[method])
    assert len(calls) == 3 and str(e.value).startswith("unusable answer from OpenHands: ")
    assert "marker" not in str(e.value) and e.value.__cause__ is None


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [{"events": [{"action": "run"}]}, {"events": [{"id": "4"}]},
                                  {"events": ["run"]}, {"events": [{"id": 1, "args": "ls"}]}],
                         ids=["no-id", "text-id", "not-an-object", "args"])
async def test_an_event_without_an_integer_id_is_unusable(data):
    oh, _ = client_for(lambda _: httpx.Response(200, json=data))
    with pytest.raises(UnusableAnswer):
        await oh.events_since("c1", -1)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", UNUSABLE, ids=UNUSABLE_IDS)
async def test_a_post_that_was_answered_is_not_sent_again(answer):
    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"llm_model": "m"})
        return httpx.Response(200, content=answer.content)

    oh, calls = client_for(respond)
    await oh.send_message("c1", "hi")
    await oh.stop("c1")
    await oh.save_settings({"llm_model": "n"})
    assert [r.method for r in calls] == ["POST", "POST", "GET", "POST"]
    with pytest.raises(UnusableAnswer):
        await oh.create_conversation("hi")
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_a_post_whose_body_is_cut_off_is_not_an_error():
    class Cut(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{"
            raise httpx.RemoteProtocolError("peer closed the connection")

    oh, calls = client_for(lambda _: httpx.Response(200, stream=Cut()))
    await oh.send_message("c1", "hi")
    await oh.stop("c1")
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("page", [[{"id": 2}], []], ids=["same-page", "empty"])
async def test_a_page_that_does_not_move_on_is_not_asked_for_for_ever(page):
    def answer(_):  # gives up after 20 requests, so that a client that never stops fails here
        return httpx.Response(200 if len(calls) <= 20 else 404, json={"events": page, "has_more": True})

    oh, calls = client_for(answer)
    with pytest.raises(UnusableAnswer, match="does not move on"):
        await oh.events_since("c1", -1)
    assert len(calls) <= 4


def unusable(times, real):
    left = [times]

    async def call(*a, **kw):
        if left[0]:
            left[0] -= 1
            raise UnusableAnswer("not JSON")
        return await real(*a, **kw)

    return call


@pytest.mark.asyncio
@pytest.mark.parametrize("times, status", [(runner.MAX_OPENHANDS_ERRORS - 1, "done"),
                                           (runner.MAX_OPENHANDS_ERRORS, "failed")])
async def test_unusable_answers_while_watching_count_like_other_errors(harness, times, status):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK + FINISH]])  # one batch: one review
    oh.events_since = unusable(times, oh.events_since)
    _, t = await run_task(ov, TASK)
    assert t["status"] == status
    assert status == "done" or t["outcome"] == "overseer error: unusable answer from OpenHands: not JSON"


@pytest.mark.asyncio
async def test_an_unusable_answer_to_a_start_is_settled_like_no_answer(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    create, stopped_at_create = oh.create_conversation, []

    async def answered_badly(*a, **kw):
        stopped_at_create.append(list(oh.stopped))
        cid = await create(*a, **kw)
        if cid == "c1":
            raise UnusableAnswer("no conversation_id")
        return cid

    oh.create_conversation = answered_badly
    _, t = await run_task(ov, TASK)
    assert stopped_at_create == [[], ["c1"]] and t["status"] == "done" and t["conversations"] == ["c2"]


# ── the recorded cause ──────────────────────────────────────────────────────

@pytest.mark.parametrize("error, outcome", [
    (KeyError("id"), "overseer error: KeyError: 'id'"),
    (ValueError(), "overseer error: ValueError"),
    (httpx.ReadError(""), "overseer error: ReadError"),
    (RuntimeError(""), "overseer error: RuntimeError"),
    (ValueError("password=hunter2hunter2"), "overseer error: ValueError: password=[redacted]"),
], ids=["bare-key", "empty", "openhands-gone", "empty-runtime", "redacted"])
@pytest.mark.asyncio
async def test_a_failure_always_names_a_cause(harness, error, outcome):
    ov, oh, _, _ = harness([], scripts=[[WORK]])

    async def fail(cid, after_id):
        raise error

    oh.events_since = fail
    _, t = await run_task(ov, TASK)
    assert t["status"] == "failed" and t["outcome"] == outcome
