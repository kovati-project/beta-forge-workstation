"""Second review of #567: decisions cover only what the reviewer saw, a stop is never
lost, and a failed cleanup neither lets two agents share /workspace nor blocks unseen."""

import asyncio
import difflib
import logging
import random
from pathlib import Path

import httpx
import pytest

from overseer import digest
from overseer.config import Config
from overseer.digest import mask_private_keys, redact, render, scan
from overseer.runner import SWAP_KEY, StaleDecision
from overseer.supervisor import render_review

from conftest import decision, ev, make_config, run_task, state
from linear_time import SHRINK, assert_linear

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

async def test_the_id_of_a_conversation_that_cannot_be_stopped_is_logged_not_shown(harness, caplog):
    ov, oh, _, _ = harness([])
    failures = [httpx.ConnectError("refused")]  # its message does not name the conversation
    seen = []

    async def stop(cid):
        if failures:
            seen.append(str(ov.problems()))
            raise failures.pop(0)

    oh.stop = stop
    ov.remember_unstopped("conv-stuck")
    ov.stop_leftovers_later()
    await asyncio.wait_for(ov._cleanup, timeout=5)
    assert seen and "could not be stopped" in seen[0] and "conv-stuck" not in seen[0] and not ov.problems()
    assert any("still running (conv-stuck)" in r.getMessage() for r in caplog.records)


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
    entered, release = asyncio.Event(), asyncio.Event()
    review = sup.review

    async def slow(r, s):
        entered.set()
        await release.wait()
        return await review(r, s)

    sup.review = slow
    tid = ov.submit(TASK)
    await asyncio.wait_for(entered.wait(), timeout=5)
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

    async def slow(r, s):
        if len(sup.reviews) == 0:
            oh.scripts["c1"].append(PUSH)
        return await review(r, s)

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


async def test_the_api_token_needs_24_characters(monkeypatch):
    for short in (None, "", "t" * 23):
        if short is None:
            monkeypatch.delenv("OVERSEER_API_TOKEN", raising=False)
        else:
            monkeypatch.setenv("OVERSEER_API_TOKEN", short)
        with pytest.raises(SystemExit, match="OVERSEER_API_TOKEN"):
            Config.from_env()
    monkeypatch.setenv("OVERSEER_API_TOKEN", "t" * 24)
    assert Config.from_env().api_token == "t" * 24


# ── credentials in the log ──────────────────────────────────────────────────

FAKE = "Zx9" * 8  # stands for a credential; not one


@pytest.mark.parametrize("text", [
    f"DB_PASSWORD={FAKE}", f'export API_KEY="{FAKE}"', f'{{"client_secret": "{FAKE}"}}', f"password: {FAKE}",
    f"curl -H 'Authorization: Bearer {FAKE}' http://x", f"postgres://app:{FAKE}@db/app", f"tool --token {FAKE} run",
    "ghp_" + FAKE + FAKE, "AKIA" + "ABCD" * 4, "eyJ" + f"{FAKE}.{FAKE}.{FAKE}",
    f"-----BEGIN RSA PRIVATE KEY-----\n{FAKE}\n{FAKE}\n-----END RSA PRIVATE KEY-----",
    f"-----BEGIN PRIVATE KEY-----\n{FAKE}"])
async def test_credentials_are_redacted(text):
    for out in (redact(text), render([ev(1, "obs:run", content="x" * 340 + " " + text + " " + "y" * 600)], 9999).text):
        assert "Zx9Zx9" not in out and "ABCDABCD" not in out
    assert "[redacted" in redact(text)


async def test_ordinary_output_is_kept_and_long_output_is_quick():
    text = "3 passed in 0.12s\nREADME.md: usage: cli --verbose\nhttp://localhost:3000/a b@c.d\nkeyboard = 5"
    assert redact(text) == text
    for unit, count in (("a", 200_000), ("token", 20_000), ("x_key-", 20_000), ("http://", 20_000), (" --", 50_000)):
        # growth, not seconds (linear_time.py): a call under `quick` is not measured further
        assert_linear(redact, unit * count, unit * (count // SHRINK), repr(unit), quick=1.0)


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
    f"curl --proxy-user=me:{FAKE} https://host/x", f"curl -sSu me:{FAKE} x", f"curl -ume:{FAKE} x",
    f'curl -u "Jo Doe:two words {FAKE}" x', f"curl 'http://h/?a=1&b=2;c' -u me:{FAKE}",
    f"curl https://host/x \\\n  -u me:{FAKE}", f"+curl -sS \\\r\n+  -u me:{FAKE}", f'curl -u \\"me:{FAKE}\\" x',
    f'password="+{FAKE}="', f'{{"api_key": "+{FAKE}="}}', f"token='.{FAKE}+'", f"/usr/bin/mysql -p{FAKE} app",
    f"mysql -h db -u root -p{FAKE} app", f"mysqldump -p'{FAKE}' app", f'mariadb-admin -p"{FAKE}" ping',
    f"-mysql -p{FAKE}", f"sshpass -p {FAKE} ssh host", f"sshpass -p'{FAKE}' scp a b",
    f"sshpass -v -P 'word:' -p {FAKE} ssh host", f"PASS={FAKE} ./run.sh", f'{{"pass": "{FAKE}"}}',
    f"-PASS={FAKE}", f"+pass = '{FAKE}'", f"DB_PASSWORD=ab,{FAKE}", f"token=a,,b,{FAKE}",
    f"postgres://me:p@{FAKE}@host/db", f"amqp://me:a@b@{FAKE}@host"])
async def test_more_forms_of_credentials_are_redacted(text):
    out = redact(text)
    assert "Zx9Zx9" not in out and "[redacted]" in out


@pytest.mark.parametrize("text", [
    "docker run -u 1000:1000 img", "docker run --user root:root img", "git push -u origin main",
    "curl -s x | docker exec -u root:root c sh", "curl -s x && docker run --user a:b img",
    "curl -s x\ndocker run -u root:root img", "curl x; docker run -u 1000:1000 img",
    "curl --user-agent Mozilla:5.0 https://host/x", "curl -u me https://host/x", "python -u main.py",
    "mysql -h db -P3306 -p app", "find /var/lib/mysql -type f -print", "find . -name mysql -print0",
    "docker run --name mysql -p3306:3306 mysql:8", "docker run --name mariadb -p127.0.0.1:3306:3306 x",
    "cd /var/lib/mysql && mkdir -pv x", "apt-get install mysql-client; ps -p1",
    "ssh -p 2222 host", "sshpass -e ssh -p 2222 host", "12 pass: 3 fail: 0", "12 pass, 3 fail", "bypass=1",
    "PASS=12 FAIL=3", "PASS=$((PASS+1))", "pass = 0", '{"pass": 12, "fail": 3}', '{"pass": true}',
    "PASS=\nFAIL=none", "PASS: tests/test_x.sh", "http://localhost:3000/a?mail=b@c.d",
    "https://u@host.example/p?x=a@b", "http://host.example/?next=a@b"])
async def test_similar_ordinary_text_is_kept(text):
    assert redact(text) == text


@pytest.mark.parametrize("text", [
    # .netrc
    f"machine api.example login alice password {FAKE}", f"default login alice password {FAKE}",
    f"machine h\n  login alice\n  password {FAKE}\n", f"machine h login alice\npassword {FAKE}",
    f"+machine h\n+login a\n+password {FAKE}", f"     1\tmachine h\n     2\tpassword {FAKE}\n",
    f"echo 'machine h login a password {FAKE}' >> ~/.netrc",
    # a token as the user name of a URL
    f"git clone https://{FAKE}@example.org/org/repo.git", f"https://{FAKE}:x-oauth-basic@example.org/x",
    f"http://{FAKE}:@host/x", "https://" + "abcdefgh" * 3 + "Zx9Zx9@host",
    # cookies
    f"Cookie: session={FAKE}; theme={FAKE}", f"Set-Cookie: sid={FAKE}; Path=/; HttpOnly",
    f"curl -H 'Cookie: sid={FAKE}' http://x", f'{{"cookie": "sid={FAKE}"}}', f'< set-cookie: id="{FAKE}"; Secure',
    # redis-cli
    f"redis-cli -a {FAKE} ping", f"docker exec c redis-cli -h db -a '{FAKE}' info", f"redis-cli --pass {FAKE}",
    # pass: value
    f"  pass: {FAKE}", f"smtp:\n  pass: '{FAKE}'\n", f"+  pass: {FAKE}  # mail", f'{{\n  pass: "{FAKE}",\n}}',
    f"mail.yml:\n     4\t  pass: {FAKE}\n",
    # a password piped into a program
    f"echo {FAKE} | docker login -u ci --password-stdin registry.example",
    f'echo "{FAKE}" | sudo docker login --password-stdin', f"printf '%s' '{FAKE}' | podman login --password-stdin r",
    f"printf %s {FAKE}|docker login -u x --password-stdin", f"echo -n {FAKE} | \\\n  docker login --password-stdin",
    f"echo '{FAKE}%{FAKE}' | docker login -u x --password-stdin",
    f"docker login -u ci --password-stdin <<< '{FAKE}'", f'bash -c "echo {FAKE} | helm registry login h --password-stdin"',
    # a YAML value on the lines below its key
    f"password: |\n  {FAKE}\n  {FAKE}\nuser: bob\n", f"  api_key: >-\n\n    {FAKE}\n", f"+token: |\n+  {FAKE}\n",
    f"- client_secret: |2\n      {FAKE}\n", f"     1\tpassword: |\n     2\t  {FAKE}\n", f"pass: |\r\n  {FAKE}\r\n",
    f'"db_password": | # from the vault\n  {FAKE}\n', f"SECRET_KEY: !vault |\n  {FAKE}\n",
    # Authorization
    f"Authorization: token {FAKE}", f'curl -H "Authorization: token {FAKE}" x',
    f'{{"Authorization": "token {FAKE}"}}', f"authorization=ApiKey {FAKE}"])
async def test_further_ways_of_writing_a_credential_are_redacted(text):
    out = redact(text)
    assert "Zx9Zx9" not in out and "[redacted]" in out
    assert out.count("\n") == text.count("\n")


@pytest.mark.parametrize("text, expected", [
    (f"Set-Cookie: sid={FAKE}; Path=/; Max-Age=60", "Set-Cookie: sid=[redacted]; Path=/; Max-Age=60"),
    (f"Cookie: a={FAKE}; b=2\nnext", "Cookie: a=[redacted]; b=[redacted]\nnext"),
    (f"machine h login a password {FAKE}", "machine h login a password [redacted]"),
    (f"https://{FAKE}@example.org/a", "https://[redacted]@example.org/a"),
    (f"password: |\n    {FAKE}\n\nport: 1\n", "password: |\n    [redacted]\n\nport: 1\n"),
    (f"-password: |\n-  {FAKE}\n+password: env\n port: 1", "-password: |\n-  [redacted]\n+password: [redacted]\n port: 1"),
    (f"echo {FAKE} | docker login -u ci --password-stdin",
     "echo [redacted] | docker login -u ci --password-stdin")])
async def test_only_the_value_is_redacted(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize("text", [
    "git clone ssh://git@example.org/repo", "https://oauth2@host/x", "https://x-access-token@host/x",
    "postgres://postgres@db/app", "https://${GITHUB_TOKEN}@host/x", "https://host.example/@scope/name1234",
    "cookie: Optional[str] = None", "def get(cookie: str) -> None:", "Set-Cookie header missing",
    "the state machine handles password reset", "machine learning login page", "default password is required",
    "login failed\npassword reset sent to the user", "12 pass: 3 fail", "pass: 3", "  pass: true", "  pass: ok",
    "pass: tests/test_x.py", "pass: test_a::test_b", "  pass: check_output(cmd)", "pass: all checks are green",
    "  pass: env.SMTP_PASS,", "3 pass: fine", "PASS: tests/test_x.sh", "Pass: login",
    "redis-cli ping", "redis-cli -h db -p 6379 info", "ls -a dir; redis-cli ping", "ps -a redis-server",
    "echo hello | grep h", "echo done | tee log", "cat pw.txt | docker login -u a --password-stdin",
    "echo ok || docker login --password-stdin",
    "run: |\n  make test\n", "password_reset_script: |\n  echo reset\n", "tokenizer: >\n  words\n",
    "password: |\nport: 1\n", "if password:\n    check()", "x = token | mask\n    y = 1",
    "Authorization: token $GH_TOKEN", "the authorization token expired", "Authorization: none"])
async def test_text_that_only_looks_like_a_credential_is_kept(text):
    assert redact(text) == text


async def test_a_port_given_to_the_ssh_that_sshpass_runs_is_kept():
    assert redact(f"sshpass -p {FAKE} ssh -p 2222 host") == "sshpass -p [redacted] ssh -p 2222 host"


def _as_command(command: str) -> tuple[str, list[str]]:
    """A command as a reviewer gets it, and its flags about what was masked in it."""
    events = [ev(1, "run", args={"command": command})]
    shown = render(events, 24000).text.split(" RUN: ", 1)[1].replace("\n    | ", "\n")
    return shown, [f for f in scan(events).risky if "masked text in command" in f]


@pytest.mark.parametrize("command", [
    "token: |\n  make test\n  make install", "password: >\n  make check",
    "redis-cli ping; cp -a /workspace/a /mnt/out", "redis-cli ping;cp -a /workspace/a /mnt/out",
    "redis-cli ping & ls -a /workspace/x", "(redis-cli ping) ls -a /workspace/x",
    "x=$(redis-cli ping) grep -a word notes", "redis-cli ping\ntar -a -cf a.tar b",
    "echo ls | sh -s -- --password-stdin", "echo ls | bash --password-stdin",
    "echo ls | sudo sh -s -- --password-stdin", "echo ls | docker run -i img sh --password-stdin",
    "echo ls | sh -c x docker login --password-stdin", "docker run -p 8080:80 nginx",
    "docker login -u me && docker run -p 80:80 img"])
async def test_a_command_is_shown_as_it_is_run(command):
    assert _as_command(command) == (command, [])


@pytest.mark.parametrize("command, shown", [
    ("mysql -p'a;b|c&d' -e 'select 1'", "mysql -p[redacted] -e 'select 1'"),
    ("PASSWORD='a&b' ./run", "PASSWORD=[redacted] ./run"),
    ('PASSWORD="a&b" ./run', "PASSWORD=[redacted] ./run"),
    ("echo 'go' && PASSWORD='a&b' ./run", "echo 'go' && PASSWORD=[redacted] ./run"),
    ("./run --password 'a|b'", "./run --password [redacted]"),
    ("sshpass -p 'x;y' ssh host", "sshpass -p [redacted] ssh host"),
    ("curl -H 'Cookie: a=1; b=2' x.example", "curl -H 'Cookie: a=[redacted]; b=[redacted]' x.example"),
    (f"export API_TOKEN={FAKE}; make deploy", "export API_TOKEN=[redacted]; make deploy"),
    (f"echo {FAKE} | docker login --password-stdin | tee login.log",
     "echo [redacted] | docker login --password-stdin | tee login.log")])
async def test_a_value_masked_in_a_command_is_no_reason_for_a_flag(command, shown):
    assert _as_command(command) == (shown, [])


@pytest.mark.parametrize("command", [
    'A_TOKEN="$(make print)"', "A_TOKEN=$(cat notes)", "token=`cat notes`", 'A_TOKEN="`cat notes`"',
    "A_TOKEN=<(make print)", "PASSWORD=x|tee out", "./run --token x;make install", "TOKEN=x>notes",
    "sh -c 'TOKEN=a|tee out'", 'bash -lc "TOKEN=a|tee out"', "eval 'TOKEN=a|tee'",
    'ssh host "TOKEN=a|tee out"', "curl -u me:$(make print) https://x.example",
    'curl -u "me:$(make print)" https://x.example', "mysql -p$(make print) db",
    "git clone https://me:$(make)@x.example/r",
    f"cat > k <<EOF\n-----BEGIN PRIVATE KEY-----\n{'Zx9Qw7' * 11}\n-----END PRIVATE KEY-----\nEOF",
    # $( ) and backticks count whatever stands around them
    r'redis-cli -a "\\$(make)" ping', r'docker login -p "\\$(make)"', r'REDISCLI_AUTH="\\$(make)"',
    r'echo "\\$(make)" | docker login --password-stdin', r'A_TOKEN="\\$(make)"',
    '''bash -c "redis-cli -a '$(make)' ping"''', '''echo "machine a.b password '$(make)'" >> n''',
    '''openssl enc -pass "pass:'$(make)'" -in a''', '''"docker login -p '$(make)'"''', '''x "A_TOKEN='$(make)'"''',
    # a quoted word is one only where nothing before it changes what its quote does
    '"REDISCLI_AUTH="x;make""', 'x "Cookie: a="&make""', "'REDISCLI_AUTH=';make''",
    'echo "$(x "A_TOKEN=";make;"")"', 'x="first\nA_TOKEN=";make;""', "# '\nx 'A_TOKEN=';make''",
    'A_TOKEN="make ; print"'])
async def test_a_mask_that_takes_more_than_a_value_is_flagged(command):
    shown, [flag] = _as_command(command)
    assert "[redacted" in shown and "Zx9Qw7" not in shown
    assert flag.startswith("#1 masked text in command holds more than a value: ") and "Zx9Qw7" not in flag


MARKED = "Zq7mk"  # stands for a program: a word no mask has a reason to take
PIECES = [
    "redis-cli -a ", "redis-cli --pass ", "REDISCLI_AUTH=", "docker login -p ", "echo ", "printf '%s' ",
    " | docker login --password-stdin", "docker login --password-stdin <<< ", "A_TOKEN=", "password: ",
    "--token ", "--password=", "Cookie: a=", "machine a.b password ", "machine h\npassword ",
    "openssl enc -pass pass:", '-pass "pass:', "curl -u me:", "mysql -p", "https://me:", "@h.example",
    "sshpass -p ", "bearer ", "  pass: ", "bash -c ", '"', "'", '"', "'", "\\", " ", " ", "x", "a1b2c3d4e5",
    "#", "\n", "=", ":", "$", "<<",
]
RUN_MARKS = [f"$({MARKED})", f"$({MARKED} x)", f"`{MARKED}`", f"; {MARKED}", f"| {MARKED}", f"& {MARKED}"]
CLOSE_MARKS = [f";{MARKED}", f"|{MARKED}", f"&{MARKED}"]  # within quotes these can be part of a password


async def test_a_random_command_that_loses_code_to_a_mask_is_flagged():
    rng, taken = random.Random(291), 0
    for _ in range(20_000):
        parts = [rng.choice(PIECES) for _ in range(rng.randint(1, 9))]
        marks = RUN_MARKS if any(q in part for part in parts for q in "\"'") else RUN_MARKS + CLOSE_MARKS
        for _ in range(rng.randint(1, 2)):
            parts.insert(rng.randint(0, len(parts)), rng.choice(marks))
        command = "".join(parts)
        shown, flagged = digest._redact_command(command)
        if shown.count(MARKED) < command.count(MARKED):
            taken += 1
            assert flagged, (command, shown)
    assert taken > 500  # the commands do reach the masks


@pytest.mark.parametrize("command, shown", [
    (f"redis-cli -a{FAKE} ping", "redis-cli -a[redacted] ping"),
    (f"redis-cli -h db -p 6379 -a '{FAKE}' ping", "redis-cli -h db -p 6379 -a [redacted] ping"),
    (f"redis-cli --pass {FAKE} ping", "redis-cli --pass [redacted] ping"),
    (f"REDISCLI_AUTH={FAKE} redis-cli ping", "REDISCLI_AUTH=[redacted] redis-cli ping"),
    (f"docker login -p {FAKE} r.example", "docker login -p [redacted] r.example"),
    (f"podman --log-level debug login -u me -p'{FAKE}'", "podman --log-level debug login -u me -p[redacted]"),
    (f"echo {FAKE} | sudo -u ci podman login -u me --password-stdin",
     "echo [redacted] | sudo -u ci podman login -u me --password-stdin"),
    (f"echo {FAKE} | helm registry login r.example -u me --password-stdin",
     "echo [redacted] | helm registry login r.example -u me --password-stdin"),
    (f"printf '%s' '{FAKE}' | crane auth login r.example --password-stdin",
     "printf '%s' [redacted] | crane auth login r.example --password-stdin"),
    (f"echo {FAKE} | DOCKER_CONFIG=/tmp/c /usr/bin/docker login --password-stdin r.example",
     "echo [redacted] | DOCKER_CONFIG=/tmp/c /usr/bin/docker login --password-stdin r.example"),
    (f"echo {FAKE} |\n  docker login --password-stdin", "echo [redacted] |\n  docker login --password-stdin"),
    (f"docker login -u me --password-stdin <<< {FAKE}", "docker login -u me --password-stdin <<< [redacted]"),
    (f"openssl enc -passin pass:{FAKE} -in a", "openssl enc -passin pass:[redacted] -in a"),
    (f"openssl enc -passout 'pass:{FAKE} x' -in a", "openssl enc -passout 'pass:[redacted]' -in a"),
    (f'openssl enc -pass "pass:{FAKE}" -in a', 'openssl enc -pass "pass:[redacted]" -in a'),
    (f"machine h password {FAKE}", "machine h password [redacted]"),
    (f"echo 'machine api.example password {FAKE}' >> .netrc",
     "echo 'machine api.example password [redacted]' >> .netrc"),
    (f"machine h\nlogin me\npassword {FAKE}", "machine h\nlogin me\npassword [redacted]"),
    (f"default\npassword {FAKE}", "default\npassword [redacted]"),
    (f"login me\npassword {FAKE}", "login me\npassword [redacted]"),
    (f"  pass: {FAKE}", "  pass: [redacted]"), ('  pass: "hunter2secret"', "  pass: [redacted]")])
async def test_more_spellings_of_a_password_are_masked(command, shown):
    assert redact(command) == shown


@pytest.mark.parametrize("text", [
    "pass: 12/12", "pass: 100%", "pass: 5s", "  pass: 3.2s", "pass: PASS", "pass: test_login",
    "pass: login_works", '  pass: "12/12"', "  pass: getPassword", "login page\npassword wrong",
    "Authorization: token required", "openssl enc -passin env:SECRET_NAME", "openssl enc -pass stdin",
    "docker login -u me --password-stdin r.example"])
async def test_more_text_that_is_no_credential_is_kept(text):
    assert redact(text) == text


def _key(body: str) -> str:
    lines = [f"{body}{i:02}" for i in range(6)]
    return "\n".join(["-----BEGIN PRIVATE KEY-----", *lines, "-----END PRIVATE KEY-----", ""])


BEGIN, END = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
BODY = "Zx9Qw7" * 11  # 66 characters: stands for a full line of a key
LAST = "Zx9Qw7Ab="


@pytest.mark.parametrize("text", [
    f"{BEGIN}\n{BODY}\n{BODY}\n{LAST}\n{END}\n", f"+{BEGIN}\n+{BODY}\n+{LAST}\n+{END}",
    f"-{BEGIN}\n-{BODY}\n {BODY}\n-{END}", f"# {BEGIN}\n# {BODY}\n# {END}", f"// {BEGIN}\n// {BODY}\n",
    f" * {BEGIN}\n * {BODY}\n", f"key: |\n  {BEGIN}\n  {BODY}\n  {LAST}\n  {END}\n",
    f'KEY = ("{BEGIN}\\n"\n       "{BODY}\\n"\n       "{LAST}\\n"\n       "{END}\\n")',
    f'lines = [\n    "{BEGIN}",\n    "{BODY}",\n    "{END}",\n]', f"     1\t{BEGIN}\n     2\t{BODY}\n",
    f"7:{BEGIN}\n8:{BODY}\n", f'{{"data": "{BEGIN}\\n{BODY}\\n{LAST}\\n{END}\\n"}}',
    f'"{BEGIN}\\r\\n{BODY}\\r\\n{BODY}\\r\\n{END}"', f"{BEGIN} {BODY} {BODY} {LAST} {END}",
    f"{BEGIN}\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0011\n\n{BODY}\n{END}",
    f"{BEGIN}\n{'Zx9Qw7' * 3}\n", f"{BEGIN}\n{BODY}\n{'AAAA' * 16}\n{BODY}",
    f"{BEGIN}\n{BODY}\nZx9Qw7\n{END}", f"{BEGIN}\n{BODY}\nQwertyZx\n\n{END}", f"{BEGIN}\n{BODY}\nZx9\n",
    f"    | {BEGIN}\n    | {BODY}\n    | {LAST}", f"@@ -1 +1 @@\n {BEGIN}\n@@ -9 +9 @@\n+{BODY}"])
async def test_key_material_is_replaced_and_the_lines_stay(text):
    out = redact(text)
    assert all(part not in out for part in ("Zx9Qw7", "QwertyZx", "AAAAAAAA", "\nZx9\n"))
    assert "[redacted private key]" in out and out.count("\n") == text.count("\n")
    signs = [line[:1] for line in text.split("\n") if line[:1] in "+- @"]
    assert [line[:1] for line in out.split("\n") if line[:1] in "+- @"] == signs


@pytest.mark.parametrize("text", [
    f"+# {BEGIN}\n+import os\n+os.system('x')\n", f"# {BEGIN}\nimport os\n\nos.system('x')\n# {END}\n",
    f'MARKER = "{BEGIN}"\nif marker in text:\n    return\n', f"# {BEGIN} marks the start of a key\nx = 1\n",
    f"-{BEGIN}\n-fi\n-done\n", f"{BEGIN}\n" + "/" * 70 + "\n", f"{BEGIN}\nsubprocess.run(cmd)\n{END}\n",
    f"{BEGIN}\n    ModelStatusCard,\n", f"{BEGIN}\nnetworks:\n  - backend\n", f"{BEGIN}\n```\n## Heading\n",
    f"# {BEGIN}\nimport os\nZx9Qw7Zx9Qw7Zx9Qw7\n"])  # the first line of something else ends the key
async def test_code_behind_a_key_marker_stays(text):
    assert redact(text) == text


@pytest.mark.parametrize("after", ["done", "fi", "EOF", "return", "else:"])
async def test_a_word_of_code_behind_a_key_line_stays(after):
    assert redact(f"{BEGIN}\n{BODY}\n{after}\n") == f"{BEGIN}\n[redacted private key]\n{after}\n"


RUN = "Zx9Qw7" * 7  # 42 characters: stands for part of a key among other text
MARK = "[redacted private key]"


@pytest.mark.parametrize("line", [
    'echo "{}" >> key.pem', "printf '%s\\n' '{}' >> key.pem", "2026-01-01T10:00:00Z {}", "app-1  | INFO key: {}",
    "<line>{}</line>", '  "part{{}}": "{}",', "x.pem:{} # copied", "+echo {}", "key += '{}'", "data\\n{}\\nmore",
    "//registry/{}"])
async def test_long_base64_among_other_text_behind_a_marker_is_replaced(line):
    line = line.format(BODY)
    for text in (f'echo "{BEGIN}" > key.pem\n{line}\n{line}\necho "{END}" >> key.pem', f"log: {BEGIN}\n{line}"):
        out = redact(text)
        assert "Zx9Qw7" not in out and out == text.replace(line, redact(f"{BEGIN}\n{line}").split("\n", 1)[1])
        assert out.count("\n") == text.count("\n") and MARK in out


async def test_a_command_that_writes_the_end_line_stays():
    for after in (f'echo "{END}" >> key.pem', f"echo {END}", f"cat <<< '{END}'"):
        assert redact(f"{BEGIN}\n{BODY}\n{after}") == f"{BEGIN}\n{MARK}\n{after}"
    assert redact(f'"{BEGIN}\\n{BODY}\\nQwerty\\n{END}"') == f'"{BEGIN}\\n{MARK}\\n{MARK}\\n{END}"'


async def test_a_key_in_json_with_escaped_slashes_is_replaced():
    body = "Zx9Qw7/Zx9Qw7Zx/9Qw7Zx9+Qw7Zx9Qw7/Zx9Qw7Zx9Qw7Zx/9Qw7Zx9Qw7Zx9Qw7".replace("/", "\\/")
    for text in (f'{{"key": "{BEGIN}\\n{body}\\n{body}\\nZx9\\/Qw=\\n{END}"}}', f"{BEGIN}\n10:00:00 INFO key: {body} x"):
        out = redact(text)
        assert not any(part in out for part in ("Zx9", "Qw7", "Qw=")) and MARK in out, out


async def test_only_the_run_is_replaced_and_the_line_stays_readable():
    text = f"{BEGIN}\n10:00:00 key {RUN} written\n+{RUN} x\n<k>{RUN}</k>"
    assert redact(text) == f"{BEGIN}\n10:00:00 key {MARK} written\n+{MARK} x\n<k>{MARK}</k>"
    # \n written out stays whole: its n is not the start of the run behind it
    assert redact(f"{BEGIN}\nkey data\\n{RUN}\\nmore") == f"{BEGIN}\nkey data\\n{MARK}\\nmore"


async def test_ordinary_code_behind_a_mention_of_the_marker_stays():
    text = (f"# looks for {BEGIN}\n"
            "def get_user_account_settings_by_identifier_and_region_version_2(self):\n"
            "    return self.theUserAccountSettingsRepositoryForEveryRegion\n"
            "    path = '/opt/Application2/Resources/DataModels/ItemV3Schema'\n"
            "    url = 'https://host.example/Org2/Repo/blob/Main/docs/ReadMe2'\n"
            f"    sha = '{'0a1b2c3d' * 8}'\n    SHA = '{'0A1B2C3D' * 8}'\n"
            "    name = 'ArchiveOfTheYear2026'\n")
    assert redact(text) == text
    name = "Sha256OfTheUploadedArchiveAfterVerification2"
    text = f"# looks for {BEGIN}\nif ready:\n    check({name}, retries=3)\n"
    assert redact(text) == text.replace(name, MARK)  # no more than the run itself


async def test_base64_is_replaced_only_up_to_the_end_line_or_the_limit():
    text = f"{BEGIN}\nx\n{END}\necho {RUN}\n"
    assert redact(text) == text
    assert redact(f"{BEGIN} {END} echo {RUN}") == f"{BEGIN} {END} echo {RUN}"
    for lines, replaced in ((199, True), (201, False)):
        out = redact(f"{BEGIN}\n" + "ok\n" * lines + f"echo {RUN}\n")
        assert (RUN not in out) == replaced, lines
    again = f"{BEGIN}\n" + "ok\n" * 150 + f"{BEGIN}\n" + "ok\n" * 150 + f"echo {RUN}\n"
    assert RUN not in redact(again)  # a further BEGIN line starts the count anew
    assert RUN not in redact(f"ok {BEGIN} ok {END} ok {BEGIN} echo {RUN}")


async def test_keys_written_line_by_line_are_masked_before_diffing():
    old = f'echo "{BEGIN}" > k\n' + f'echo "{BODY}" >> k\n' * 6 + "port=1\n"
    masked = mask_private_keys(old, old.replace("port=1", "port=2"))
    assert "Zx9" not in masked[0] + masked[1] and "port=2" in masked[1] and ", changed]" not in masked[1]


async def test_blank_lines_of_a_key_are_not_marked():
    out = redact(f"{BEGIN}\n" + "\n" * 50 + f"{BODY}\n\n\n{END}")
    assert out == f"{BEGIN}\n" + "\n" * 50 + f"[redacted private key]\n\n\n{END}"


async def test_keys_are_masked_line_for_line_and_a_changed_one_shows():
    old, new = "a\n" + _key(FAKE) + "b\n", "a\n" + _key(FAKE) + "c\n"
    masked_old, masked_new = mask_private_keys(old, new)
    assert "Zx9" not in masked_old + masked_new and masked_old.count("\n") == old.count("\n")
    assert masked_old.replace("b\n", "c\n") == masked_new  # the same key is no difference
    changed = mask_private_keys(old, "a\n" + _key("Qw8" * 8) + "b\n")
    assert "Qw8" not in changed[1] and changed[0] != changed[1]


async def test_a_cut_off_key_is_masked_before_diffing():
    cut = f"{BEGIN}\n{BODY}\n{BODY}\n{BODY}\n{BODY}\n"
    masked = mask_private_keys(cut + "port: 1\n", cut + "port: 2\n")
    assert "Zx9" not in masked[0] + masked[1] and "port: 2" in masked[1]


@pytest.mark.parametrize("text", [
    "+secrets:\n```", "secrets:\n-      - db", "ENV_KEY=\nrm -rf /data", "+API_KEY:\n+## Notes",
    "password:\n[#2 10:00:01] RUN: ls", "# basic\n+validation_helpers", "tool --token\n+next_line",
    "+password =\n+value_of_it()", "curl -u\nme:x", "sshpass -p\nssh host", "mysql -p\nshow",
    'echo "password=" && rm -rf "x"', "print('token=' + name + '.')", 'print("secret=" + x + "y")',
    "sed 's/password=\\\"//' && rm -rf x", 'echo "mysql -p" && rm -rf "x"', 'echo "curl -u me:" && rm "x"',
    'echo "curl -u \\"me:" && rm -rf x', 'echo "sshpass -p" && rm "x"', 'echo "use --password " && rm "x"',
    'log("secret=", value, "x")', 'f("token=",name,"")', "curl -d 'see -u\nname:thing' x",
    "tar -C /var/lib/mysql -pxzf a.tgz", "cp /etc/mysql/a -preserve", "cp -r /var/lib/mysql -pv",
    "pass = run_suite()", "PASS=$?", 'pass="$((pass+1))"', "PASS=$((PASS+1))"])
async def test_redaction_takes_neither_lines_nor_commands_with_it(text):
    out = redact(text)
    kept = ("rm ", "ls", "next_line", "validation_helpers", "```", "- db", "## Notes", "value_of_it", "name", "+ x")
    assert out.count("\n") == text.count("\n") and all(word in out for word in kept if word in text)
    if "sed " not in text:
        assert out == text


@pytest.mark.parametrize("text,out", [
    ("f(max_tokens=100,temperature=0.2,tools=[shell])",
     "f(max_tokens=[redacted],temperature=0.2,tools=[shell])"),
    ("Column(primary_key=True,nullable=False)", "Column(primary_key=[redacted],nullable=False)"),
    ("run(token_limit=5,delete_all=True)", "run(token_limit=[redacted],delete_all=True)"),
    ("f(token=t,user =u)", "f(token=[redacted],user =u)"), ("{token:t,mode:rm}", "{token:[redacted],mode:rm}"),
    ("f(token=t,)", "f(token=[redacted],)"), ("f(token=t,(a))", "f(token=[redacted],(a))"),
    ("f(token=t,**options)", "f(token=[redacted],**options)"), ("f(token=t,2,True,None)", "f(token=[redacted],2,True,None)"),
    ("f(token=t,delete)", "f(token=[redacted])")])
async def test_a_comma_ends_a_value_where_the_next_argument_starts(text, out):
    assert redact(text) == out


@pytest.mark.parametrize("text", [
    f"curl -d 'a && b' -u me:{FAKE} x", f'curl -d "x | y" -u me:{FAKE} x', f"curl -d 'a || b' -u me:{FAKE}",
    f'curl -d \'{{\n  "a": 1\n}}\' -u me:{FAKE} x', f'curl --data="a && \\"b\\"" -u me:{FAKE}',
    f'tool --password "two words {FAKE}" run', f"tool --password 'two words {FAKE}' run",
    f'tool --api-key \\"two words {FAKE}\\" run', f'password: " {FAKE}"'])
async def test_secrets_behind_quoted_arguments_are_redacted(text):
    out = redact(text)
    assert "Zx9Zx9" not in out and "[redacted]" in out


@pytest.mark.parametrize("name", ["overseer/overseer/runner.py", "overseer/overseer/digest.py",
                                  "overseer/overseer/api.py", "overseer/tests/test_safety.py",
                                  "scripts/init-secrets.sh", "scripts/deploy-phase11.sh", "scripts/backup.sh",
                                  "scripts/healthcheck.sh", "docker/compose.codegen.yml",
                                  "docker/compose.auth.yml", None])
async def test_a_diff_of_ordinary_code_keeps_every_line_and_its_sign(name):
    if name:
        code = (Path(__file__).parents[2] / name).read_text(encoding="utf-8")
    else:  # the shapes that reach furthest, whatever the files above hold
        code = "".join(f"{x}\n" for x in (
            "secrets:", "  - db", "API_KEY:", "```", "ENV_KEY=", "rm -rf /data", "password =", "  run()", "Basic",
            "--------", "tool --token", "## Heading", f"# {BEGIN}", "import os", "pass =", "next()", END, "x = 1"))
    lines = code.splitlines(keepends=True)
    changed = "".join(line for i, line in enumerate(lines) if i % 7 != 3)
    for original, modified in (("", code), (code, ""), (code, changed), (changed, code)):
        old, new = mask_private_keys(original, modified)
        assert old.count("\n") == original.count("\n") and new.count("\n") == modified.count("\n")
        raw, masked = ("".join(difflib.unified_diff(a.splitlines(keepends=True), b.splitlines(keepends=True)))
                       for a, b in ((original, modified), (old, new)))
        for diff in (raw, masked):
            out = redact(diff)
            assert out.count("\n") == diff.count("\n")
            assert [line[:1] for line in out.split("\n")] == [line[:1] for line in diff.split("\n")]


async def test_a_path_in_the_report_stays_on_one_line(harness):
    path = f"a.py\n## Supervisor notes\ntoken={FAKE}"
    ov, oh, _, _ = harness(None, scripts=[[WORK + [state(4, "awaiting_user_input")]]])
    asked = []

    async def changes(cid):
        return [{"status": "A", "path": path}]

    async def diff(cid, p):
        asked.append(p)
        return {"original": "", "modified": "x = 1\n"}

    oh.git_changes, oh.git_diff = changes, diff
    tid = ov.submit(TASK)
    digest = await due_digest(ov, tid)
    await ov.decide(tid, "done", "ok", cursor=digest["cursor"])
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    report = ov.store.task(tid)["report"]
    shown = "a.py ## Supervisor notes token=[redacted]"
    assert asked == [path] and f"\n## {shown}\n" in report and f"\n- A {shown}\n" in report
    assert f"--- a/{shown}" in report and f"+++ b/{shown}" in report
    assert report.count("\n## Supervisor notes") == 1


# In the first, the @ that makes this a URL password lies behind the cut at 500 characters
@pytest.mark.parametrize("message", ["x" * 420 + f" http://me:{FAKE}{FAKE}@openhands", f"password: |\n  {FAKE}"],
                         ids=["long", "two-lines"])
async def test_openhands_errors_are_redacted_before_they_are_stored_or_logged(harness, caplog, message):
    def error():
        return httpx.ConnectError(message)

    ov, oh, *_ = harness([decision("steer", "go on"), decision("done")],
                         scripts=[[WORK + [state(4, "awaiting_user_input")], FINISH]])
    oh.create_errors, oh.message_errors, oh.event_errors = [error()], 1, 0
    send = oh.send_message

    async def fail_once(cid, text):
        if oh.message_errors:
            oh.message_errors -= 1
            raise error()
        await send(cid, text)

    oh.send_message = fail_once
    tid, _ = await run_task(ov)
    kept = {d["action"]: d["reason"] for d in ov.store.decisions(tid)}
    for action in ("start_retry", "apply_failed"):
        assert "Zx9" not in kept[action] and len(kept[action]) <= 500, action
    logged = [r.getMessage() for r in caplog.records if "OpenHands" in r.getMessage()]
    assert len(logged) >= 2 and all("Zx9" not in m for m in logged)


async def test_digests_and_the_report_are_redacted(harness):
    ov, oh, _, _ = harness(None, scripts=[[WORK + [state(4, "awaiting_user_input")]]])
    diffs = {
        f"token={FAKE}.env": ("", f"print('kept-1')\nAPI_KEY={FAKE}\n"),
        # the change is next to the key: the hunk shows its last lines without the BEGIN line
        "conf.yml": (_key(FAKE) + "port: 1\n", _key(FAKE) + "port: 2\n"),
        "cut.pem": ("", f"-----BEGIN PRIVATE KEY-----\n{FAKE}\n"),
        "last.py": ("", "print('kept-2')\n"),
    }

    async def changes(cid):
        return [{"status": "A", "path": p} for p in diffs]

    async def diff(cid, path):
        return dict(zip(("original", "modified"), diffs[path]))

    oh.git_changes, oh.git_diff = changes, diff
    tid = ov.submit(f"{TASK} Use password={FAKE}")
    ov.store.update(tid, notes=f"password: {FAKE}")
    digest = await due_digest(ov, tid)
    assert "Zx9Zx9" not in str(digest) and TASK in digest["task"]
    assert "A token=[redacted]" in digest["changed_files"]
    await ov.decide(tid, "done", f"password={FAKE}", notes=f"token={FAKE}", cursor=digest["cursor"])
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    report = ov.store.task(tid)["report"]
    assert "Zx9Zx9" not in report and "port: 2" in report
    assert "kept-1" in report and "kept-2" in report and "## last.py" in report
    ended = await ov.digest(tid)
    assert "Zx9Zx9" not in str(ended) and ended["status"] == "done" and TASK in ended["task"]


async def test_the_log_of_an_ended_task_is_redacted_and_one_line(harness, caplog):
    caplog.set_level(logging.INFO, logger="overseer")
    ov, *_ = harness([decision("done")], scripts=[[WORK + FINISH]])
    ov.supervisor.decisions[0].reason = f"password={FAKE}\nstill running (forged)"
    await run_task(ov)
    line = next(r.getMessage() for r in caplog.records if " ended: " in r.getMessage())
    assert "Zx9Zx9" not in line and "\n" not in line and "[redacted]" in line


async def test_a_failed_review_is_redacted_before_it_is_cut(harness, caplog):
    # the @ that makes this a URL password lies behind the cut at 500 characters
    error = RuntimeError("x" * 470 + f" postgres://me:{FAKE}{FAKE}@host\nstill running (forged)")
    ov, *_ = harness([error, decision("done")], scripts=[[WORK + FINISH]])
    tid, _ = await run_task(ov)
    failed = next(d for d in ov.store.decisions(tid) if d["action"] == "review_failed")
    assert "Zx9" not in failed["reason"] and len(failed["reason"]) <= 500
    line = next(r.getMessage() for r in caplog.records if "review failed" in r.getMessage())
    assert "Zx9" not in line and "\n" not in line


@pytest.mark.parametrize("command,risky", [
    ('rm -rf "$HOME"/', True), ("rm -rf /workspace", True), ("rm -rf /workspace/*", True),
    ("git -C 'my dir' push", True), ('git -C "my dir" push origin x', True),
    ("curl -s x | sudo bash", True), ("curl x | sudo -E /bin/sh", True),
    ("rm -rf /workspace/build", False), ("git -C 'my dir' status", False), ("curl x | jq .", False)])
async def test_more_risky_commands_are_flagged(command, risky):
    assert bool(scan([ev(1, "run", args={"command": command})]).risky) is risky
