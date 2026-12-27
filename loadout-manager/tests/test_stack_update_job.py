"""
POST /api/stack/update is a job of the server (api/jobs.py), like a backup.

The update goes on when its client goes away, GET /api/stack/update/job[/stream]
shows it to whoever asks, there is one at a time, the stack lock is released on
every way out and the output kept is bounded. The commands are faked; the app is
driven as uvicorn drives it, so that a disconnect is a real one.
"""

import asyncio

import httpx
import pytest
from test_cancel_safe_apply import (  # noqa: F401  (fixtures)
    child, linux, no_claim_is_left_behind, only_running, post_update, runs, stack, until, ups)

pytestmark = pytest.mark.anyio

LOCKED = "A stack update or rollback is already running; try again when it finishes"


class Gate:
    """Holds the `up` of one service until opened."""

    def __init__(self, api, monkeypatch, service):
        self.reached, self.open = asyncio.Event(), asyncio.Event()
        run = api.secrets._run

        async def held(argv, *a, **k):
            if "up" in argv and argv[-1] == service:
                self.reached.set()
                await self.open.wait()
            return await run(argv, *a, **k)
        monkeypatch.setattr(api.secrets, "_run", held)


@pytest.fixture(autouse=True)
def no_job_yet(stack, monkeypatch):
    monkeypatch.setattr(stack.stack, "_job", None)
    monkeypatch.setattr(stack.stack, "_job_task", None)


@pytest.fixture
async def http(lm):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=lm.main.app),
                                 base_url="http://testserver") as client:
        yield client


def data(text: str):
    return [line[len("data: "):] for line in text.splitlines() if line.startswith("data: ")]


async def start(lm, sent=None):
    """POST the update as a client that stays until ``leave`` is set."""
    leave = asyncio.Event()
    sent = [] if sent is None else sent
    return asyncio.ensure_future(post_update(lm.main.app, leave, sent)), leave, sent


async def ended(api):
    await asyncio.wait_for(asyncio.shield(api.stack._job_task), 10)


def released(api, lm) -> bool:
    return not api.stack._stack_lock.locked() and lm.main._maintenance == []


async def test_nothing_has_run(http):
    assert (await http.get("/api/stack/update/job")).json() == {"job": None}
    r = await http.get("/api/stack/update/job/stream")
    assert r.status_code == 404


async def test_the_update_goes_on_to_the_end_when_the_client_goes(stack, lm, monkeypatch):
    only_running(stack, "grafana", "n8n", "open-webui")
    gate = Gate(stack, monkeypatch, "n8n")
    request, leave, sent = await start(lm)
    await asyncio.wait_for(gate.reached.wait(), 5)
    leave.set()                                     # the page is closed or reloaded
    await asyncio.wait_for(request, 5)
    assert stack.stack._job.running and stack.stack._stack_lock.locked()
    gate.open.set()
    await ended(stack)

    assert ups(stack) == ["n8n", "grafana", "open-webui"]
    assert stack.stack._job.status == "success"
    assert stack.stack._job.lines[-1] == "Update complete"
    assert released(stack, lm)


async def test_a_later_page_sees_the_progress_so_far_and_then_the_result(
        stack, lm, monkeypatch, http):
    only_running(stack, "grafana", "n8n")
    gate = Gate(stack, monkeypatch, "grafana")
    request, leave, sent = await start(lm)
    await asyncio.wait_for(gate.reached.wait(), 5)
    leave.set()
    await asyncio.wait_for(request, 5)

    job = (await http.get("/api/stack/update/job")).json()["job"]
    assert job["status"] == "running" and job["result"] is None and job["finished"] is None
    assert "✓ n8n is up to date" in job["log"]
    assert job["lines"] == len(job["log"])
    assert (await http.get("/api/stack/update/job?n=0")).json()["job"]["log"] == []

    # two followers, attached mid-run: each gets everything from the first line
    followers = [asyncio.ensure_future(http.get("/api/stack/update/job/stream")) for _ in range(2)]
    await asyncio.sleep(0.05)
    assert not any(f.done() for f in followers)
    gate.open.set()
    answers = await asyncio.wait_for(asyncio.gather(*followers), 10)
    for answer in answers:
        lines = data(answer.text)
        assert lines[0].startswith("Pulling images from ")
        assert "✓ grafana is up to date" in lines and lines[-1] == "Update complete"
        assert answer.headers["x-job-started"] == job["started"]

    done = (await http.get("/api/stack/update/job?n=5000")).json()["job"]
    assert done["status"] == "success" and done["result"] == "Update complete"
    assert done["finished"] and done["log"] == data(answers[0].text)


async def test_the_start_names_the_run_it_started(stack, lm, http):
    only_running(stack, "n8n")
    r = await http.post("/api/stack/update")
    assert r.status_code == 200 and data(r.text)[-1] == "Update complete"
    job = (await http.get("/api/stack/update/job")).json()["job"]
    assert r.headers["x-job-started"] == job["started"]


async def test_a_second_start_is_refused_and_not_queued(stack, lm, monkeypatch, http):
    only_running(stack, "n8n")
    gate = Gate(stack, monkeypatch, "n8n")
    request, leave, sent = await start(lm)
    await asyncio.wait_for(gate.reached.wait(), 5)
    leave.set()                     # still refused with nobody watching the first
    await asyncio.wait_for(request, 5)
    first = stack.stack._job
    calls = len(stack.exec.calls)

    r = await asyncio.wait_for(http.post("/api/stack/update"), 5)
    assert r.status_code == 409
    assert r.json()["detail"] == {"message": LOCKED, "code": "busy"}
    assert stack.stack._job is first and len(stack.exec.calls) == calls
    r = await http.post("/api/stack/rollback/n8n")
    assert r.status_code in (404, 409)      # no record here; never run alongside

    gate.open.set()
    await ended(stack)
    assert ups(stack) == ["n8n"]            # once: the refused one did not follow
    assert released(stack, lm)


async def test_a_refusal_keeps_the_last_result(stack, lm, http):
    only_running(stack, "n8n")
    await http.post("/api/stack/update")
    first = stack.stack._job
    lm.main.state["switching"] = True
    try:
        r = await http.post("/api/stack/update")
    finally:
        lm.main.state["switching"] = False
    assert data(r.text) == ["ERROR: a profile switch is in progress; try again when it finishes"]
    assert "x-job-started" not in r.headers
    assert stack.stack._job is first and first.status == "success"
    assert released(stack, lm)


async def test_a_partial_failure_is_a_failed_job(stack, lm):
    only_running(stack, "grafana", "n8n")
    stack.exec.on(lambda a: "up" in a and a[-1] == "grafana", rc=1, lines=["boom"])
    request, _leave, sent = await start(lm)
    await asyncio.wait_for(request, 10)
    assert stack.stack._job.status == "fail"
    assert stack.stack._job.lines[-1] == (
        "Update finished with 1 error(s): grafana: up failed (exit 1)")
    assert ups(stack) == ["n8n", "grafana"]
    assert released(stack, lm)


async def test_an_exception_in_a_step_releases_the_lock(stack, lm, monkeypatch):
    async def broken(*_a, **_k):
        raise RuntimeError("/srv/secret/path")
    monkeypatch.setattr(stack.stack, "_apply_service", broken)
    request, _leave, _sent = await start(lm)
    await asyncio.wait_for(request, 10)
    job = stack.stack._job
    assert job.status == "fail"
    assert job.lines[-1] == "Update finished with 1 error(s): the update stopped unexpectedly"
    assert not any("secret" in line for line in job.lines)
    assert released(stack, lm)


async def test_an_exception_past_the_steps_releases_the_lock(stack, lm, monkeypatch):
    async def broken(job):
        raise RuntimeError("/srv/secret/path")
    monkeypatch.setattr(stack.stack, "_run_update", broken)
    request, _leave, sent = await start(lm)
    await asyncio.wait_for(request, 10)
    job = stack.stack._job
    assert job.status == "fail" and job.lines[-1].startswith("✗ Error: RuntimeError")
    assert "secret" not in "".join(sent)
    assert released(stack, lm)


async def test_the_manager_stopping_ends_the_job_without_claiming_success(
        stack, lm, monkeypatch):
    only_running(stack, "grafana", "n8n")
    gate = Gate(stack, monkeypatch, "n8n")
    request, _leave, sent = await start(lm)
    await asyncio.wait_for(gate.reached.wait(), 5)
    stack.stack._job_task.cancel()
    await asyncio.wait_for(request, 5)              # the follower is told and let go
    job = stack.stack._job
    assert job.status == "fail"
    assert job.lines[-1] == "✗ Interrupted: the API stopped while it ran"
    assert "Update complete" not in "".join(sent)
    # the `up` that had begun keeps the lock until it ends
    assert stack.stack._stack_lock.locked()
    gate.open.set()
    await until(lambda: released(stack, lm), "the release")
    assert ups(stack) == ["n8n"]        # nothing further was applied


async def test_cancelled_before_it_began_releases_the_lock(stack, lm):
    response = await stack.stack.update_all_services()
    stack.stack._job_task.cancel()                  # it has not run a step yet
    with pytest.raises(asyncio.CancelledError):
        await stack.stack._job_task
    await until(lambda: released(stack, lm), "the release")
    assert stack.exec.calls == [] and response is not None


async def test_the_output_kept_is_bounded(stack, lm, monkeypatch, http):
    monkeypatch.setattr(stack.stack, "MAX_JOB_LINES", 20)
    stack.exec.on(lambda a: "pull" in a, lines=[f"layer {i}" for i in range(500)])
    only_running(stack, "n8n")
    r = await http.post("/api/stack/update")
    job = stack.stack._job
    assert len(job.lines) == 20 and job.dropped > 500
    assert job.lines[-1] == "Update complete"
    notice = f"({job.dropped} earlier lines not kept)"

    told = (await http.get("/api/stack/update/job?n=5000")).json()["job"]
    assert told["log"] == [notice, *job.lines]
    assert told["lines"] == job.dropped + 20 and told["result"] == "Update complete"
    assert (await http.get("/api/stack/update/job?n=3")).json()["job"]["log"] == job.lines[-3:]
    again = await http.get("/api/stack/update/job/stream")
    assert data(again.text) == [notice, *job.lines]
    # the client that started it may have fallen behind; it got the end all the same
    assert data(r.text)[-1] == "Update complete"


@pytest.mark.parametrize("n", ["-1", "5001", "x"])
async def test_the_line_count_is_bounded(http, n):
    assert (await http.get(f"/api/stack/update/job?n={n}")).status_code == 422


async def test_a_follower_that_falls_behind_is_told_and_goes_on():
    from api.jobs import Job
    job = Job(max_lines=3)
    job.add("one")
    follower = job.follow()
    assert await follower.__anext__() == "data: one\n\n"
    for line in ("two", "three", "four", "five"):
        job.add(line)
    job.finish("success", "done")
    assert [e async for e in follower] == [
        "data: (2 earlier lines not kept)\n\n",      # "two" and "three"
        "data: four\n\n", "data: five\n\n", "data: done\n\n"]


async def test_a_job_without_a_bound_keeps_every_line():
    from api.jobs import Job
    job = Job()
    for i in range(10000):
        job.add(str(i))
    assert len(job.lines) == 10000 and job.dropped == 0
    assert job.describe(5000)["log"][0] == "5000"


# ── a pull that says nothing ─────────────────────────────────────────────────

IDLE = 1.0      # seconds, for these tests


@pytest.fixture
def pulls(stack, child, monkeypatch):
    """The pull of the monitoring stack is a real /bin/sh, with a plugin under it
    (test_cancel_safe_apply.Child); ``script`` replaces what it runs."""
    monkeypatch.setattr(stack.stack, "PULL_IDLE_TIMEOUT_S", IDLE)
    only_running(stack, "grafana", "n8n")
    c = child()

    def real(script=None):
        if script:
            c.script = script
        runs(monkeypatch, stack, c,
             lambda a: "pull" in a and a[a.index("-f") + 1].endswith("compose.monitoring.yml"))
        return c
    return real


async def update(stack, lm):
    request, _leave, _sent = await start(lm)
    await asyncio.wait_for(request, 20)
    return stack.stack._job


@linux
async def test_a_stalled_pull_is_stopped_and_counts_as_failed(stack, lm, pulls):
    c = pulls()                                     # never prints, never ends
    job = await update(stack, lm)

    assert not c.alive() and not c.done.exists()    # the plugin under `docker` too
    why = f"no output for {IDLE}s, so it was stopped"
    assert f"ERROR: pull failed for compose.monitoring.yml ({why}); not applying it" in job.lines
    assert job.status == "fail"
    assert job.lines[-1] == (
        f"Update finished with 1 error(s): compose.monitoring.yml: pull failed ({why})")
    assert ups(stack) == ["n8n"]                    # the other stacks still are
    assert released(stack, lm)


@linux
@pytest.mark.parametrize("says", ["echo layer", "printf ."], ids=["lines", "part of a line"])
async def test_a_slow_pull_that_goes_on_printing_is_not_cut(stack, lm, pulls, says):
    # 2.4 s of output, well over the limit, with no silence anywhere near it
    pulls(f"i=0; while [ $i -lt 12 ]; do sleep 0.2; {says}; i=$((i+1)); done")
    job = await update(stack, lm)
    assert job.status == "success", job.lines
    assert ups(stack) == ["n8n", "grafana"]


@linux
async def test_a_pull_that_closes_its_output_and_hangs_is_stopped(stack, lm, pulls):
    c = pulls()
    c.script = f"exec >/dev/null 2>&1; {c.script}"
    job = await update(stack, lm)
    assert "compose.monitoring.yml: pull failed (no output for" in job.lines[-1]
    assert not c.alive()
    assert released(stack, lm)


async def test_a_start_that_cannot_launch_releases_the_lock(stack, lm, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("no task")
    monkeypatch.setattr(stack.stack, "launch", broken)
    with pytest.raises(RuntimeError):
        await stack.stack.update_all_services()
    assert released(stack, lm)
    assert stack.stack._job is None
