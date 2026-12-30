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
from overseer.runner import START_KEY, SUPERVISOR_RETRY_SECONDS, SWAP_KEY, UNSTOPPED_KEY, Overseer
from overseer.store import Store
from overseer.supervisor import SupervisorError

from conftest import FakeOpenHands, FakeSupervisor, decision, ev, make_config, run_task, state

TASK = "Create hello.py that prints hello, with a test."
LOCAL = "openai/qwen3.8-27b"
WORK = [state(1, "running"), ev(2, "run", args={"command": "python hello.py"}),
        ev(3, "obs:run", extras={"metadata": {"exit_code": 0}}, content="hello")]
FINISH = [ev(4, "finish", args={"final_thought": "Done."}), state(5, "finished")]
ASK = [ev(4, "message", args={"content": "Should I add tests?"}), state(5, "awaiting_user_input")]
RESUME = [state(6, "running"), ev(7, "run", args={"command": "pytest"})]
FINISH2 = [ev(9, "finish", args={"final_thought": "Done with tests."}), state(10, "finished")]
WRITES = ("create_task", "update", "add_decision", "set_meta", "delete_meta", "end")
READS = ("task", "get_meta", "tasks", "decisions")


class Disk:
    """Makes store calls fail as on a full or locked database."""

    def __init__(self, store, names=WRITES):
        self.left, self.skip, self.calls, self.failed = 0, 0, 0, []
        for name in names:
            setattr(store, name, self._wrap(name, getattr(store, name)))

    def _wrap(self, name, real):
        def call(*a, **kw):
            self.calls += 1
            if self.skip:
                self.skip -= 1
            elif self.left:
                self.left -= 1
                self.failed.append(name)
                raise sqlite3.OperationalError("database or disk is full")
            return real(*a, **kw)
        return call

    def fail(self, times=-1, skip=0):  # -1: until free(); `skip` calls still work
        self.left, self.skip = times, skip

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

    async def review(r, s):
        out = await real(r, s)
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


# ── never two agents, and the cloud model is not left saved ─────────────────

def watch_creates(oh):
    """What holds at every start: the conversations still running, and the saved model."""
    create, seen = oh.create_conversation, []

    async def watched(message, *a, **kw):
        running = [c["cid"] for c in oh.created if c["cid"] not in oh.stopped]
        cloud = oh.current_settings["llm_model"] != LOCAL
        seen.append((running, cloud != ("Original task:" in message)))
        return await create(message, *a, **kw)

    oh.create_conversation = watched
    return seen


def restart(ov, oh):
    """The overseer started again: the same database and OpenHands, a reviewer that says done."""
    return Overseer(ov.cfg, ov.store, oh, FakeSupervisor([decision("done")] * 20), ov.mint_token,
                    clock=ov.clock, sleep=ov.sleep)


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [1, 3, 5])
async def test_the_next_task_waits_for_a_leftover_to_be_recorded(harness, failures):
    ov, oh, _, _ = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    disk, seen = Disk(ov.store), watch_creates(oh)
    events, stop, refused = oh.events_since, oh.stop, []

    async def gone(cid, after_id):
        if cid == "c1":
            raise httpx.ConnectError("refused")
        return await events(cid, after_id)

    async def refuse_once(cid):
        if not refused:
            refused.append(cid)
            disk.fail(failures)
            raise httpx.ConnectError("refused")
        await stop(cid)

    oh.events_since, oh.stop = gone, refuse_once
    first, second = ov.submit(TASK), ov.submit("Second task: create bye.py.")
    one, two = await finish(ov, first, second)
    assert one["status"] == "failed" and two["status"] == "done"
    assert [running for running, _ in seen] == [[], []] and sorted(oh.stopped) == ["c1", "c2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [WRITES, WRITES + READS], ids=["writes", "reads-too"])
async def test_the_local_model_comes_back_while_the_database_still_fails(harness, names):
    ov, oh, _, _ = harness([decision("escalate", "Fix it."), decision("done")],
                           cfg=make_config(max_runtime_minutes=100_000),
                           scripts=[[WORK, ASK], [[state(1, "running")], FINISH]])
    disk = Disk(ov.store, names)

    def break_both():  # the database, and the first try to put the local model back
        disk.fail()
        oh.fail_settings = 1

    after(oh, "create_conversation", break_both, nth=2)
    tid = ov.submit(TASK)
    await until(lambda: ov.db_waiting and oh.current_settings["llm_model"] == LOCAL)
    disk.free()
    [t] = await finish(ov, tid)
    await asyncio.wait_for(ov._recovery, timeout=5)
    assert t["status"] == "done" and t["conversations"] == ["c1", "c2"] and oh.stopped == ["c1", "c2"]
    assert oh.current_settings["llm_model"] == LOCAL and ov.store.get_meta(SWAP_KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_works", [True, False], ids=["stopped", "openhands-gone-too"])
@pytest.mark.parametrize("last_write", ["save_settings", "create_conversation"])
async def test_no_cloud_agent_is_left_by_a_shutdown_during_the_wait(harness, last_write, stop_works):
    """The database fails from the cloud settings on (the start record), or from the
    start of the conversation on (the new ID)."""
    ov, oh, _, _ = harness([decision("escalate", "Fix it.")],
                           scripts=[[WORK, ASK], [[state(1, "running")]], [WORK, FINISH]])
    disk, seen = Disk(ov.store), watch_creates(oh)
    after(oh, last_write, disk.fail, nth=2 if last_write == "create_conversation" else 1)
    tid = ov.submit(TASK)
    await until(lambda: ov.db_waiting)
    stop = oh.stop
    if not stop_works:
        async def refused(cid):
            raise httpx.ConnectError("refused")

        oh.stop = refused
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    assert ("c2" in oh.stopped) == stop_works
    oh.stop = stop
    disk.free()
    again = restart(ov, oh)
    await again.resume()
    second = again.submit("Second task: create bye.py.")
    one, two = await finish(again, tid, second)
    assert one["status"] == two["status"] == "done"
    assert [running for running, _ in seen] == [[], [], []] and set(oh.stopped) == {"c1", "c2", "c3"}
    assert not any(wrong for _, wrong in seen) and oh.current_settings["llm_model"] == LOCAL


@pytest.mark.asyncio
async def test_a_conversation_the_task_has_recorded_is_not_taken_for_an_unanswered_one(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it.")],
                           scripts=[[WORK, ASK], [[state(1, "running")], [], FINISH]])
    disk, update = Disk(ov.store), ov.store.update

    def then_fail(tid, **fields):
        update(tid, **fields)
        if fields.get("escalated"):
            disk.fail()

    ov.store.update = then_fail
    tid = ov.submit(TASK)
    await until(lambda: ov.db_waiting)
    await asyncio.wait_for(ov.shutdown(), timeout=5)
    disk.free()
    assert ov.store.get_meta(START_KEY) and oh.stopped == ["c1"]
    again = restart(ov, oh)
    await again.resume()
    [t] = await finish(again, tid)
    await asyncio.wait_for(again._cleanup, timeout=5)
    assert t["status"] == "done" and oh.stopped == ["c1", "c2"] and ov.store.get_meta(START_KEY) is None


# ── a damaged database, a stop before the start, the timing ─────────────────

def damaged(*a, **kw):
    raise sqlite3.DatabaseError("database disk image is malformed")


@pytest.mark.asyncio
async def test_a_damaged_database_is_not_retried_and_the_end_is_not_silent(harness, caplog):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    calls = []

    def broken(*a, **kw):
        calls.append(a)
        damaged()

    def damage():  # the decision and the end
        ov.store.add_decision = ov.store.end = broken

    after(oh, "events_since", damage)
    tid = ov.submit(TASK)
    [t] = await finish(ov, tid)  # the runner itself does not die of it
    assert len(calls) == 2 and not ov.db_waiting and ov.runs[tid].ended and oh.stopped == ["c1"]
    assert "its end cannot be recorded" in caplog.text
    assert "the overseer's database cannot be written" in ov.problems()


def test_health_names_a_damaged_database(service):
    client, ov, _ = service
    ov.store.set_meta = damaged
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["problems"] == ["the overseer's database cannot be written"]


@pytest.mark.asyncio
async def test_the_cleanup_loop_survives_a_damaged_database(harness):
    ov, oh, _, _ = harness([])
    ov.remember_unstopped("conv-stuck")
    stop, read = oh.stop, ov.store.get_meta

    async def refused(cid):
        def once(key):
            ov.store.get_meta = read
            damaged()

        oh.stop, ov.store.get_meta = stop, once
        raise httpx.ConnectError("refused")

    oh.stop = refused
    ov.stop_leftovers_later()
    await asyncio.wait_for(ov._cleanup, timeout=5)
    assert oh.stopped == ["conv-stuck"]


@pytest.mark.asyncio
async def test_no_conversation_is_started_for_a_task_stopped_while_the_request_was_recorded(harness):
    ov, oh, _, _ = harness([])
    disk = Disk(ov.store, ("set_meta",))
    disk.fail()
    tid = ov.submit(TASK)
    await until(lambda: ov.db_waiting)
    assert await ov.stop_task(tid)
    disk.free()
    [t] = await finish(ov, tid)
    assert t["status"] == "stopped" and oh.created == [] and ov.store.get_meta(START_KEY) is None


@pytest.mark.asyncio
async def test_a_healthy_database_leaves_the_timing_as_it_was(harness):
    ov, _, sup, clock = harness([SupervisorError("refused"), decision("steer", "Add a test."), decision("done")],
                                scripts=[[WORK, ASK, [], RESUME, FINISH2]])
    review, seen = sup.review, []

    async def slow(r, s):
        run = next(iter(ov.runs.values()))
        seen.append((clock.t, run.retry_after, run.last_review, run.grace_until))
        clock.t += 100  # the review takes this long
        return await review(r, s)

    sup.review = slow
    _, t = await run_task(ov, TASK)
    (first, *_), (second, retry_after, *_), (_, _, last_review, grace_until) = seen
    assert t["status"] == "done"
    # counted from the poll before the review, not from its end
    assert retry_after == first + SUPERVISOR_RETRY_SECONDS
    assert last_review == second and grace_until == second + 30


# ── every store call of a whole run ─────────────────────────────────────────

def whole_run(harness):
    """Steer, escalation, done, and a second task behind them."""
    ov, oh, sup, _ = harness(
        [decision("steer", "Add a test."), decision("escalate", "Fix it."), decision("done"), decision("done")],
        scripts=[[WORK, ASK, [], RESUME, [ev(9, "message", args={"content": "Stuck."}),
                                          state(10, "awaiting_user_input")]],
                 [[state(1, "running")], FINISH], [WORK, FINISH]])
    disk, seen = Disk(ov.store, WRITES + READS), watch_creates(oh)
    return ov, oh, sup, disk, seen


async def settled(ov, oh, disk, seen, tids):
    """Every task has ended; what never may happen has not."""
    for tid in tids:
        await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    for loop in (ov._recovery, ov._cleanup):
        if loop:
            await asyncio.wait_for(loop, timeout=5)
    disk.free()  # faults that nothing came to: not for the reads below
    ends = [ov.store.task(t) for t in tids]
    assert not any(running for running, _ in seen), seen  # never two agents at once
    assert not any(wrong for _, wrong in seen), seen      # the cloud model only for the escalated one
    assert {c["cid"] for c in oh.created} == set(oh.stopped)
    assert oh.current_settings["llm_model"] == LOCAL
    assert [ov.store.get_meta(k) for k in (SWAP_KEY, START_KEY, UNSTOPPED_KEY)] == [None] * 3
    return [t["status"] for t in ends]


async def run_whole(harness, failures, at):
    ov, oh, sup, disk, seen = whole_run(harness)
    tids = [ov.submit(TASK), ov.submit("Second task: create bye.py.")]
    disk.calls = 0
    disk.fail(failures, skip=at)
    statuses = await settled(ov, oh, disk, seen, tids)
    calls = disk.calls
    return calls, (statuses, oh.messages, [c["cid"] for c in oh.created], oh.stopped, len(sup.reviews),
                   [actions(ov, t) for t in tids])


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [1, 2, 6])
async def test_failures_at_any_store_call_change_nothing(harness, failures):
    calls, healthy = await run_whole(harness, 0, 0)
    assert healthy[0] == ["done", "done"] and healthy[2] == ["c1", "c2", "c3"] and calls > 30
    for at in range(calls):
        _, outcome = await run_whole(harness, failures, at)
        assert outcome == healthy, f"calls {at} to {at + failures - 1} failed"


@pytest.mark.asyncio
async def test_a_database_that_fails_for_good_then_a_restart(harness):
    calls, _ = await run_whole(harness, 0, 0)
    for at in range(calls):
        ov, oh, _, disk, seen = whole_run(harness)
        tids = [ov.submit(TASK), ov.submit("Second task: create bye.py.")]
        disk.fail(skip=at)
        await until(lambda ov=ov: ov.db_waiting or all(run.handle.done() for run in ov.runs.values()))
        for _ in range(100):
            await asyncio.sleep(0)
        await asyncio.wait_for(ov.shutdown(), timeout=5)
        disk.free()
        again = restart(ov, oh)
        await again.resume()
        ended = [t for t in tids if ov.store.task(t)["status"] not in ("queued", "running")]
        try:
            await settled(again, oh, disk, seen, [t for t in tids if t not in ended])
            assert len(oh.messages) <= 1
        except (AssertionError, TimeoutError) as e:
            raise AssertionError(f"failing from call {at} on: {e!r}") from e
