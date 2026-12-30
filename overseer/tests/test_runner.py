import asyncio

import pytest

from overseer.supervisor import SupervisorError

from conftest import decision, ev, make_config, run_task, state

WORK = [state(1, "running"), ev(2, "run", args={"command": "python hello.py"}),
        ev(3, "obs:run", extras={"metadata": {"exit_code": 0}}, content="hello")]
FINISH = [ev(4, "finish", args={"final_thought": "Done."}), state(5, "finished")]
ASK = [ev(4, "message", args={"content": "Should I add tests?"}), state(5, "awaiting_user_input")]
RESUME = [state(6, "running"), ev(7, "run", args={"command": "pytest"}),
          ev(8, "obs:run", extras={"metadata": {"exit_code": 0}}, content="1 passed")]
FINISH2 = [ev(9, "finish", args={"final_thought": "Done with tests."}), state(10, "finished")]

pytestmark = pytest.mark.asyncio


async def test_done_stops_the_conversation_and_writes_a_report(harness):
    ov, oh, sup, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    _, t = await run_task(ov)
    assert t["status"] == "done"
    assert oh.stopped == ["c1"]
    assert "hello.py" in t["report"] and "+print('hello')" in t["report"]
    assert len(sup.reviews) == 1
    review = sup.reviews[0]
    assert review.agent_state == "finished"
    assert "RUN: python hello.py" in review.log and "A hello.py" in review.changed_files


async def test_steer_sends_the_message_then_finishes(harness):
    ov, oh, sup, _ = harness([decision("steer", "Yes, add a pytest test."), decision("done")],
                             scripts=[[WORK, ASK, [], RESUME, FINISH2]])
    _, t = await run_task(ov)
    assert oh.messages == [("c1", "Yes, add a pytest test.")]
    assert t["steers"] == 1 and t["status"] == "done"
    assert "pytest" in sup.reviews[1].log  # the second review sees only new activity
    assert "python hello.py" not in sup.reviews[1].log


async def test_continue_while_idle_becomes_a_nudge(harness):
    ov, oh, _, _ = harness([decision("continue"), decision("done")],
                           scripts=[[WORK, ASK, [], RESUME, FINISH2]])
    _, t = await run_task(ov)
    assert oh.messages and "not finished" in oh.messages[0][1]
    assert t["status"] == "done"


async def test_steer_limit_ends_the_run(harness):
    ov, oh, _, _ = harness([decision("steer", "again")] * 3, cfg=make_config(max_steers=2),
                           scripts=[[WORK, ASK, [], [state(6, "running")], [state(7, "awaiting_user_input")],
                                     [], [state(8, "running")], [state(9, "awaiting_user_input")]]])
    _, t = await run_task(ov)
    assert t["status"] == "stopped" and "steer limit" in t["outcome"]
    assert len(oh.messages) == 2


async def test_escalation_swaps_settings_only_while_the_new_conversation_starts(harness):
    ov, oh, sup, _ = harness(
        [decision("escalate", "Fix the import error in hello.py.", notes="hello.py exists; import fails"),
         decision("done")],
        scripts=[[WORK, ASK], [[state(1, "running")], FINISH]])
    _, t = await run_task(ov)
    assert t["status"] == "done" and t["escalated"] == 1 and t["escalations"] == 1
    assert t["conversations"] == ["c1", "c2"] and oh.stopped == ["c1", "c2"]
    # c2 was created while the escalation model and the minted token were in place...
    assert oh.created[1]["settings"]["llm_model"] == "bedrock/anthropic.claude-opus-5-5"
    assert oh.settings_log[0] == {"llm_model": "bedrock/anthropic.claude-opus-5-5",
                                  "llm_base_url": "https://bedrock-runtime.us-east-1.amazonaws.com",
                                  "llm_api_key": "bedrock-token"}
    assert oh.created[1]["settings"]["llm_base_url"] == "https://bedrock-runtime.us-east-1.amazonaws.com"
    # ...and the local model and key came back right after.
    assert oh.settings_log[1] == {"llm_model": "openai/qwen3.8-27b",
                                  "llm_base_url": "http://vllm-4gpu:8000/v1", "llm_api_key": "local-llm"}
    assert "Fix the import error" in oh.created[1]["message"]
    assert "hello.py exists; import fails" in oh.created[1]["message"]
    assert sup.reviews[1].escalated and not sup.reviews[1].escalation_available


async def test_settings_are_restored_when_the_escalated_conversation_fails_to_start(harness):
    ov, oh, _, _ = harness([decision("escalate", "retry")], scripts=[[WORK, ASK]])
    oh_create = oh.create_conversation

    async def create_then_fail(*a, **kw):
        if oh.created:
            raise RuntimeError("create failed")
        return await oh_create(*a, **kw)

    oh.create_conversation = create_then_fail
    _, t = await run_task(ov)
    assert t["status"] == "failed"
    assert oh.current_settings["llm_model"] == "openai/qwen3.8-27b"
    assert oh.settings_log[-1]["llm_api_key"] == "local-llm"


async def test_escalation_without_a_configured_model_stops(harness):
    ov, oh, _, _ = harness([decision("escalate", "retry")], cfg=make_config(escalation_llm_model=""),
                           scripts=[[WORK, ASK]])
    _, t = await run_task(ov)
    assert t["status"] == "stopped" and "unavailable" in t["outcome"]
    assert oh.settings_log == [] and len(oh.created) == 1


async def test_repeated_supervisor_failures_end_the_run(harness):
    ov, oh, _, _ = harness([SupervisorError("refused")] * 3, scripts=[[WORK, ASK]])
    _, t = await run_task(ov)
    assert t["status"] == "failed" and "supervisor unavailable" in t["outcome"]
    assert oh.stopped == ["c1"]
    actions = [d["action"] for d in ov.store.decisions(t["id"])]
    assert actions.count("review_failed") == 3


async def test_risky_command_triggers_an_immediate_review(harness):
    risky = [state(1, "running"), ev(2, "run", args={"command": "git push origin main"})]
    ov, oh, sup, _ = harness([decision("stop")], scripts=[[risky]])
    _, t = await run_task(ov)
    assert t["status"] == "stopped"
    assert sup.reviews[0].risky and "git push" in sup.reviews[0].risky[0]


async def test_runtime_limit(harness):
    working = [[state(1, "running")]] + [[ev(i, "run", args={"command": "sleep 60"})] for i in range(2, 400)]
    ov, oh, sup, _ = harness([decision("continue")] * 50,
                             cfg=make_config(max_runtime_minutes=10, review_seconds=10_000),
                             scripts=[working])
    _, t = await run_task(ov)
    assert t["status"] == "stopped" and "runtime limit" in t["outcome"]
    assert oh.stopped == ["c1"]


async def test_operator_stop(harness):
    import asyncio
    working = [[state(1, "running")]] + [[ev(i, "run", args={"command": "make"})] for i in range(2, 50)]
    ov, oh, _, _ = harness([], cfg=make_config(review_seconds=10_000), scripts=[working])
    tid = ov.submit("Build the project and fix warnings.")
    await asyncio.sleep(0)
    assert await ov.stop_task(tid)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    t = ov.store.task(tid)
    assert t["status"] == "stopped" and t["outcome"] == "stopped by operator"
    assert oh.stopped == ["c1"]


# ── external supervisor: decisions arrive through Overseer.decide ────────────

async def test_external_supervisor_flags_the_run_and_applies_decisions(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    oh.echo = False  # this is about the API, not about how a message comes back as an event
    tid = ov.submit("Create hello.py that prints hello, with a test.")

    d = await ov.digest(tid, wait=5)
    assert d["review_due"] and d["due_reasons"] == ["agent is awaiting_user_input"]
    assert "Should I add tests?" in d["log"] and d["changed_files"] == ["A hello.py"]

    assert await ov.decide(tid, "steer", "it asked", "Yes, add a pytest test.", "asked about tests",
                           cursor=d["cursor"]) is False
    assert oh.messages == [("c1", "Yes, add a pytest test.")]
    d = await ov.digest(tid)
    assert not d["review_due"] and d["log"] == "(no new activity)" and d["notes"] == "asked about tests"

    assert await ov.decide(tid, "done", "verified", cursor=d["cursor"]) is True
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    t = ov.store.task(tid)
    assert t["status"] == "done" and t["steers"] == 1 and "hello.py" in t["report"]
    assert t["notes"] == "asked about tests"  # empty notes keep the previous ones
    assert [(x["source"], x["action"]) for x in ov.store.decisions(tid)] == [
        ("operator", "steer"), ("operator", "done"), ("operator", "end")]
    assert oh.stopped == ["c1"]

    assert await ov.decide(tid, "continue", "too late") is None
    assert (await ov.digest(tid))["status"] == "done"
    assert await ov.digest("nope") is None


async def test_a_run_that_ends_while_a_reviewer_waits_is_shown_as_ended(harness):
    ov, _, _, _ = harness(None, scripts=[[WORK]])
    tid = ov.submit("Create hello.py that prints hello, with a test.")
    while ov.store.task(tid)["status"] != "running":
        await asyncio.sleep(0)
    waiting = asyncio.ensure_future(ov.digest(tid, wait=5))
    await asyncio.sleep(0)
    assert not waiting.done() and await ov.stop_task(tid)
    d = await waiting
    assert d["status"] == "stopped" and d["outcome"] == "stopped by operator"


async def test_external_supervisor_never_ends_a_run_on_its_own_before_the_runtime_limit(harness):
    ov, oh, _, _ = harness(None, cfg=make_config(max_runtime_minutes=5), scripts=[[WORK, ASK]])
    tid, t = await run_task(ov)
    assert t["status"] == "stopped" and t["outcome"] == "runtime limit (5 min)"
    assert oh.messages == [] and t["reviews"] == 0
