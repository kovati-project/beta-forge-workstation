"""
A claim or lock is not given up while the command it covers is still running.

The stack update is a job that a client going away does not touch, and its apply
outlives a cancellation of that job (api/stack.py). A cancelled command is
stopped, with its child processes, before the cancellation goes on
(secrets.stop_process). Real /bin/sh processes stand in for `docker` and
for the compose plugin it runs as a child; nothing talks to Docker.
"""

import asyncio
import os
import shlex
import signal
from pathlib import Path

import pytest
from test_backup_api import _make_run

pytestmark = pytest.mark.anyio

# /proc says whether a process is still there
linux = pytest.mark.skipif(not os.path.exists("/proc/self/stat"), reason="needs Linux /proc")
PF_EXITING = 0x4    # linux/sched.h


async def until(predicate, what="condition"):
    for _ in range(500):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture(autouse=True)
def no_claim_is_left_behind():
    yield
    from api import service_locks
    left = dict(service_locks._claims)
    service_locks._claims.clear()
    assert not left, f"claims not released: {left}"


@pytest.fixture
def stack(api, monkeypatch):
    from api import stack as stack_mod
    monkeypatch.setattr(stack_mod, "docker_client", object())
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR",
                        Path(__file__).resolve().parents[2] / "docker")
    monkeypatch.setattr(api.secrets, "HOST_COMPOSE_DIR", "/srv/beta-workstation/docker")
    monkeypatch.setattr(stack_mod, "_stack_lock", asyncio.Lock())
    api.env_file.write_text("X=1\n")
    api.stack = stack_mod
    return api


class Child:
    """`docker` (a shell) with a plugin process under it, which runs until
    ``gate`` exists and then writes ``done``."""

    def __init__(self, tmp: Path, ignore_term: bool = False):
        self.gate, self.done, self.pid_file = tmp / "gate", tmp / "done", tmp / "plugin.pid"
        trap = "trap '' TERM; " if ignore_term else ""
        plugin = (f"echo $$ > {shlex.quote(str(self.pid_file))}; "
                  f"while [ ! -e {shlex.quote(str(self.gate))} ]; do sleep 0.02; done; "
                  f"echo x > {shlex.quote(str(self.done))}")
        self.script = f"{trap}/bin/sh -c {shlex.quote(trap + plugin)} & wait"

    def started(self) -> bool:
        return self.pid_file.exists() and self.pid_file.read_text().strip() != ""

    def alive(self) -> bool:
        """Can it still run? Not a zombie, nor already on its way out: an
        exiting process closes its pipes before it turns into one, so under load
        it can be seen in between by the caller that read those pipes to the end."""
        try:
            stat = Path(f"/proc/{int(self.pid_file.read_text())}/stat").read_text()
        except (FileNotFoundError, ProcessLookupError):
            return False
        fields = stat.rsplit(")", 1)[1].split()     # from field 3, the state
        return fields[0] not in ("Z", "X") and not int(fields[6]) & PF_EXITING


@pytest.fixture
def child(tmp_path):
    made = []

    def make(**kwargs):
        c = Child(tmp_path, **kwargs)
        made.append(c)
        return c
    yield make
    for c in made:
        c.gate.touch()      # nothing is left looping, also after a failure


def runs(monkeypatch, api, child, match, started_first=False):
    """The commands ``match`` picks run ``child``; all others stay faked.
    ``started_first``: hand the process to the caller only once its plugin is
    up, so a short command timeout cannot run out before that."""
    fake, real = api.exec, api.exec._real

    async def create(*argv, **kwargs):
        if match(argv):
            fake.calls.append([str(a) for a in argv])
            proc = await real("/bin/sh", "-c", child.script, **kwargs)
            if started_first:
                await until(child.started, "the plugin")
            return proc
        return await fake(*argv, **kwargs)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)


def only_running(api, *services):
    api.exec.on(lambda a: "ps" in a and "--status" in a and a[-1] in services, lines=["c0ffee"])


def ups(api):
    return [c[-1] for c in api.exec.calls if "up" in c]


# ── a cancelled command ──────────────────────────────────────────────────────

def _through_run(api):
    return api.secrets._run(["docker", "compose", "up", "-d", "n8n"])


def _through_services(api):
    from api import services
    return services._compose("compose.agentic.yml", "up", "-d", "n8n")


def _through_setup_check(api):
    return api.setup._compose_output("compose.core.yml", ["config", "--services"])


def _through_backup(api):
    from api.jobs import Job
    return api.backup._execute(Job(), "/srv/beta-workstation")


def _through_backup_delete(api):
    _make_run(api, "20261001-020000")
    return api.backup.delete_backup("20261001-020000")


def _docker(argv):
    return argv[0] == "docker"


OWN_AWAIT = [_through_run, _through_services, _through_setup_check, _through_backup,
             _through_backup_delete]
OWN_AWAIT_IDS = ["secrets", "services", "setup-check", "backup", "backup-delete"]


@linux
@pytest.mark.parametrize("call", OWN_AWAIT, ids=OWN_AWAIT_IDS)
async def test_a_cancelled_command_and_its_plugin_are_gone_when_the_cancel_arrives(
        api, child, monkeypatch, call):
    c = child()
    runs(monkeypatch, api, c, _docker)
    task = asyncio.ensure_future(call(api))
    await until(c.started, "the command")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not c.alive() and not c.done.exists()


@linux
async def test_a_second_cancel_does_not_return_before_the_command_is_gone(
        api, child, monkeypatch):
    """A command that ignores SIGTERM is killed after STOP_GRACE; cancelling
    again meanwhile must not let the caller go on (and release its claim)."""
    monkeypatch.setattr(api.secrets, "STOP_GRACE", 0.3)
    c = child(ignore_term=True)
    runs(monkeypatch, api, c, lambda a: "up" in a)
    task = asyncio.ensure_future(_through_run(api))
    await until(c.started, "the command")
    signals, second, gone_at_return = [], [], []
    signal_group = api.secrets._signal_group

    def cancel_again_while_it_stops(proc, sig):
        signal_group(proc, sig)
        signals.append(sig)
        if sig == signal.SIGTERM:
            # runs next on the loop: stop_process is waiting out STOP_GRACE then
            asyncio.get_running_loop().call_soon(lambda: second.append(task.cancel()))
        else:
            # read next, for the wait after SIGKILL: not one a busy machine can miss
            monkeypatch.setattr(api.secrets, "STOP_GRACE", 30)
    monkeypatch.setattr(api.secrets, "_signal_group", cancel_again_while_it_stops)
    task.add_done_callback(lambda _: gone_at_return.append(not c.alive()))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert second == [True]                 # it reached a task that was still waiting
    assert signals == [signal.SIGTERM, signal.SIGKILL]
    assert gone_at_return == [True]


def _through_stack_update(api):
    async def read():
        async for _ in api.stack._stream_cmd(["docker", "compose", "pull"], {}):
            pass
    return read()


def _through_setup(api):
    from api.jobs import Job
    return api.setup._provision(Job())


@linux
@pytest.mark.parametrize("pipe_connected", [False, True], ids=["before-the-pipe", "after-the-pipe"])
@pytest.mark.parametrize("call", [*OWN_AWAIT, _through_stack_update, _through_setup],
                         ids=[*OWN_AWAIT_IDS, "stack", "setup"])
async def test_a_cancel_while_the_command_is_starting_takes_its_plugin_with_it(
        stack, child, monkeypatch, call, pipe_connected):
    """The shell can have started its plugin before create_subprocess_exec has
    returned, and asyncio, cancelled there, kills the shell alone."""
    monkeypatch.setattr(stack.setup, "_stack_files", lambda: ["compose.core.yml"])
    c = child()
    runs(monkeypatch, stack, c, _docker)
    loop = asyncio.get_running_loop()
    connect = loop.connect_read_pipe

    async def cancelled_meanwhile(*args, **kwargs):
        if pipe_connected:
            pipe = await connect(*args, **kwargs)
        await until(c.started, "the plugin")
        task.cancel()
        if not pipe_connected:
            pipe = await connect(*args, **kwargs)
        return pipe
    monkeypatch.setattr(loop, "connect_read_pipe", cancelled_meanwhile)
    task = asyncio.ensure_future(call(stack))
    done, _ = await asyncio.wait([task], timeout=10)
    assert done, "the cancelled command was left to run"
    assert task.cancelled()
    assert not c.alive() and not c.done.exists()


@linux
async def test_a_timed_out_command_takes_its_plugin_with_it(api, child, monkeypatch):
    monkeypatch.setattr(api.secrets, "COMMAND_TIMEOUT", 0.5)
    c = child()
    runs(monkeypatch, api, c, lambda a: "up" in a, started_first=True)
    rc, out = await _through_run(api)
    assert rc == 124 and "may still complete" in out
    assert c.started() and not c.alive()


@linux
async def test_a_timed_out_setup_check_takes_its_plugin_with_it(api, child, monkeypatch):
    monkeypatch.setattr(api.setup, "COMPOSE_CHECK_TIMEOUT_S", 0.5)
    c = child()
    runs(monkeypatch, api, c, _docker, started_first=True)
    assert await _through_setup_check(api) == (124, "", "timed out after 0.5s")
    assert c.started() and not c.alive()


@linux
async def test_a_command_flooding_its_own_stderr_pipe_can_still_be_stopped(
        main_module, monkeypatch, caplog):
    """_compose_output reads stderr apart from stdout: left unread while the
    command is stopped, the pipe fills, is paused, and never reports its end.
    stdout is closed first, so that nothing but stderr is left to wait for."""
    from api import secrets
    monkeypatch.setattr(secrets, "STOP_GRACE", 1)
    proc = await secrets.start_process(
        "/bin/sh", "-c", "trap '' TERM; echo ready; exec >&-; while :; do echo xxxxxxxxxxxxxxxx >&2; done",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    assert await proc.stdout.readline() == b"ready\n"        # SIGTERM is ignored by now
    await asyncio.wait_for(secrets.stop_process(proc), 30)
    assert proc.returncode == -signal.SIGKILL
    assert "did not exit" not in caplog.text


@linux
async def test_an_interrupted_backup_job_stops_its_command_before_releasing_the_lock(
        api, child, monkeypatch):
    c = child()
    runs(monkeypatch, api, c, _docker)
    await api.backup.run_backup_now()
    await until(c.started, "the backup")
    gone_at_return = []
    api.backup._job_task.add_done_callback(lambda _: gone_at_return.append(not c.alive()))
    api.backup._job_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await api.backup._job_task
    assert gone_at_return == [True] and not c.done.exists()
    assert not api.backup._run_lock.locked()
    assert api.backup._job.describe()["result"] == "✗ Interrupted: the API stopped while it ran"


@linux
async def test_a_timed_out_setup_pull_takes_its_plugin_with_it(api, child, monkeypatch):
    from api import setup
    from api.jobs import Job
    monkeypatch.setattr(setup, "PULL_TIMEOUT_S", 0.5)
    monkeypatch.setattr(setup, "_stack_files", lambda: ["compose.core.yml"])
    c = child()
    runs(monkeypatch, api, c, lambda a: "pull" in a, started_first=True)
    job = Job()
    await asyncio.wait_for(setup._provision(job), 30)
    assert job.status == "fail" and c.started() and not c.alive()


@linux
async def test_a_cancelled_setup_pull_stops_its_plugin_and_stays_cancelled(
        api, child, monkeypatch):
    """Not taken for a failed pull: the job does not go on to the next stack."""
    from api import setup
    from api.jobs import Job
    monkeypatch.setattr(setup, "_stack_files",
                        lambda: ["compose.core.yml", "compose.agentic.yml"])
    c = child()
    runs(monkeypatch, api, c, lambda a: "pull" in a)
    job = Job()
    task = asyncio.ensure_future(setup._provision(job))
    await until(c.started, "the pull")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 30)
    assert not c.alive() and not c.done.exists()
    assert len([a for a in api.exec.calls if "pull" in a]) == 1


@linux
async def test_a_setup_pull_whose_output_cannot_be_read_takes_its_plugin_with_it(
        api, child, monkeypatch):
    """Neither a timeout nor a cancel, and the job goes on to the next stack."""
    from api import setup
    from api.jobs import Job
    monkeypatch.setattr(setup, "_stack_files",
                        lambda: ["compose.core.yml", "compose.agentic.yml"])
    c = child()
    runs(monkeypatch, api, c,
         lambda a: "pull" in a and any(str(x).endswith("compose.core.yml") for x in a))

    lines = api.secrets.output_lines

    async def broken(stream):
        if isinstance(stream, asyncio.StreamReader):    # the real command's
            await until(c.started, "the plugin")
            raise OSError("read failed")
        async for line in lines(stream):
            yield line
    monkeypatch.setattr(api.secrets, "output_lines", broken)
    job = Job()
    await asyncio.wait_for(setup._provision(job), 30)
    assert job.status == "fail" and c.started()
    assert not c.alive() and not c.done.exists()
    assert "✓ compose.agentic.yml" in job.describe()["log"]


@linux
async def test_a_setup_check_whose_output_cannot_be_read_takes_its_plugin_with_it(
        api, child, monkeypatch):
    c = child()
    runs(monkeypatch, api, c, _docker)

    async def broken(proc, input=None):
        await until(c.started, "the plugin")
        raise OSError("read failed")
    monkeypatch.setattr(asyncio.subprocess.Process, "communicate", broken)
    with pytest.raises(OSError):
        await asyncio.wait_for(_through_setup_check(api), 30)
    assert not c.alive() and not c.done.exists()


# ── stack update, client gone ────────────────────────────────────────────────

async def post_update(app, leave: asyncio.Event, sent: list):
    """POST /api/stack/update as uvicorn drives it (ASGI 2.3): through the app's
    middleware, with a client that disconnects when ``leave`` is set."""
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
             "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/api/stack/update", "raw_path": b"/api/stack/update", "root_path": "",
             "query_string": b"", "headers": [(b"host", b"testserver")],
             "client": ("127.0.0.1", 1), "server": ("testserver", 80)}
    asked = False

    async def receive():
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await leave.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message.get("body", b"").decode())

    await app(scope, receive, send)


@linux
async def test_the_claim_is_held_until_up_exits_after_a_disconnect(stack, child, monkeypatch, lm):
    from api import service_locks
    only_running(stack, "n8n", "open-webui")
    c = child()
    runs(monkeypatch, stack, c, lambda a: "up" in a and a[-1] == "n8n")
    leave, sent = asyncio.Event(), []
    request = asyncio.ensure_future(post_update(lm.main.app, leave, sent))
    await until(c.started, "up")
    leave.set()                                             # the tab is closed
    await asyncio.wait_for(request, 5)
    await asyncio.sleep(0.1)

    assert c.alive() and not c.done.exists()
    assert service_locks.current("n8n") == "a stack update"
    assert stack.stack._stack_lock.locked() and lm.main._maintenance == ["a stack update"]
    with pytest.raises(stack.stack.HTTPException) as refused:
        service_locks.claim("a stop", "n8n")
    assert refused.value.status_code == 409

    c.gate.touch()
    await until(lambda: not stack.stack._stack_lock.locked(), "the release")
    assert c.done.exists()                                  # up ran to its end
    assert service_locks.current("n8n") is None and lm.main._maintenance == []
    # the update goes on without the client, to its end
    assert ups(stack)[-1] == "open-webui" and stack.stack._job.lines[-1] == "Update complete"
    assert "Update complete" not in "".join(sent)


async def test_the_lockstep_companion_follows_after_a_disconnect(stack, monkeypatch):
    """Cancelling the update while the server is applied must not leave the worker on
    the old image."""
    from api import service_locks
    only_running(stack, "authentik", "authentik-worker")
    up, release = asyncio.Event(), asyncio.Event()
    run = stack.secrets._run

    async def slow_up(argv, *a, **k):
        if "up" in argv and argv[-1] == "authentik":
            up.set()
            await release.wait()
        return await run(argv, *a, **k)
    monkeypatch.setattr(stack.secrets, "_run", slow_up)

    reading = asyncio.ensure_future(
        stack.stack._apply_reporting("authentik", "compose.auth.yml", {}).__anext__())
    await up.wait()
    reading.cancel()                                        # the update is cancelled
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert service_locks.current("authentik") == "a stack update"
    assert service_locks.current("authentik-worker") == "a stack update"
    release.set()
    await until(lambda: not stack.stack._DETACHED, "the apply")
    assert ups(stack) == ["authentik", "authentik-worker"]


async def test_leaving_during_the_companions_database_wait_does_not_split_the_pair(
        stack, monkeypatch):
    """The server is changed by then, so the wait is not given up."""
    from api import db_gate, service_locks
    only_running(stack, "authentik", "authentik-worker")
    waiting, healthy = asyncio.Event(), asyncio.Event()

    async def slow_for_the_worker(compose_dir, compose_file, svc, report=None):
        if svc == "authentik-worker":
            report("waiting")
            waiting.set()
            await healthy.wait()
    monkeypatch.setattr(db_gate, "held_back", slow_for_the_worker)
    gen = stack.stack._apply_reporting("authentik", "compose.auth.yml", {})
    seen = [await gen.__anext__()]
    while seen[-1] != "waiting":
        seen.append(await gen.__anext__())
    assert "✓ authentik is up to date" in seen       # the server's lines come first
    await gen.aclose()
    assert service_locks.current("authentik-worker") == "a stack update"
    healthy.set()
    await until(lambda: not stack.stack._DETACHED, "the apply")
    assert ups(stack) == ["authentik", "authentik-worker"]


@pytest.mark.parametrize("busy", ["authentik", "authentik-worker"])
async def test_a_busy_server_or_worker_holds_back_both(stack, busy):
    from api import service_locks
    only_running(stack, "authentik", "authentik-worker")
    release = service_locks.claim("a restart", busy)
    lines, error = await stack.stack._apply_service("authentik", "compose.auth.yml")
    release()
    where = "it" if busy == "authentik" else "authentik-worker, which must run the same image"
    assert lines == [
        f"ERROR: authentik: not applied, a restart is in progress on {where}. "
        "Run the update again when it has finished.",
        "Skipped authentik-worker: authentik was not applied, and both must run the same image"]
    assert error.startswith("authentik: held back, ") and error.endswith("busy")
    assert stack.exec.calls == []


@linux
async def test_cancelling_the_update_during_a_pull_stops_it_before_the_lock_is_released(
        stack, child, monkeypatch, lm):
    """A pull that goes on moves image tags under the next rollback."""
    c = child()
    runs(monkeypatch, stack, c, lambda a: "pull" in a)
    leave = asyncio.Event()
    request = asyncio.ensure_future(post_update(lm.main.app, leave, []))
    await until(c.started, "the pull")
    leave.set()                                             # the tab is closed
    await asyncio.wait_for(request, 5)
    await asyncio.sleep(0.1)
    assert c.alive() and stack.stack._stack_lock.locked()   # that stops nothing

    alive_at_release = []
    release = stack.stack._release_stack_lock

    def note(also=None):
        alive_at_release.append(c.alive())
        release(also)
    monkeypatch.setattr(stack.stack, "_release_stack_lock", note)
    # on_exit was bound before the patch: it looks the name up when it runs
    stack.stack._job_task.cancel()                          # the manager stops
    await until(lambda: not stack.stack._stack_lock.locked(), "the release")
    assert alive_at_release == [False] and not c.done.exists()
    assert lm.main._maintenance == []


@linux
async def test_cancelling_while_a_pull_is_starting_stops_it_before_the_lock_is_released(
        stack, child, monkeypatch, lm):
    """The same, before the pull's process has been handed back."""
    c = child()
    runs(monkeypatch, stack, c, lambda a: "pull" in a)
    loop = asyncio.get_running_loop()
    connect = loop.connect_read_pipe

    async def cancelled_meanwhile(*args, **kwargs):
        pipe = await connect(*args, **kwargs)
        await until(c.started, "the pull")
        stack.stack._job_task.cancel()
        await asyncio.sleep(0.1)        # the cancellation is acted on before this ends
        return pipe
    monkeypatch.setattr(loop, "connect_read_pipe", cancelled_meanwhile)
    request = asyncio.ensure_future(post_update(lm.main.app, asyncio.Event(), []))
    done, _ = await asyncio.wait([request], timeout=10)
    assert done, "the request did not end"
    await until(lambda: not stack.stack._stack_lock.locked(), "the release")
    assert not c.alive() and not c.done.exists()


async def test_a_cancellation_during_a_stop_is_raised_once_the_child_is_gone(main_module):
    from api import secrets
    gone = asyncio.Event()

    class Child:
        pid = returncode = None

        def kill(self):
            pass

        async def wait(self):
            await gone.wait()

    stopping = asyncio.ensure_future(secrets.stop_process(Child()))
    for _ in range(5):
        await asyncio.sleep(0)
    stopping.cancel()
    for _ in range(5):
        await asyncio.sleep(0)
    assert not stopping.done()                  # the child is still there
    gone.set()
    with pytest.raises(asyncio.CancelledError):
        await stopping
