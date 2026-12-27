"""A start request without an answer: OpenHands may have started the conversation all the same."""

import asyncio

import httpx
import pytest

from overseer.openhands import OpenHands
from overseer.runner import START_APPEARS, START_KEY, START_TIMEOUT, SWAP_KEY

from conftest import decision, ev, run_task, state

TASK = "Create hello.py that prints hello, with a test."
WORK = [state(1, "running"), ev(2, "run", args={"command": "python hello.py"})]
FINISH = [ev(4, "finish", args={"final_thought": "Done."}), state(5, "finished")]
ASK = [ev(4, "message", args={"content": "Should I add tests?"}), state(5, "awaiting_user_input")]

pytestmark = pytest.mark.asyncio


def lose_first_answer(oh, error, message=None):
    """The next create_conversation starts one, but its answer is lost."""
    create, lost = oh.create_conversation, []

    async def losing(text, *a, **kw):
        cid = await create(text, *a, **kw)
        if not lost and (message is None or message in text):
            lost.append(cid)
            raise error
        return cid

    oh.create_conversation = losing
    return lost


def http_503():
    req = httpx.Request("POST", "http://oh/api/conversations")
    return httpx.HTTPStatusError("503", request=req, response=httpx.Response(503, request=req))


@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("dropped"), http_503()],
                         ids=["timeout", "dropped", "503"])
async def test_the_first_conversation_is_stopped_before_the_second_starts(harness, error):
    ov, oh, _, _ = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    lost = lose_first_answer(oh, error)
    stopped_at_create, create = [], oh.create_conversation

    async def watch(*a, **kw):
        stopped_at_create.append(list(oh.stopped))
        return await create(*a, **kw)

    oh.create_conversation = watch
    _, t = await run_task(ov, TASK)
    assert lost == ["c1"] and stopped_at_create == [[], ["c1"]]
    assert t["status"] == "done" and t["conversations"] == ["c2"]
    assert ov.store.get_meta(START_KEY) is None


async def test_nothing_starts_until_a_late_conversation_can_have_appeared(harness):
    ov, oh, _, clock = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    lose_first_answer(oh, httpx.ReadTimeout("slow"))
    sent, listed, created = clock(), oh.conversations, []

    async def late():  # c1 is listed only after 40 s
        return [c for c in await listed() if c["conversation_id"] != "c1" or clock() - sent >= 40]

    create = oh.create_conversation

    async def timed(*a, **kw):
        created.append(clock() - sent)
        return await create(*a, **kw)

    oh.conversations, oh.create_conversation = late, timed
    _, t = await run_task(ov, TASK)
    assert t["status"] == "done" and oh.stopped[0] == "c1"
    assert len(created) == 2 and created[1] >= 40


async def test_a_timeout_that_started_nothing_is_retried(harness):
    ov, oh, _, clock = harness([decision("done")], scripts=[[WORK, FINISH]])
    oh.create_errors = [httpx.ReadTimeout("slow")]
    start = clock()
    _, t = await run_task(ov, TASK)
    assert t["status"] == "done" and t["conversations"] == ["c1"] and oh.create_attempts == 2
    assert clock() - start >= START_APPEARS


async def test_a_conversation_someone_else_opened_meanwhile_is_left_alone(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    oh.create_errors = [httpx.ReadTimeout("slow")]
    listed, first = oh.conversations, oh.first_message

    async def with_others():
        others = [{"conversation_id": c, "status": "RUNNING"} for c in ("ui-other", "ui-empty")]
        return await listed() + (others if oh.create_attempts else [])

    async def message(cid):
        return {"ui-other": "Something else.", "ui-empty": None}[cid] if cid.startswith("ui") else await first(cid)

    oh.conversations, oh.first_message = with_others, message
    _, t = await run_task(ov, TASK)
    assert t["status"] == "done"
    assert not [c for c in oh.stopped if c.startswith("ui")]


async def test_a_conversation_without_a_message_yet_is_waited_for(harness):
    ov, oh, _, clock = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    lose_first_answer(oh, httpx.ReadTimeout("slow"))
    sent, first = clock(), oh.first_message

    async def slow(cid):  # the sandbox needs longer than START_APPEARS
        return await first(cid) if clock() - sent > START_APPEARS + 30 else None

    oh.first_message = slow
    _, t = await run_task(ov, TASK)
    assert t["status"] == "done" and t["conversations"] == ["c2"] and oh.stopped[0] == "c1"
    assert START_APPEARS + 30 < START_TIMEOUT


async def test_it_is_stopped_even_when_the_task_is_stopped_first(harness):
    ov, oh, _, _ = harness([], scripts=[[]])
    lost = lose_first_answer(oh, httpx.ReadTimeout("slow"))
    tid = ov.submit(TASK)
    while not lost:
        await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert await ov.stop_task(tid)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    await asyncio.wait_for(ov._cleanup, timeout=5)
    assert ov.store.task(tid)["status"] == "stopped"
    assert oh.stopped == ["c1"] and len(oh.created) == 1


async def test_a_request_the_overseer_died_in_is_settled_after_the_restart(harness):
    ov, oh, _, clock = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    tid = ov.store.create_task(TASK, None, None)
    await oh.create_conversation(TASK)  # c1: its answer never reached the old process
    ov.store.set_meta(START_KEY, {"message": TASK, "known": [], "sent": clock(), "appears": START_APPEARS})
    await ov.resume()
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    assert ov.store.task(tid)["conversations"] == ["c2"] and oh.stopped[0] == "c1"


async def test_the_request_is_recorded_while_it_is_open(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[WORK, FINISH]])
    create, seen = oh.create_conversation, []

    async def watch(*a, **kw):
        seen.append(ov.store.get_meta(START_KEY)["message"])
        return await create(*a, **kw)

    oh.create_conversation = watch
    await run_task(ov, TASK)
    assert seen == [TASK] and ov.store.get_meta(START_KEY) is None


async def test_an_escalated_conversation_without_an_answer_is_stopped_before_the_next(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it."), decision("escalate", "Fix it."), decision("done")],
                           scripts=[[WORK, ASK], [], [[state(1, "running")], FINISH]])
    lost = lose_first_answer(oh, httpx.ReadTimeout("slow"), message="Original task")
    _, t = await run_task(ov, TASK)
    assert lost == ["c2"] and "c2" in oh.stopped
    assert t["status"] == "done" and t["conversations"] == ["c1", "c3"]
    assert oh.current_settings["llm_model"] == "openai/qwen3.8-27b"


async def test_no_escalated_conversation_starts_while_an_earlier_one_is_not_found_yet(harness):
    ov, oh, _, clock = harness([decision("escalate", "Fix it.")] * 3 + [decision("done")],
                               scripts=[[WORK, ASK], [], [[state(1, "running")], FINISH]])
    create, listed, sent, stopped_at_create = oh.create_conversation, oh.conversations, [], []

    async def lost_once(*a, **kw):
        stopped_at_create.append(list(oh.stopped))
        cid = await create(*a, **kw)
        if cid == "c2":
            sent.append(clock())
            raise httpx.ReadTimeout("slow")
        return cid

    async def late():  # c2 is listed only after 50 s
        return [c for c in await listed() if c["conversation_id"] != "c2" or clock() - sent[0] >= 50]

    oh.create_conversation, oh.conversations = lost_once, late
    ov.stop_leftovers_later = lambda: None  # the escalation has to look for itself
    _, t = await run_task(ov, TASK)
    assert len(stopped_at_create) == 3 and "c2" in stopped_at_create[2]
    assert t["status"] == "done" and t["conversations"] == ["c1", "c3"]


async def test_a_conversation_from_before_the_request_is_left_alone(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    await oh.create_conversation(TASK)  # c1: the same text, started by a person earlier
    oh.create_errors = [httpx.ReadTimeout("slow")]
    _, t = await run_task(ov, TASK)
    assert t["conversations"] == ["c2"] and "c1" not in oh.stopped


async def test_a_restart_settles_the_request_without_any_task_waiting(harness):
    ov, oh, _, clock = harness([])
    await oh.create_conversation(TASK)
    ov.store.set_meta(START_KEY, {"message": TASK, "known": [], "sent": clock(), "appears": START_APPEARS})
    await ov.resume()
    await asyncio.wait_for(ov._cleanup, timeout=5)
    assert oh.stopped == ["c1"] and ov.store.get_meta(START_KEY) is None


async def test_the_settings_swap_is_recorded_before_the_settings_change(harness):
    ov, oh, _, _ = harness([decision("escalate", "Fix it."), decision("done")],
                           scripts=[[WORK, ASK], [[state(1, "running")], FINISH]])
    save, recorded = oh.save_settings, []

    async def watch(changes):
        recorded.append(ov.store.get_meta(SWAP_KEY))
        await save(changes)

    oh.save_settings = watch
    tid, _ = await run_task(ov, TASK)
    assert recorded[0] == {"task": tid, "llm_model": "openai/qwen3.8-27b",
                           "llm_base_url": "http://vllm-4gpu:8000/v1", "conversation": None}


async def test_the_client_lists_conversations_and_reads_the_first_message(fizzbuzz_events):
    def answer(request):
        if request.url.path == "/api/conversations":
            return httpx.Response(200, json={"results": [{"conversation_id": "a", "status": "RUNNING"}],
                                             "next_page_id": None})
        events = fizzbuzz_events if "/full/" in request.url.path else fizzbuzz_events[:2]
        return httpx.Response(200, json={"events": events[:100], "has_more": False})

    oh = OpenHands("http://oh", transport=httpx.MockTransport(answer))
    assert [c["conversation_id"] for c in await oh.conversations()] == ["a"]
    assert (await oh.first_message("full")).startswith("In /workspace create a folder named smoke_test.")
    assert await oh.first_message("early") is None
    await oh.aclose()


async def test_a_conversation_that_no_longer_runs_is_not_waited_for(harness):
    ov, oh, _, _ = harness([decision("done")], scripts=[[], [WORK, FINISH]])
    lose_first_answer(oh, http_503())
    oh.status["c1"] = "ERROR"
    _, t = await run_task(ov, TASK)
    assert t["conversations"] == ["c2"] and "c1" not in oh.stopped
