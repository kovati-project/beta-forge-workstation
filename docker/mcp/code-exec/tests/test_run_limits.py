"""
Limits, timeouts and cleanup of server.py's side of a run: ``run_python`` and
``Launcher.run``, in-process against a fake launcher on a socketpair (as in
test_sweep.py). No container needed. Linux only (SOCK_SEQPACKET, fd passing).
"""

import asyncio
import json
import os
import socket
import sys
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
            if lw.reader:
                lw.reader.cancel()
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
