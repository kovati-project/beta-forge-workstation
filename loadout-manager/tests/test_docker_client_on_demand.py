"""
The Docker client is made when it is needed, not at import, and is tried again
after a failure; reads wait READ_TIMEOUT_S for the daemon, not docker-py's 60 s
(api/runtime.py shared_client, _client).

The tests with a ``daemon`` use docker-py itself (skipped when it is not
installed) against a socket of their own in a temp directory, never the host's
Docker.
"""

import asyncio
import contextlib
import importlib
import importlib.machinery
import importlib.util
import json
import shutil
import socketserver
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace

import pytest

API_DIR = Path(__file__).resolve().parents[1] / "api"
WAIT = 10       # seconds: only reached when something is wrong
NAME = "vllm-embed"
CID = "c" * 64


@pytest.fixture
def mods(api, monkeypatch):
    """The API with no client yet: services and stack use the shared one."""
    from api import runtime, services, stack
    monkeypatch.setattr(services, "docker_client", None)
    monkeypatch.setattr(stack, "docker_client", None)
    monkeypatch.setattr(runtime, "CONNECT_RETRY_S", 0, raising=False)
    monkeypatch.setitem(services.SERVICE_MAP, NAME, NAME)
    return SimpleNamespace(api=api, client=api.client, runtime=runtime,
                           services=services, stack=stack)


def _container(status="running"):
    return SimpleNamespace(
        id=CID, name=NAME, status=status,
        attrs={"Config": {"Image": "x:1"}, "Image": "sha256:x", "State": {"Status": status}},
        reload=lambda: None, start=lambda: None, stop=lambda **_kw: None,
        logs=lambda **_kw: b"")


class _Host:
    """docker.from_env() of a daemon that can go away and come back."""

    def __init__(self):
        self.down = True
        self.calls = []             # (ran on the event loop, keyword arguments)
        self.hold = None            # Event: from_env waits for it
        self.entered = threading.Event()

    def from_env(self, **options):
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        self.calls.append((on_loop, options))
        self.entered.set()
        if self.hold is not None:
            assert self.hold.wait(WAIT)
        if self.down:
            import docker
            raise docker.errors.DockerException("Error while fetching server API version")
        c = _container()

        def listing(all=False, sparse=False, filters=None):
            if sparse:
                return [SimpleNamespace(id=CID, name=None, status=c.status,
                                        attrs={"Names": ["/" + NAME]})]
            return [c]

        return SimpleNamespace(
            containers=SimpleNamespace(list=listing, get=lambda _id: c),
            api=SimpleNamespace(timeout=options.get("timeout"), request=lambda *a, **kw: None),
            close=lambda: None)


@pytest.fixture
def host(mods, monkeypatch):
    h = _Host()
    monkeypatch.setattr(mods.runtime.docker, "from_env", h.from_env)
    return h


# ── not at import ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("module", ["services", "stack"])
def test_importing_does_not_contact_docker(mods, host, module):
    name = f"api.{module}_fresh"
    spec = importlib.util.spec_from_file_location(name, API_DIR / f"{module}.py")
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    assert host.calls == []


# ── down, then back ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("path,found", [
    ("/api/services", lambda body: body[NAME]["status"] == "running"),
    (f"/api/services/{NAME}", lambda body: body["status"] == "running"),
    ("/api/stack/images", lambda body: body["images"][0]["service"] == NAME),
])
def test_reads_work_again_once_docker_is_back(mods, host, path, found):
    r = mods.client.get(path)
    assert r.status_code == 503
    assert r.json()["detail"]["message"].startswith("Docker cannot be queried")

    host.down = False
    r = mods.client.get(path)
    assert r.status_code == 200, r.text
    assert found(r.json())


@pytest.mark.parametrize("action", ["start", "stop"])
def test_service_control_comes_back(mods, host, action):
    path = f"/api/services/{NAME}/{action}"
    assert mods.client.post(path).status_code == 503
    host.down = False
    r = mods.client.post(path)
    assert r.status_code != 503, r.text


def test_the_client_is_made_once_and_kept(mods, host):
    host.down = False
    first = mods.services.get_client()
    assert mods.stack.get_client() is first
    assert mods.client.get("/api/services").status_code == 200
    assert len(host.calls) == 1


def test_a_failure_is_answered_again_for_a_short_while(mods, host, monkeypatch):
    import docker
    monkeypatch.setattr(mods.runtime, "CONNECT_RETRY_S", 60)
    for _ in range(3):
        with pytest.raises(docker.errors.DockerException):
            mods.services.get_client()
        with pytest.raises(mods.runtime.DockerUnavailable):
            mods.runtime._client()
    assert len(host.calls) == 1

    monkeypatch.setattr(mods.runtime, "CONNECT_RETRY_S", 0)
    host.down = False
    assert mods.services.get_client() is not None
    assert len(host.calls) == 2


def test_the_pause_is_a_few_seconds_at_most():
    from api import runtime
    assert 0 < runtime.CONNECT_RETRY_S <= 5


# ── one attempt for many requests ────────────────────────────────────────────

def _outcomes(futures):
    return [type(f.exception(timeout=WAIT)).__name__ for f in futures]


def test_callers_share_the_first_attempt(mods, host, monkeypatch):
    host.hold = threading.Event()
    with ThreadPoolExecutor(8) as pool:
        futures = [pool.submit(mods.services.get_client) for _ in range(8)]
        assert host.entered.wait(WAIT)
        time.sleep(0.2)             # the others reach the lock
        assert len(host.calls) == 1
        monkeypatch.setattr(mods.runtime, "CONNECT_RETRY_S", 60)
        host.hold.set()
        assert _outcomes(futures) == ["DockerException"] * 8
    assert len(host.calls) == 1


@pytest.mark.parametrize("call", ["shared", "own"])
def test_while_one_tries_again_the_others_are_answered_at_once(mods, host, call):
    connect = mods.services.get_client if call == "shared" else mods.runtime._client
    with pytest.raises(Exception):
        connect()
    host.hold = threading.Event()
    host.entered.clear()
    with ThreadPoolExecutor(2) as pool:
        retrying = pool.submit(connect)
        assert host.entered.wait(WAIT)
        # would wait for the hold, and fail on it, if it tried or queued too
        with pytest.raises(Exception):
            pool.submit(connect).result(timeout=WAIT / 2)
        assert not retrying.done()
        host.hold.set()
        assert retrying.exception(timeout=WAIT) is not None
    assert len(host.calls) == 2


# ── never on the event loop ──────────────────────────────────────────────────

@pytest.mark.anyio
@pytest.mark.parametrize("method,path", [
    ("GET", "/api/services"),
    ("GET", f"/api/services/{NAME}"),
    ("POST", f"/api/services/{NAME}/start"),
    ("POST", f"/api/services/{NAME}/stop"),
    ("GET", f"/api/services/{NAME}/logs"),
    ("GET", "/api/stack/images"),
    ("POST", "/api/stack/update"),
    ("GET", "/api/operations/services"),
])
async def test_connecting_is_not_done_on_the_event_loop(mods, host, async_client, method, path):
    r = await asyncio.wait_for(async_client.request(method, path), WAIT)
    assert r.status_code == 503, r.text
    assert host.calls and not any(on_loop for on_loop, _ in host.calls)


# ── unknown is never "not there" ─────────────────────────────────────────────

def test_an_unreachable_docker_is_not_an_absent_container(mods, host):
    import docker
    with pytest.raises(docker.errors.DockerException):
        mods.services._sdk_find(NAME)
    from api import switch_steps
    assert switch_steps._remove_legacy_whisper() is not None


@pytest.mark.parametrize("error", ["ReadTimeout", "ConnectionError"])
def test_images_are_503_when_the_list_fails(mods, monkeypatch, error):
    import requests

    def listing(**_kw):
        raise getattr(requests, error)("UnixHTTPConnectionPool: /var/run/docker.sock")

    monkeypatch.setattr(mods.stack, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=listing)))
    r = mods.client.get("/api/stack/images")
    assert r.status_code == 503
    assert r.json()["detail"]["message"].startswith("Docker cannot be queried")
    assert "docker.sock" not in r.text


def test_start_up_does_not_wait_long_for_docker(lm, monkeypatch):
    """The two questions the API asks before it listens (main.py startup)."""
    import subprocess
    from api import hostpath
    limits = []

    def run(cmd, **kwargs):
        limits.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(lm.main.subprocess, "run", run)
    hostpath.apply()
    assert lm.main._running_containers() is None
    assert len(limits) == 2 and max(limits) <= 10


def test_the_exec_of_the_network_page_has_the_read_limit(mods, monkeypatch):
    """It follows the container state: docker can answer that and hang on exec."""
    from api import runtime, secrets
    limits = []

    async def run(argv, stdin=None, env=None, timeout=None):
        if argv[0] == "docker":
            limits.append(timeout)
        return 124, ""

    async def states(names=None):
        return {"caddy": {"status": "running"}}

    monkeypatch.setattr(secrets, "_run", run)
    monkeypatch.setattr(runtime, "container_states", states)
    monkeypatch.setattr(runtime, "READ_TIMEOUT_S", 7)
    body = mods.client.get("/api/network").json()
    assert limits == [7]
    assert "timed out after 7s" in body["routes_reason"]


# ── docker-py against a socket of our own ────────────────────────────────────

_INSPECT = {"Id": CID, "Name": "/" + NAME, "Image": "sha256:x",
            "State": {"Status": "running"}, "Config": {"Image": "x:1", "Tty": False}}


class _Request(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def _send(self, status, body=None):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def _answer(self):
        daemon = self.server
        path = self.path.split("?")[0]
        daemon.requests.append((self.command, path))
        if daemon.hung:
            daemon.release.wait(WAIT * 3)
            self.close_connection = True
            return
        time.sleep(daemon.delay.get(self.command, 0))
        if self.command != "GET":
            self._send(204)
        elif path.endswith("/version"):
            self._send(200, {"ApiVersion": "1.45", "Version": "test"})
        elif path.endswith("/containers/json"):
            self._send(200, [{"Id": CID, "Names": ["/" + NAME], "State": "running"}])
        elif path.endswith("/logs"):
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            time.sleep(daemon.log_pause)
            self.wfile.write(b"\x01\0\0\0" + (5).to_bytes(4, "big") + b"late\n")
            self.close_connection = True
        elif path.endswith("/events"):
            self._send(200, {"status": "oom"})
        else:
            self._send(200, _INSPECT)

    def do_GET(self):
        self._answer()

    do_POST = do_DELETE = do_GET


class _Daemon(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 128        # many clients at once

    def __init__(self, path):
        super().__init__(path, _Request)
        self.requests = []
        self.hung = False
        self.release = threading.Event()
        self.delay = {}             # method -> seconds before the answer
        self.log_pause = 0

    def handle_error(self, request, client_address):
        pass                        # a client that stopped waiting


@contextlib.contextmanager
def _real_docker_modules():
    """docker-py in place of conftest's stub, for one test."""
    def mine():
        return [n for n in sys.modules if n.split(".")[0] == "docker"]

    stub = {n: sys.modules.pop(n) for n in mine()}
    try:
        yield importlib.import_module("docker")
    finally:
        for n in mine():
            del sys.modules[n]
        sys.modules.update(stub)


@pytest.fixture
def daemon(mods, monkeypatch):
    if not hasattr(socketserver, "UnixStreamServer"):
        pytest.skip("no unix sockets")
    if importlib.machinery.PathFinder.find_spec("docker") is None:
        pytest.skip("docker-py is not installed")
    directory = tempfile.mkdtemp(prefix="dkr-")     # a socket path has to be short
    try:
        server = _Daemon(f"{directory}/d.sock")
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            # everything from_env reads: it must only ever find this socket
            monkeypatch.setenv("DOCKER_HOST", f"unix://{directory}/d.sock")
            monkeypatch.setenv("DOCKER_CONFIG", directory)
            for name in ("DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_CONTEXT"):
                monkeypatch.delenv(name, raising=False)
            with _real_docker_modules() as docker:
                for module in (mods.runtime, mods.services, mods.stack):
                    monkeypatch.setattr(module, "docker", docker)
                # bound at import, from the stub
                monkeypatch.setattr(mods.runtime, "_DockerException",
                                    docker.errors.DockerException, raising=False)
                monkeypatch.setattr(mods.services, "_DOCKER_DOWN",
                                    (docker.errors.DockerException, OSError))
                monkeypatch.setattr(mods.runtime, "READ_TIMEOUT_S", 0.4, raising=False)
                monkeypatch.setattr(mods.runtime, "ACTION_TIMEOUT_S", 8, raising=False)
                server.docker = docker
                yield server
        finally:
            server.release.set()
            server.shutdown()
            server.server_close()
    finally:
        shutil.rmtree(directory)


def test_importing_does_not_open_the_socket(daemon):
    for module in ("services", "stack"):
        name = f"api.{module}_on_a_socket"
        spec = importlib.util.spec_from_file_location(name, API_DIR / f"{module}.py")
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
    assert daemon.requests == []


@pytest.mark.parametrize("path", ["/api/services", f"/api/services/{NAME}",
                                  "/api/stack/images", "/api/operations/services"])
def test_a_hung_daemon_is_503_after_the_read_limit(mods, daemon, path):
    daemon.hung = True
    began = time.monotonic()
    r = mods.client.get(path)
    assert r.status_code == 503, r.text
    assert time.monotonic() - began < 5
    daemon.hung = False
    assert mods.client.get(path).status_code == 200


def test_a_read_that_timed_out_leaves_the_client_usable(mods, daemon):
    client = mods.services.get_client()
    assert client.containers.list()
    daemon.hung = True
    began = time.monotonic()
    with pytest.raises(OSError):            # requests' ReadTimeout
        client.containers.list()
    assert time.monotonic() - began < 5
    assert mods.client.get("/api/services").status_code == 503
    daemon.hung = False
    assert mods.services.get_client() is client
    assert [c.name for c in client.containers.list()] == [NAME]


@pytest.mark.parametrize("act", [
    lambda c: c.start(),
    lambda c: c.stop(),
    lambda c: c.stop(timeout=1),
    lambda c: c.restart(),
    lambda c: c.remove(force=True),
], ids=["start", "stop", "stop with a grace", "restart", "remove"])
def test_actions_wait_longer_than_reads(mods, daemon, act):
    container = mods.services._sdk_find(NAME)       # as the start and stop routes do
    daemon.delay = {"POST": 1, "DELETE": 1, "GET": 1}
    act(container)
    with pytest.raises(OSError):
        container.reload()


def test_a_followed_log_may_be_silent_for_longer_than_a_read(mods, daemon):
    daemon.log_pause = 1
    container = mods.services._sdk_find(NAME)
    assert list(container.logs(stream=True, follow=True)) == [b"late\n"]


def test_a_request_made_without_a_limit_keeps_none(mods, daemon):
    client = mods.services.get_client()
    daemon.delay = {"GET": 1}
    assert list(client.events(decode=True)) == [{"status": "oom"}]


@pytest.mark.parametrize("read", [
    lambda runtime: runtime.container_states(),
    lambda runtime: runtime.container_logs(NAME, 10),
    lambda runtime: runtime.docker_version(),
], ids=["states", "logs", "version"])
@pytest.mark.anyio
async def test_the_other_reads_have_the_same_limit(mods, daemon, read):
    daemon.hung = True
    began = time.monotonic()
    with pytest.raises(mods.runtime.DockerUnavailable) as failed:
        await asyncio.wait_for(read(mods.runtime), WAIT)
    assert time.monotonic() - began < 5
    assert failed.value.answer.endswith("timed out")
