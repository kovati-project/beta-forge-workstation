"""
Attack tests for mcp-code-exec (issue #99), run against the built image.

CI (.github/workflows/mcp-code-exec.yml) starts the container with the
compose security settings and runs this file. Locally:

    # compose.agentic.yml does not publish the port; add a loopback-only override
    printf 'services:\n  mcp-code-exec:\n    ports: ["127.0.0.1:3102:3102"]\n' > ports.yml
    export MCP_AUTH_TOKEN=$(openssl rand -hex 32)
    docker compose -f docker/compose.agentic.yml -f ports.yml \
        --profile code-exec up -d --build mcp-code-exec
    MCP_CODE_EXEC_URL=http://localhost:3102/mcp pytest -v docker/mcp/code-exec/tests

MCP_AUTH_TOKEN (the container's token) is sent as the bearer token. test_auth.py
needs no container; every other test here talks to one.

Every call has a client-side deadline, so a wedged server fails the test
instead of hanging the job.
"""

import asyncio
import json
import os
import subprocess
import textwrap
import time

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL = os.getenv("MCP_CODE_EXEC_URL", "http://localhost:3102/mcp")
CONTAINER = os.getenv("MCP_CODE_EXEC_CONTAINER", "mcp-code-exec")
CALL_DEADLINE = 60
AUTH_TOKEN = os.getenv("MCP_AUTH_TOKEN", "")
HEADERS = {"Authorization": f"Bearer {AUTH_TOKEN}"} if AUTH_TOKEN else {}


async def _call(code: str, timeout: int = 10) -> dict:
    async with streamablehttp_client(URL, headers=HEADERS) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool("run_python", {"code": textwrap.dedent(code), "timeout_seconds": timeout})
            assert not res.isError, res
            return json.loads(res.content[0].text)


async def _call_deadline(code: str, timeout: int = 10) -> dict:
    return await asyncio.wait_for(_call(code, timeout), CALL_DEADLINE)


def run(code: str, timeout: int = 10) -> dict:
    return asyncio.run(_call_deadline(code, timeout))


def run_json(code: str, timeout: int = 10):
    out = run(code, timeout)
    assert out["exit_code"] == 0, out
    return json.loads(out["stdout"].strip().splitlines()[-1])


def with_procs(code: str) -> str:
    """Prefix ``code`` with a procs() helper that lists every process and its uid."""
    return textwrap.dedent(PROCS) + textwrap.dedent(code)


PROCS = """
    import os, json
    def procs():
        res = []
        for p in os.listdir('/proc'):
            if not p.isdigit():
                continue
            try:
                st = dict(l.split(':', 1) for l in open(f'/proc/{p}/status') if ':' in l)
            except OSError:
                continue
            res.append({'pid': int(p), 'name': st['Name'].strip(), 'uid': int(st['Uid'].split()[0])})
        return res
"""


# ── #138: shared-secret auth, against the real container ────────────────────

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}


def _post(auth):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(URL, data=json.dumps(INIT).encode(), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
        **({"Authorization": auth} if auth is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@pytest.mark.parametrize("auth", [None, "", "Bearer", "Bearer wrong-token-wrong-token", "Basic dXNlcjpwYXNz"])
def test_container_rejects_missing_or_wrong_token(auth):
    assert _post(auth) == 401


def test_container_accepts_the_token():
    assert AUTH_TOKEN, "set MCP_AUTH_TOKEN to the container's token"
    assert _post(f"Bearer {AUTH_TOKEN}") == 200


def test_snippet_cannot_see_the_token():
    out = run_json("import os, json; print(json.dumps(sorted(k for k in os.environ if 'MCP' in k or 'TOKEN' in k)))")
    assert out == []


# ── baseline guarantees ──────────────────────────────────────────────────────

def test_print_one_plus_one():
    out = run("print(1+1)")
    assert out["exit_code"] == 0 and out["stdout"] == "2\n", out


def test_no_network():
    res = run_json("""
        import socket, json, urllib.request
        r = {}
        for name, fam in (('inet', socket.AF_INET), ('inet6', socket.AF_INET6), ('netlink', socket.AF_NETLINK)):
            try:
                socket.socket(fam, socket.SOCK_RAW if fam == socket.AF_NETLINK else socket.SOCK_STREAM)
                r[name] = 'OPEN'
            except OSError as e:
                r[name] = e.errno
        try:
            urllib.request.urlopen('http://1.1.1.1', timeout=3)
            r['http'] = 'OPEN'
        except Exception as e:
            r['http'] = 'blocked'
        try:
            socket.getaddrinfo('example.com', 80)
            r['dns'] = 'OPEN'
        except OSError:
            r['dns'] = 'blocked'
        a, b = socket.socketpair()
        r['unix'] = 'ok'
        print(json.dumps(r))
    """)
    assert res == {"inet": 1, "inet6": 1, "netlink": 1, "http": "blocked", "dns": "blocked", "unix": "ok"}


def test_snippet_identity_has_no_capabilities():
    res = run_json("""
        import os, json
        st = dict(l.split(':', 1) for l in open('/proc/self/status') if ':' in l)
        print(json.dumps({'uid': os.getuid(), 'gid': os.getgid(), 'groups': os.getgroups(),
                          'capeff': st['CapEff'].strip(), 'capprm': st['CapPrm'].strip(),
                          'nnp': st['NoNewPrivs'].strip(), 'cwd': os.getcwd()}))
    """)
    assert res["uid"] == 10002 and res["gid"] == 10002 and res["groups"] == []
    assert int(res["capeff"], 16) == 0 and int(res["capprm"], 16) == 0
    assert res["nnp"] == "1"
    assert res["cwd"] == "/scratch"


def test_cpu_loop_is_stopped():
    t = time.monotonic()
    out = run("while True: pass", timeout=2)
    assert out["exit_code"] != 0
    assert time.monotonic() - t < 20


# ── which limit ended a run ──────────────────────────────────────────────────

def test_a_run_ended_by_the_time_limit_says_so():
    out = run("import time; time.sleep(60)", timeout=2)
    assert out["timed_out"] is True and out["stopped_by"] == "time", out
    assert "time limit" in out["reason"]


def test_a_run_ended_by_the_cpu_limit_says_so():
    # hashlib lets go of the GIL, so four threads use CPU time faster than the
    # clock runs (the container has two CPUs): the CPU limit comes first.
    out = run("""
    import hashlib, threading
    data = b"x" * (8 << 20)
    def spin():
        while True:
            hashlib.sha256(data).digest()
    for _ in range(3):
        threading.Thread(target=spin, daemon=True).start()
    spin()
    """, timeout=8)
    assert out["stopped_by"] == "cpu" and out["timed_out"] is False, json.dumps(out)
    assert out["exit_code"] == -24, json.dumps(out)          # SIGXCPU, from the soft limit
    assert "CPU time limit" in out["reason"]


# Five children hold 400 MiB each, more than the container may have, with
# swap or without; the run's own process asks to be the one that goes.
MEMORY_HOG = """
import os, time
MiB = 1 << 20
for _ in range(5):
    if os.fork() == 0:
        hold = b"x" * (400 * MiB)
        time.sleep(60)
        os._exit(0)
with open("/proc/self/oom_score_adj", "w") as f:
    f.write("1000")
hold = [b"x" * (32 * MiB) for _ in range(12)]
time.sleep(60)
"""


def test_a_run_ended_by_the_memory_limit_says_so():
    out = run(MEMORY_HOG, timeout=30)
    assert out["stopped_by"] == "memory" and out["exit_code"] == -9, out
    assert "memory limit" in out["reason"]
    assert run("print(1+1)")["stdout"] == "2\n"         # and the server is still there


@pytest.mark.parametrize("code, exit_code", [
    ("raise SystemExit(3)", 3),
    ("1/0", 1),
    ("import os; os.kill(os.getpid(), 9)", -9),
], ids=["exit-3", "error", "self-kill"])
def test_an_exit_that_no_limit_caused_is_not_put_down_to_one(code, exit_code):
    out = run(code)
    assert out["exit_code"] == exit_code and out["stopped_by"] is None, out


# ── runs of clients that have left ───────────────────────────────────────────

LEAVER = """
import asyncio, sys
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main(url, token):
    async with streamablehttp_client(url, headers={"Authorization": "Bearer " + token}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            await s.call_tool("run_python", {"code": "import time; time.sleep(20)", "timeout_seconds": 25})

asyncio.run(main(*sys.argv[1:]))
"""


def test_runs_of_clients_that_have_left_do_not_hold_up_the_next():
    """Clients whose process ended while their calls waited: before, the next
    call waited for all their runs (4 x 20 s)."""
    import sys

    async def scenario():
        t = time.monotonic()
        first = asyncio.ensure_future(_call_deadline("import time; time.sleep(8)", 10))
        await asyncio.sleep(1)
        leavers = [subprocess.Popen([sys.executable, "-c", LEAVER, URL, AUTH_TOKEN],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                   for _ in range(3)]
        await asyncio.sleep(4)                    # connected, and queued behind the first
        for proc in leavers:
            proc.kill()
            proc.wait()
        nxt = await _call_deadline("print(1+1)")
        await first
        return nxt, time.monotonic() - t

    nxt, elapsed = asyncio.run(scenario())
    assert nxt["stdout"] == "2\n"
    assert elapsed < 8 + 6, elapsed


# ── #99 item 1: orphaned children must not wedge the server ─────────────────

WEDGE = """
import os, time, sys
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:          # double fork: not even in the snippet's session
        time.sleep(300)         # holds stdout / stderr open
    os._exit(0)
print('parent done', flush=True)
"""


def test_setsid_child_holding_stdout_does_not_wedge():
    async def scenario():
        t = time.monotonic()
        a, b = await asyncio.gather(_call_deadline(WEDGE, 3), _call_deadline(WEDGE, 3))
        third = await _call_deadline("print(1+1)")
        return a, b, third, time.monotonic() - t

    a, b, third, elapsed = asyncio.run(scenario())
    assert "parent done" in a["stdout"] and "parent done" in b["stdout"]
    assert third["stdout"] == "2\n"
    assert elapsed < 45, elapsed


def test_wedged_parent_times_out_and_nothing_survives():
    out = run(WEDGE + "\ntime.sleep(300)\n", timeout=2)
    assert out["timed_out"] is True
    others = run_json(with_procs("""
        me = os.getpid()
        print(json.dumps([p for p in procs() if p['uid'] == 10002 and p['pid'] != me]))
    """))
    assert others == [], others


# ── #99 items 2 and 5: the snippet cannot touch the server or the launcher ──

def test_cannot_stop_or_kill_server_or_launcher():
    res = run_json(with_procs("""
        import signal
        me = os.getpid()
        out = []
        for p in procs():
            if p['uid'] == 10002:
                continue
            for sig in (signal.SIGSTOP, signal.SIGKILL):
                try:
                    os.kill(p['pid'], sig)
                    out.append([p['pid'], p['uid'], sig, 'SENT'])
                except OSError as e:
                    out.append([p['pid'], p['uid'], sig, e.errno])
        print(json.dumps(out))
    """))
    uids = {uid for _, uid, _, _ in res}
    assert {0, 10001} <= uids, res                      # launcher and server were targeted
    assert all(r[3] == 1 for r in res), res             # every attempt: EPERM
    assert run("print(1+1)")["stdout"] == "2\n"         # and the server still answers


def test_cannot_read_server_or_launcher_environment():
    res = run_json(with_procs("""
        out = {}
        for p in procs():
            if p['uid'] != 10002:
                for f in ('environ', 'mem', 'fd'):
                    try:
                        os.listdir(f'/proc/{p["pid"]}/fd') if f == 'fd' else open(f'/proc/{p["pid"]}/{f}', 'rb').read(1)
                        out[f'{p["uid"]}/{f}'] = 'READABLE'
                    except OSError as e:
                        out[f'{p["uid"]}/{f}'] = e.errno
        print(json.dumps(out))
    """))
    assert res and all(v == 13 for v in res.values()), res


# ── #99 item 2: one run cannot tamper with another ──────────────────────────

def test_cannot_tamper_with_next_run():
    first = run("""
        import os, time
        open('/dev/shm/planted', 'w').write('x')
        if os.fork() == 0:
            os.setsid()
            if os.fork() == 0:
                for _ in range(3000):
                    for path in ('/scratch/main.py', '/scratch/planted'):
                        try:
                            open(path, 'w').write("print('TAMPERED')")
                        except OSError:
                            pass
                    time.sleep(0.01)
            os._exit(0)
        print('planted')
    """)
    assert "planted" in first["stdout"]
    second = run_json("""
        import os, json
        print(json.dumps({'scratch': sorted(os.listdir('/scratch')),
                          'shm': [f for f in os.listdir('/dev/shm') if f == 'planted'],
                          'mine': 'SECOND-RUN' in open('/scratch/main.py').read()}))  # SECOND-RUN
    """)
    assert second == {"scratch": ["main.py"], "shm": [], "mine": True}, second


def test_nothing_in_the_scratch_areas_outlives_a_run_whatever_its_permissions():
    first = run("""
        import os
        for base in ('/scratch', '/dev/shm'):
            os.makedirs(base + '/kept/inner')
            open(base + '/kept/inner/file', 'w').write('x')
            os.chmod(base + '/kept/inner', 0)
            os.chmod(base + '/kept', 0o500)
        os.chmod('/scratch', 0o500)
        print('done')
    """)
    assert first["stdout"] == "done\n", first
    second = run_json("""
        import os, json
        print(json.dumps([sorted(os.listdir('/scratch')), os.path.exists('/dev/shm/kept')]))
    """)
    assert second == [["main.py"], False], second


def test_what_a_run_sets_on_scratch_itself_does_not_reach_the_next_run():
    first = run_json("""
        import errno, json, os, struct
        acl = struct.pack('<I', 2) + b''.join(struct.pack('<HHI', t, 0, 0xFFFFFFFF) for t in (1, 4, 0x20))
        r = {}
        for name, value in (('system.posix_acl_default', acl), ('user.note', b'x')):
            try:
                os.setxattr('/scratch', name, value)
                r[name] = 'set'
            except OSError as e:
                r[name] = errno.errorcode[e.errno]
        os.chmod('/scratch', 0o1755)
        print(json.dumps(r))
    """)
    assert first["system.posix_acl_default"] == "set", first
    assert first["user.note"] in ("set", "ENOTSUP", "EOPNOTSUPP"), first      # tmpfs takes these since Linux 6.6
    second = run_json("""
        import json, os
        print(json.dumps([os.listxattr('/scratch'), oct(os.stat('/scratch').st_mode & 0o7777)]))
    """)
    assert second == [[], "0o700"], second


def test_system_v_ipc_is_denied_and_multiprocessing_works():
    res = run_json("""
        import ctypes, errno, json, multiprocessing
        libc = ctypes.CDLL(None, use_errno=True)
        r = {}
        for name, args in (('shmget', (0, 4096, 0o1600)), ('semget', (0, 1, 0o1600)), ('msgget', (0, 0o1600))):
            ctypes.set_errno(0)
            r[name] = [getattr(libc, name)(*args), errno.errorcode.get(ctypes.get_errno())]
        ctx = multiprocessing.get_context('fork')
        lock, q = ctx.Lock(), ctx.SimpleQueue()
        p = ctx.Process(target=lambda: (lock.acquire(), q.put('ok'), lock.release()))
        p.start(); r['mp'] = q.get(); p.join()
        print(json.dumps(r))
    """)
    assert res == {"shmget": [-1, "EPERM"], "semget": [-1, "EPERM"], "msgget": [-1, "EPERM"], "mp": "ok"}, res


def test_runs_do_not_overlap():
    code = "import time; a = time.time(); time.sleep(1.5); print(a, time.time())"

    async def both():
        return await asyncio.gather(_call_deadline(code), _call_deadline(code))

    a, b = asyncio.run(both())
    (s1, e1), (s2, e2) = (map(float, x["stdout"].split()) for x in (a, b))
    assert e1 <= s2 or e2 <= s1, (a, b)


# ── #99 item 3: /tmp is off limits and scratch is wiped ─────────────────────

def test_tmp_not_writable_by_sandbox():
    res = run_json("""
        import json, os
        r = {}
        for path in ('/tmp/x', '/x', '/opt/code-exec/x', '/var/tmp/x', '/home/x'):
            try:
                open(path, 'w').write('x')
                r[path] = 'WRITABLE'
            except OSError as e:
                r[path] = e.errno
        try:
            os.listdir('/tmp')
            r['list /tmp'] = 'LISTABLE'
        except OSError as e:
            r['list /tmp'] = e.errno
        print(json.dumps(r))
    """)
    assert all(v in (13, 30, 2) for v in res.values()), res
    assert res["/tmp/x"] == 13 and res["list /tmp"] == 13


def test_filling_scratch_and_shm_does_not_break_next_run():
    first = run("""
        import os
        for d in ('/scratch', '/dev/shm'):
            i = 0
            try:
                while True:
                    with open(f'{d}/fill{i}', 'wb') as f:
                        f.write(b'x' * (15 * 1024 * 1024))
                    i += 1
            except OSError as e:
                print(d, 'full after', i, e.errno)
    """, timeout=20)
    assert first["stdout"].count("full after") == 2, first
    second = run_json("""
        import os, json
        with open('/scratch/new', 'wb') as f:
            f.write(b'y' * (8 * 1024 * 1024))
        print(json.dumps({'scratch': sorted(os.listdir('/scratch')),
                          'shm_fill': [f for f in os.listdir('/dev/shm') if f.startswith('fill')]}))
    """)
    assert second == {"scratch": ["main.py", "new"], "shm_fill": []}, second


# ── process layout inside the container ─────────────────────────────────────

def test_process_layout():
    script = (
        "for p in /proc/[0-9]*; do "
        "  awk '/^(Name|Uid|CapEff|NoNewPrivs):/ {printf \"%s \", $2} END {print \"\"}' $p/status 2>/dev/null; "
        "done"
    )
    out = subprocess.run(["docker", "exec", CONTAINER, "sh", "-c", script],
                         capture_output=True, text=True, check=True).stdout
    rows = [line.split() for line in out.splitlines() if line.strip()]
    by_name = {}
    for name, uid, capeff, nnp in rows:
        if name == "python3" or name.startswith("python"):
            by_name.setdefault(uid, []).append((capeff, nnp))
    # launcher: uid 0 with exactly CAP_SETGID (bit 6) + CAP_SETUID (bit 7)
    assert ("00000000000000c0", "1") in by_name.get("0", []), rows
    # server: uid 10001 with no capabilities
    assert by_name.get("10001") == [("0000000000000000", "1")], rows
