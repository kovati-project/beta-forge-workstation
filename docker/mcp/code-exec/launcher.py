"""
PID 1 of mcp-code-exec: the only process that can change uid.

The container starts this as uid 0 holding exactly two capabilities, SETUID and
SETGID (compose: ``cap_drop: [ALL]``, ``cap_add: [SETUID, SETGID]``,
``no-new-privileges``). It never touches the network. It:

1. starts the MCP server as uid 10001 with no capabilities, connected to this
   process by a private AF_UNIX SOCK_SEQPACKET socketpair;
2. on ``run``: forks a child that becomes uid 10002 (the sandbox uid, with no
   capabilities), writes the snippet to /scratch/main.py and execs sandbox.py,
   with stdout / stderr on pipe ends the server passed over the socket;
3. on ``sweep``: forks a helper that becomes uid 10002 and calls
   kill(-1, SIGKILL), which kills every process of that uid, including
   setsid()'d or double-forked ones, then empties /scratch, /dev/shm and
   /dev/mqueue of the sandbox's files and resets /scratch itself. It repeats until /proc shows no
   sandbox-uid process and the helper found nothing of the sandbox's left; if
   that does not happen, the server exits and the container restarts;
4. reaps every child (it is PID 1) and reports run exit statuses, with what
   server.py needs to say which limit ended a run: the CPU time the run used
   (wait4) and whether the kernel's out-of-memory killer ended a process in
   the container meanwhile (the cgroup's oom_kill counter).

The server cannot signal sandbox processes and a sandbox process cannot signal
the server or this process, because each runs under a different uid and none
holds CAP_KILL. no-new-privileges and the absence of setuid binaries mean
neither can regain capabilities.
"""

import errno
import json
import os
import signal
import socket
import stat
import sys
import time

SERVER_UID = 10001
SANDBOX_UID = 10002
SCRATCH = "/scratch"
SHARED_DIRS = ("/scratch", "/dev/shm", "/dev/mqueue")
PYTHON = "/usr/bin/python3"
HERE = os.path.dirname(os.path.abspath(__file__))
SANDBOX = os.path.join(HERE, "sandbox.py")
SERVER = ["/opt/mcp/bin/python", os.path.join(HERE, "server.py")]
MAX_MSG = 256 * 1024
MAX_CPU_SECONDS = 3600     # the largest CODE_EXEC_MAX_TIMEOUT server.py accepts
# The container's own cgroup (cgroup v2, then v1): "oom_kill N" counts the
# processes the out-of-memory killer ended.
OOM_COUNTERS = ("/sys/fs/cgroup/memory.events", "/sys/fs/cgroup/memory/memory.oom_control")

runs = {}        # pid -> run id
reaped = {}      # pid of a sweep helper -> its exit status
server_pid = None
sock = None
oom_at_start = None   # oom_kills() when the current run started


def send(msg: dict) -> None:
    sock.send(json.dumps(msg).encode())


def become(uid: int) -> None:
    """Irreversibly switch to ``uid`` (drops all capabilities)."""
    os.setgroups([])
    os.setgid(uid)
    os.setuid(uid)
    if os.getuid() != uid or os.geteuid() != uid:
        os._exit(70)


def sandbox_pids() -> list:
    pids = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            # bytes: the Name line is whatever the process called itself
            with open(f"/proc/{entry}/status", "rb") as f:
                for line in f:
                    if line.startswith(b"Uid:"):
                        if int(line.split()[1]) == SANDBOX_UID:
                            pids.append(int(entry))
                        break
        except (FileNotFoundError, ProcessLookupError):
            pass       # it has exited since the listing
    return pids


def oom_kills():
    """The container's out-of-memory kill count, or None if it cannot be read."""
    for path in OOM_COUNTERS:
        try:
            with open(path, "rb") as f:
                for line in f:
                    key, _, value = line.partition(b" ")
                    if key == b"oom_kill":
                        return int(value)
        except (OSError, ValueError):
            pass
    return None


def exit_report(run_id: int, status: int, cpu_seconds=None) -> dict:
    """The "exit" message of a run. ``oom_kills`` is how many processes the
    out-of-memory killer ended since the run started (None: not known)."""
    now = oom_kills()
    oom = None if now is None or oom_at_start is None else max(0, now - oom_at_start)
    return {"op": "exit", "id": run_id, "status": status,
            "cpu_seconds": cpu_seconds, "oom_kills": oom}


def on_sigchld(*_):
    global server_pid
    while True:
        try:
            pid, status, usage = os.wait4(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return
        if pid == server_pid:
            os._exit(os.waitstatus_to_exitcode(status) or 1)
        run_id = runs.pop(pid, None)
        if run_id is not None:
            # the run's own CPU time and that of the children it waited for
            cpu = round(usage.ru_utime + usage.ru_stime, 3)
            send(exit_report(run_id, os.waitstatus_to_exitcode(status), cpu))
        else:
            reaped[pid] = os.waitstatus_to_exitcode(status)


def on_term(*_):
    if server_pid:
        try:
            os.kill(server_pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    os._exit(0)


def start_run(msg: dict, fds: list) -> None:
    global oom_at_start
    code = msg["code"]
    reaped.clear()     # an earlier process's status must not pass for this child's
    oom_at_start = oom_kills()
    pid = os.fork()
    if pid == 0:
        try:
            os.setsid()
            become(SANDBOX_UID)
            os.dup2(fds[0], 1)
            os.dup2(fds[1], 2)
            null = os.open("/dev/null", os.O_RDONLY)
            os.dup2(null, 0)
            os.closerange(3, 65536)
            os.chdir(SCRATCH)
            cpu = int(msg.get("cpu", 10))
            if not 1 <= cpu <= MAX_CPU_SECONDS:
                raise ValueError("CPU limit out of range")
            fd = os.open("main.py", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            data = memoryview(code.encode("utf-8", "surrogatepass"))
            while data:                   # a write may take only part of it
                data = data[os.write(fd, data):]
            os.close(fd)
            env = {
                "PATH": "/usr/bin:/bin", "HOME": SCRATCH, "TMPDIR": SCRATCH,
                "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                "SANDBOX_CPU_SECONDS": str(cpu),
            }
            os.execve(PYTHON, [PYTHON, "-I", SANDBOX, os.path.join(SCRATCH, "main.py")], env)
        finally:
            os._exit(71)
    for fd in fds:
        os.close(fd)
    runs[pid] = msg["id"]
    status = reaped.pop(pid, None)     # it ended before it was recorded
    send({"op": "started", "id": msg["id"], "pid": pid})
    if status is not None:
        del runs[pid]
        send(exit_report(msg["id"], status))


ACLS = ("system.posix_acl_access", "system.posix_acl_default")


def attributes(path: str) -> list:
    """Names of the ACLs and user attributes set on ``path``."""
    try:
        names = os.listxattr(path, follow_symlinks=False)
    except OSError as e:
        if e.errno == errno.ENOTSUP:
            return []
        raise
    return [n for n in names if n in ACLS or n.startswith("user.")]


def reset(path: str) -> None:
    """Undo what a run can set on a directory that itself stays, which is
    /scratch: a default ACL there would decide who can open the next run's
    main.py. Does nothing to a directory of another uid."""
    if os.lstat(path).st_uid != os.getuid():
        return
    for name in attributes(path):
        os.removexattr(path, name, follow_symlinks=False)
    os.chmod(path, 0o700)      # as compose mounts it


def left_over(path: str) -> bool:
    """True if ``path`` still holds something the current uid owns or has set, or cannot be checked."""
    try:
        with os.scandir(path) as entries:
            if any(e.stat(follow_symlinks=False).st_uid == os.getuid() for e in entries):
                return True
        return os.lstat(path).st_uid == os.getuid() and bool(attributes(path))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def wipe(path: str) -> None:
    """Delete everything under ``path`` that the current uid can delete, and
    ``reset`` ``path`` itself.

    Not recursive, so depth alone cannot stop it. What is nested beyond PATH_MAX
    stays; ``left_over`` then sees its top directory and the sweep fails."""
    found, pending = [], [path]
    while pending:
        current = pending.pop()
        found.append(current)
        try:       # the owner needs all three permissions to list and empty it
            os.chmod(current, stat.S_IMODE(os.lstat(current).st_mode) | stat.S_IRWXU)
        except OSError:
            pass   # not ours, such as /dev/shm itself
        try:
            with os.scandir(current) as entries:
                entries = list(entries)
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                else:
                    os.unlink(entry.path)
            except OSError:
                pass
    for directory in reversed(found[1:]):      # a parent is always found before its children
        try:
            os.rmdir(directory)
        except OSError:
            pass
    try:
        reset(path)
    except OSError:
        pass       # left_over reports what is still set


def sweep(msg: dict) -> None:
    ok = False
    for _ in range(5):
        reaped.clear()     # an earlier status must not pass for this helper's
        pid = os.fork()
        if pid == 0:
            try:
                os.closerange(3, 65536)
                become(SANDBOX_UID)
                for _ in range(3):
                    try:
                        os.kill(-1, signal.SIGKILL)
                    except OSError as e:
                        if e.errno != errno.ESRCH:
                            raise
                for d in SHARED_DIRS:
                    wipe(d)
                os._exit(74 if any(left_over(d) for d in SHARED_DIRS) else 0)
            finally:
                os._exit(72)
        deadline = time.monotonic() + 5
        while pid not in reaped and time.monotonic() < deadline:
            time.sleep(0.01)   # SIGCHLD (on_sigchld) reaps the helper
        time.sleep(0.05)
        # Zombies of killed runs are reaped by on_sigchld; anything left with
        # the sandbox uid is still alive. A helper that failed, or that found
        # files it could not remove, is a failed sweep too, and so is a
        # process that cannot be checked.
        try:
            clean = reaped.pop(pid, None) == 0 and not sandbox_pids()
        except OSError:
            clean = False
        if clean:
            ok = True
            break
    send({"op": "swept", "id": msg["id"], "ok": ok})


def main() -> None:
    global server_pid, sock
    if os.getuid() != 0:
        sys.exit("launcher must start as uid 0 (with only CAP_SETUID/CAP_SETGID)")
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    sock = ours
    signal.signal(signal.SIGCHLD, on_sigchld)
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    server_pid = os.fork()
    if server_pid == 0:
        try:
            ours.close()
            become(SERVER_UID)
            os.chdir("/tmp")
            env = dict(os.environ)
            env["LAUNCHER_FD"] = str(theirs.fileno())
            os.set_inheritable(theirs.fileno(), True)
            os.execve(SERVER[0], SERVER, env)
        finally:
            os._exit(73)
    theirs.close()

    while True:
        try:
            data, fds, _flags, _addr = socket.recv_fds(sock, MAX_MSG, 4)
        except InterruptedError:
            continue
        if not data:
            on_term()
        msg = json.loads(data)
        if msg["op"] == "run":
            start_run(msg, fds)
        else:
            for fd in fds:
                os.close(fd)
            if msg["op"] == "sweep":
                sweep(msg)


if __name__ == "__main__":
    main()
