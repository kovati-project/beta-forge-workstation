"""Issue #276: one task at a time, OpenHands errors, resume, stop during start,
leaked conversations, limits and the crash-safe escalation settings swap."""

import asyncio

import httpx
import pytest

from overseer.openhands import OpenHands
from overseer.runner import MAX_OPENHANDS_ERRORS, SWAP_KEY

from conftest import decision, ev, make_config, run_task, state

WORK = [state(1, "running"), ev(2, "run", args={"command": "python hello.py"}),
        ev(3, "obs:run", extras={"metadata": {"exit_code": 0}}, content="hello")]
FINISH = [ev(4, "finish", args={"final_thought": "Done."}), state(5, "finished")]
ASK = [ev(4, "message", args={"content": "Should I add tests?"}), state(5, "awaiting_user_input")]

pytestmark = pytest.mark.asyncio


async def spin(n=20):
    for _ in range(n):
        await asyncio.sleep(0)


def record_statuses_at_create(ov, oh, tids):
    """Wrap create_conversation to note every task's status when it is called."""
    seen, create = [], oh.create_conversation

    async def wrapped(*a, **kw):
        seen.append({tid: ov.store.task(tid)["status"] for tid in tids})
        return await create(*a, **kw)

    oh.create_conversation = wrapped
    return seen


# ── one task at a time ──────────────────────────────────────────────────────

async def test_tasks_run_one_at_a_time_in_submission_order(harness):
    ov, oh, _, _ = harness([decision("done"), decision("done")], scripts=[[WORK, FINISH], [WORK, FINISH]])
    tids = []
    seen = record_statuses_at_create(ov, oh, tids)
    first = ov.submit("First task: create hello.py.")
    second = ov.submit("Second task: create bye.py.")
    tids += [first, second]
    await asyncio.wait_for(ov.runs[first].handle, timeout=5)
    await asyncio.wait_for(ov.runs[second].handle, timeout=5)
    assert [c["message"][:6] for c in oh.created] == ["First ", "Second"]
    assert ov.store.task(first)["status"] == ov.store.task(second)["status"] == "done"
    # The second conversation was created only after the first task had ended.
    assert seen[0] == {first: "queued", second: "queued"}
    assert seen[1] == {first: "done", second: "queued"}
    assert oh.stopped == ["c1", "c2"]


async def test_stopping_a_queued_task_ends_it_without_a_conversation(harness):
    working = [[state(1, "running")]] + [[ev(i, "run", args={"command": "make"})] for i in range(2, 50)]
    ov, oh, _, _ = harness([], cfg=make_config(review_seconds=10_000), scripts=[working])
    first = ov.submit("Build the project and fix warnings.")
    second = ov.submit("Another task that has to wait.")
    await spin()
    assert await ov.stop_task(second)
    t = ov.store.task(second)
    assert t["status"] == "stopped" and t["outcome"] == "stopped by operator"
    assert len(oh.created) == 1
    assert not await ov.stop_task(second)  # already ended
    await ov.stop_task(first)
    await asyncio.wait_for(ov.runs[first].handle, timeout=5)


# ── OpenHands errors ────────────────────────────────────────────────────────

async def test_transient_openhands_errors_are_retried(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK + FINISH]])
    oh.event_errors = MAX_OPENHANDS_ERRORS - 1
    _, t = await run_task(ov)
    assert t["status"] == "done"


async def test_openhands_errors_in_a_row_fail_the_task(harness):
    ov, oh, _, clock = harness([], scripts=[[WORK]])
    oh.event_errors = MAX_OPENHANDS_ERRORS
    start = clock()
    _, t = await run_task(ov)
    assert t["status"] == "failed" and "OpenHands is restarting" in t["outcome"]
    assert oh.stopped == ["c1"]
    assert clock() - start > 15 * (2 + 4 + 8 + 16)  # it backed off between polls


async def test_openhands_client_retries_gets_but_not_posts():
    calls = {"GET": 0, "POST": 0}

    def handler(request):
        calls[request.method] += 1
        if calls[request.method] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"llm_model": "m"})

    oh = OpenHands("http://oh", transport=httpx.MockTransport(handler), retry_delays=(0, 0))
    assert await oh.settings() == {"llm_model": "m"}
    assert calls["GET"] == 3
    with pytest.raises(httpx.HTTPStatusError):
        await oh.send_message("c1", "hi")
    assert calls["POST"] == 1
    await oh.aclose()


async def test_openhands_client_does_not_retry_client_errors():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(404)

    oh = OpenHands("http://oh", transport=httpx.MockTransport(handler), retry_delays=(0, 0))
    with pytest.raises(httpx.HTTPStatusError):
        await oh.conversation("c1")
    assert len(calls) == 1
    await oh.aclose()


async def test_openhands_health_uses_a_short_timeout():
    seen = {}

    def handler(request):
        seen.update(request.extensions["timeout"])
        return httpx.Response(200)

    oh = OpenHands("http://oh", transport=httpx.MockTransport(handler))
    assert await oh.health()
    assert seen["read"] <= 3
    await oh.aclose()


# ── leaked conversations and stop during start ──────────────────────────────

async def test_a_conversation_that_fails_to_start_is_stopped(harness):
    ov, oh, _, _ = harness([])
    oh.status["c1"] = "ERROR"
    _, t = await run_task(ov)
    assert t["status"] == "failed" and "failed to start" in t["outcome"]
    assert oh.stopped == ["c1"]


async def test_a_conversation_that_never_starts_is_stopped(harness):
    ov, oh, _, _ = harness([])
    oh.status["c1"] = "STARTING"
    _, t = await run_task(ov)
    assert t["status"] == "failed" and "did not start" in t["outcome"]
    assert oh.stopped == ["c1"]


async def test_stop_while_the_conversation_starts(harness):
    ov, oh, _, clock = harness([])
    oh.status["c1"] = "STARTING"
    start = clock()
    tid = ov.submit("Build the project and fix warnings.")
    await spin(5)
    assert await ov.stop_task(tid)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    t = ov.store.task(tid)
    assert t["status"] == "stopped" and t["outcome"] == "stopped by operator"
    assert oh.stopped == ["c1"]
    assert clock() - start < 30  # not the 180 s start timeout
    assert not ov.lock.locked()


async def test_an_escalated_conversation_that_fails_to_start_is_stopped(harness):
    ov, oh, _, _ = harness([decision("escalate", "retry")], scripts=[[WORK, ASK]])
    oh.status["c2"] = "ERROR"
    _, t = await run_task(ov)
    assert t["status"] == "failed"
    assert "c2" in oh.stopped
    assert oh.current_settings["llm_model"] == "openai/qwen3.8-27b"
    assert ov.store.get_meta(SWAP_KEY) is None


# ── resume ──────────────────────────────────────────────────────────────────

async def test_resume_rebuilds_signals_and_reviews_only_unreviewed_events(harness):
    ov, oh, sup, _ = harness([decision("done")])
    tid = ov.store.create_task("Create hello.py that prints hello, with a test.", None, None)
    ov.store.update(tid, status="running", conversation="c9", conversations=["c9"],
                    last_event_id=5, reviews=1)
    reviewed = WORK + [ev(4, "run", args={"command": "git push origin main"}), state(5, "awaiting_user_input")]
    unreviewed = [state(6, "running"), ev(7, "run", args={"command": "pytest"}),
                  ev(8, "finish", args={"final_thought": "Done."}), state(9, "finished")]
    oh.served["c9"], oh.scripts["c9"] = reviewed + unreviewed, []

    await ov.resume()
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    t = ov.store.task(tid)
    assert t["status"] == "done" and len(sup.reviews) == 1
    review = sup.reviews[0]
    assert review.agent_state == "finished"
    assert "RUN: pytest" in review.log and "python hello.py" not in review.log
    assert review.risky == []  # the git push was flagged in an earlier review
    assert ov.runs[tid].sig.commands == 3  # counters cover the whole conversation


async def test_resume_without_new_events_keeps_the_reviewed_idle_state(harness):
    ov, oh, sup, _ = harness([], cfg=make_config(max_runtime_minutes=10, idle_review_seconds=10_000))
    tid = ov.store.create_task("Create hello.py that prints hello, with a test.", None, None)
    ov.store.update(tid, status="running", conversation="c9", conversations=["c9"], last_event_id=5)
    oh.served["c9"], oh.scripts["c9"] = WORK + ASK, []
    ov.runs.clear()
    await ov.resume()
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    # The agent was already awaiting input at the last review: no new review is due.
    assert sup.reviews == [] and "runtime limit" in ov.store.task(tid)["outcome"]


async def test_last_event_id_is_saved_at_review_not_at_fetch(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit("Create hello.py that prints hello, with a test.")
    d = await ov.digest(tid, wait=5)
    assert d["review_due"]
    assert ov.store.task(tid)["last_event_id"] == -1  # fetched, not reviewed yet
    await ov.decide(tid, "continue", "fine", cursor=(await ov.digest(tid))["cursor"])
    assert ov.store.task(tid)["last_event_id"] == 5
    await ov.stop_task(tid)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)


async def test_resume_starts_running_tasks_before_queued_ones(harness):
    ov, oh, _, _ = harness([decision("done"), decision("done")], scripts=[[WORK, FINISH]])
    queued = ov.store.create_task("A queued task, submitted first.", None, None)
    running = ov.store.create_task("A running task, submitted second.", None, None)
    ov.store.update(running, status="running", conversation="c9", conversations=["c9"])
    oh.served["c9"], oh.scripts["c9"] = [], [WORK, FINISH]
    seen = record_statuses_at_create(ov, oh, [queued, running])
    await ov.resume()
    await asyncio.wait_for(ov.runs[running].handle, timeout=5)
    await asyncio.wait_for(ov.runs[queued].handle, timeout=5)
    assert ov.store.task(running)["status"] == ov.store.task(queued)["status"] == "done"
    assert seen == [{queued: "queued", running: "done"}]


# ── limits and operator messages ────────────────────────────────────────────

async def test_external_mode_enforces_the_review_limit(harness):
    ov, oh, _, _ = harness(None, cfg=make_config(max_reviews=1), scripts=[[WORK, ASK, [state(6, "running")],
                                                                         [state(7, "awaiting_user_input")]]])
    tid = ov.submit("Create hello.py that prints hello, with a test.")
    d = await ov.digest(tid, wait=5)
    assert d["review_due"]
    assert await ov.decide(tid, "steer", "it asked", "Yes, add tests.", cursor=d["cursor"]) is False
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    t = ov.store.task(tid)
    assert t["status"] == "stopped" and t["outcome"] == "review limit (1)"


async def test_operator_message_starts_a_grace_period(harness):
    ov, oh, _, clock = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit("Create hello.py that prints hello, with a test.")
    await spin()
    await clock.sleep(15)
    await spin()
    assert await ov.message(tid, "Yes, add tests.")
    run = ov.runs[tid]
    assert run.grace_until >= clock() + 30
    # the stale idle state is not a new stop
    assert not any(r.startswith("agent is") for r in run._due(clock(), idle=True))
    await ov.stop_task(tid)
    await asyncio.wait_for(run.handle, timeout=5)


# ── crash-safe escalation settings swap ─────────────────────────────────────

async def test_resume_restores_settings_left_swapped_by_a_crash(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    tid = ov.store.create_task("Escalated before the crash.", None, None)
    ov.store.update(tid, status="stopped")
    oh.current_settings["llm_model"] = "bedrock/anthropic.claude-opus-5-5"
    ov.store.set_meta(SWAP_KEY, {"task": tid, "llm_model": "openai/qwen3.8-27b",
                                 "llm_base_url": "http://vllm-4gpu:8000/v1", "conversation": "c-orphan"})
    queued = ov.store.create_task("Queued before the crash.", None, None)
    oh.fail_settings = 1  # the first restore attempt fails; it is retried

    await ov.resume()
    await asyncio.wait_for(ov.runs[queued].handle, timeout=5)
    assert ov.store.get_meta(SWAP_KEY) is None
    assert oh.current_settings["llm_model"] == "openai/qwen3.8-27b"
    assert oh.settings_log[-1]["llm_api_key"] == "local-llm"
    assert oh.stopped[0] == "c-orphan"
    # the queued task started only after the local model was back
    assert oh.created[0]["settings"]["llm_model"] == "openai/qwen3.8-27b"


async def test_a_failed_restore_after_escalation_is_retried_before_the_next_task(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it."), decision("done"), decision("done")],
                           scripts=[[WORK, ASK], [[state(1, "running")], FINISH], [WORK, FINISH]])
    calls = {"n": 0}
    save = oh.save_settings

    async def flaky_save(changes):
        calls["n"] += 1
        if calls["n"] == 2:  # the restore right after the escalated conversation starts
            raise httpx.ConnectError("OpenHands is restarting")
        await save(changes)

    oh.save_settings = flaky_save
    first = ov.submit("First task, escalated.")
    second = ov.submit("Second task, after the escalation.")
    await asyncio.wait_for(ov.runs[first].handle, timeout=5)
    await asyncio.wait_for(ov.runs[second].handle, timeout=5)
    assert ov.store.task(first)["escalated"] == 1
    assert oh.created[1]["settings"]["llm_model"] == "bedrock/anthropic.claude-opus-5-5"
    assert oh.created[2]["settings"]["llm_model"] == "openai/qwen3.8-27b"
    assert ov.store.get_meta(SWAP_KEY) is None
    assert "c2" not in oh.stopped[:1]  # the recorded escalated conversation was not stopped as an orphan


async def test_a_decision_for_a_resumed_task_still_in_the_queue_is_refused(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK]])
    first = ov.submit("A task that holds the slot.")
    waiting = ov.store.create_task("A resumed task waiting its turn.", None, None)
    ov.store.update(waiting, status="running", conversation="c9", conversations=["c9"], last_event_id=7)
    ov._start(waiting)
    await spin()
    assert await ov.decide(waiting, "continue", "too early") is None
    assert ov.store.task(waiting)["last_event_id"] == 7
    assert await ov.stop_task(waiting)  # queued: ended at once, its handle cancelled
    assert ov.store.task(waiting)["status"] == "stopped" and "c9" in oh.stopped
    await ov.stop_task(first)
    await asyncio.wait_for(ov.runs[first].handle, timeout=5)


async def test_time_spent_queued_does_not_count_against_the_runtime_limit(harness):
    working = [[state(1, "running")]] + [[ev(i, "run", args={"command": "sleep 60"})] for i in range(2, 200)]
    ov, oh, sup, clock = harness([decision("done")], cfg=make_config(max_runtime_minutes=10, review_seconds=10_000),
                                 scripts=[working, [WORK, FINISH]])
    first = ov.submit("A long task that hits the runtime limit.")
    second = ov.submit("A short task that waited behind it.")
    await asyncio.wait_for(ov.runs[first].handle, timeout=5)
    await asyncio.wait_for(ov.runs[second].handle, timeout=5)
    assert "runtime limit" in ov.store.task(first)["outcome"]
    t = ov.store.task(second)
    assert t["status"] == "done"  # its 10+ minutes in the queue did not count
    assert t["started"] - t["created"] >= 600


# ── OpenHands unavailable while a task's conversation starts ────────────────

def http_status(code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://oh/api/conversations")
    return httpx.HTTPStatusError(f"{code}", request=req, response=httpx.Response(code, request=req))


async def test_an_outage_at_start_is_retried_and_the_task_runs(harness):
    from overseer.runner import CREATE_BACKOFF
    ov, oh, _, clock = harness([decision("done")], scripts=[[WORK, FINISH]])
    oh.create_errors = [httpx.ConnectError("refused"), http_status(503), http_status(429)]
    statuses = []
    create = oh.create_conversation

    async def watch(*a, **kw):
        statuses.append(ov.store.task(tid)["status"])
        return await create(*a, **kw)

    oh.create_conversation = watch
    start = clock()
    tid = ov.submit("Create hello.py that prints hello, with a test.")
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    t = ov.store.task(tid)
    assert t["status"] == "done" and oh.create_attempts == 4
    assert statuses == ["queued"] * 4  # never marked failed (or running) while retrying
    assert clock() - start >= CREATE_BACKOFF * (1 + 2 + 4)  # exponential backoff
    assert [d["action"] for d in ov.store.decisions(tid)].count("start_retry") == 3


async def test_a_persistent_outage_fails_the_task_after_the_bound_and_the_next_gets_its_own_attempts(harness):
    from overseer.runner import CREATE_ATTEMPTS
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    oh.create_errors = [http_status(503)] * CREATE_ATTEMPTS  # OpenHands is back for the second task
    first = ov.submit("First task, during the outage.")
    second = ov.submit("Second task, queued behind it.")
    await asyncio.wait_for(ov.runs[first].handle, timeout=5)
    t = ov.store.task(first)
    assert t["status"] == "failed"
    assert f"OpenHands unavailable: could not start a conversation after {CREATE_ATTEMPTS} attempts" in t["outcome"]
    assert "503" in t["outcome"]
    await asyncio.wait_for(ov.runs[second].handle, timeout=5)
    assert ov.store.task(second)["status"] == "done"
    assert oh.create_attempts == CREATE_ATTEMPTS + 1


async def test_the_next_task_is_not_failed_instantly_after_an_outage(harness):
    from overseer.runner import CREATE_ATTEMPTS
    ov, oh, _, _ = harness([])
    oh.create_errors = [httpx.ConnectError("refused")] * (2 * CREATE_ATTEMPTS)
    first = ov.submit("First task, during the outage.")
    second = ov.submit("Second task, also during the outage.")
    await asyncio.wait_for(ov.runs[first].handle, timeout=5)
    await asyncio.wait_for(ov.runs[second].handle, timeout=5)
    assert oh.create_attempts == 2 * CREATE_ATTEMPTS  # each task made its own attempts
    for tid in (first, second):
        assert "OpenHands unavailable" in ov.store.task(tid)["outcome"]


async def test_a_4xx_at_start_fails_the_task_at_once(harness):
    ov, oh, _, _ = harness([])
    oh.create_errors = [http_status(400)]
    _, t = await run_task(ov)
    assert t["status"] == "failed" and "400" in t["outcome"]
    assert oh.create_attempts == 1


async def test_stop_during_the_start_backoff(harness):
    from overseer.runner import STOP_CHECK_SECONDS
    ov, oh, _, clock = harness([])
    oh.create_errors = [httpx.ConnectError("refused")] * 10
    tid = ov.submit("Create hello.py that prints hello, with a test.")
    while oh.create_attempts < 1:
        await asyncio.sleep(0)
    await spin(3)
    assert not ov.lock.locked()  # the global lock is not held across the backoff
    stopped_at = clock()
    assert await ov.stop_task(tid)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    t = ov.store.task(tid)
    assert t["status"] == "stopped" and t["outcome"] == "stopped by operator"
    assert clock() - stopped_at <= STOP_CHECK_SECONDS
    assert oh.create_attempts == 1


async def test_a_conversation_created_before_a_transient_error_is_stopped_then_retried(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    status = oh.conversation
    calls = {"n": 0}

    async def flaky(cid):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("slow")
        return await status(cid)

    oh.conversation = flaky
    _, t = await run_task(ov)
    assert t["status"] == "done" and t["conversations"] == ["c2"]
    assert oh.stopped[0] == "c1"  # the half-started one did not leak


async def test_settings_without_a_base_url_do_not_keep_the_bedrock_one(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it."), decision("done")],
                           scripts=[[WORK, ASK], [[state(1, "running")], FINISH]])
    oh.current_settings["llm_base_url"] = None
    await run_task(ov)
    assert not oh.current_settings["llm_base_url"]


# ── a decision that could not be carried out ────────────────────────────────

async def test_a_steer_that_was_not_delivered_is_reviewed_again(harness):
    ov, oh, sup, _ = harness([decision("steer", "Add a test."), decision("steer", "Add a test."), decision("done")],
                             scripts=[[WORK, ASK, [], [state(6, "running")], [state(7, "awaiting_user_input")]]])
    oh.message_errors = 1
    _, t = await run_task(ov)
    assert t["status"] == "done"
    assert [m for _, m in oh.messages] == ["Add a test."]
    assert sup.reviews[1].log == sup.reviews[0].log != "(no new activity)"
    assert "apply_failed" in [d["action"] for d in ov.store.decisions(t["id"])]
    assert t["reviews"] == 3


async def test_an_external_decision_that_failed_can_be_repeated(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit("Build the project and fix warnings.")
    await asyncio.wait_for(ov.runs[tid].due_event.wait(), timeout=5)
    before = await ov.digest(tid)
    oh.message_errors = 1
    with pytest.raises(httpx.ConnectError):
        await ov.decide(tid, "steer", "not tested", "Add a test.", cursor=before["cursor"])
    after = await ov.digest(tid)
    assert after["review_due"] and after["log"] == before["log"]
    assert await ov.decide(tid, "steer", "not tested", "Add a test.", cursor=before["cursor"]) is False
    assert [m for _, m in oh.messages] == ["Add a test."]
    await ov.stop_task(tid)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)


# ── the overseer stops while a conversation is starting ─────────────────────

async def test_shutdown_stops_a_conversation_that_is_starting(harness):
    ov, oh, _, _ = harness([])
    oh.status["c1"] = "STARTING"
    tid = ov.submit("Build the project and fix warnings.")
    await spin(5)
    await ov.shutdown()
    assert oh.stopped == ["c1"]  # before the caller closes the HTTP client
    t = ov.store.task(tid)
    assert t["status"] == "queued" and t["conversation"] is None  # starts afresh after the restart


async def test_a_conversation_left_starting_by_a_crash_is_stopped_first(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    tid = ov.store.create_task("Was starting when the overseer died.", None, None)
    ov.store.update(tid, conversation="c-left")
    stop, calls = oh.stop, []

    async def flaky_stop(cid):
        calls.append((cid, len(oh.created)))
        if len(calls) == 1:
            raise httpx.ConnectError("OpenHands is restarting")
        await stop(cid)

    oh.stop = flaky_stop
    await ov.resume()
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    t = ov.store.task(tid)
    assert t["status"] == "done" and t["conversations"] == ["c1"]
    assert calls[:2] == [("c-left", 0), ("c-left", 0)]  # nothing new before it was stopped
