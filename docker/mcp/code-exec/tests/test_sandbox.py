"""
sandbox.py, which puts the limits and the syscall filter on a run before the
snippet gets the interpreter. No container needed.

Debian's ``seccomp`` module is not installable from PyPI, so it is faked here
throughout: these tests prove which rules sandbox.py asks for, and that nothing
runs when asking fails, but not that the kernel enforces them. That is
test_attacks.py, against the built image. The rlimits are applied for real in
the last test, in an interpreter of its own.
"""

import errno
import json
import os
import runpy
import socket
import subprocess
import sys
import types
from pathlib import Path

import pytest

resource = pytest.importorskip("resource")

SANDBOX = str(Path(__file__).resolve().parents[1] / "sandbox.py")
MiB = 1024 * 1024
# (soft, hard); the hard CPU limit is a second above the soft one (SIGXCPU first)
LIMITS = {
    resource.RLIMIT_CPU: (7, 8),
    resource.RLIMIT_AS: (512 * MiB, 512 * MiB),
    resource.RLIMIT_FSIZE: (16 * MiB, 16 * MiB),
    resource.RLIMIT_NOFILE: (64, 64),
    resource.RLIMIT_NPROC: (64, 64),
    resource.RLIMIT_CORE: (0, 0),
}
DENIED = {
    "io_uring_setup", "io_uring_enter", "io_uring_register",
    "ptrace", "process_vm_readv", "process_vm_writev", "pidfd_getfd",
    "unshare", "setns", "mount", "bpf", "perf_event_open",
    "keyctl", "add_key", "request_key", "userfaultfd",
    "shmget", "shmat", "shmctl", "semget", "semop", "semtimedop", "semctl",
    "msgget", "msgsnd", "msgrcv", "msgctl",
}


class Run:
    """sandbox.py executed in this process: setrlimit, the seccomp module and
    execv are fakes that record into ``events``."""

    def __init__(self, monkeypatch, *, cpu="7", fail=None):
        self.events = []
        self.fail = fail
        if cpu is None:
            monkeypatch.delenv("SANDBOX_CPU_SECONDS", raising=False)
        else:
            monkeypatch.setenv("SANDBOX_CPU_SECONDS", cpu)
        monkeypatch.setattr(resource, "setrlimit", self._setrlimit)
        monkeypatch.setattr(os, "execv", lambda path, argv: self.events.append(
            ("execv", path, argv, "SANDBOX_CPU_SECONDS" in os.environ)))
        monkeypatch.setattr(sys, "argv", [SANDBOX, "/scratch/main.py"])
        monkeypatch.setitem(sys.modules, "seccomp", None if fail == "import" else self._seccomp())

    def _maybe_fail(self, what):
        if self.fail == what:
            raise OSError(errno.EINVAL, what)

    def _setrlimit(self, res, limits):
        if self.fail == res:
            raise ValueError("not allowed to raise maximum limit")
        self.events.append(("setrlimit", res, limits))

    def _seccomp(self):
        run = self

        class SyscallFilter:
            def __init__(self, defaction):
                run._maybe_fail("filter")
                run.events.append(("filter", defaction))

            def add_rule(self, action, name, *args):
                run._maybe_fail("add_rule")
                run.events.append(("rule", action, name, args))

            def load(self):
                run._maybe_fail("load")
                run.events.append(("load",))

        return types.SimpleNamespace(
            SyscallFilter=SyscallFilter, ALLOW="allow", NE="!=",
            ERRNO=lambda number: ("errno", number), Arg=lambda *args: args)

    def __call__(self):
        runpy.run_path(SANDBOX)
        return self

    def of(self, kind):
        return [e[1:] for e in self.events if e[0] == kind]

    def ran(self):
        return bool(self.of("execv"))


def test_every_limit_is_set_soft_and_hard_before_the_snippet_starts(monkeypatch):
    run = Run(monkeypatch)()
    assert dict(run.of("setrlimit")) == LIMITS
    kinds = [e[0] for e in run.events]
    assert kinds[:len(LIMITS)] == ["setrlimit"] * len(LIMITS)


def test_the_cpu_limit_defaults_to_ten_seconds(monkeypatch):
    run = Run(monkeypatch, cpu=None)()
    assert dict(run.of("setrlimit"))[resource.RLIMIT_CPU] == (10, 11)


def test_the_filter_refuses_every_socket_but_local_ones_and_the_listed_calls(monkeypatch):
    run = Run(monkeypatch)()
    eperm = ("errno", errno.EPERM)
    assert run.of("filter") == [("allow",)]
    rules = run.of("rule")
    assert all(action == eperm for action, _, _ in rules)
    assert {name: args for _, name, args in rules} == {
        "socket": ((0, "!=", socket.AF_UNIX),), **{name: () for name in DENIED}}


def test_the_snippet_runs_after_the_filter_is_loaded_in_a_fresh_isolated_interpreter(monkeypatch):
    run = Run(monkeypatch)()
    kinds = [e[0] for e in run.events]
    assert kinds[-2:] == ["load", "execv"] and kinds.count("load") == 1
    [(path, argv, cpu_still_set)] = run.of("execv")
    assert path == sys.executable and argv == [sys.executable, "-I", "-B", "/scratch/main.py"]
    assert cpu_still_set is False


@pytest.mark.parametrize("res", list(LIMITS), ids=["cpu", "as", "fsize", "nofile", "nproc", "core"])
def test_a_limit_that_cannot_be_set_runs_nothing(monkeypatch, res):
    run = Run(monkeypatch, fail=res)
    with pytest.raises(ValueError):
        run()
    assert not run.ran()


@pytest.mark.parametrize("step", ["import", "filter", "add_rule", "load"])
def test_a_filter_that_cannot_be_installed_runs_nothing(monkeypatch, step):
    run = Run(monkeypatch, fail=step)
    with pytest.raises((ImportError, OSError)):
        run()
    assert not run.ran()


@pytest.mark.parametrize("cpu", ["", "ten", "1.5"])
def test_an_unreadable_cpu_limit_runs_nothing(monkeypatch, cpu):
    run = Run(monkeypatch, cpu=cpu)
    with pytest.raises(ValueError):
        run()
    assert not run.ran()


@pytest.mark.parametrize("cpu", ["0", "-1", "3601"])
def test_a_cpu_limit_out_of_range_runs_nothing(monkeypatch, cpu):
    run = Run(monkeypatch, cpu=cpu)
    with pytest.raises(SystemExit) as stopped:
        run()
    assert stopped.value.code not in (0, None)
    assert not run.ran() and run.of("setrlimit") == []


@pytest.mark.parametrize("cpu", ["1", "30", "3600"])
def test_a_cpu_limit_in_range_is_applied(monkeypatch, cpu):
    run = Run(monkeypatch, cpu=cpu)()
    assert dict(run.of("setrlimit"))[resource.RLIMIT_CPU] == (int(cpu), int(cpu) + 1) and run.ran()


# ── the limits, applied for real ─────────────────────────────────────────────

# sandbox.py with a seccomp module that does nothing; setrlimit and execv are real.
WRAPPER = """
import runpy, sys, types

class SyscallFilter:
    def __init__(self, defaction): pass
    def add_rule(self, *args): pass
    def load(self): pass

sys.modules["seccomp"] = types.SimpleNamespace(
    SyscallFilter=SyscallFilter, ALLOW=0, NE=1, ERRNO=lambda number: 2, Arg=lambda *args: args)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0])
"""

# Every attempt is bounded, so a missing limit costs little: the memory is never
# touched, the large file is a hole, and no process is forked or CPU burnt.
SNIPPET = """
import errno, json, os, resource, sys

names = ("CPU", "AS", "FSIZE", "NOFILE", "NPROC", "CORE")
out = {"limits": {n: resource.getrlimit(getattr(resource, "RLIMIT_" + n)) for n in names}}
try:
    resource.setrlimit(resource.RLIMIT_AS, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    out["raise"] = "raised"
except (ValueError, OSError):
    out["raise"] = "refused"
try:
    bytearray(600 * 1024 * 1024)
    out["memory"] = "allocated"
except MemoryError:
    out["memory"] = "refused"
with open(sys.argv[0] + ".big", "wb") as f:
    try:
        f.truncate(16 * 1024 * 1024 + 1)
        out["file"] = "written"
    except OSError as e:
        out["file"] = errno.errorcode[e.errno]
os.unlink(sys.argv[0] + ".big")
held = []
try:
    while len(held) < 200:
        held.append(os.open(os.devnull, os.O_RDONLY))
except OSError:
    pass
out["open_files"] = len(held)
for fd in held:
    os.close(fd)
out["flags"] = [sys.flags.isolated, sys.flags.dont_write_bytecode]
out["env"] = "SANDBOX_CPU_SECONDS" in os.environ
print(json.dumps(out))
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs Linux rlimits")
@pytest.mark.skipif(os.getuid() == 0, reason="root can raise a hard limit")
def test_the_limits_hold_in_the_snippets_interpreter(tmp_path):
    """Real setrlimit and execv. No filter, so nothing here says anything about
    sockets or syscalls; CPU time and the process count are only read back."""
    script = tmp_path / "main.py"
    script.write_text(SNIPPET)
    done = subprocess.run([sys.executable, "-I", "-c", WRAPPER, SANDBOX, str(script)],
                          env=dict(os.environ, SANDBOX_CPU_SECONDS="7"), cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["limits"] == {name: list(limits) for name, limits in zip(
        ("CPU", "AS", "FSIZE", "NOFILE", "NPROC", "CORE"), LIMITS.values())}
    assert out["raise"] == "refused" and out["memory"] == "refused" and out["file"] == "EFBIG"
    assert 0 < out["open_files"] <= 61
    assert out["flags"] == [1, 1] and out["env"] is False
