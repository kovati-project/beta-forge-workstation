"""
Error and cleanup paths of launcher.py, the privileged PID 1 of mcp-code-exec.
No container needed; what the running sandbox does is in test_attacks.py.

The launcher changes uid, forks and calls kill(-1). None of that may happen for
real here: where a test reaches such code, ``launcher.os`` is replaced by
``FakeOS``, which only records, and has nothing else the module could call. The
wipe tests use the real ``os`` on a temporary directory.
"""

import os
import signal
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs POSIX")

import launcher  # noqa: E402

HELPER = 4242


class Exited(Exception):
    """Stands in for os._exit."""


class FakeOS:
    O_WRONLY, O_CREAT, O_EXCL, O_RDONLY, WNOHANG = 1, 64, 128, 0, 1
    path = os.path
    waitstatus_to_exitcode = staticmethod(os.waitstatus_to_exitcode)

    def __init__(self, *, fork=HELPER, uid_changes=True, setuid_error=None):
        self.calls = []
        self.exits = []
        self.uid = 0
        self.fork_result = fork
        self.uid_changes = uid_changes
        self.setuid_error = setuid_error
        self.to_reap = []

    def __getattr__(self, name):
        if name in ("setgroups", "setgid", "setsid", "dup2", "closerange", "chdir", "write", "close",
                    "execve", "kill"):
            return lambda *args: self.calls.append((name, *args))
        raise AttributeError(name)

    def fork(self):
        self.calls.append(("fork",))
        return self.fork_result

    def setuid(self, uid):
        self.calls.append(("setuid", uid))
        if self.setuid_error:
            raise self.setuid_error
        if self.uid_changes:
            self.uid = uid

    def getuid(self):
        return self.uid

    geteuid = getuid

    def open(self, *args):
        self.calls.append(("open", args[0]))
        return 9

    def waitpid(self, pid, flags):
        return self.to_reap.pop(0) if self.to_reap else (0, 0)

    def _exit(self, code):
        self.exits.append(code)
        raise Exited(code)

    def names(self):
        return [c[0] for c in self.calls]


class Clock:
    """``launcher.time`` without the waiting; each sleep delivers a SIGCHLD."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(seconds, 1.0)
        launcher.on_sigchld(signal.SIGCHLD, None)


def use(monkeypatch, fake):
    monkeypatch.setattr(launcher, "os", fake)
    monkeypatch.setattr(launcher, "runs", {})
    monkeypatch.setattr(launcher, "reaped", {})
    return fake


# ── privilege drop ───────────────────────────────────────────────────────────

def test_become_exits_if_the_uid_did_not_change(monkeypatch):
    fake = use(monkeypatch, FakeOS(uid_changes=False))
    with pytest.raises(Exited):
        launcher.become(launcher.SANDBOX_UID)
    assert fake.exits == [70]


def test_the_snippet_child_drops_privileges_before_it_writes_or_runs_anything(monkeypatch):
    fake = use(monkeypatch, FakeOS(fork=0))
    with pytest.raises(Exited):                      # the fake execve returns
        launcher.start_run({"id": 1, "code": "print(1)"}, [7, 8])
    names = fake.names()
    assert names.index("setgroups") < names.index("setgid") < names.index("setuid")
    assert names.index("setuid") < names.index("open") < names.index("execve")
    assert ("setuid", launcher.SANDBOX_UID) in fake.calls


def test_a_snippet_is_not_run_when_privileges_cannot_be_dropped(monkeypatch):
    fake = use(monkeypatch, FakeOS(fork=0, setuid_error=PermissionError("setuid")))
    with pytest.raises(Exited):
        launcher.start_run({"id": 1, "code": "print(1)"}, [7, 8])
    assert fake.exits == [71]                        # the child ends; it never becomes a second launcher
    assert "execve" not in fake.names() and "open" not in fake.names()


# ── the sweep's verdict ──────────────────────────────────────────────────────

@pytest.mark.parametrize("helper_status, survivors, ok, helpers", [
    (0, [], True, 1),
    (0, [123], False, 5),          # a sandbox process survives every round
    (72, [], False, 5),            # the helper failed: nothing says the scratch areas are empty
    (74, [], False, 5),            # the helper found files it could not remove
    (None, [], False, 5),          # the helper never finishes: bounded, and not a success
])
def test_the_sweep_is_confirmed_only_when_nothing_is_left(monkeypatch, helper_status, survivors, ok, helpers):
    fake = use(monkeypatch, FakeOS())
    launcher.reaped[HELPER] = 0                        # stale: not this helper's
    monkeypatch.setattr(launcher, "time", Clock())
    monkeypatch.setattr(launcher, "sandbox_pids", lambda: survivors)
    sent = []
    monkeypatch.setattr(launcher, "send", sent.append)
    if helper_status is not None:
        real_fork = fake.fork

        def fork():
            fake.to_reap.append((HELPER, helper_status << 8))     # as waitpid encodes it
            return real_fork()

        fake.fork = fork
    launcher.sweep({"id": 3})
    assert sent == [{"op": "swept", "id": 3, "ok": ok}]
    assert fake.names().count("fork") == helpers


@pytest.mark.parametrize("left, wipe_error, status", [
    (False, None, 0),
    (True, None, 74),
    (False, RecursionError(), 72),
])
def test_the_sweep_helper_reports_what_it_could_not_remove(monkeypatch, left, wipe_error, status):
    fake = use(monkeypatch, FakeOS(fork=0))

    def wipe(path):
        if wipe_error:
            raise wipe_error

    monkeypatch.setattr(launcher, "wipe", wipe)
    monkeypatch.setattr(launcher, "left_over", lambda path: left and path == "/dev/shm")
    with pytest.raises(Exited):
        launcher.sweep({"id": 3})
    assert fake.exits[0] == status                   # later ones only come from the fake _exit raising
    assert fake.names().index("setuid") < fake.names().index("kill")


# ── the wipe ─────────────────────────────────────────────────────────────────

def test_wipe_does_not_follow_symlinks(tmp_path):
    outside = tmp_path / "outside"          # writable: following the link would empty it
    closed = tmp_path / "closed"            # following the link would change its permissions
    scratch = tmp_path / "scratch"
    for directory in (outside, closed, scratch):
        directory.mkdir()
    (outside / "keep").write_text("keep")
    closed.chmod(0o500)
    (scratch / "to-dir").symlink_to(outside)
    (scratch / "to-closed-dir").symlink_to(closed)
    (scratch / "to-file").symlink_to(outside / "keep")
    try:
        launcher.wipe(str(scratch))
        assert list(scratch.iterdir()) == []
        assert (outside / "keep").read_text() == "keep"
        assert closed.stat().st_mode & 0o777 == 0o500
    finally:
        closed.chmod(0o700)


@pytest.mark.skipif(hasattr(os, "getuid") and os.getuid() == 0, reason="permissions do not stop root")
@pytest.mark.parametrize("target, mode", [("a", 0o000), ("a", 0o500), ("a/b", 0o000),
                                          (".", 0o500), (".", 0o000)])
def test_wipe_empties_directories_whatever_their_permissions(tmp_path, target, mode):
    scratch = tmp_path / "scratch"
    (scratch / "a" / "b").mkdir(parents=True)
    (scratch / "a" / "b" / "file").write_text("x")
    (scratch / "main.py").write_text("x")
    assert launcher.left_over(str(scratch))
    (scratch / target).chmod(mode)
    try:
        launcher.wipe(str(scratch))
        assert os.listdir(scratch) == []
        assert not launcher.left_over(str(scratch))
    finally:
        # so that a failure here does not also break pytest's removal of tmp_path
        for path in (scratch, scratch / "a", scratch / "a" / "b"):
            if path.exists():
                path.chmod(0o700)


@pytest.mark.skipif(hasattr(os, "getuid") and os.getuid() == 0, reason="permissions do not stop root")
def test_what_cannot_be_checked_counts_as_left_over(tmp_path):
    assert not launcher.left_over(str(tmp_path / "missing"))       # no such mount: nothing there
    closed = tmp_path / "closed"
    closed.mkdir(mode=0o000)
    try:
        assert launcher.left_over(str(closed))
    finally:
        closed.chmod(0o700)


# owner, group and others: no permission at all
NO_ACCESS_ACL = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", tag, 0, 0xFFFFFFFF) for tag in (0x01, 0x04, 0x20))


@pytest.mark.skipif(not hasattr(os, "setxattr"), reason="needs Linux")
@pytest.mark.parametrize("name, value", [("system.posix_acl_default", NO_ACCESS_ACL), ("user.note", b"from run 1")])
def test_wipe_resets_what_a_run_set_on_the_directory_itself(tmp_path, name, value):
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    try:
        os.setxattr(scratch, name, value)
    except OSError as e:
        pytest.skip(f"this file system does not take {name}: {e}")
    scratch.chmod(0o1755)
    assert launcher.left_over(str(scratch))          # it is empty, but not as it was
    launcher.wipe(str(scratch))
    assert os.listxattr(scratch) == [] and scratch.stat().st_mode & 0o7777 == 0o700
    assert not launcher.left_over(str(scratch))
    os.close(os.open(scratch / "main.py", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    assert (scratch / "main.py").stat().st_mode & 0o777 == 0o600


def test_a_directory_of_another_uid_is_not_reset(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    uid = os.getuid()
    monkeypatch.setattr(launcher.os, "getuid", lambda: uid + 1)
    launcher.reset(str(shared))
    assert shared.stat().st_mode & 0o777 == 0o755


def test_wipe_is_not_stopped_by_depth(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    deep = str(scratch)
    for _ in range(sys.getrecursionlimit() + 100):
        deep += "/d"
        os.mkdir(deep)
    launcher.wipe(str(scratch))
    assert os.listdir(scratch) == []
