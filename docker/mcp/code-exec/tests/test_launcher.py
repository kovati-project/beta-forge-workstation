"""
Error and cleanup paths of launcher.py, the privileged PID 1 of mcp-code-exec.
No container needed; what the running sandbox does is in test_attacks.py.

The launcher changes uid, forks and calls kill(-1). None of that may happen for
real here: where a test reaches such code, ``launcher.os`` is replaced by
``FakeOS``, which only records, and has nothing else the module could call. The
wipe tests use the real ``os`` on a temporary directory.

What ``FakeOS`` shows is the order of the calls and what happens when one of
them fails, not what the kernel does with them: that a setuid drops every
capability, or that the sweep really ends every process, is test_attacks.py's.

The tests under "a run, started for real" call ``start_run`` in an interpreter of
their own, with a real fork and execve into a probe script in place of
sandbox.py. They never reach the sweep.
"""

import errno
import json
import os
import signal
import struct
import subprocess
import sys
import types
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

    def __init__(self, *, fork=HELPER, uid_changes=True, setuid_error=None, errors=None):
        self.calls = []
        self.exits = []
        self.uid = 0
        self.fork_result = fork
        self.uid_changes = uid_changes
        self.setuid_error = setuid_error
        self.errors = errors or {}                 # call name -> exception it raises
        self.to_reap = []
        self.environ = {}

    def __getattr__(self, name):
        if name in ("setgroups", "setgid", "setsid", "dup2", "closerange", "chdir", "close",
                    "execve", "kill", "set_inheritable"):
            def call(*args):
                self.calls.append((name, *args))
                if name in self.errors:
                    raise self.errors[name]
            return call
        raise AttributeError(name)

    def write(self, fd, data):
        self.calls.append(("write", fd, data))
        return len(data)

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

    def wait4(self, pid, flags):
        """``to_reap`` holds (pid, status) or (pid, status, CPU seconds)."""
        pid, status, cpu = (*self.to_reap.pop(0), 0.0)[:3] if self.to_reap else (0, 0, 0.0)
        return pid, status, types.SimpleNamespace(ru_utime=cpu / 2, ru_stime=cpu / 2)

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


@pytest.fixture(autouse=True)
def never_signal_a_group(monkeypatch):
    """Safety net: should a change to the launcher get past the fakes, no test
    here may signal more than one process."""
    real = os.kill

    def kill(pid, sig):
        if pid <= 0:
            raise AssertionError(f"real kill({pid}) from a unit test")
        real(pid, sig)

    monkeypatch.setattr(os, "kill", kill)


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


# ── a privilege drop that cannot be made ─────────────────────────────────────

class EffectiveUidStuck(FakeOS):
    """The real uid changes and the effective one stays 0."""

    def geteuid(self):
        return 0


def _failing_drop(how, **more):
    """A FakeOS on which one step of ``become`` does not work."""
    error = PermissionError(errno.EPERM, "not permitted")
    if how == "setuid":
        return FakeOS(setuid_error=error, **more)
    if how == "uid-unchanged":
        return FakeOS(uid_changes=False, **more)
    if how == "euid-unchanged":
        return EffectiveUidStuck(**more)
    return FakeOS(errors={how: error}, **more)


DROP_FAILURES = ["setgroups", "setgid", "setuid", "uid-unchanged", "euid-unchanged"]


def fake_server_start(monkeypatch, fake):
    """Set up ``launcher.main`` on ``fake``: no signal handler is installed in
    the test process. Returns the handlers it would have installed and the two
    ends of its real socketpair."""
    use(monkeypatch, fake)
    handlers, pair = {}, []
    monkeypatch.setattr(launcher, "signal", types.SimpleNamespace(
        SIGCHLD=signal.SIGCHLD, SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT, signal=handlers.__setitem__))
    monkeypatch.setattr(launcher, "server_pid", None)
    monkeypatch.setattr(launcher, "sock", None)
    real = launcher.socket.socketpair

    def socketpair(*args):
        pair.extend(real(*args))
        return tuple(pair)

    monkeypatch.setattr(launcher.socket, "socketpair", socketpair)
    return handlers, pair


@pytest.mark.parametrize("how", DROP_FAILURES)
def test_no_snippet_is_run_after_any_failed_step_of_the_drop(monkeypatch, how):
    fake = use(monkeypatch, _failing_drop(how, fork=0))
    with pytest.raises(Exited):
        launcher.start_run({"id": 1, "code": "print(1)"}, [7, 8])
    assert fake.exits[-1] == 71
    assert not {"execve", "open", "write"} & set(fake.names())


@pytest.mark.parametrize("how", DROP_FAILURES)
def test_the_sweep_helper_kills_and_wipes_nothing_unless_it_dropped_privileges(monkeypatch, how):
    """kill(-1) as uid 0 would take the launcher's whole container with it."""
    fake = use(monkeypatch, _failing_drop(how, fork=0))
    wiped = []
    monkeypatch.setattr(launcher, "wipe", wiped.append)
    monkeypatch.setattr(launcher, "left_over", lambda path: False)
    with pytest.raises(Exited):
        launcher.sweep({"id": 3})
    assert "kill" not in fake.names() and wiped == []
    assert fake.exits and 0 not in fake.exits        # never reads as a confirmed sweep


@pytest.mark.parametrize("how", DROP_FAILURES)
def test_the_server_is_not_started_unless_it_dropped_privileges(monkeypatch, how):
    fake = _failing_drop(how, fork=0)
    fake_server_start(monkeypatch, fake)
    with pytest.raises(Exited):
        launcher.main()
    assert fake.exits[-1] == 73
    assert "execve" not in fake.names()


# ── starting the launcher and the server ─────────────────────────────────────

def test_the_server_starts_under_its_own_uid_without_the_launchers_socket_end(monkeypatch):
    """The environment is handed on as it is: the server needs its token from
    it. Whether uid 10001 ends up without capabilities is test_attacks.py's."""
    fake = FakeOS(fork=0)
    fake.environ = {"MCP_AUTH_TOKEN": "x" * 32}
    _, pair = fake_server_start(monkeypatch, fake)
    at_exec = []

    def execve(path, argv, env):
        at_exec.append((path, argv, env, pair[0].fileno(), pair[1].fileno()))

    fake.execve = execve
    with pytest.raises(Exited):                      # the fake execve returns
        launcher.main()
    [(path, argv, env, launchers_end, servers_end)] = at_exec
    assert launchers_end == -1                       # closed: the server cannot use it
    assert (path, argv) == (launcher.SERVER[0], launcher.SERVER)
    assert env == {"MCP_AUTH_TOKEN": "x" * 32, "LAUNCHER_FD": str(servers_end)}
    assert ("set_inheritable", servers_end, True) in fake.calls
    assert ("setuid", launcher.SERVER_UID) in fake.calls
    assert fake.names().index("setuid") < fake.names().index("chdir")
    pair[1].close()


def test_the_launcher_refuses_to_start_unless_it_is_root(monkeypatch):
    fake = FakeOS()
    fake.uid = 1000
    handlers, pair = fake_server_start(monkeypatch, fake)
    with pytest.raises(SystemExit, match="uid 0"):
        launcher.main()
    assert pair == [] and handlers == {} and fake.calls == []


def test_the_launcher_dispatches_requests_and_keeps_no_descriptor_it_was_sent(monkeypatch):
    fake = FakeOS()                                  # fork returns: the launcher's own side
    handlers, pair = fake_server_start(monkeypatch, fake)
    requests = [InterruptedError(),
                (b'{"op": "run", "id": 1}', [10, 11]),
                (b'{"op": "sweep", "id": 1}', [12]),
                (b'{"op": "shell", "id": 2}', [13, 14]),
                (b"", [])]                           # the server is gone

    def recv_fds(sock, size, maxfds):
        got = requests.pop(0)
        if isinstance(got, BaseException):
            raise got
        return got[0], got[1], 0, None

    monkeypatch.setattr(launcher.socket, "recv_fds", recv_fds)
    done = []
    monkeypatch.setattr(launcher, "start_run", lambda msg, fds: done.append(("run", msg["id"], fds)))
    monkeypatch.setattr(launcher, "sweep", lambda msg: done.append(("sweep", msg["id"])))
    with pytest.raises(Exited):
        launcher.main()
    assert done == [("run", 1, [10, 11]), ("sweep", 1)]
    assert [c for c in fake.calls if c[0] == "close"] == [("close", 12), ("close", 13), ("close", 14)]
    assert ("kill", HELPER, signal.SIGTERM) in fake.calls and fake.exits == [0]
    assert handlers == {signal.SIGCHLD: launcher.on_sigchld, signal.SIGTERM: launcher.on_term,
                        signal.SIGINT: launcher.on_term}
    assert pair[1].fileno() == -1                    # the server's end is not kept either
    pair[0].close()


@pytest.mark.skipif(os.getuid() == 0, reason="needs an ordinary user")
def test_launcher_py_run_by_an_ordinary_user_stops_at_once():
    done = subprocess.run([sys.executable, "-I", launcher.__file__], capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "must start as uid 0" in done.stderr


# ── reaping and shutdown ─────────────────────────────────────────────────────

@pytest.mark.parametrize("status, code", [
    (0, 1),                          # a clean exit of the server still restarts the container
    (5 << 8, 5),
    (signal.SIGKILL, -signal.SIGKILL),
], ids=["clean", "error", "killed"])
def test_the_launcher_ends_when_the_server_does(monkeypatch, status, code):
    fake = use(monkeypatch, FakeOS())
    monkeypatch.setattr(launcher, "server_pid", 77)
    fake.to_reap = [(77, status)]
    with pytest.raises(Exited):
        launcher.on_sigchld(signal.SIGCHLD, None)
    assert fake.exits == [code]


def test_every_dead_child_is_reaped_and_only_runs_are_reported(monkeypatch):
    fake = use(monkeypatch, FakeOS())
    monkeypatch.setattr(launcher, "server_pid", 77)
    monkeypatch.setattr(launcher, "oom_at_start", 3)
    monkeypatch.setattr(launcher, "oom_kills", lambda: 3)
    sent = []
    monkeypatch.setattr(launcher, "send", sent.append)
    launcher.runs[50] = 9
    fake.to_reap = [(50, signal.SIGXCPU, 2.5), (60, 74 << 8)]
    launcher.on_sigchld(signal.SIGCHLD, None)
    assert sent == [{"op": "exit", "id": 9, "status": -signal.SIGXCPU, "cpu_seconds": 2.5, "oom_kills": 0}]
    assert launcher.runs == {} and launcher.reaped == {60: 74} and fake.to_reap == []


@pytest.mark.parametrize("at_start, at_exit, reported", [
    (3, 5, 2), (0, 0, 0), (None, 4, None), (4, None, None), (5, 2, 0)],
    ids=["two-kills", "none", "unknown-at-start", "unknown-at-exit", "counter-reset"])
def test_the_exit_report_says_how_many_processes_ran_out_of_memory(monkeypatch, at_start, at_exit, reported):
    monkeypatch.setattr(launcher, "oom_at_start", at_start)
    monkeypatch.setattr(launcher, "oom_kills", lambda: at_exit)
    assert launcher.exit_report(1, -9, 0.5)["oom_kills"] == reported


@pytest.mark.parametrize("files, count", [
    ({"memory.events": b"low 0\nhigh 0\nmax 7\noom 2\noom_kill 2\noom_group_kill 0\n"}, 2),
    ({"memory.oom_control": b"oom_kill_disable 0\nunder_oom 0\noom_kill 5\n"}, 5),     # cgroup v1
    ({}, None),
    ({"memory.events": b"oom_kill many\n"}, None),
], ids=["v2", "v1", "neither", "unreadable"])
def test_the_out_of_memory_count_is_read_from_the_cgroup(tmp_path, monkeypatch, files, count):
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    monkeypatch.setattr(launcher, "OOM_COUNTERS", (str(tmp_path / "memory.events"),
                                                   str(tmp_path / "memory.oom_control")))
    assert launcher.oom_kills() == count


def test_a_run_counts_out_of_memory_kills_from_its_own_start(monkeypatch):
    use(monkeypatch, FakeOS())
    monkeypatch.setattr(launcher, "send", lambda msg: None)
    monkeypatch.setattr(launcher, "oom_kills", lambda: 6)
    monkeypatch.setattr(launcher, "oom_at_start", 1)
    launcher.start_run({"id": 1, "code": "pass"}, [7, 8])
    assert launcher.oom_at_start == 6


def test_reaping_with_no_child_left_is_not_an_error(monkeypatch):
    fake = use(monkeypatch, FakeOS())

    def wait4(pid, flags):
        raise ChildProcessError

    fake.wait4 = wait4
    launcher.on_sigchld(signal.SIGCHLD, None)


@pytest.mark.parametrize("server_pid, gone, kills", [
    (77, False, [("kill", 77, signal.SIGTERM)]),
    (77, True, [("kill", 77, signal.SIGTERM)]),
    (None, False, []),               # no server yet: nothing is signalled
])
def test_shutdown_signals_only_the_server(monkeypatch, server_pid, gone, kills):
    fake = use(monkeypatch, FakeOS(errors={"kill": ProcessLookupError()} if gone else None))
    monkeypatch.setattr(launcher, "server_pid", server_pid)
    with pytest.raises(Exited):
        launcher.on_term(signal.SIGTERM, None)
    assert [c for c in fake.calls if c[0] == "kill"] == kills and fake.exits == [0]


# ── more of the sweep ────────────────────────────────────────────────────────

@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_processes_of_the_sandbox_uid_are_found_in_proc(monkeypatch):
    """Real /proc, with this user's uid standing in for the sandbox's."""
    child = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    try:
        monkeypatch.setattr(launcher, "SANDBOX_UID", os.getuid())
        assert {os.getpid(), child.pid} <= set(launcher.sandbox_pids())
        monkeypatch.setattr(launcher, "SANDBOX_UID", 2**31 - 7)      # nobody's
        assert launcher.sandbox_pids() == []
    finally:
        child.communicate(timeout=30)


def test_a_process_that_exits_while_proc_is_read_is_not_an_error(monkeypatch):
    monkeypatch.setattr(launcher, "SANDBOX_UID", os.getuid())
    gone = 2**30                                     # above any pid_max
    monkeypatch.setattr(launcher.os, "listdir", lambda path: ["self", str(gone), str(os.getpid())])
    assert launcher.sandbox_pids() == [os.getpid()]


def _sweep_helper(monkeypatch, fake):
    """Run the helper's side of ``sweep``; returns what it wiped and checked."""
    use(monkeypatch, fake)
    wiped, checked = [], []
    monkeypatch.setattr(launcher, "wipe", wiped.append)
    monkeypatch.setattr(launcher, "left_over", lambda path: checked.append(path) or False)
    with pytest.raises(Exited):
        launcher.sweep({"id": 3})
    return wiped, checked


def test_the_sweep_helper_kills_as_the_sandbox_then_wipes_all_shared_directories(monkeypatch):
    fake = FakeOS(fork=0)
    wiped, checked = _sweep_helper(monkeypatch, fake)
    names = fake.names()
    assert names.index("closerange") < names.index("setuid") < names.index("kill")
    assert [c for c in fake.calls if c[0] == "kill"] == [("kill", -1, signal.SIGKILL)] * 3
    assert wiped == checked == ["/scratch", "/dev/shm", "/dev/mqueue"]
    assert fake.exits[0] == 0


def test_no_process_to_kill_is_not_a_failed_sweep(monkeypatch):
    fake = FakeOS(fork=0, errors={"kill": ProcessLookupError(errno.ESRCH, "none")})
    wiped, _ = _sweep_helper(monkeypatch, fake)
    assert wiped == list(launcher.SHARED_DIRS) and fake.exits[0] == 0


def test_a_kill_that_is_refused_fails_the_sweep(monkeypatch):
    fake = FakeOS(fork=0, errors={"kill": PermissionError(errno.EPERM, "no")})
    wiped, _ = _sweep_helper(monkeypatch, fake)
    assert wiped == [] and fake.exits[0] == 72


@pytest.mark.parametrize("directory", launcher.SHARED_DIRS)
def test_something_left_in_any_shared_directory_fails_the_sweep(monkeypatch, directory):
    fake = use(monkeypatch, FakeOS(fork=0))
    monkeypatch.setattr(launcher, "wipe", lambda path: None)
    monkeypatch.setattr(launcher, "left_over", lambda path: path == directory)
    with pytest.raises(Exited):
        launcher.sweep({"id": 3})
    assert fake.exits[0] == 74


def test_a_survivor_that_dies_in_a_later_round_still_confirms_the_sweep(monkeypatch):
    fake = use(monkeypatch, FakeOS())
    monkeypatch.setattr(launcher, "time", Clock())
    rounds = [[123], []]
    monkeypatch.setattr(launcher, "sandbox_pids", lambda: rounds.pop(0))
    sent = []
    monkeypatch.setattr(launcher, "send", sent.append)

    def fork():
        fake.calls.append(("fork",))
        fake.to_reap.append((HELPER, 0))
        return HELPER

    fake.fork = fork
    launcher.sweep({"id": 3})
    assert sent == [{"op": "swept", "id": 3, "ok": True}] and fake.names().count("fork") == 2


# ── what the wipe cannot remove or check ─────────────────────────────────────

@pytest.mark.parametrize("call", ["unlink", "removexattr"])
def test_what_the_wipe_is_refused_is_left_over(tmp_path, monkeypatch, call):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    if call == "unlink":
        (scratch / "stays").write_text("x")

    def refuse(*args, **kwargs):
        raise PermissionError(errno.EPERM, "no")

    monkeypatch.setattr(launcher.os, "listxattr",
                        lambda path, **kwargs: ["user.note"] if call == "removexattr" else [], raising=False)
    monkeypatch.setattr(launcher.os, call, refuse, raising=False)
    launcher.wipe(str(scratch))                      # does not raise
    assert launcher.left_over(str(scratch))


@pytest.mark.parametrize("number, left", [(errno.EIO, True), (errno.ENOTSUP, False)], ids=["EIO", "ENOTSUP"])
def test_attributes_that_cannot_be_listed_count_as_left_over(tmp_path, monkeypatch, number, left):
    def listxattr(path, **kwargs):
        raise OSError(number, "listxattr")

    monkeypatch.setattr(launcher.os, "listxattr", listxattr, raising=False)
    assert launcher.left_over(str(tmp_path)) is left


@pytest.mark.skipif(not os.path.isdir("/proc/self") or os.open not in os.supports_dir_fd, reason="needs Linux")
def test_a_tree_deeper_than_a_path_can_name_fails_the_wipe_instead_of_passing_it(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    name = "d" * 200
    levels = os.pathconf(tmp_path, "PC_PATH_MAX") // len(name) + 3
    fds = [os.open(scratch, os.O_RDONLY)]
    try:
        for _ in range(levels):
            os.mkdir(name, dir_fd=fds[-1])
            fds.append(os.open(name, os.O_RDONLY, dir_fd=fds[-1]))
        launcher.wipe(str(scratch))
        assert os.listdir(scratch) == [name] and launcher.left_over(str(scratch))
    finally:
        # by descriptor, bottom up; what the wipe did remove is already gone
        for parent in reversed(fds[:-1]):
            try:
                os.rmdir(name, dir_fd=parent)
            except OSError:
                pass
        for fd in fds:
            os.close(fd)


# ── a run, started for real ──────────────────────────────────────────────────

# Runs launcher.start_run in an interpreter of its own. With "faked", the four
# identity calls succeed without doing anything; with "real", the kernel answers
# them, which for an ordinary user means no.
START = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
import launcher
launcher.SCRATCH, launcher.SANDBOX, identity, pipes = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
launcher.PYTHON = sys.executable
if identity == "faked":
    uid = [os.getuid()]
    os.setgroups = os.setgid = lambda value: None
    os.setuid = lambda value: uid.__setitem__(0, value)
    os.getuid = os.geteuid = lambda: uid[0]
sent = []
launcher.send = sent.append
null = os.open("/dev/null", os.O_RDONLY)
os.dup2(null, 200)                              # inheritable, like a descriptor someone forgot
out_r, out_w = os.pipe()
err_r, err_w = os.pipe()
launcher.start_run({"id": 1, "code": "# the snippet\\n", "cpu": 7}, [out_w, err_w] if pipes == "pipes" else [])
out = err = b""
if pipes == "pipes":
    # returns only once every writer, the launcher included, has closed its end
    with os.fdopen(out_r, "rb") as o, os.fdopen(err_r, "rb") as e:
        out, err = o.read(), e.read()
_, status = os.waitpid(sent[0]["pid"], 0)
print(json.dumps({"out": out.decode(), "err": err.decode(), "sent": sent,
                  "status": os.waitstatus_to_exitcode(status), "launcher_pid": os.getpid()}))
"""

# Stands in for sandbox.py and reports what it was started with.
PROBE = """
import json, os, stat, sys
open({marker!r}, "w").close()
fds = []
for fd in range(1024):
    try:
        os.fstat(fd)
        fds.append(fd)
    except OSError:
        pass
print(json.dumps({{
    "env": dict(os.environ), "fds": fds, "cwd": os.getcwd(), "stdin": sys.stdin.read(),
    "own_session": os.getsid(0) == os.getpid(), "isolated": sys.flags.isolated, "argv": sys.argv,
    "snippet": open(sys.argv[1]).read(), "mode": stat.S_IMODE(os.stat(sys.argv[1]).st_mode)}}))
print("on stderr", file=sys.stderr)
"""

linux_only = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs Linux")


def _start_for_real(tmp_path, scratch, identity="faked", pipes="pipes"):
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE.format(marker=str(tmp_path / "ran")))
    env = dict(os.environ, MCP_AUTH_TOKEN="x" * 32, MCP_LEGACY_TOKEN="y" * 32)
    done = subprocess.run(
        [sys.executable, "-c", START, str(Path(launcher.__file__).parent), str(scratch), str(probe),
         identity, pipes],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@linux_only
def test_a_snippet_gets_a_clean_environment_and_only_its_three_descriptors(tmp_path):
    """Real fork, descriptor handling and execve. The identity calls are faked:
    the uid and capabilities of a run are test_attacks.py's to show."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result = _start_for_real(tmp_path, scratch)
    assert result["status"] == 0, result
    seen = json.loads(result["out"])
    assert seen["env"] == {"PATH": "/usr/bin:/bin", "HOME": str(scratch), "TMPDIR": str(scratch),
                           "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "SANDBOX_CPU_SECONDS": "7"}
    assert seen["fds"] == [0, 1, 2] and seen["stdin"] == ""
    assert result["err"] == "on stderr\n"
    assert seen["cwd"] == str(scratch) and seen["own_session"] is True and seen["isolated"] == 1
    assert seen["argv"] == [str(tmp_path / "probe.py"), str(scratch / "main.py")]
    assert seen["snippet"] == "# the snippet\n" and seen["mode"] == 0o600
    [started] = result["sent"]
    assert started["op"] == "started" and started["id"] == 1 and started["pid"] != result["launcher_pid"]


@linux_only
@pytest.mark.skipif(os.getuid() == 0, reason="needs a user the kernel refuses setgroups")
def test_a_snippet_is_not_run_when_the_kernel_refuses_the_drop(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result = _start_for_real(tmp_path, scratch, identity="real")
    assert result["status"] == 71 and result["out"] == ""
    assert not (tmp_path / "ran").exists() and list(scratch.iterdir()) == []


@linux_only
@pytest.mark.parametrize("what", ["a-file", "a-symlink", "no-scratch", "no-pipes"])
def test_a_run_that_cannot_be_set_up_runs_nothing(tmp_path, what):
    scratch = tmp_path / "scratch"
    outside = tmp_path / "outside"
    outside.write_text("keep")
    if what != "no-scratch":
        scratch.mkdir()
    if what == "a-file":
        (scratch / "main.py").write_text("planted")
    if what == "a-symlink":
        (scratch / "main.py").symlink_to(outside)
    result = _start_for_real(tmp_path, scratch, pipes="none" if what == "no-pipes" else "pipes")
    assert result["status"] == 71, result
    assert not (tmp_path / "ran").exists()
    assert outside.read_text() == "keep"
    if what == "a-file":
        assert (scratch / "main.py").read_text() == "planted"


@pytest.mark.parametrize("cpu", ["ten", None, [10]], ids=["word", "null", "list"])
def test_a_run_with_an_unreadable_cpu_limit_is_not_started(monkeypatch, cpu):
    fake = use(monkeypatch, FakeOS(fork=0))
    with pytest.raises(Exited):
        launcher.start_run({"id": 1, "code": "print(1)", "cpu": cpu}, [7, 8])
    assert "execve" not in fake.names() and fake.exits == [71]


# ── what a run is set up with, in full or not at all ──────────────────────────

@pytest.mark.parametrize("cpu", [0, -1, 3601])
def test_a_run_with_a_cpu_limit_out_of_range_is_not_started(monkeypatch, cpu):
    fake = use(monkeypatch, FakeOS(fork=0))
    with pytest.raises(Exited):
        launcher.start_run({"id": 1, "code": "print(1)", "cpu": cpu}, [7, 8])
    assert "execve" not in fake.names() and ("open", "main.py") not in fake.calls and fake.exits == [71]


@pytest.mark.parametrize("cpu", [1, 30, 3600])
def test_a_cpu_limit_in_range_is_handed_to_the_sandbox(monkeypatch, cpu):
    fake = use(monkeypatch, FakeOS(fork=0))
    with pytest.raises(Exited):                      # the fake execve returns
        launcher.start_run({"id": 1, "code": "print(1)", "cpu": cpu}, [7, 8])
    [(_, _, _, env)] = [c for c in fake.calls if c[0] == "execve"]
    assert env["SANDBOX_CPU_SECONDS"] == str(cpu)


def test_a_snippet_written_in_pieces_is_written_in_full(monkeypatch):
    fake = use(monkeypatch, FakeOS(fork=0))
    written = bytearray()

    def write(fd, data):
        written.extend(data[:3])
        return min(3, len(data))

    fake.write = write
    with pytest.raises(Exited):
        launcher.start_run({"id": 1, "code": "print('all of it')"}, [7, 8])
    assert bytes(written) == b"print('all of it')" and "execve" in fake.names()


def test_a_snippet_that_could_not_be_written_in_full_is_not_run(monkeypatch):
    fake = use(monkeypatch, FakeOS(fork=0))
    results = [3]

    def write(fd, data):
        if results:
            return results.pop()
        raise OSError(errno.ENOSPC, "full")

    fake.write = write
    with pytest.raises(Exited):
        launcher.start_run({"id": 1, "code": "print('all of it')"}, [7, 8])
    assert "execve" not in fake.names() and fake.exits == [71]


# ── what the sweep cannot check ──────────────────────────────────────────────

def _unreadable_proc(monkeypatch, error):
    monkeypatch.setattr(launcher.os, "listdir", lambda path: ["4321"])

    def unreadable(*args, **kwargs):
        raise error

    monkeypatch.setattr(launcher, "open", unreadable, raising=False)


@pytest.mark.parametrize("number", [errno.EMFILE, errno.ENOMEM, errno.EACCES, errno.EIO],
                         ids=["EMFILE", "ENOMEM", "EACCES", "EIO"])
def test_a_process_that_cannot_be_checked_does_not_count_as_gone(monkeypatch, number):
    _unreadable_proc(monkeypatch, OSError(number, "unreadable"))
    with pytest.raises(OSError):
        launcher.sandbox_pids()


@pytest.mark.parametrize("error", [FileNotFoundError(), ProcessLookupError()], ids=["ENOENT", "ESRCH"])
def test_a_process_that_has_vanished_counts_as_gone(monkeypatch, error):
    _unreadable_proc(monkeypatch, error)
    assert launcher.sandbox_pids() == []


@pytest.mark.parametrize("where", ["listdir", "status"])
def test_a_sweep_that_cannot_check_the_processes_is_reported_as_failed(monkeypatch, where):
    """The launcher answers instead of ending; server.py then exits on "ok": False."""
    fake = use(monkeypatch, FakeOS())
    monkeypatch.setattr(launcher, "time", Clock())
    sent = []
    monkeypatch.setattr(launcher, "send", sent.append)

    def fork():
        fake.calls.append(("fork",))
        fake.to_reap.append((HELPER, 0))             # the helper itself succeeded
        return HELPER

    fake.fork = fork

    def unreadable(*args, **kwargs):
        raise OSError(errno.EMFILE, "too many open files")

    fake.listdir = unreadable if where == "listdir" else (lambda path: ["4321"])
    monkeypatch.setattr(launcher, "open", unreadable, raising=False)
    launcher.sweep({"id": 3})
    assert sent == [{"op": "swept", "id": 3, "ok": False}] and fake.names().count("fork") == 5


@pytest.mark.skipif(not os.path.isfile("/proc/self/comm"), reason="needs Linux")
def test_a_process_name_that_is_not_text_does_not_stop_the_check(monkeypatch):
    child = subprocess.Popen(
        [sys.executable, "-I", "-c",
         "import sys; open('/proc/self/comm', 'wb').write(b'\\xff\\xfe'); print(flush=True); sys.stdin.read()"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        child.stdout.readline()                      # the name is set
        monkeypatch.setattr(launcher, "SANDBOX_UID", os.getuid())
        assert child.pid in launcher.sandbox_pids()
    finally:
        child.communicate(timeout=30)


# ── a run that ends at once ──────────────────────────────────────────────────

# A real child, a real SIGCHLD and the real handler. fork is held back in the
# parent until the child has ended, so that it ends before start_run can record
# it, however start_run goes about that. Without descriptors the child cannot
# set up its output and exits at once.
ENDS_AT_ONCE = """
import json, os, signal, sys, time
sys.path.insert(0, sys.argv[1])
import launcher
sent = []
launcher.send = sent.append
signal.signal(signal.SIGCHLD, launcher.on_sigchld)
real_fork = os.fork

def fork():
    pid = real_fork()
    if pid:
        try:
            os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
        except ChildProcessError:
            pass                                     # the handler has reaped it
        time.sleep(0.05)
    return pid

os.fork = fork
launcher.start_run({"id": 1, "code": "pass"}, [])
deadline = time.monotonic() + 10
while len(sent) < 2 and time.monotonic() < deadline:
    time.sleep(0.01)
time.sleep(0.05)                                     # a second report would be here by now
print(json.dumps([sent, launcher.runs]))
"""


@linux_only
def test_the_exit_of_a_run_that_ends_at_once_is_reported_once(tmp_path):
    done = subprocess.run([sys.executable, "-c", ENDS_AT_ONCE, str(Path(launcher.__file__).parent)],
                          cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    sent, left = json.loads(done.stdout)
    # in either order: server.py matches a reply by its op and id
    exited, started = sorted(sent, key=lambda msg: msg["op"])
    assert started["op"] == "started" and exited["status"] == 71
    assert {"op": "exit", "id": 1, "cpu_seconds": None}.items() <= exited.items()
    assert left == {}


def test_an_earlier_status_does_not_pass_for_a_new_runs(monkeypatch):
    fake = use(monkeypatch, FakeOS())
    sent = []
    monkeypatch.setattr(launcher, "send", sent.append)
    launcher.reaped[HELPER] = 0                      # an orphan that had this pid before
    launcher.start_run({"id": 1, "code": "pass"}, [7, 8])
    assert sent == [{"op": "started", "id": 1, "pid": HELPER}] and launcher.runs == {HELPER: 1}
    assert fake.names().count("fork") == 1
