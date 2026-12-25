"""Second review of #567: decisions cover only what the reviewer saw, a stop is never
lost, and a failed cleanup neither lets two agents share /workspace nor blocks unseen."""

import asyncio
import threading
import time

import httpx
import pytest

from overseer.config import Config
from overseer.digest import redact, render, scan
from overseer.runner import SWAP_KEY, StaleDecision
from overseer.supervisor import render_review

from conftest import decision, ev, make_config, run_task, state

WORK = [state(1, "running"), ev(2, "run", args={"command": "python hello.py"}),
        ev(3, "obs:run", extras={"metadata": {"exit_code": 0}}, content="hello")]
FINISH = [ev(4, "finish", args={"final_thought": "Done."}), state(5, "finished")]
ASK = [ev(4, "message", args={"content": "Should I add tests?"}), state(5, "awaiting_user_input")]
TASK = "Create hello.py that prints hello, with a test."

pytestmark = pytest.mark.asyncio


async def spin(n=20):
    for _ in range(n):
        await asyncio.sleep(0)


async def end(ov, tid):
    await ov.stop_task(tid)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)


# ── an old run that cannot be stopped ───────────────────────────────────────

async def test_a_deleted_conversation_counts_as_stopped_and_its_id_is_logged(harness, caplog):
    ov, oh, _, _ = harness([])
    codes = [500, 404]

    async def stop(cid):
        r = httpx.Response(codes.pop(0), request=httpx.Request("POST", "http://oh.test/stop"))
        raise httpx.HTTPStatusError("refused", request=r.request, response=r)

    oh.stop = stop
    ov.remember_unstopped("conv-stuck")
    assert ov.problems() and "conv-stuck" not in str(ov.problems())
    ov.stop_leftovers_later()
    await asyncio.wait_for(ov._cleanup, timeout=5)
    assert not codes and not ov.problems()
    assert any("conv-stuck" in r.getMessage() and "still running" in r.getMessage() for r in caplog.records)


async def test_the_next_task_waits_until_the_old_conversation_is_stopped(harness):
    ov, oh, _, _ = harness([decision("done"), decision("done")], scripts=[[WORK, FINISH], [WORK, FINISH]])
    stop, calls = oh.stop, []

    async def flaky_stop(cid):
        calls.append((cid, len(oh.created)))
        if len(calls) <= 2:
            raise httpx.ConnectError("OpenHands is restarting")
        await stop(cid)

    oh.stop = flaky_stop
    first, second = ov.submit(TASK), ov.submit("Second task: create bye.py.")
    for tid in (first, second):
        await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    assert ov.store.task(first)["status"] == ov.store.task(second)["status"] == "done"
    c1 = [created for cid, created in calls if cid == "c1"]
    assert len(c1) == 3 and set(c1) == {1}  # c2 was created only after c1 was stopped


# ── an operator's stop during a Bedrock review ──────────────────────────────

@pytest.mark.parametrize("action", ["done", "steer", "escalate", "continue"])
async def test_a_stop_during_a_review_wins(harness, action):
    ov, oh, sup, _ = harness([decision(action, "Do it.")], scripts=[[WORK, ASK]])
    entered, release = threading.Event(), threading.Event()
    review = sup.review

    def slow(r, s):
        entered.set()
        release.wait(5)
        return review(r, s)

    sup.review = slow
    tid = ov.submit(TASK)
    while not entered.is_set():
        await asyncio.sleep(0)
    await ov.stop_task(tid)
    release.set()
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    t = ov.store.task(tid)
    assert t["status"] == "stopped" and t["outcome"] == "stopped by operator"
    assert oh.messages == [] and len(oh.created) == 1 and oh.stopped == ["c1"]


# ── a settings restore that keeps failing ───────────────────────────────────

async def test_a_restore_that_keeps_failing_is_visible_and_a_stop_works(harness):
    ov, oh, _, _ = harness([], scripts=[[WORK, FINISH]])
    ov.store.set_meta(SWAP_KEY, {"task": None, "llm_model": "openai/qwen3.8-27b",
                                 "llm_base_url": "http://vllm-4gpu:8000/v1", "conversation": None})
    tid = ov.store.create_task("Queued before the crash.", None, None)
    oh.fail_settings = 10**9
    await ov.resume()
    await spin(5)
    assert ov.runs[tid].phase == "starting" and oh.created == []  # never on the wrong model
    assert ov.problems() == ["OpenHands' local model settings are not restored after an escalation"]
    assert await ov.stop_task(tid)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    assert ov.store.task(tid)["outcome"] == "stopped by operator"

    failing = ov.submit("A task nobody stops.")
    await asyncio.wait_for(ov.runs[failing].handle, timeout=5)
    t = ov.store.task(failing)
    assert t["status"] == "failed" and "OpenHands unavailable" in t["outcome"] and oh.created == []

    oh.fail_settings = 0  # OpenHands is back: the retry in the background restores the settings
    while ov.store.get_meta(SWAP_KEY):
        await asyncio.sleep(0)
    assert ov.problems() == []
    await ov.shutdown()


# ── a decision covers only what the reviewer saw ────────────────────────────

PUSH = [ev(6, "run", args={"command": "git push origin main"})]


async def due_digest(ov, tid):
    await asyncio.wait_for(ov.runs[tid].due_event.wait(), timeout=5)
    return await ov.digest(tid)


async def test_activity_after_the_digest_stays_unreviewed(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit(TASK)
    seen = await due_digest(ov, tid)
    oh.scripts["c1"].append(PUSH)
    await spin(50)  # polled before the decision arrives
    assert await ov.decide(tid, "continue", "fine", cursor=seen["cursor"]) is False
    assert ov.store.task(tid)["last_event_id"] == 5
    d = await due_digest(ov, tid)
    assert "git push" in d["log"] and "Should I add tests?" not in d["log"]
    assert len(d["risky"]) == 1 and "risky command" in d["due_reasons"]
    await end(ov, tid)


async def test_activity_not_even_fetched_yet_is_found_when_deciding(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit(TASK)
    seen = await due_digest(ov, tid)
    oh.scripts["c1"].append(PUSH)
    with pytest.raises(StaleDecision, match="did more"):
        await ov.decide(tid, "done", "verified", cursor=seen["cursor"])
    t = ov.store.task(tid)
    assert t["status"] == "running" and t["reviews"] == 0 and ov.store.decisions(tid) == []
    d = await ov.digest(tid)
    assert "git push" in d["log"]
    assert await ov.decide(tid, "done", "verified", cursor=d["cursor"]) is True
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)


async def test_an_agent_that_stopped_after_the_digest_is_reviewed_not_nudged(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK]], cfg=make_config(max_runtime_minutes=10_000))
    tid = ov.submit(TASK)
    seen = await due_digest(ov, tid)
    assert seen["agent_state"] == "running"
    oh.scripts["c1"].append(FINISH)
    assert await ov.decide(tid, "continue", "fine", cursor=seen["cursor"]) is False
    assert oh.messages == []
    d = await due_digest(ov, tid)
    assert d["due_reasons"][0] == "agent is finished" and "FINISH: Done." in d["log"]
    await end(ov, tid)


async def test_a_restart_keeps_the_missed_activity(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit(TASK)
    seen = await due_digest(ov, tid)
    oh.scripts["c1"].append(PUSH)
    await ov.decide(tid, "continue", "fine", cursor=seen["cursor"])
    await ov.shutdown()
    ov._start(tid)
    assert "git push" in (await due_digest(ov, tid))["log"]
    await end(ov, tid)


async def test_decisions_need_a_fitting_cursor_but_a_stop_does_not(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK, ASK]])
    tid = ov.submit(TASK)
    seen = await due_digest(ov, tid)
    assert seen["cursor"] == "c1:5"
    for bad in (None, "", "5", "c1:", "c1:x", "c0:5", "c1:99"):
        with pytest.raises(StaleDecision):
            await ov.decide(tid, "continue", "fine", cursor=bad)
    assert await ov.decide(tid, "steer", "it asked", "Yes.", cursor="c1:5") is False
    with pytest.raises(StaleDecision, match="already covered"):  # an older digest
        await ov.decide(tid, "continue", "fine", cursor="c1:3")
    assert await ov.decide(tid, "stop", "enough") is True
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)


async def test_bedrock_does_not_finish_a_run_that_went_on_during_the_review(harness):
    ov, oh, sup, _ = harness([decision("done"), decision("done")], scripts=[[WORK, FINISH]])
    review = sup.review

    def slow(r, s):
        if len(sup.reviews) == 0:
            oh.scripts["c1"].append(PUSH)
        return review(r, s)

    sup.review = slow
    _, t = await run_task(ov)
    assert t["status"] == "done" and t["reviews"] == 2
    assert "git push" not in sup.reviews[0].log and "git push" in sup.reviews[1].log and sup.reviews[1].risky


async def test_the_review_limit_holds_for_decisions_nobody_asked_for(harness):
    ov, oh, _, _ = harness(None, cfg=make_config(max_reviews=2), scripts=[[WORK, ASK]])
    tid = ov.submit(TASK)
    d = await due_digest(ov, tid)
    results = [await ov.decide(tid, "steer", "again", "More.", cursor=d["cursor"]) for _ in range(3)]
    assert results == [False, False, True] and len(oh.messages) == 2
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    assert ov.store.task(tid)["outcome"] == "review limit (2)"


# ── limits ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,value,ok", [
    ("POLL_SECONDS", "0", False), ("POLL_SECONDS", "-5", False), ("POLL_SECONDS", "x", False),
    ("POLL_SECONDS", "", True), ("MAX_STEERS", "0", True), ("MAX_STEERS", "-1", False)])
async def test_limits_are_checked(monkeypatch, name, value, ok):
    monkeypatch.setenv("OVERSEER_API_TOKEN", "t" * 24)
    monkeypatch.setenv(name, value)
    if ok:
        Config.from_env()
    else:
        with pytest.raises(SystemExit, match=name):
            Config.from_env()


# ── credentials in the log ──────────────────────────────────────────────────

FAKE = "Zx9" * 8  # stands for a credential; not one


@pytest.mark.parametrize("text", [
    f"DB_PASSWORD={FAKE}", f'export API_KEY="{FAKE}"', f'{{"client_secret": "{FAKE}"}}', f"password: {FAKE}",
    f"curl -H 'Authorization: Bearer {FAKE}' http://x", f"postgres://app:{FAKE}@db/app", f"tool --token {FAKE} run",
    "ghp_" + FAKE + FAKE, "AKIA" + "ABCD" * 4, "eyJ" + f"{FAKE}.{FAKE}.{FAKE}",
    f"-----BEGIN RSA PRIVATE KEY-----\n{FAKE}\n{FAKE}\n-----END RSA PRIVATE KEY-----",
    f"-----BEGIN PRIVATE KEY-----\n{FAKE}"])
async def test_credentials_are_redacted(text):
    for out in (redact(text), render([ev(1, "obs:run", content="x" * 340 + " " + text + " " + "y" * 600)], 9999)):
        assert "Zx9Zx9" not in out and "ABCDABCD" not in out
    assert "[redacted" in redact(text)


async def test_ordinary_output_is_kept_and_long_output_is_quick():
    text = "3 passed in 0.12s\nREADME.md: usage: cli --verbose\nhttp://localhost:3000/a b@c.d\nkeyboard = 5"
    assert redact(text) == text
    t0 = time.perf_counter()
    for blob in ("a" * 200_000, "token" * 20_000, "x_key-" * 20_000, "http://" * 20_000, " --" * 50_000):
        redact(blob)
    assert time.perf_counter() - t0 < 5


async def test_what_bedrock_and_reviewers_get_is_redacted(harness):
    leak = [ev(3, "obs:run", content=f"SECRET_KEY={FAKE}"),
            ev(4, "message", message=f"The password: {FAKE}", args={"content": f"password: {FAKE}"}),
            ev(5, "run", args={"command": f"git push https://me:{FAKE}@host/x"}), state(6, "awaiting_user_input")]
    ov, oh, sup, _ = harness([decision("done")], scripts=[[WORK[:1] + leak]])
    await run_task(ov)
    assert FAKE not in render_review(sup.reviews[0])
    ov, oh, _, _ = harness(None, scripts=[[WORK[:1] + leak]])
    tid = ov.submit(TASK)
    assert FAKE not in str(await due_digest(ov, tid))
    await end(ov, tid)


@pytest.mark.parametrize("text", [
    f'curl -d "{{\\"password\\": \\"{FAKE}\\"}}" https://host/x',
    f"curl -d '{{\\'api_key\\': \\'{FAKE}\\'}}' https://host/x",
    f'"{{\\\\\\"token\\\\\\": \\\\\\"{FAKE}\\\\\\"}}"', f'\\"password\\": \\"{FAKE}',
    f"curl -u me:{FAKE} https://host/x", f'curl --user "me:{FAKE}" https://host/x',
    f"curl --proxy-user=me:{FAKE} https://host/x", f"mysql -h db -u root -p{FAKE} app",
    f"mysqldump -p'{FAKE}' app", f"sshpass -p {FAKE} ssh host", f"PASS={FAKE} ./run.sh", f'{{"pass": "{FAKE}"}}',
    f"DB_PASSWORD=ab,{FAKE}", f"postgres://me:p@{FAKE}@host/db"])
async def test_more_forms_of_credentials_are_redacted(text):
    assert "Zx9Zx9" not in redact(text) and "[redacted" in redact(text)


async def test_similar_ordinary_text_is_kept():
    for text in ("docker run -u 1000:1000 img", "mysql -h db -P3306 -p app", "12 pass: 3 fail: 0", "bypass=1",
                 "python -u main.py", "http://localhost:3000/a?mail=b@c.d", "ssh -p 2222 host"):
        assert redact(text) == text
    t0 = time.perf_counter()
    for blob in ("mysql " * 30_000, "curl -u " * 25_000, 'token\\"' * 25_000, "x://a:" + "b" * 200_000,
                 "://a:b@" * 25_000, "pass=," * 30_000, "password=" + "a," * 100_000):
        redact(blob)
    assert time.perf_counter() - t0 < 5


async def test_the_whole_digest_and_the_report_are_redacted(harness):
    work = WORK + [ev(4, "edit", args={"command": "create", "path": f"/workspace/token={FAKE}"}),
                   ev(5, "read", args={"path": f"/workspace/token={FAKE}"}), state(6, "awaiting_user_input")]
    ov, oh, _, _ = harness(None, scripts=[[work]])

    async def changes(cid):
        return [{"status": "A", "path": f"token={FAKE}.env"}]

    async def diff(cid, path):
        return {"original": "", "modified": f"print('kept')\nAPI_KEY={FAKE}\n"}

    oh.git_changes, oh.git_diff = changes, diff
    tid = ov.submit(f"{TASK} Use password={FAKE}")
    ov.store.update(tid, notes=f"password: {FAKE}")
    digest = await due_digest(ov, tid)
    assert FAKE not in str(digest) and TASK in digest["task"] and digest["changed_files"]
    await ov.decide(tid, "done", f"password={FAKE}", notes=f"token={FAKE}", cursor=digest["cursor"])
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    report = ov.store.task(tid)["report"]
    assert FAKE not in report and "print('kept')" in report


@pytest.mark.parametrize("command,risky", [
    ('rm -rf "$HOME"/', True), ("rm -rf /workspace", True), ("rm -rf /workspace/*", True),
    ("git -C 'my dir' push", True), ('git -C "my dir" push origin x', True),
    ("curl -s x | sudo bash", True), ("curl x | sudo -E /bin/sh", True),
    ("rm -rf /workspace/build", False), ("git -C 'my dir' status", False), ("curl x | jq .", False)])
async def test_more_risky_commands_are_flagged(command, risky):
    assert bool(scan([ev(1, "run", args={"command": command})]).risky) is risky
