"""
The post-run sweep must be confirmed before the next run can start (#273).

``Launcher.run`` asks the launcher to kill every sandbox-uid process and wipe the
scratch areas after each run. If that reply never came, the ``TimeoutError``
from ``wait_for`` left the ``finally`` block, skipped the "sweep failed → exit"
guard, and released the run lock: the next snippet could start in a sandbox
that was never swept.

These tests drive ``Launcher.run`` in-process against a fake launcher on a
socketpair (no container, no uid switching). ``os._exit`` is replaced so the
test can see that the server would exit. Linux only (SOCK_SEQPACKET, fd passing).
"""

import asyncio
import json
import os
import socket
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "common"))
sys.path.insert(0, str(HERE.parent))

pytestmark = pytest.mark.skipif(not hasattr(socket, "recv_fds"), reason="needs Linux fd passing")

server = pytest.importorskip("server")


class Exited(Exception):
    """Stands in for os._exit in these tests."""


def fake_launcher(sock: socket.socket, sweep_reply):
    """Answer one run: started, then exit 0 (closing the output pipes), then
    the sweep as ``sweep_reply`` (None: never answer)."""
    def serve():
        msg, fds, _, _ = socket.recv_fds(sock, 1 << 20, 2)
        req = json.loads(msg)
        for fd in fds:
            os.close(fd)        # the "snippet" wrote nothing and exited
        rid = req["id"]
        sock.send(json.dumps({"op": "started", "id": rid}).encode())
        sock.send(json.dumps({"op": "exit", "id": rid, "status": 0}).encode())
        sweep = json.loads(sock.recv(65536))
        assert sweep == {"op": "sweep", "id": rid}
        if sweep_reply is not None:
            sock.send(json.dumps({"op": "swept", "id": rid, **sweep_reply}).encode())
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return t


@pytest.fixture
def launcher(monkeypatch):
    exits = []

    def fake_exit(code):
        exits.append(code)
        raise Exited(code)

    monkeypatch.setattr(server.os, "_exit", fake_exit)
    monkeypatch.setattr(server, "LAUNCHER_REPLY_TIMEOUT", 0.5)
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    lw = server.Launcher(ours.detach())
    yield lw, theirs, exits
    theirs.close()


def run(lw, timeout=5):
    async def go():
        try:
            return await lw.run("print(1)", timeout)
        finally:
            if lw.reader:
                lw.reader.cancel()
    return asyncio.run(go())


def test_confirmed_sweep_returns_the_result(launcher):
    lw, theirs, exits = launcher
    fake_launcher(theirs, {"ok": True})
    result = run(lw)
    assert result["exit_code"] == 0
    assert result["timed_out"] is False
    assert exits == []


def test_unanswered_sweep_exits_before_releasing_the_lock(launcher):
    lw, theirs, exits = launcher
    fake_launcher(theirs, None)
    with pytest.raises(Exited):
        run(lw)
    assert exits == [1]


def test_failed_sweep_still_exits(launcher, monkeypatch):
    # The existing guard: a sweep that reports a survivor schedules an exit.
    lw, theirs, exits = launcher
    later = []
    real_loop_call_later = asyncio.BaseEventLoop.call_later

    def call_later(self, delay, fn, *args):
        if fn is server.os._exit:
            later.append(args)
            return None
        return real_loop_call_later(self, delay, fn, *args)

    monkeypatch.setattr(asyncio.BaseEventLoop, "call_later", call_later)
    fake_launcher(theirs, {"ok": False})
    run(lw)
    assert later == [(1,)]
