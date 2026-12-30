"""
Limits, timeouts and cleanup of server.py's side of a run: ``run_python`` and
``Launcher.run``, in-process against a fake launcher on a socketpair (as in
test_sweep.py). No container needed. Linux only (SOCK_SEQPACKET, fd passing).
"""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "common"))
sys.path.insert(0, str(HERE.parent))

pytestmark = pytest.mark.skipif(not hasattr(socket, "recv_fds"), reason="needs Linux fd passing")

server = pytest.importorskip("server")


class Exited(Exception):
    """Stands in for os._exit."""


@pytest.fixture
def launcher(monkeypatch):
    """(server.Launcher, the other end of its socket, the exit codes)."""
    exits = []

    def fake_exit(code):
        exits.append(code)
        raise Exited(code)

    monkeypatch.setattr(server.os, "_exit", fake_exit)
    monkeypatch.setattr(server, "LAUNCHER_REPLY_TIMEOUT", 2)
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    theirs.setblocking(False)
    lw = server.Launcher(ours.detach())
    yield lw, theirs, exits
    theirs.close()
    lw.sock.close()


class Peer:
    """The launcher's end, driven step by step from the test's own event loop."""

    def __init__(self, sock):
        self.sock = sock
        self.fds = []

    async def receive(self):
        """The next request; a run's output pipes are kept in ``self.fds``."""
        loop = asyncio.get_running_loop()
        readable = loop.create_future()
        loop.add_reader(self.sock, lambda: readable.done() or readable.set_result(None))
        try:
            await asyncio.wait_for(readable, 5)
        finally:
            loop.remove_reader(self.sock)
        data, fds, _, _ = socket.recv_fds(self.sock, 1 << 20, 2)
        self.fds += fds
        return json.loads(data)

    def reply(self, op, rid, **more):
        self.sock.send(json.dumps({"op": op, "id": rid, **more}).encode())

    def close_pipes(self):
        while self.fds:
            os.close(self.fds.pop())


def drive(lw, coroutine):
    async def go():
        try:
            return await asyncio.wait_for(coroutine, 15)
        finally:
            for task in (lw.reader, lw.worker):
                if task:
                    task.cancel()
    return asyncio.run(go())


def nothing_was_sent(sock) -> bool:
    try:
        sock.recv(1)
    except BlockingIOError:
        return True
    return False


# ── limits ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("code, refusal", [
    # over the documented limit
    ("#" * (server.MAX_CODE + 1), f"code is larger than {server.MAX_CODE} bytes"),
    # under it, but too large for one message once escaped
    ("\x01" * 40_000, "code is too large"),
], ids=["code", "message"])
def test_code_over_the_limit_never_reaches_the_launcher(launcher, monkeypatch, code, refusal):
    lw, theirs, exits = launcher
    monkeypatch.setattr(server, "launcher", lw)
    monkeypatch.setattr(server, "LAUNCHER_REPLY_TIMEOUT", 0.3)
    result = drive(lw, server.run_python(code))
    assert result["exit_code"] is None and result["stderr"] == refusal
    assert nothing_was_sent(theirs)
    assert exits == []


@pytest.mark.parametrize("asked, given", [(10**9, server.MAX_TIMEOUT), (server.MAX_TIMEOUT + 1, server.MAX_TIMEOUT),
                                          (0, 1), (-5, 1), (7, 7)])
def test_the_requested_timeout_is_clamped(monkeypatch, asked, given):
    seen = []

    class Recorder:
        async def run(self, code, timeout):
            seen.append(timeout)
            return {}

    monkeypatch.setattr(server, "launcher", Recorder())
    result = asyncio.run(server.run_python("pass", asked))
    assert seen == [given]
    # only a call that asked for more than the limit is told about it
    assert result == ({"timeout_limit_seconds": given} if asked > server.MAX_TIMEOUT else {})


@pytest.mark.parametrize("stdout, stderr", [(b"o" * 500, b"e"), (b"o", b"e" * 500)], ids=["stdout", "stderr"])
def test_output_over_the_limit_is_cut_and_marked(launcher, monkeypatch, stdout, stderr):
    lw, theirs, exits = launcher
    monkeypatch.setattr(server, "MAX_OUTPUT", 100)
    peer = Peer(theirs)

    async def go():
        run = asyncio.ensure_future(lw.run("pass", 5))
        rid = (await peer.receive())["id"]
        os.write(peer.fds[0], stdout)
        os.write(peer.fds[1], stderr)
        peer.close_pipes()
        peer.reply("started", rid)
        peer.reply("exit", rid, status=0)
        assert (await peer.receive())["op"] == "sweep"
        peer.reply("swept", rid, ok=True)
        return await run

    result = drive(lw, go())
    assert result["stdout"] == stdout[:100].decode() and result["stderr"] == stderr[:100].decode()
    assert result["truncated"] is True


# ── timeouts and cleanup ─────────────────────────────────────────────────────

@pytest.mark.parametrize("started", [True, False], ids=["snippet-runs-on", "launcher-never-starts-it"])
def test_a_run_that_does_not_finish_is_reported_and_swept(launcher, monkeypatch, started):
    lw, theirs, exits = launcher
    if not started:
        monkeypatch.setattr(server, "LAUNCHER_REPLY_TIMEOUT", 0.5)
    peer = Peer(theirs)

    async def go():
        run = asyncio.ensure_future(lw.run("pass", 0.3))
        rid = (await peer.receive())["id"]
        if started:
            peer.reply("started", rid)
        assert await peer.receive() == {"op": "sweep", "id": rid}
        peer.close_pipes()                        # the sweep killed the writers
        peer.reply("swept", rid, ok=True)
        return await run

    result = drive(lw, go())
    assert result["timed_out"] is True and result["exit_code"] is None
    assert result["stopped_by"] == "time" and "time limit" in result["reason"]
    assert exits == [] and lw.waiters == {}


def test_a_cancelled_call_is_swept_before_the_next_run_starts(launcher):
    lw, theirs, exits = launcher
    peer = Peer(theirs)

    async def go():
        first = asyncio.ensure_future(lw.run("first", 30))
        rid = (await peer.receive())["id"]
        peer.reply("started", rid)
        await asyncio.sleep(0.05)
        second = asyncio.ensure_future(lw.run("second", 30))      # queued behind the first
        first.cancel()
        assert await peer.receive() == {"op": "sweep", "id": rid}
        await asyncio.sleep(0.2)
        assert nothing_was_sent(theirs)           # the sweep is not confirmed: the lock is held
        peer.close_pipes()
        peer.reply("swept", rid, ok=True)
        with pytest.raises(asyncio.CancelledError):
            await first
        request = await peer.receive()
        assert request["op"] == "run" and request["code"] == "second"
        peer.close_pipes()
        peer.reply("started", request["id"])
        peer.reply("exit", request["id"], status=0)
        assert (await peer.receive())["op"] == "sweep"
        peer.reply("swept", request["id"], ok=True)
        assert (await second)["exit_code"] == 0

    drive(lw, go())
    assert exits == []


def test_output_still_held_open_after_the_sweep_does_not_wedge_the_call(launcher, monkeypatch):
    lw, theirs, exits = launcher
    monkeypatch.setattr(server, "DRAIN_GRACE", 0.3)
    peer = Peer(theirs)

    async def go():
        run = asyncio.ensure_future(lw.run("pass", 5))
        rid = (await peer.receive())["id"]
        peer.reply("started", rid)
        peer.reply("exit", rid, status=0)
        assert (await peer.receive())["op"] == "sweep"
        peer.reply("swept", rid, ok=True)         # but the pipes stay open
        return await asyncio.wait_for(run, 5)

    try:
        result = drive(lw, go())
    finally:
        peer.close_pipes()
    assert result["stderr"] == "<output unavailable>" and result["stdout"] == ""
    assert result["truncated"] is True and exits == []


def test_the_server_exits_when_the_launcher_is_gone(launcher):
    lw, theirs, exits = launcher
    theirs.close()
    with pytest.raises(Exited):
        asyncio.run(asyncio.wait_for(lw._read_loop(), 5))
    assert exits == [1]


def test_output_past_the_limit_keeps_being_read(launcher, monkeypatch):
    """More than a pipe holds: a reader that stopped at the limit would leave the
    writer blocked until the timeout."""
    lw, theirs, exits = launcher
    monkeypatch.setattr(server, "MAX_OUTPUT", 100)
    peer = Peer(theirs)

    async def go():
        loop = asyncio.get_running_loop()
        run = asyncio.ensure_future(lw.run("pass", 5))
        rid = (await peer.receive())["id"]
        fd = peer.fds[0]
        os.set_blocking(fd, False)
        left = 1024 * 1024
        deadline = loop.time() + 5
        while left and loop.time() < deadline:
            try:
                left -= os.write(fd, b"o" * min(left, 65536))
            except BlockingIOError:
                pass
            await asyncio.sleep(0.001)
        peer.close_pipes()
        peer.reply("started", rid)
        peer.reply("exit", rid, status=0)
        assert (await peer.receive())["op"] == "sweep"
        peer.reply("swept", rid, ok=True)
        return await run, left

    result, left = drive(lw, go())
    assert left == 0
    assert result["stdout"] == "o" * 100 and result["truncated"] is True


def test_the_confirmation_of_another_run_does_not_confirm_this_sweep(launcher, monkeypatch):
    lw, theirs, exits = launcher
    monkeypatch.setattr(server, "LAUNCHER_REPLY_TIMEOUT", 0.5)
    peer = Peer(theirs)

    async def go():
        run = asyncio.ensure_future(lw.run("pass", 5))
        rid = (await peer.receive())["id"]
        peer.reply("started", rid)
        peer.reply("exit", rid, status=0)
        assert (await peer.receive())["op"] == "sweep"
        peer.reply("swept", rid + 1, ok=True)
        peer.close_pipes()
        return await run

    with pytest.raises(Exited):
        drive(lw, go())
    assert exits == [1]


# ── which limit ended a run ──────────────────────────────────────────────────

@pytest.mark.parametrize("status, timed_out, cpu, oom, stopped_by, words", [
    (None, True, None, None, "time", "time limit"),
    (-signal.SIGKILL, False, 5.0, 0, "cpu", "CPU time limit"),
    (-signal.SIGKILL, False, 4.8, 0, "cpu", "CPU time limit"),         # the hard limit, counted in ticks
    (-signal.SIGKILL, False, 4.7, 0, None, "not by a limit"),
    (-signal.SIGXCPU, False, 0.2, 0, "cpu", "CPU time limit"),
    (-signal.SIGKILL, False, 0.3, 1, "memory", "memory limit"),
    (-signal.SIGKILL, False, 5.0, 2, "memory", "memory limit"),         # the kernel's count decides
    (-signal.SIGXFSZ, False, 0.1, 0, "file_size", "file size limit"),
    (0, False, 0.1, 0, None, None),
    (1, False, 0.1, 0, None, None),               # an error exit is the snippet's own
    (3, False, 5.0, 0, None, None),               # even when it used all its CPU time
    (1, False, 0.1, 1, None, "memory limit"),     # a child was ended for memory; the exit code stays
    (-signal.SIGKILL, False, 0.3, 0, None, "not by a limit"),     # it killed itself
    (-signal.SIGKILL, False, 0.3, None, None, "could not check"),
    (-signal.SIGSEGV, False, 0.1, 0, None, "SIGSEGV"),
    (-signal.SIGTERM, False, 5.0, 1, None, "SIGTERM"),
    (-200, False, 0.1, 0, None, "signal 200"),
], ids=["timeout", "cpu", "cpu-ticks", "below-cpu", "sigxcpu", "oom", "oom-at-cpu-limit", "fsize", "clean",
        "error", "error-at-cpu-limit", "child-oom", "self-kill", "oom-unknown", "segv", "term", "no-such-signal"])
def test_the_limit_that_ended_a_run_is_named(status, timed_out, cpu, oom, stopped_by, words):
    named, reason = server.stop_reason(status, timed_out, 5, cpu, oom)
    assert named == stopped_by
    if words is None:
        assert reason is None
    else:
        assert words in reason


@pytest.mark.parametrize("report, stopped_by", [
    ({"status": -9, "cpu_seconds": 5.0, "oom_kills": 0}, "cpu"),
    ({"status": -9, "cpu_seconds": 0.5, "oom_kills": 1}, "memory"),
    ({"status": 1, "cpu_seconds": 5.0, "oom_kills": 0}, None),
    ({"status": -9}, None),                       # a launcher that reports nothing more
], ids=["cpu", "memory", "error-exit", "bare"])
def test_the_result_names_the_limit_the_launcher_reported(launcher, report, stopped_by):
    lw, theirs, exits = launcher
    peer = Peer(theirs)

    async def go():
        run = asyncio.ensure_future(lw.run("pass", 5))
        rid = (await peer.receive())["id"]
        peer.close_pipes()
        peer.reply("started", rid)
        peer.reply("exit", rid, **report)
        assert (await peer.receive())["op"] == "sweep"
        peer.reply("swept", rid, ok=True)
        return await run

    result = drive(lw, go())
    assert result["exit_code"] == report["status"] and result["timed_out"] is False
    assert result["stopped_by"] == stopped_by
    assert (result["reason"] is None) == (report["status"] >= 0)
    assert result.get("cpu_seconds") == report.get("cpu_seconds")


def test_the_limits_named_in_messages_are_the_ones_sandbox_py_sets():
    import re
    text = (HERE.parent / "sandbox.py").read_text()
    assert re.search(r"RLIMIT_AS: \((\d+) \* MiB, \1 \* MiB\)", text).group(1) == str(server.MEMORY_LIMIT_MIB)
    assert re.search(r"RLIMIT_FSIZE: \((\d+) \* MiB, \1 \* MiB\)", text).group(1) == str(server.FILE_SIZE_LIMIT_MIB)
    assert f"{server.MEMORY_LIMIT_MIB} MiB of memory" in server.RUN_PYTHON_DESCRIPTION


# The launcher's reaping (on_sigchld, wait4) of a real child that the kernel
# ends, and what server.py makes of its report.
REAL_RUN = """
import json, os, signal, sys, time
sys.path.insert(0, sys.argv[1])
import launcher
launcher.oom_kills = lambda: 0        # this machine's counter is not the run's
launcher.oom_at_start = 0
sent = []
launcher.send = sent.append
signal.signal(signal.SIGCHLD, launcher.on_sigchld)
signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGCHLD])
pid = os.fork()
if pid == 0:
    signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGCHLD])
    os.execv(sys.executable, [sys.executable, "-c", sys.argv[2]])
launcher.runs[pid] = 1
signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGCHLD])
deadline = time.monotonic() + 30
while not sent and time.monotonic() < deadline:
    time.sleep(0.01)
print(json.dumps(sent))
"""

linux_only = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs Linux")


@linux_only
@pytest.mark.parametrize("snippet, status, stopped_by", [
    # the limits as sandbox.py sets them: SIGXCPU at the soft one
    ("import resource\nresource.setrlimit(resource.RLIMIT_CPU, (1, 2))\nwhile True: pass",
     -signal.SIGXCPU, "cpu"),
    # a snippet that ignores SIGXCPU meets the hard limit
    ("import resource, signal\nsignal.signal(signal.SIGXCPU, signal.SIG_IGN)\n"
     "resource.setrlimit(resource.RLIMIT_CPU, (1, 2))\nwhile True: pass",
     -signal.SIGKILL, "cpu"),
    ("import resource, signal\nsignal.signal(signal.SIGXFSZ, signal.SIG_DFL)\n"
     "resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024))\nwith open(PATH, 'wb') as f: f.write(b'x' * 4096)",
     -signal.SIGXFSZ, "file_size"),
    # Python ignores SIGXFSZ: the write fails, the snippet exits 1 with a traceback
    ("import resource\nresource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024))\n"
     "with open(PATH, 'wb') as f: f.write(b'x' * 4096)", 1, None),
    ("import os, time\nt = time.process_time()\nwhile time.process_time() - t < 0.3: pass\n"
     "os.kill(os.getpid(), 9)", -signal.SIGKILL, None),
    ("import time\ntime.sleep(0.3)\nraise SystemExit(3)", 3, None),
], ids=["cpu", "cpu-hard", "file-size", "file-size-in-python", "self-kill", "exit-3"])
def test_a_run_ended_by_the_kernel_is_put_down_to_its_limit(tmp_path, snippet, status, stopped_by):
    snippet = snippet.replace("PATH", repr(str(tmp_path / "big")))
    done = subprocess.run([sys.executable, "-c", REAL_RUN, str(HERE.parent), snippet],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    [report] = json.loads(done.stdout)
    assert report["op"] == "exit" and report["status"] == status and report["oom_kills"] == 0
    if stopped_by == "cpu":
        assert report["cpu_seconds"] >= server.CPU_KILL_SHARE
    named, reason = server.stop_reason(report["status"], False, 1, report["cpu_seconds"], report["oom_kills"])
    assert named == stopped_by, (report, reason)


# ── the queue: callers that have gone ────────────────────────────────────────

async def _finish(peer, rid, status=0):
    """The running run ``rid`` exits with ``status`` and is swept."""
    peer.close_pipes()
    peer.reply("exit", rid, status=status, cpu_seconds=0.1, oom_kills=0)
    assert await peer.receive() == {"op": "sweep", "id": rid}
    peer.reply("swept", rid, ok=True)


@pytest.mark.parametrize("how", ["disconnected", "cancelled"])
def test_a_queued_run_whose_caller_has_gone_never_starts(launcher, how):
    lw, theirs, exits = launcher
    peer = Peer(theirs)

    async def go():
        loop = asyncio.get_running_loop()
        first = asyncio.ensure_future(lw.run("first", 30))
        rid = (await peer.receive())["id"]
        peer.reply("started", rid)
        gone = asyncio.Event()
        told = []

        async def on_queued(ahead):
            told.append(ahead)

        second = asyncio.ensure_future(lw.run("second", 30, gone=gone, on_queued=on_queued))
        third = asyncio.ensure_future(lw.run("third", 30, gone=asyncio.Event(), on_queued=on_queued))
        await asyncio.sleep(0.05)
        assert told == [1, 2] and len(lw.queue) == 2
        if how == "disconnected":
            gone.set()
            assert await asyncio.wait_for(second, 1) is None
        else:
            second.cancel()
            with pytest.raises(asyncio.CancelledError):
                await second
        assert [job.code for job in lw.queue] == ["third"]
        await asyncio.sleep(1)                    # so that the third has waited
        await _finish(peer, rid)
        assert (await first)["exit_code"] == 0
        request = await peer.receive()            # the second never reaches the launcher
        assert request["op"] == "run" and request["code"] == "third"
        peer.reply("started", request["id"])
        await _finish(peer, request["id"], status=4)
        result = await third
        assert result["exit_code"] == 4 and result["queued_seconds"] >= 1
        return loop

    drive(lw, go())
    assert exits == []


def test_the_queue_is_served_oldest_first(launcher):
    lw, theirs, exits = launcher
    peer = Peer(theirs)

    async def go():
        first = asyncio.ensure_future(lw.run("first", 30))
        rid = (await peer.receive())["id"]
        peer.reply("started", rid)
        waiting = []
        for n in range(4):
            waiting.append(asyncio.ensure_future(lw.run(f"queued {n}", 30)))
            await asyncio.sleep(0.01)
        await _finish(peer, rid)
        await first
        order = []
        for _ in waiting:
            request = await peer.receive()
            order.append(request["code"])
            peer.reply("started", request["id"])
            await _finish(peer, request["id"])
        await asyncio.gather(*waiting)
        return order

    assert drive(lw, go()) == [f"queued {n}" for n in range(4)]
    assert exits == []


@pytest.mark.parametrize("how", ["disconnected", "cancelled", "cancel-scope"])
def test_a_running_run_whose_caller_has_gone_is_stopped_and_swept_at_once(launcher, how):
    """"cancel-scope" is how the MCP SDK cancels a call (notifications/cancelled,
    or the end of the session): anyio cancels again at every await until the
    scope is left, which must not cut the sweep short."""
    import anyio

    lw, theirs, exits = launcher
    peer = Peer(theirs)

    async def go():
        loop = asyncio.get_running_loop()
        gone = asyncio.Event()
        scope = anyio.CancelScope()

        async def call():
            with scope:
                return await lw.run("long", 30, gone=gone)

        run = asyncio.ensure_future(call())
        rid = (await peer.receive())["id"]
        peer.reply("started", rid)
        await asyncio.sleep(0.05)
        t = loop.time()
        if how == "disconnected":
            gone.set()
        elif how == "cancelled":
            run.cancel()
        else:
            scope.cancel()
        assert await peer.receive() == {"op": "sweep", "id": rid}
        assert loop.time() - t < 1
        await asyncio.sleep(0.3)                  # the sweep takes a while; nothing else starts
        assert nothing_was_sent(theirs)
        peer.close_pipes()
        peer.reply("swept", rid, ok=True)
        if how == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await run
        else:
            assert await run is None
        nxt = asyncio.ensure_future(lw.run("next", 30))
        request = await peer.receive()
        assert request["code"] == "next"
        peer.reply("started", request["id"])
        await _finish(peer, request["id"])
        assert (await nxt)["exit_code"] == 0

    drive(lw, go())
    assert exits == []


def test_a_result_nobody_takes_does_not_stop_the_queue(launcher):
    lw, theirs, exits = launcher
    peer = Peer(theirs)

    async def go():
        first = asyncio.ensure_future(lw.run("first", 30))
        rid = (await peer.receive())["id"]
        peer.reply("started", rid)
        lw.current.result.cancel()                # as if its caller had taken it away
        with pytest.raises(asyncio.CancelledError):
            await first
        await _finish(peer, rid)
        nxt = asyncio.ensure_future(lw.run("next", 30))
        request = await peer.receive()
        peer.reply("started", request["id"])
        await _finish(peer, request["id"])
        assert (await nxt)["exit_code"] == 0

    drive(lw, go())
    assert exits == []


@pytest.mark.parametrize("ctx", [
    SimpleNamespace(),                                            # no request context at all
    SimpleNamespace(request_context=SimpleNamespace(request=None)),
    SimpleNamespace(request_context=SimpleNamespace(request=object())),
], ids=["no-context", "no-request", "not-http"])
def test_a_call_that_is_not_over_http_is_never_taken_for_gone(ctx):
    gone = asyncio.Event()
    asyncio.run(asyncio.wait_for(server._watch_caller(ctx, gone), 5))
    assert not gone.is_set()


@pytest.mark.parametrize("failure", [RuntimeError("stream closed"), asyncio.TimeoutError()])
def test_a_progress_notification_that_cannot_be_sent_does_not_fail_the_call(failure):
    async def report_progress(*args, **kwargs):
        raise failure

    asyncio.run(server._tell_queued(SimpleNamespace(report_progress=report_progress), 2))


# ── the queue, through server.py and a real MCP client ──────────────────────

TOKEN = "t" * 40
CLIENT = """
import asyncio, sys
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main(url, token, code):
    async with streamablehttp_client(url, headers={"Authorization": "Bearer " + token}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print("ready", flush=True)
            await asyncio.get_running_loop().run_in_executor(None, sys.stdin.readline)
            res = await s.call_tool("run_python", {"code": code, "timeout_seconds": 30})
            print(res.content[0].text, flush=True)

asyncio.run(main(*sys.argv[1:]))
"""


class FakeLauncher:
    """The launcher's end of server.py's socket, in a thread. A run of the code
    ``"sleep N"`` exits after N seconds unless it is swept before."""

    def __init__(self, sock):
        self.sock = sock
        self.events = []                          # (what, code or id, monotonic time)
        self.lock = threading.Lock()
        self.timers = {}
        self.fds = {}                             # run id -> the output pipes still open
        threading.Thread(target=self._serve, daemon=True).start()

    def _send(self, msg):
        with self.lock:
            self.sock.send(json.dumps(msg).encode())

    def _close(self, rid):
        with self.lock:
            fds = self.fds.pop(rid, [])
        for fd in fds:
            os.close(fd)

    def _end(self, rid):
        self._close(rid)
        self._send({"op": "exit", "id": rid, "status": 0, "cpu_seconds": 0.0, "oom_kills": 0})

    def _serve(self):
        while True:
            try:
                data, fds, _, _ = socket.recv_fds(self.sock, 1 << 20, 2)
            except OSError:
                return
            if not data:
                return
            msg = json.loads(data)
            rid = msg["id"]
            if msg["op"] == "run":
                self.events.append(("run", msg["code"], time.monotonic()))
                with self.lock:
                    self.fds[rid] = fds
                self._send({"op": "started", "id": rid})
                self.timers[rid] = threading.Timer(float(msg["code"].split()[1]), self._end, (rid,))
                self.timers[rid].start()
            elif msg["op"] == "sweep":
                self.events.append(("sweep", rid, time.monotonic()))
                timer = self.timers.pop(rid, None)
                if timer:
                    timer.cancel()
                    timer.join()
                self._close(rid)                  # the sweep kills the writers
                self._send({"op": "swept", "id": rid, "ok": True})

    def runs(self):
        return [e[1] for e in self.events if e[0] == "run"]


@pytest.fixture(scope="module")
def served():
    """server.py, started for real (as in test_auth.py), with a FakeLauncher."""
    if os.getuid() == 0:
        pytest.skip("server.py refuses to run as root")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    env = {k: v for k, v in os.environ.items() if not k.startswith("MCP_")}
    env.update(MCP_HOST="127.0.0.1", MCP_PORT=str(port), LAUNCHER_FD=str(theirs.fileno()),
               MCP_AUTH_TOKEN=TOKEN, PYTHONPATH=str(HERE.parents[1] / "common"))
    proc = subprocess.Popen([sys.executable, str(HERE.parent / "server.py")], env=env,
                            pass_fds=[theirs.fileno()], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    theirs.close()
    fake = FakeLauncher(ours)
    try:
        deadline = time.time() + 30
        while True:
            assert proc.poll() is None and time.time() < deadline, "server.py did not start"
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp", fake, proc
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        ours.close()
        proc.stdout.close()


def _client(url, code):
    """A client in a process of its own, connected; ``_go`` makes the call."""
    proc = subprocess.Popen([sys.executable, "-c", CLIENT, url, TOKEN, code], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    assert proc.stdout.readline().strip() == "ready"
    return proc


def _go(proc):
    proc.stdin.write("go\n")
    proc.stdin.flush()


def _end(*procs):
    for proc in procs:
        proc.kill()
        proc.wait()
        proc.stdin.close()
        proc.stdout.close()


def _wait_for(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def _call(url, code, on_progress=None):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool("run_python", {"code": code, "timeout_seconds": 30},
                                        progress_callback=on_progress)
                return json.loads(res.content[0].text)

    return asyncio.run(asyncio.wait_for(go(), 60))


def test_runs_of_clients_that_have_left_are_dropped_and_do_not_hold_up_the_next(served):
    """W8 of the failure run: after abandoned runs, the next call waited for all of them."""
    url, fake, _ = served
    first = _client(url, "sleep 4")
    leavers = [_client(url, f"sleep 20 # {n}") for n in range(3)]
    _go(first)
    _wait_for(lambda: "sleep 4" in fake.runs())
    t0 = time.monotonic()
    for proc in leavers:
        _go(proc)
    time.sleep(1)                                 # their calls are queued behind the first
    for proc in leavers:
        proc.kill()
    result = _call(url, "sleep 0")
    elapsed = time.monotonic() - t0
    _end(first, *leavers)
    assert result["exit_code"] == 0 and result["queued_seconds"] >= 1, result
    assert elapsed < 4 + 3, elapsed              # the first's 4 s, not 4 + 3 x 20
    assert not any(code.startswith("sleep 20") for code in fake.runs()), fake.runs()


def test_a_run_whose_client_has_left_is_stopped(served):
    url, fake, _ = served
    proc = _client(url, "sleep 25 # left")
    _go(proc)
    _wait_for(lambda: "sleep 25 # left" in fake.runs())
    time.sleep(0.5)
    swept = len([e for e in fake.events if e[0] == "sweep"])
    t = time.monotonic()
    _end(proc)
    _wait_for(lambda: len([e for e in fake.events if e[0] == "sweep"]) > swept, 3)
    assert time.monotonic() - t < 3
    assert _call(url, "sleep 0")["exit_code"] == 0      # and the next run goes ahead


def test_a_waiting_caller_is_told_it_is_queued(served):
    url, fake, _ = served
    first = _client(url, "sleep 5 # first")
    _go(first)
    _wait_for(lambda: "sleep 5 # first" in fake.runs())
    told = []

    async def on_progress(progress, total, message):
        told.append(message)

    result = _call(url, "sleep 0", on_progress)
    _end(first)
    assert result["exit_code"] == 0
    assert told and "Queued: 1 run(s) ahead" in told[0], told


# ── the server refuses to start ──────────────────────────────────────────────

@pytest.mark.parametrize("uid, prctl, refusal", [(0, 0, "not as root"), (10001, -1, "PR_SET_DUMPABLE")],
                         ids=["as-root", "stays-dumpable"])
def test_the_server_does_not_serve_without_its_own_protections(monkeypatch, uid, prctl, refusal):
    served = []
    monkeypatch.setattr(server.os, "getuid", lambda: uid)
    monkeypatch.setattr(server.ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace(prctl=lambda *a: prctl))
    monkeypatch.setattr(server.uvicorn, "run", lambda *args, **kwargs: served.append(args))
    monkeypatch.setenv("MCP_AUTH_TOKEN", "x" * 32)
    with pytest.raises(SystemExit, match=refusal):
        server.main()
    assert served == []
    assert os.environ["MCP_AUTH_TOKEN"] == "x" * 32      # stopped before the token was even read
