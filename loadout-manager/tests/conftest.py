"""
Shared fixtures for the Loadout Manager tests (gating/switching and api/*).

Nothing here talks to a GPU, a Docker daemon, or the live workstation:

* ``pynvml`` and ``docker`` are replaced with stubs in ``sys.modules`` BEFORE
  ``main`` is imported, so importing the app has no host side effects.
* ``switch_steps._run_in_group`` (what a switch uses for ``docker compose``) and
  ``subprocess.run`` are replaced by a recorder, ``FakeDocker``, that never
  executes anything.
* ``asyncio.sleep`` as seen by ``main`` is replaced so the 3 s GPU-release
  pause costs nothing (and so tests can park a switch mid-transition).
* State/schedule files are redirected into a temp dir; ``/data`` is never touched.

Tests must not depend on the order they run in. Check with
``pytest --order=reverse`` (CI runs it) or ``--order=random``. Before every
test the app's module state is restored (pristine.py) and the scratch host
directory is emptied, so a test starts from a freshly imported app.

What this can NOT prove: that real ``docker compose`` honours the command lines
we assert on, that real NVML reports what the stub reports, or any timing of the
real stack. See docs/validation/TASK-025-026-027-loadout-gating.md.
"""

import asyncio
import atexit
import importlib
import os
import pickle
import random
import shutil
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

import pristine

LM_DIR = Path(__file__).resolve().parents[1]

# Tests change the fake NVML between requests; a reused read (api/gpu.py
# cached_gpu_telemetry, #274) would leak one test's GPUs into the next.
# tests/test_event_loop_274.py turns the cache on where it is under test.
os.environ.setdefault("LOADOUT_GPU_TELEMETRY_TTL", "0")
GIB = 1024 ** 3


# ── YAML ─────────────────────────────────────────────────────────────────────
# The app rightly reads the compose files again after a change, and tests drop its
# caches all the time, so the suite spent most of its time parsing the same few
# texts. Remember what a text parses to: same input, same result, and a fresh
# object each time (unpickled), so one caller's edits never reach another.

_yaml_safe_load = yaml.safe_load
_yaml_parsed = {}       # text -> its pickled document


def _safe_load_once(stream):
    text = stream.read() if hasattr(stream, "read") else stream
    if text not in _yaml_parsed:
        if text is not stream:
            stream.seek(0)      # parse the file itself: an error names it
        _yaml_parsed[text] = pickle.dumps(_yaml_safe_load(stream))      # an error is not kept
    return pickle.loads(_yaml_parsed[text])


yaml.safe_load = _safe_load_once

# ── test order ───────────────────────────────────────────────────────────────
# A test that passes only because of what ran before it is a bug. --order runs
# the collected tests in another order; a shuffle prints its seed so that a
# failure can be repeated.

def pytest_addoption(parser):
    parser.addoption("--order", default="default",
                     help="order to run the tests in: default, reverse, random (new seed) "
                          "or seed:N (repeat a shuffle)")


@pytest.hookimpl(optionalhook=True)     # pytest-xdist's hook
def pytest_configure_node(node):
    # every worker (-n) has to collect in the same order: hand it the one drawn here
    node.workerinput["test_order"] = node.config._test_order


def pytest_configure(config):
    order = getattr(config, "workerinput", {}).get("test_order") \
        or config.getoption("--order", default="default")
    if order == "random":
        order = f"seed:{random.randrange(1_000_000)}"
    if order not in ("default", "reverse") and not (order.startswith("seed:") and order[5:].isdigit()):
        raise pytest.UsageError(f"--order={order}: use default, reverse, random or seed:N")
    config._test_order = order


def pytest_collection_modifyitems(config, items):
    order = config._test_order
    if order == "reverse":
        items.reverse()
    elif order != "default":
        random.Random(int(order[5:])).shuffle(items)


def pytest_terminal_summary(terminalreporter, config):
    if config._test_order != "default":      # printed with -q too, unlike the header
        terminalreporter.write_line(f"tests ran with --order={config._test_order}")


# ── pynvml stub ──────────────────────────────────────────────────────────────

class NvmlConfig:
    """Mutable description of what the fake NVML should report."""

    def __init__(self):
        self.reset()

    def reset(self):
        # 4 x 24 GiB, all free: enough for every profile in profiles.yaml.
        self.devices = [{"total_gb": 24.0, "free_gb": 24.0} for _ in range(4)]
        self.init_error = None       # exception instance raised by nvmlInit
        self.memory_error = None     # exception instance raised by GetMemoryInfo
        self.processes = {}          # gpu index -> [(pid, used_gb)] for per-process queries


NVML = NvmlConfig()


def _build_pynvml_stub() -> types.ModuleType:
    m = types.ModuleType("pynvml")
    m.NVML_TEMPERATURE_GPU = 0

    def nvmlInit():
        if NVML.init_error is not None:
            raise NVML.init_error

    def nvmlShutdown():
        return None

    def nvmlDeviceGetCount():
        return len(NVML.devices)

    def nvmlDeviceGetHandleByIndex(i):
        return i

    def nvmlDeviceGetMemoryInfo(handle):
        if NVML.memory_error is not None:
            raise NVML.memory_error
        d = NVML.devices[handle]
        total = int(d["total_gb"] * GIB)
        free = int(d["free_gb"] * GIB)
        return SimpleNamespace(total=total, free=free, used=total - free)

    def _procs(handle):
        return [SimpleNamespace(pid=pid, usedGpuMemory=int(gb * GIB))
                for pid, gb in NVML.processes.get(handle, [])]

    m.nvmlDeviceGetComputeRunningProcesses = _procs
    m.nvmlDeviceGetGraphicsRunningProcesses = lambda h: []
    m.nvmlInit = nvmlInit
    m.nvmlShutdown = nvmlShutdown
    m.nvmlDeviceGetCount = nvmlDeviceGetCount
    m.nvmlDeviceGetHandleByIndex = nvmlDeviceGetHandleByIndex
    m.nvmlDeviceGetMemoryInfo = nvmlDeviceGetMemoryInfo
    m.nvmlDeviceGetUtilizationRates = lambda h: SimpleNamespace(gpu=0)
    m.nvmlDeviceGetTemperature = lambda h, kind: 40
    m.nvmlDeviceGetPowerUsage = lambda h: 100_000
    m.nvmlDeviceGetPowerManagementLimit = lambda h: NVML.devices[h].get("limit_w", 230) * 1000
    m.nvmlDeviceGetPciInfo = lambda h: SimpleNamespace(busId=b"0000:00:00.0")
    m.nvmlDeviceGetName = lambda h: "NVIDIA RTX A5500"
    return m


def _build_docker_stub() -> None:
    docker = types.ModuleType("docker")
    errors = types.ModuleType("docker.errors")

    class DockerException(Exception):
        pass

    class NotFound(DockerException):
        pass

    class APIError(DockerException):
        pass

    errors.DockerException = DockerException
    errors.NotFound = NotFound
    errors.APIError = APIError
    docker.errors = errors
    docker.DockerClient = MagicMock()
    # api.services / api.stack call docker.from_env() at import and tolerate failure.
    docker.from_env = MagicMock(side_effect=DockerException("docker is stubbed in tests"))
    sys.modules["docker"] = docker
    sys.modules["docker.errors"] = errors


# ── real docker CLI guard (#361) ─────────────────────────────────────────────
# FakeDocker (subprocess.run, switch_steps._run_in_group) and FakeExec/_no_real_docker (asyncio subprocesses)
# replace docker inside the `lm`/`api` fixtures, but a test that runs without
# them, or a new code path that spawns docker another way, would reach the real
# CLI. On a CI runner that has a daemon, that pulled images until the disk was
# full (#348's branch). Every subprocess goes through subprocess.Popen (run,
# check_output, and asyncio's subprocess transport on Linux), so a docker
# command is refused there for the whole session and recorded; the autouse
# fixture below fails the test that did it.

_DOCKER_PROGRAMS = {"docker", "docker.exe", "docker-compose", "docker-compose.exe"}
REAL_DOCKER_CALLS = []      # argv of each refused call, until a test's teardown takes them


def _program(args) -> str:
    if isinstance(args, (str, bytes, os.PathLike)):
        args = os.fsdecode(args).split()     # shell=True strings: the first word
    args = list(args)
    return os.fsdecode(args[0]) if args else ""


def _is_docker(args) -> bool:
    return Path(_program(args)).name.lower() in _DOCKER_PROGRAMS


class _NoDockerPopen(subprocess.Popen):
    def __init__(self, args, *a, **kw):
        if _is_docker(args):
            argv = [os.fsdecode(x) for x in args] if not isinstance(args, (str, bytes)) \
                else [os.fsdecode(args)]
            REAL_DOCKER_CALLS.append(argv)
            # What a host without docker reports, so the code under test takes
            # its "docker not available" path instead of running anything.
            raise FileNotFoundError(2, "the real docker CLI is blocked in tests (conftest.py)",
                                    _program(args))
        super().__init__(args, *a, **kw)


subprocess.Popen = _NoDockerPopen


@pytest.fixture(autouse=True)
def _no_real_docker_cli():
    """Fail any test that tried to run the real docker CLI (#361)."""
    REAL_DOCKER_CALLS.clear()
    yield
    check_no_real_docker()


def check_no_real_docker() -> None:
    """pytest.fail if a docker command was refused since the last check."""
    calls = list(REAL_DOCKER_CALLS)
    REAL_DOCKER_CALLS.clear()
    if calls:
        pytest.fail("the test reached the real docker CLI (refused by conftest.py): "
                    + "; ".join(" ".join(c) for c in calls), pytrace=False)


def _stub_if_missing(name: str) -> None:
    """Third-party deps that only api/* routers need; stub them if not installed."""
    try:
        importlib.import_module(name)
    except ImportError:
        sys.modules[name] = MagicMock(name=name)


# ── subprocess recorder ──────────────────────────────────────────────────────

class Call:
    """One recorded ``subprocess.run`` or ``switch_steps._run_in_group`` invocation."""

    START_VERBS = {"up", "start", "run", "create"}

    def __init__(self, seq, cmd, switching, active, on_loop, env=None):
        self.seq = seq
        self.env = env                  # subprocess env= (None => inherited unchanged)
        self.cmd = [str(c) for c in cmd]
        self.switching = switching      # state["switching"] at call time
        self.active = active            # state["active_profile"] at call time
        self.on_loop = on_loop          # True => blocking call made on the event loop

    @property
    def verb(self):
        for v in ("up", "down", "pull", "start", "stop", "run", "create"):
            if v in self.cmd:
                return v
        return None

    @property
    def compose_files(self):
        out = []
        for i, a in enumerate(self.cmd):
            if a == "-f" and i + 1 < len(self.cmd):
                out.append(Path(self.cmd[i + 1]).name)
        return out

    @property
    def is_start(self):
        return self.cmd[:2] == ["docker", "compose"] and self.verb in self.START_VERBS

    @property
    def is_down(self):
        return self.cmd[:2] == ["docker", "compose"] and self.verb == "down"

    def __repr__(self):
        return f"Call#{self.seq}({' '.join(self.cmd)})"


class FakeDocker:
    """Replacement for subprocess.run and switch_steps._run_in_group. Records every
    call, never executes."""

    def __init__(self, main):
        self._main = main
        self.calls = []
        self.rules = []     # callables(Call) -> None | CompletedProcess | BaseException
        self.delay = 0.0    # seconds of *blocking* time.sleep per call

    def __call__(self, cmd, *args, **kwargs):
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        st = self._main.state
        rec = Call(len(self.calls), cmd, st["switching"], st["active_profile"], on_loop,
                   env=kwargs.get("env"))
        self.calls.append(rec)
        if self.delay:
            time.sleep(self.delay)
        for rule in self.rules:
            out = rule(rec)
            if out is None:
                continue
            if isinstance(out, BaseException):
                raise out
            return out
        if rec.verb == "up" and not rec.compose_files:
            # Modelled behaviour of `docker compose up` with no -f and no compose
            # file in cwd (documented docker behaviour; NOT verified on a host).
            return subprocess.CompletedProcess(cmd, 1, "", "no configuration file provided: not found")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    # convenience views
    @property
    def starts(self):
        return [c for c in self.calls if c.is_start]

    @property
    def downs(self):
        return [c for c in self.calls if c.is_down]

    @property
    def writes(self):
        """Calls that can change something: all but the read-only `docker ps` the
        VRAM gate uses to find out whether whisper is up."""
        return [c for c in self.calls if c.cmd[:2] != ["docker", "ps"]]

    @property
    def pulls(self):
        return [c for c in self.calls if c.cmd[:2] == ["docker", "compose"] and c.verb == "pull"]

    def fail(self, verb, rc=1, stderr="boom"):
        def rule(c):
            if c.verb == verb:
                return subprocess.CompletedProcess(c.cmd, rc, "", stderr)
        self.rules.append(rule)

    def raise_on(self, verb, exc):
        def rule(c):
            if c.verb == verb:
                return exc
        self.rules.append(rule)


def _running_via(fake):
    """api.runtime.running_names answered by FakeDocker, so that one set of rules
    says what runs: the SDK list is recorded and ruled as the command
    `docker ps --filter status=running`. test_status_running_services.py covers the
    real function."""
    def running_names(timeout):
        from api import runtime
        try:
            out = fake(["docker", "ps", "--format", "{{.Names}}", "--filter", "status=running"])
        except Exception as e:
            raise runtime.DockerUnavailable(str(e))
        if out.returncode != 0:
            raise runtime.DockerUnavailable(out.stderr)
        return set(out.stdout.split())
    return running_names


class FakeWS:
    """Stand-in for a connected /ws client; records pushed state events."""

    def __init__(self, fail=False):
        self.events = []
        self.fail = fail

    async def send_json(self, event):
        if self.fail:
            raise RuntimeError("peer gone")
        self.events.append(dict(event))


class _AsyncioProxy:
    """What ``main.asyncio`` is replaced with: real asyncio except ``sleep``."""

    def __init__(self, harness):
        self._h = harness

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, delay, *a, **kw):
        await self._h.sleep_hook(delay)

    def create_task(self, coro, *a, **kw):
        task = asyncio.create_task(coro, *a, **kw)
        self._h.tasks.append(task)
        return task


class Harness:
    def __init__(self, main, docker, ws, client):
        self.main = main
        self.docker = docker
        self.ws = ws
        self.client = client
        self.nvml = NVML
        self.profiles = main.load_profiles()
        self.sleeps = []
        self.tasks = []   # tasks main created via asyncio.create_task

        async def _noop(delay):
            self.sleeps.append(delay)
        self.sleep_hook = _noop

    # -- GPU telemetry
    def set_free(self, free_gb, total_gb=24.0):
        """Per-GPU free VRAM in GiB, e.g. set_free([5, 24, 24, 5])."""
        if isinstance(free_gb, (int, float)):
            free_gb = [free_gb] * 4
        NVML.devices = [{"total_gb": total_gb, "free_gb": f} for f in free_gb]

    def telemetry_down(self):
        NVML.init_error = RuntimeError("NVML Shared Library Not Found")

    # -- state helpers
    def make_active(self, name):
        p = self.profiles[name]
        self.main.state.update(
            active_profile=name, running_services=list(p["services"]),
            last_switched=1000.0, switching=False)

    def add_ws(self, fail=False):
        """Connect another fake /ws client; fail=True makes its sends raise."""
        ws = FakeWS(fail=fail)
        self.main._ws_clients.add(ws)
        return ws

    @property
    def state(self):
        return self.main.state

    def activate(self, name):
        return self.client.post(f"/activate/{name}")

    def snapshot(self):
        return dict(self.main.state)


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _isolate_from_host() -> Path:
    """Stub the host libraries and point every host path at a scratch dir.

    Runs when conftest is imported, before any test: api/* binds pynvml, docker
    and these paths at import, so a test that imported one of them before the
    app did would otherwise leave the real ones there for every later test."""
    tmp = tempfile.mkdtemp(prefix="loadout-tests-")
    os.environ["LOADOUT_STATE_PATH"] = str(Path(tmp) / "state.json")
    os.environ["LOADOUT_SCHEDULE_PATH"] = str(Path(tmp) / "schedule.json")
    os.environ["LOADOUT_CUSTOM_PROFILES_PATH"] = str(Path(tmp) / "custom-profiles.yaml")
    os.environ["LOADOUT_ASSISTANT_CONFIG_PATH"] = str(Path(tmp) / "assistant.json")
    os.environ.pop("KOVATI_OS_MODE", None)
    # Host paths the modules read at import time default to absolute /compose,
    # /data and /etc paths. On a box that has them (a dev machine with
    # D:\compose, the workstation itself) real files leaked into tests: a real
    # webhook token gave 401s, a real compose file made tests call docker
    # (#289). Set them all, overriding the shell too, so a local run sees what
    # CI sees: the repo's compose files (what api/secrets.py falls back to when
    # /compose is missing) and no .env.
    os.environ["COMPOSE_DIR"] = str(LM_DIR.parent / "docker")
    os.environ["ENV_FILE"] = str(Path(tmp) / "env" / ".env")
    os.environ["ALERT_HISTORY_PATH"] = str(Path(tmp) / "alert-history.json")
    os.environ["ALERT_QUEUE_PATH"] = str(Path(tmp) / "alert-queue.json")
    os.environ["ACTIVITY_LOG_PATH"] = str(Path(tmp) / "activity.jsonl")
    os.environ["API_KEYS_FILE"] = str(Path(tmp) / "api_keys.json")
    os.environ["SECRET_ROTATIONS_PATH"] = str(Path(tmp) / "secret_rotations.json")
    os.environ["SYSTEMD_UNIT_DIR"] = str(Path(tmp) / "systemd")
    # The rest of the host paths read or written outside a fixture that
    # redirects them: backups, models, checkpoints, the stack's rollback
    # record and the Alertmanager config (#289 follow-up).
    os.environ["BACKUP_ROOT"] = str(Path(tmp) / "data" / "backups")
    os.environ["LOADOUT_MODELS_ROOT"] = str(Path(tmp) / "data" / "models")
    os.environ["LOADOUT_CHECKPOINTS_ROOT"] = str(Path(tmp) / "data" / "checkpoints")
    os.environ["STACK_PREVIOUS_IMAGES_PATH"] = str(
        Path(tmp) / "data" / "loadout-manager" / "stack-previous-images.json")
    os.environ["ALERTMANAGER_CONFIG"] = str(Path(tmp) / "configs" / "alertmanager.yml")
    for var in ("LOADOUT_SCHEDULE_TZ", "AUTHENTIK_TOKEN", "LOADOUT_REQUIRE_AUTH"):
        os.environ.pop(var, None)

    sys.modules["pynvml"] = _build_pynvml_stub()
    _build_docker_stub()
    for dep in ("psutil", "minio", "huggingface_hub"):
        _stub_if_missing(dep)

    sys.path.insert(0, str(LM_DIR))
    return Path(tmp)


_SCRATCH = _isolate_from_host()
# Each process, xdist's workers too, removes its own dir when it ends and no
# other: a run beside this one is using its own.
atexit.register(shutil.rmtree, _SCRATCH, ignore_errors=True)


@pytest.fixture(scope="session")
def main_module():
    """Import loadout-manager/main.py once, with every host dependency stubbed."""
    main = importlib.import_module("main")
    _redirect_fixed_host_paths(_SCRATCH / "data")
    return main


@pytest.fixture(scope="session", autouse=True)
def _as_imported(main_module):
    """The app's state right after import. Autouse, so that every test sees the
    app imported and its fixed paths redirected, whichever test runs first."""
    # The compose scans are part of that state: taken warm, so that restoring
    # it does not make every test parse the repo's compose files again.
    from api import custom_loadouts, runtime, secrets, services
    custom_loadouts.compose_catalog(secrets.COMPOSE_DIR,
                                    main_module.switch_steps.MANAGED_COMPOSE_FILES)
    runtime.compose_catalog()
    services._gpu_services({})
    return pristine.Snapshot()


@pytest.fixture(autouse=True)
def _fresh_app_state(_as_imported):
    """Undo what earlier tests left in the app: module state, the fake NVML and
    the files under the scratch host paths (schedule, alert history, keys, ...)."""
    _as_imported.restore()
    NVML.reset()
    for left in _SCRATCH.iterdir():
        if left.is_dir() and not left.is_symlink():
            shutil.rmtree(left, ignore_errors=True)
        else:
            left.unlink(missing_ok=True)


def _redirect_fixed_host_paths(data: Path) -> None:
    """Point the paths that have no env override at the session's scratch dir.

    config.DATA_DIR is a fixed /data, and api/setup.py and api/storage.py bind
    it (and paths built from it) at import; models.VLLM_MODEL_DIR is a fixed
    /data/models/vllm. On the workstation itself these are real: the setup
    flag decided whether setup counted as done, and the model listing and
    storage browser saw the host's files. Fixtures that need them monkeypatch
    them further, which restores these scratch values afterwards (#289)."""
    from api import models, setup, storage
    storage.DATA_DIR = data
    setup.DATA_DIR = data
    setup.SETUP_COMPLETE_FLAG = data / "loadout-manager" / ".kovati-setup-complete"
    setup.LEGACY_SETUP_COMPLETE_FLAG = data / ".kovati-setup-complete"
    setup.SETUP_RESET_FLAG = data / "loadout-manager" / ".kovati-setup-reset"
    setup.WIREGUARD_DIR = data / "loadout-manager" / "wireguard"
    setup.LEGACY_WIREGUARD_DIR = data / "wireguard"
    models.VLLM_MODEL_DIR = data / "models" / "vllm"


def _numeric_only_resolve(host, port):
    """assistant._resolve without DNS: IP literals (in any form the OS accepts)
    resolve, names do not (so they pass the target check, as an unresolvable
    name does for real)."""
    import socket
    try:
        return sorted({i[4][0] for i in socket.getaddrinfo(
            host, port, type=socket.SOCK_STREAM, flags=socket.AI_NUMERICHOST)})
    except (OSError, UnicodeError):
        return []


def _can_symlink(tmp_path) -> bool:
    try:
        (tmp_path / "_symlink_probe").symlink_to(tmp_path, target_is_directory=True)
    except (OSError, NotImplementedError):
        return False
    (tmp_path / "_symlink_probe").unlink()
    return True


@pytest.fixture
def symlinks(tmp_path):
    """Skip a test that creates symlinks where that needs a privilege the user
    lacks (Windows without Developer Mode or admin)."""
    if not _can_symlink(tmp_path):
        pytest.skip("this OS/user cannot create symlinks")


def _no_real_docker(real):
    """asyncio.create_subprocess_exec that never reaches the real docker CLI: a
    docker command fails (exit 1) as it does where Docker is not available. Tests
    that check only the auth gate call real handlers, and POST /api/setup/provision
    would otherwise pull every image of the stack."""
    async def create(program, *args, **kwargs):
        if str(program) == "docker":
            program, args = sys.executable, ("-c", "import sys; sys.exit('no docker in tests')")
        return await real(program, *args, **kwargs)
    return create


@pytest.fixture
def lm(main_module, monkeypatch, tmp_path):
    """Fresh, fully-mocked Loadout Manager harness for one test."""
    from fastapi.testclient import TestClient

    main = main_module
    NVML.reset()

    monkeypatch.delenv("KOVATI_OS_MODE", raising=False)
    monkeypatch.setattr(main, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(main.custom_loadouts, "CUSTOM_PATH", tmp_path / "custom-profiles.yaml")
    monkeypatch.setattr(main.assistant_api, "CONFIG_PATH", tmp_path / "assistant.json")
    monkeypatch.setattr(main.assistant_api, "_resolve", _numeric_only_resolve)   # no real DNS
    # api/secrets.py is bound to whichever copy of main.py was imported last (a
    # test loads a second one); point it back at this harness's module.
    monkeypatch.setattr(main.secrets_api, "_host", main)
    main.assistant_api.clear_proposals()
    monkeypatch.setattr(main, "schedule", [])
    main.state.update(active_profile=None, switching=False, rotating=False,
                      last_switched=None, last_stopped=None, running_services=[], last_error=None, last_error_at=None, phase=None,
                      skipped_services=[])
    main._maintenance.clear()
    main._ws_clients.clear()
    monkeypatch.setattr(main, "_skipped_ps_failed_at", None)

    docker = FakeDocker(main)
    monkeypatch.setattr(main.subprocess, "run", docker)
    # The SDK's side of the same host: it answers, and has no containers. A test
    # about another host sets its own client (None: the stub, which refuses).
    from api import services as services_api
    no_containers = SimpleNamespace(containers=SimpleNamespace(list=lambda **_kw: []))
    monkeypatch.setattr(services_api, "docker_client", no_containers)
    monkeypatch.setattr(main.switch_steps, "_run_in_group", docker)     # the switch's compose calls
    monkeypatch.setattr(main.runtime, "running_names", _running_via(docker))     # /status
    monkeypatch.setattr(asyncio, "create_subprocess_exec",
                        _no_real_docker(asyncio.create_subprocess_exec))
    # Per test: an endpoint that writes docker/.env (generate-secrets, a config
    # PATCH) must not leave a file later tests' compose calls would pick up.
    from api import setup as setup_api
    for mod in (main.secrets_api, setup_api):
        monkeypatch.setattr(mod, "ENV_FILE", tmp_path / "env" / ".env")
    # Per test, like .env: events one test logs must not reach the next one's
    # file (api/activity.py persists the feed, #361).
    from api import activity as activity_api
    monkeypatch.setattr(activity_api, "ACTIVITY_LOG_PATH", tmp_path / "activity.jsonl")

    ws = FakeWS()
    main._ws_clients.add(ws)

    # No lifespan context => the scheduler loop is NOT started by TestClient.
    client = TestClient(main.app)
    h = Harness(main, docker, ws, client)
    monkeypatch.setattr(main, "asyncio", _AsyncioProxy(h))

    yield h

    main._ws_clients.clear()
    main._maintenance.clear()
    NVML.reset()
    main.state.update(active_profile=None, switching=False,
                      last_switched=None, last_stopped=None, running_services=[], last_error=None, last_error_at=None, phase=None)


# ── api/* router harness ─────────────────────────────────────────────────────

class FakeProc:
    """What a faked ``asyncio.create_subprocess_exec`` returns."""

    def __init__(self, rc, lines):
        self._rc = rc
        self._lines = [l if isinstance(l, bytes) else l.encode() for l in lines]
        self.returncode = None
        self.stdout = self
        self._unread = b"".join(line + b"\n" for line in self._lines)

    async def read(self, n=-1):
        end = len(self._unread) if n < 0 else n
        chunk, self._unread = self._unread[:end], self._unread[end:]
        return chunk

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for line in self._lines:
            yield line + b"\n"

    async def wait(self):
        self.returncode = self._rc
        return self._rc

    async def communicate(self, input=None):
        self.input = input.decode() if input else None
        self.returncode = self._rc
        return b"\n".join(self._lines), None

    def kill(self):
        pass


class FakeExec:
    """Replacement for asyncio.create_subprocess_exec. Records argv, never executes
    unless a test opts a command in with ``passthrough``."""

    def __init__(self, real):
        self._real = real
        self.calls = []
        self.kwargs = []  # kwargs of each call, parallel to calls (e.g. env=)
        self.procs = []   # (argv, FakeProc); FakeProc.input is what went to stdin
        self.rules = []   # callables(argv) -> None | (rc, lines)

    async def __call__(self, *argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        self.kwargs.append(kwargs)
        for rule in self.rules:
            out = rule(argv)
            if out == "passthrough":
                return await self._real(*argv, **kwargs)
            if out is not None:
                return self._keep(argv, FakeProc(*out))
        # the fake host's databases and Redis are healthy unless a rule says otherwise
        if argv[:2] == ["docker", "inspect"] and "State.Health" in argv[-2]:
            return self._keep(argv, FakeProc(0, ["healthy true false 2026-01-01T00:00:00Z"]))
        # and every container asked for its status runs (db_gate.how_to_recreate)
        if argv[:3] == ["docker", "container", "inspect"] and "State.Status" in argv[-2]:
            return self._keep(argv, FakeProc(0, ["running"]))
        return self._keep(argv, FakeProc(0, []))

    def _keep(self, argv, proc):
        proc.input = None
        self.procs.append((argv, proc))
        return proc

    def on(self, predicate, rc=0, lines=(), effect=None):
        def rule(argv):
            if predicate(argv):
                if effect:
                    effect(argv)
                return rc, list(lines)
        self.rules.append(rule)

    def passthrough(self, predicate):
        self.rules.append(lambda argv: "passthrough" if predicate(argv) else None)

    def find(self, *words):
        return [c for c in self.calls if all(w in c for w in words)]


ENV_SAMPLE = """\
# Kovati docker/.env (test fixture)
GHCR_USER=octocat
GHCR_TOKEN=ghp_realtoken0000000000000000000000
HUGGINGFACE_TOKEN=hf_realtoken000000000000000000000000
WANDB_API_KEY=wandb0000000000000000000000000000000000
POSTGRES_ADMIN_PASSWORD=pg-admin-old
LANGFUSE_DB_PASSWORD=langfuse-db-old
LANGFUSE_NEXTAUTH_SECRET=nextauth-old
DIFY_DB_PASSWORD=dify-db-old
MINIO_ROOT_PASSWORD=minio-old
AUTHENTIK_SECRET_KEY=authentik-secret-old
KOVATI_OS_MODE=workstation
"""


@pytest.fixture
def api(lm, monkeypatch, tmp_path):
    """The api/* routers with every filesystem/process side effect redirected.

    * subprocess.run is already FakeDocker (via ``lm``; it patches the global).
    * asyncio.create_subprocess_exec is FakeExec (``api.exec``).
    * .env, the setup flag and BACKUP_ROOT live under tmp_path.
    * HOST_COMPOSE_DIR is set, so the backup helper has a repo path to mount.
    """
    from api import backup, secrets, setup

    env_file = tmp_path / "docker" / ".env"
    env_file.parent.mkdir()
    for mod in (secrets, setup):
        monkeypatch.setattr(mod, "ENV_FILE", env_file)
    monkeypatch.setattr(setup, "SETUP_COMPLETE_FLAG",
                        tmp_path / "data" / "loadout-manager" / ".kovati-setup-complete")
    monkeypatch.setattr(setup, "LEGACY_SETUP_COMPLETE_FLAG", tmp_path / "data" / ".kovati-setup-complete")
    monkeypatch.setattr(setup, "WIREGUARD_DIR", tmp_path / "data" / "loadout-manager" / "wireguard")
    monkeypatch.setattr(setup, "LEGACY_WIREGUARD_DIR", tmp_path / "data" / "wireguard")
    monkeypatch.setattr(setup, "SETUP_RESET_FLAG",
                        tmp_path / "data" / "loadout-manager" / ".kovati-setup-reset")

    data = tmp_path / "data"
    backups = data / "backups"
    backups.mkdir(parents=True)
    monkeypatch.setattr(backup, "BACKUP_ROOT", backups)
    monkeypatch.setattr(backup, "HOST_COMPOSE_DIR", "/srv/beta-workstation/docker")
    monkeypatch.setattr(backup, "_job", None)          # no run from an earlier test
    monkeypatch.setattr(backup, "_job_task", None)
    monkeypatch.setattr(setup, "_provision_job", None)
    monkeypatch.setattr(setup, "_provision_task", None)

    fake_exec = FakeExec(asyncio.create_subprocess_exec)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    return SimpleNamespace(
        client=lm.client, docker=lm.docker, exec=fake_exec,
        env_file=env_file, data=data, backups=backups, tmp=tmp_path,
        backup=backup, secrets=secrets, setup=setup)


@pytest.fixture
def async_client(lm):
    """httpx.AsyncClient bound to the app in-process (for concurrency tests)."""
    import httpx
    transport = httpx.ASGITransport(app=lm.main.app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")
