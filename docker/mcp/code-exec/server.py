"""
mcp-code-exec: a minimal MCP server with one tool, ``run_python``.

There is no official MCP code-execution server, and the third-party ones either
run code with network access or are unmaintained, so this is deliberately small
enough to audit in one sitting.

Process layout (see launcher.py):

    launcher.py   uid 0, only CAP_SETUID + CAP_SETGID, PID 1, no network
     ├─ server.py uid 10001 (this file), no capabilities, serves MCP on :3102
     └─ runs      uid 10002, no capabilities, one at a time

Isolation, outermost first:

* Container (docker/compose.agentic.yml): read-only root filesystem,
  ``cap_drop: [ALL]`` + ``cap_add: [SETUID, SETGID]`` (held by the launcher
  only), ``no-new-privileges``, memory / CPU / pids limits. The port is not
  published: callers reach it by container name on the ai-workstation network,
  and every request needs ``Authorization: Bearer $MCP_AUTH_TOKEN`` (#138; the
  container's value is this server's own token, see bearer_auth.py, #215).
  Never run it with ``seccomp=unconfined``: the filter below leaves clone /
  clone3 namespace flags to Docker's default seccomp profile.
* Snippets run as their own uid, so they cannot signal or inspect this server,
  the launcher, or files under /tmp (0700, owned by 10001). Their only
  writable space is /scratch (plus /dev/shm and /dev/mqueue), which is wiped
  after every run.
* Each run is a fresh ``python3 -I`` process started through ``sandbox.py``:
  rlimits plus a seccomp filter that refuses every non-AF_UNIX socket, so the
  snippet has no network. The filter also blocks io_uring, ptrace and
  cross-process memory access.
* After every run, whatever happened, the launcher kills every sandbox-uid
  process (kill(-1, SIGKILL) as that uid, which also catches setsid()'d and
  double-forked children) and wipes the scratch areas. Output reading has its
  own deadline, so a leftover process holding stdout cannot wedge a call.
* Runs are serialised: one sandbox uid and one scratch area, so one run can
  never see or touch another. They wait in a queue that one worker task works
  through (``Launcher._work``). A caller that cancels the call, or whose HTTP
  connection closes, takes its run out of the queue; if it is already running,
  it is stopped and swept as on a timeout. The worker, not the caller, owns a
  started run, so a cancelled caller can never cut its sweep short.
"""

import asyncio
import collections
import ctypes
import itertools
import json
import os
import signal
import socket
import sys

import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from bearer_auth import BearerAuthMiddleware, legacy_token_from_env, token_from_env

def _env_int(name: str, default: int, maximum: int) -> int:
    """``name`` as a whole number from 1 to ``maximum``. Unset or blank is the
    default; so is anything else, with a warning. Never "no limit"."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if not 1 <= value <= maximum:
        print(f"{name} is not a whole number from 1 to {maximum}; using {default}",
              file=sys.stderr, flush=True)
        return default
    return value


HOST = os.getenv("MCP_HOST", "0.0.0.0")
PORT = _env_int("MCP_PORT", 3102, 65535)
MAX_TIMEOUT = _env_int("CODE_EXEC_MAX_TIMEOUT", 30, 3600)
DEFAULT_TIMEOUT = min(10, MAX_TIMEOUT)     # of a call that names none
MAX_OUTPUT = _env_int("CODE_EXEC_MAX_OUTPUT_BYTES", 64 * 1024, 16 * 1024 * 1024)
MAX_CODE = 64 * 1024           # the run request is one SOCK_SEQPACKET message
MAX_MSG = 200_000              # under the default socket send buffer (~208 KiB)
DRAIN_GRACE = 5                # seconds to finish reading output after the sweep
LAUNCHER_REPLY_TIMEOUT = 20    # seconds for "started" / "swept"
CLIENT_CHECK_INTERVAL = 0.5    # seconds between checks that a caller is still connected
# A SIGKILL after at least this share of the CPU limit is the hard CPU limit
# (sandbox.py): the snippet caught the SIGXCPU of the soft one. A share, as the
# kernel counts CPU time for the limit by timer ticks, and wait4 does not.
CPU_KILL_SHARE = 0.95
# What sandbox.py sets (RLIMIT_AS, RLIMIT_FSIZE); here only to name them in messages.
MEMORY_LIMIT_MIB = 512
FILE_SIZE_LIMIT_MIB = 16

# Host-header allowlist (DNS-rebinding protection), same policy as the
# mcp-proxy servers: loopback plus the comma-separated MCP_ALLOWED_HOSTS
# (host:port, or host:* for any port).
ALLOWED_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"] + [
    h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()
]

PR_SET_DUMPABLE = 4

mcp = FastMCP(
    "code-exec",
    host=HOST,
    port=PORT,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=ALLOWED_HOSTS,
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
    ),
)


async def _drain(fd: int, limit: int) -> tuple:
    """Read a pipe to EOF, keeping at most ``limit`` bytes. Takes ownership of ``fd``."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    transport, _ = await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(fd, "rb", 0))
    kept = bytearray()
    truncated = False
    try:
        while chunk := await reader.read(65536):
            room = limit - len(kept)
            if room > 0:
                kept += chunk[:room]
            if len(chunk) > room:
                truncated = True
    finally:
        transport.close()
    return bytes(kept), truncated


def _signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name
    except ValueError:
        return f"signal {number}"


def stop_reason(status, timed_out: bool, timeout: int, cpu_seconds=None, oom_kills=None) -> tuple:
    """(``stopped_by``, ``reason``) of a run: which limit ended it, and a
    sentence that says so. ``stopped_by`` is "time", "cpu", "memory",
    "file_size" or None; ``reason`` is None when there is nothing to say.

    ``status`` is the exit code (negative: the signal that ended the process).
    The launcher adds ``cpu_seconds``, the CPU time of the process and of the
    children it waited for (wait4), and ``oom_kills``, how many processes the
    kernel's out-of-memory killer ended in the container during the run (None:
    not known). The CPU limit of a run is its time limit: SIGXCPU there, and
    SIGKILL a second later (sandbox.py).

    Only a death by signal is put down to a limit: an exit code the snippet
    chose, however it got there, stays its own.
    """
    if timed_out:
        return "time", f"Stopped by the time limit: the run was still going after {timeout} s."
    if status is None or status >= 0:
        if oom_kills:
            return None, ("A process this run started was ended by the memory limit "
                          "(the sandbox ran out of memory).")
        return None, None
    number = -status
    if number == signal.SIGXFSZ:
        return "file_size", f"Stopped by the file size limit: a file grew past {FILE_SIZE_LIMIT_MIB} MiB."
    if number == signal.SIGKILL and oom_kills:
        return "memory", ("Stopped by the memory limit: the sandbox ran out of memory and the "
                          "kernel ended the run. Use less memory, or work on the data in parts.")
    if number == signal.SIGXCPU or (number == signal.SIGKILL and cpu_seconds is not None
                                    and cpu_seconds >= CPU_KILL_SHARE * timeout):
        return "cpu", (f"Stopped by the CPU time limit: the run used {timeout} s of CPU time, "
                       "which is also its time limit. Work spread over several threads or "
                       "processes reaches it sooner than the time limit.")
    if number == signal.SIGKILL and oom_kills is None:
        return None, ("Ended by SIGKILL. Not by the time or CPU limit; it may have been the "
                      "memory limit, which this server could not check.")
    return None, f"Ended by {_signal_name(number)}; as far as this server can tell, not by a limit of the sandbox."


class Job:
    """One call's run, from the queue to its result."""

    def __init__(self, code: str, timeout: int):
        loop = asyncio.get_running_loop()
        self.code = code
        self.timeout = timeout
        self.result = loop.create_future()
        self.stop = asyncio.Event()      # set when nobody waits for the result any more
        self.queued_at = loop.time()


class Launcher:
    """Client for the launcher's socket. Replies are matched by (op, id)."""

    def __init__(self, fd: int):
        self.sock = socket.socket(fileno=fd)
        self.sock.setblocking(False)
        self.ids = itertools.count(1)
        self.waiters: dict = {}
        self.queue = collections.deque()  # jobs not started yet, oldest first
        self.current = None              # the job that is running
        self.wakeup = None               # created on the server's event loop
        self.reader = None
        self.worker = None

    def _future(self, op: str, rid: int) -> asyncio.Future:
        fut = asyncio.get_running_loop().create_future()
        self.waiters[(op, rid)] = fut
        return fut

    async def _read_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            data = await loop.sock_recv(self.sock, 65536)
            if not data:
                os._exit(1)              # launcher gone: let the container restart
            msg = json.loads(data)
            fut = self.waiters.pop((msg["op"], msg["id"]), None)
            if fut and not fut.done():
                fut.set_result(msg)

    def _start_tasks(self) -> None:
        loop = asyncio.get_running_loop()
        if self.wakeup is None:
            self.wakeup = asyncio.Event()
        if self.reader is None or self.reader.done():
            self.reader = loop.create_task(self._read_loop())
        if self.worker is None or self.worker.done():
            self.worker = loop.create_task(self._work())

    async def run(self, code: str, timeout: int, gone: asyncio.Event = None, on_queued=None):
        """Queue a run and return its result. Returns None, and runs nothing or
        stops what runs, once ``gone`` is set (the caller has left); the same
        happens when this call is cancelled. ``on_queued(ahead)`` is awaited
        when other runs are ahead of this one."""
        size = len(json.dumps({"op": "run", "id": 2**40, "code": code, "cpu": timeout},
                              ensure_ascii=False).encode())
        if size > MAX_MSG:
            return {"exit_code": None, "timed_out": False, "stdout": "",
                    "stderr": "code is too large", "truncated": False}

        self._start_tasks()
        job = Job(code, timeout)
        ahead = len(self.queue) + (self.current is not None)
        self.queue.append(job)
        self.wakeup.set()
        try:
            if ahead and on_queued is not None:
                await on_queued(ahead)
            if gone is None:
                return await asyncio.shield(job.result)
            leaving = asyncio.ensure_future(gone.wait())
            try:
                await asyncio.wait({job.result, leaving}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                leaving.cancel()
            return job.result.result() if job.result.done() else None
        finally:
            if not job.result.done():
                self._abandon(job)

    def _abandon(self, job: Job) -> None:
        """Nobody waits for ``job`` any more: take it out of the queue, or stop it."""
        try:
            self.queue.remove(job)
        except ValueError:
            job.stop.set()           # running: _execute stops and sweeps it
            print("stopping a run: its caller has gone", file=sys.stderr, flush=True)
        else:
            job.result.cancel()
            print("dropped a queued run: its caller has gone", file=sys.stderr, flush=True)

    async def _work(self) -> None:
        """Run the queued jobs one at a time, each to the end of its sweep."""
        while True:
            while not self.queue:
                self.wakeup.clear()
                await self.wakeup.wait()
            job = self.queue.popleft()
            self.current = job
            try:
                result = await self._execute(job)
            except Exception as e:
                if not job.result.done():
                    job.result.set_exception(e)
            else:
                if not job.result.done():
                    job.result.set_result(result)
            finally:
                self.current = None
            if asyncio.current_task().cancelling():
                # Cancelled during a run: its sweep has ended the server
                # already (os._exit), unless that is a test's stand-in.
                raise asyncio.CancelledError

    async def _execute(self, job: Job) -> dict:
        loop = asyncio.get_running_loop()
        timeout = job.timeout
        waited = loop.time() - job.queued_at
        rid = next(self.ids)
        payload = json.dumps({"op": "run", "id": rid, "code": job.code, "cpu": timeout},
                             ensure_ascii=False).encode()
        out_r, out_w = os.pipe()
        err_r, err_w = os.pipe()
        started = self._future("started", rid)
        exited = self._future("exit", rid)
        swept = self._future("swept", rid)
        try:
            socket.send_fds(self.sock, [payload], [out_w, err_w])
        finally:
            # The launcher has its own copies now; ours must go, or EOF never comes.
            os.close(out_w)
            os.close(err_w)

        readers = asyncio.gather(_drain(out_r, MAX_OUTPUT), _drain(err_r, MAX_OUTPUT))
        timed_out = False
        left = False
        report = {}
        try:
            await asyncio.wait_for(started, LAUNCHER_REPLY_TIMEOUT)
            stopping = asyncio.ensure_future(job.stop.wait())
            try:
                await asyncio.wait({exited, stopping}, timeout=timeout,
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                stopping.cancel()
            if exited.done():
                report = exited.result()
            elif job.stop.is_set():
                left = True
            else:
                timed_out = True
        except asyncio.TimeoutError:
            timed_out = True
        finally:
            # Always, also after a clean exit: kill every sandbox-uid process
            # (the snippet's process group and anything that escaped it) and
            # wipe the scratch areas.
            try:
                await loop.sock_sendall(self.sock, json.dumps({"op": "sweep", "id": rid}).encode())
                sweep = await asyncio.wait_for(swept, LAUNCHER_REPLY_TIMEOUT)
            except BaseException as e:
                # The sweep was not confirmed (no reply in time, the socket
                # failed, or the worker was cancelled while waiting): the
                # sandbox may be dirty, and going on would let the next run
                # start in it. Exit now; the container restarts.
                print(f"sweep not confirmed ({type(e).__name__}); exiting",
                      file=sys.stderr, flush=True)
                os._exit(1)
            self.waiters.pop(("exit", rid), None)
            self.waiters.pop(("started", rid), None)

        try:
            (out, out_trunc), (err, err_trunc) = await asyncio.wait_for(readers, DRAIN_GRACE)
        except asyncio.TimeoutError:
            # Every writer is dead after the sweep, so this should not
            # happen; if it does, give up on the output rather than wedge.
            out, err, out_trunc, err_trunc = b"", b"<output unavailable>", True, True

        if not sweep["ok"]:
            # A sandbox process survived SIGKILL, or files could not be
            # removed; do not run anything else in a dirty sandbox. Exiting
            # makes the container restart.
            print("sweep failed; exiting", file=sys.stderr, flush=True)
            loop.call_later(0.5, os._exit, 1)
        status = report.get("status")
        if left:
            stopped_by, reason = "cancelled", "Stopped: the caller left before the run ended."
        else:
            stopped_by, reason = stop_reason(status, timed_out, timeout,
                                             report.get("cpu_seconds"), report.get("oom_kills"))
        result = {
            "exit_code": status,
            "timed_out": timed_out,
            "stdout": out.decode("utf-8", "replace"),
            "stderr": err.decode("utf-8", "replace"),
            "truncated": out_trunc or err_trunc,
            "stopped_by": stopped_by,
            "reason": reason,
        }
        if report.get("cpu_seconds") is not None:
            result["cpu_seconds"] = report["cpu_seconds"]
        if waited >= 1:
            result["queued_seconds"] = round(waited, 1)
        return result


launcher: Launcher = None


# What tools/list tells the model. Not a docstring: it names this server's limits.
RUN_PYTHON_DESCRIPTION = f"""\
Run a Python 3 snippet in a sandbox and return its exit code, stdout and stderr.

The sandbox has the standard library only, no network access, no persistent
files (each run starts in an empty directory that is wiped afterwards), and
limits: the time limit, the same amount of CPU time, {MEMORY_LIMIT_MIB} MiB of memory per
process, files up to {FILE_SIZE_LIMIT_MIB} MiB, and {MAX_OUTPUT} bytes of stdout and of stderr
(the rest is left out and truncated is true). When a limit ends the run,
stopped_by names it ("time", "cpu", "memory" or "file_size") and reason says so
in words; reason can also explain an exit by signal. cpu_seconds is the CPU
time the run used. Runs are queued one at a time; a call that waited for
others has queued_seconds. Print what you want to see; the value of the last
expression is not returned.

Args:
    code: Python source to execute (at most 64 KiB).
    timeout_seconds: wall-clock limit, 1-{MAX_TIMEOUT} seconds (default {DEFAULT_TIMEOUT}). A longer
        one is cut to {MAX_TIMEOUT}, and the result then has timeout_limit_seconds.
"""


async def _watch_caller(ctx: Context, gone: asyncio.Event) -> None:
    """Set ``gone`` once the HTTP connection of this call has closed.

    A client that cancels the call is handled by the MCP SDK, which cancels
    this call; one that just goes away (its process ended, its connection
    dropped) is not, so check the connection itself. Under uvicorn, a closed
    connection makes every later ``receive`` return ``http.disconnect`` at
    once, which is what ``Request.is_disconnected`` looks for."""
    try:
        request = ctx.request_context.request
    except (AttributeError, ValueError):
        return
    if request is None or not hasattr(request, "is_disconnected"):
        return
    while not await request.is_disconnected():
        await asyncio.sleep(CLIENT_CHECK_INTERVAL)
    gone.set()


async def _tell_queued(ctx: Context, ahead: int) -> None:
    """A progress notification for a call that has to wait. Sent only if the
    client asked for progress (a progressToken); a failure to send is no
    reason to fail the call."""
    try:
        await asyncio.wait_for(ctx.report_progress(
            0, message=f"Queued: {ahead} run(s) ahead of this one; runs go one at a time."), 5)
    except Exception:
        pass


@mcp.tool(description=RUN_PYTHON_DESCRIPTION)
async def run_python(code: str, timeout_seconds: int = DEFAULT_TIMEOUT, ctx: Context = None) -> dict:
    if len(code.encode("utf-8", "surrogatepass")) > MAX_CODE:
        return {"exit_code": None, "timed_out": False, "stdout": "",
                "stderr": f"code is larger than {MAX_CODE} bytes", "truncated": False}
    timeout = max(1, min(int(timeout_seconds), MAX_TIMEOUT))
    if ctx is None:
        result = await launcher.run(code, timeout)
    else:
        gone = asyncio.Event()
        watcher = asyncio.ensure_future(_watch_caller(ctx, gone))
        try:
            result = await launcher.run(code, timeout, gone=gone,
                                        on_queued=lambda ahead: _tell_queued(ctx, ahead))
        finally:
            watcher.cancel()
        if result is None:          # the caller has gone; nobody reads this
            return {"exit_code": None, "timed_out": False, "stdout": "", "stderr": "",
                    "truncated": False, "stopped_by": "cancelled",
                    "reason": "The caller left before the run ended."}
    if timeout_seconds > MAX_TIMEOUT:
        # a field of its own: stderr stays what the snippet wrote
        result["timeout_limit_seconds"] = timeout
    return result


def main() -> None:
    global launcher
    if os.getuid() == 0:
        sys.exit("server.py must be started by launcher.py, not as root")
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        sys.exit("prctl(PR_SET_DUMPABLE) failed")
    # Fail closed: no token, no server. Popped so nothing inherits it.
    try:
        token = token_from_env(pop=True)
        legacy_token = legacy_token_from_env(pop=True)
    except RuntimeError as e:
        sys.exit(str(e))
    launcher = Launcher(int(os.environ.pop("LAUNCHER_FD")))
    app = mcp.streamable_http_app()
    app.add_middleware(BearerAuthMiddleware, token=token, legacy_token=legacy_token)
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
