"""
The health checks of mcp-filesystem, mcp-fetch, mcp-browser and mcp-code-exec in
docker/compose.agentic.yml: each makes a real call (initialize, then tools/list)
through to the program behind the server's proxy, so a program that hangs makes
the container unhealthy, where a check that only connects would pass.

The commands are taken from `docker compose config` (the compose file as Docker
reads it, anchors resolved) and run here, not in a container, against stand-ins:
the real proxies (fetch/mcp_proxy_auth.py, browser/auth-proxy.mjs) in front of a
working and of a hung program (tests/mcp_stand_in.py), and for mcp-code-exec,
which has no proxy, a working and a hung server. Each check must say healthy or
unhealthy within the timeout compose gives it.

Needs the docker CLI (only to read the compose file), node, mcp and mcp-proxy;
skipped without them, except in CI.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

MCP = Path(__file__).resolve().parents[1]
REPO = MCP.parents[1]
COMPOSE = REPO / "docker" / "compose.agentic.yml"
STAND_IN = Path(__file__).resolve().parent / "mcp_stand_in.py"
WORKING_STDIO = MCP / "fetch" / "tests" / "stub_server.py"
PROXY_AUTH = MCP / "fetch" / "mcp_proxy_auth.py"
BROWSER_PROXY = MCP / "browser" / "auth-proxy.mjs"
COMMON = MCP / "common"

DOCKER = shutil.which("docker.exe" if os.name == "nt" else "docker")
NODE = shutil.which("node")
TOKEN = "t0ken-" + "a1b2c3d4" * 6
PORTS = {"mcp-filesystem": "3100", "mcp-fetch": "3103", "mcp-browser": "3101", "mcp-code-exec": "3102"}

if not os.environ.get("CI"):
    pytestmark = pytest.mark.skipif(DOCKER is None or NODE is None, reason="needs docker (the CLI) and node")
    pytest.importorskip("mcp_proxy")


def _seconds(value):
    """A compose duration as `docker compose config` writes it: 10s, 1m0s."""
    total, number = 0.0, ""
    for ch in value:
        if ch.isdigit() or ch == ".":
            number += ch
        else:
            total += float(number) * {"h": 3600, "m": 60, "s": 1}[ch]
            number = ""
    return total


@pytest.fixture(scope="module")
def checks():
    env = dict(os.environ, MCP_AUTH_TOKEN="x" * 32)
    r = subprocess.run([DOCKER, "compose", "-f", str(COMPOSE), "--profile", "code-exec", "config", "--format", "json"],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    services = json.loads(r.stdout)["services"]
    return {name: services[name]["healthcheck"] for name in PORTS}


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_listening(proc, port):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"stand-in exited early:\n{proc.stdout.read()}")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            time.sleep(0.05)
    pytest.fail("stand-in did not start")


def _clean_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("MCP_AUTH_TOKEN", "MCP_LEGACY_TOKEN", "MCP_ACCEPT_LEGACY_TOKEN")}
    env.update(extra)
    return env


def _start(service, hung, record=None, alive_port=None):
    """The server of `service` on a free port, in front of a working or a hung program.
    With `record` (a file), mcp-browser and mcp-code-exec get a program that opens a
    session, never answers tools/list, and writes each DELETE to that file.
    With `alive_port`, the hung stdio program of mcp-filesystem and mcp-fetch listens
    on that port for as long as it runs.

    Returns (process, port).
    """
    port = _free_port()
    env = _clean_env(MCP_AUTH_TOKEN=TOKEN, PYTHONPATH=str(COMMON))
    if service in ("mcp-filesystem", "mcp-fetch"):                 # mcp_proxy_auth.py and a stdio server
        program = [sys.executable, str(STAND_IN), "stdio-hung"] if hung else [sys.executable, str(WORKING_STDIO)]
        if hung and alive_port:
            program += ["--port", str(alive_port)]
        cmd = [sys.executable, str(PROXY_AUTH), "--host", "127.0.0.1", "--port", str(port), "--", *program]
        wait = [port, alive_port] if hung and alive_port else [port]
    elif service == "mcp-browser":                                # auth-proxy.mjs and an HTTP server
        upstream = _free_port()
        program = ["http-stuck", str(record)] if record else ["http-hung" if hung else "http"]
        cmd = [NODE, str(BROWSER_PROXY), "--listen-port", str(port), "--upstream-port", str(upstream), "--",
               sys.executable, str(STAND_IN), *program]
        wait = [port, upstream]
    else:                                                         # server.py: no proxy
        program = ["http-stuck", str(record)] if record else ["http-hung" if hung else "http", "--auth"]
        cmd = [sys.executable, str(STAND_IN), *program, "--port", str(port)]
        wait = [port]
    proc = _popen(cmd, env=env)
    try:
        for p in wait:
            _wait_listening(proc, p)
    except BaseException:                                         # Ctrl-C or a failure: no test will stop it
        _stop(proc)
        raise
    return proc, port


def _popen(cmd, **kwargs):
    """Start `cmd` as the first process of a group of its own, so that _stop can end
    everything it starts as well (the proxies start the program behind them)."""
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kwargs)


def _leader_exited(proc):
    """Whether `proc` has exited, without reaping it: until it is reaped its pid, and
    so its group id, cannot go to another process."""
    try:
        return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    except ChildProcessError:                                # already reaped
        return True


def _stop(proc, grace=3):
    """End `proc` (started by _popen) and every process it started.

    POSIX: SIGTERM to its group, up to `grace` seconds for `proc` to end, then SIGKILL
    to the group, for what is left. `proc` is reaped only after that, so the group id
    is still ours when it is signalled.
    Windows: taskkill /T /F ends the tree under `proc` (console programs have no
    softer stop); `proc` is killed itself if it is still there after `grace` seconds.
    While `proc` is not closed its pid cannot go to another process.
    """
    if proc.returncode is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            try:
                proc.wait(grace)
            except subprocess.TimeoutExpired:
                proc.kill()
        else:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except (ProcessLookupError, PermissionError):  # the group is gone
                    break
                if sig == signal.SIGTERM:
                    deadline = time.monotonic() + grace
                    while not _leader_exited(proc) and time.monotonic() < deadline:
                        time.sleep(0.05)
    proc.wait(10)
    proc.stdout.close()


def _run_check(check, port, token=TOKEN):
    """Run the compose health check against 127.0.0.1:`port`: (exit code, output, seconds)."""
    test = check["test"]
    assert test[0] == "CMD"
    interpreter = {"python3": sys.executable, "node": NODE}[test[1]]
    argv = [interpreter, *test[2:-1], str(port)]
    start = time.monotonic()
    r = subprocess.run(argv, capture_output=True, text=True, env=_clean_env(MCP_AUTH_TOKEN=token),
                       timeout=_seconds(check["timeout"]) + 20)
    return r.returncode, r.stdout + r.stderr, time.monotonic() - start


def test_each_server_has_a_check_that_makes_a_real_call(checks):
    for service, port in PORTS.items():
        check = checks[service]
        assert check["test"][0] == "CMD"
        assert check["test"][-1] == port, service          # its own port, inside the container
        assert "tools/list" in check["test"][-2], service
        # Unhealthy after a minute and a half at most; nothing restarts it (no autoheal here).
        assert _seconds(check["interval"]) * check["retries"] <= 90
        assert _seconds(check["timeout"]) <= 10
    # one script for the three python images
    assert len({checks[s]["test"][-2] for s in ("mcp-filesystem", "mcp-fetch", "mcp-code-exec")}) == 1


@pytest.mark.parametrize("service", list(PORTS))
def test_healthy_when_the_server_answers(checks, service):
    proc, port = _start(service, hung=False)
    try:
        code, output, took = _run_check(checks[service], port)
    finally:
        _stop(proc)
    assert code == 0, output
    assert output.startswith("ok: "), output
    assert took < _seconds(checks[service]["timeout"])


@pytest.mark.parametrize("service", list(PORTS))
def test_unhealthy_within_the_timeout_when_the_program_behind_it_hangs(checks, service):
    proc, port = _start(service, hung=True)
    try:
        code, output, took = _run_check(checks[service], port)
        assert proc.poll() is None                           # the server itself still runs
    finally:
        _stop(proc)
    assert code == 1, output
    assert "no tools/list answer within 7 s" in output
    assert took < _seconds(checks[service]["timeout"])


@pytest.mark.parametrize("service", list(PORTS))
def test_unhealthy_when_the_token_is_refused(checks, service):
    proc, port = _start(service, hung=False)
    try:
        code, output, took = _run_check(checks[service], port, token="wrong-" + "0" * 32)
    finally:
        _stop(proc)
    assert code == 1, output
    assert "initialize: HTTP 401" in output
    assert took < _seconds(checks[service]["timeout"])


@pytest.mark.parametrize("service", list(PORTS))
def test_unhealthy_at_once_when_nothing_listens(checks, service):
    code, output, took = _run_check(checks[service], _free_port())
    assert code == 1, output
    assert took < _seconds(checks[service]["timeout"])


# mcp-browser has the node check, mcp-code-exec the python one of the other three.
@pytest.mark.parametrize("service", ["mcp-browser", "mcp-code-exec"])
def test_a_check_that_fails_still_ends_its_session(checks, service, tmp_path):
    record = tmp_path / "deleted"
    record.touch()
    proc, port = _start(service, hung=True, record=record)
    try:
        code, output, took = _run_check(checks[service], port)
    finally:
        _stop(proc)
    assert code == 1, output
    assert "no tools/list answer within 7 s" in output
    assert record.read_text().splitlines() == ["DELETE stuck-session"]
    assert took < _seconds(checks[service]["timeout"])


@pytest.mark.parametrize("service", ["mcp-browser", "mcp-code-exec"])
def test_a_check_that_succeeds_ends_its_session(checks, service):
    """The working stand-ins keep their sessions; a DELETE that ends one is answered 200."""
    proc, port = _start(service, hung=False)
    try:
        code, output, _ = _run_check(checks[service], port)
    finally:
        _stop(proc)
    assert code == 0 and "not ended" not in output, output


def _gone(port, what):
    """Wait up to 10 s until nothing listens on 127.0.0.1:`port` any more."""
    deadline = time.monotonic() + 10
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except OSError:
            return
        assert time.monotonic() < deadline, f"{what} still runs"
        time.sleep(0.1)


def test_stop_ends_what_the_started_process_started():
    """_stop also ends a child of the process it was given, as the program a proxy starts."""
    child = ("import socket, time\n"
             "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen()\n"
             "print(s.getsockname()[1], flush=True)\n"
             "time.sleep(300)\n")
    parent = ("import subprocess, sys, time\n"
              "c = subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdout=subprocess.PIPE, text=True)\n"
              "print(c.stdout.readline().strip(), flush=True)\n"
              "time.sleep(300)\n")
    proc = _popen([sys.executable, "-c", parent, child])
    try:
        port = int(proc.stdout.readline())
        socket.create_connection(("127.0.0.1", port), timeout=5).close()    # the child listens
    finally:
        _stop(proc)
    _gone(port, "the child of the stopped process")


def test_stop_ends_the_hung_stdio_program_behind_the_proxy():
    """mcp starts the stdio program in a session of its own, outside the group _stop
    ends: the hung one must end by itself once the proxy is gone."""
    alive = _free_port()
    proc, _ = _start("mcp-fetch", hung=True, alive_port=alive)
    _stop(proc)
    _gone(alive, "the stdio-hung program behind the stopped proxy")
