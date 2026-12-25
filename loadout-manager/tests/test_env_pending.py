"""While a write of docker/.env by the host scripts is unfinished (a
docker/.env.bak-write-* that differs from it), the loadout manager applies no
stack and starts no container, as the scripts themselves do not (#561, #563).

One test per path that does either, what stays possible (stops, reads), and the
agreement with env_file_pending in scripts/lib/env-file.sh about what is pending.
The writes refused since #563 are in test_envfile_pending.py. All values are fake.
"""

import ast
import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

# `api` reads host paths when it is imported: only after conftest.py has redirected them.

LM_DIR = Path(__file__).resolve().parents[1]
REPO = LM_DIR.parent
DOCKER = REPO / "docker"
LIB = REPO / "scripts" / "lib" / "env-file.sh"

CUT = "LANGFUSE_NEXTAUTH_SECRET=fake-old\nWEBUI_SECR"
WHOLE = ("LANGFUSE_NEXTAUTH_SECRET=fake-old\nWEBUI_SECRET_KEY=fake-webui\n")
COPY = ".env.bak-write-abc123"


@pytest.fixture
def envfile(main_module):
    from api import envfile
    return envfile


# ── what counts as pending: the shell and Python agree ───────────────────────

def _write(path: Path, content: str, mtime: int = None) -> None:
    path.write_bytes(content.encode())
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def _case(env=None, **copies):
    """A docker/ directory: ``env`` is docker/.env (None: not there), ``copies``
    are the files beside it as suffix -> content, in the order they were written."""
    def build(d: Path):
        if env is not None:
            _write(d / ".env", env)
        for i, (suffix, content) in enumerate(copies.items()):
            _write(d / f".env.bak-{suffix.replace('_', '-')}", content, 1_700_000_000 + 100 * i)
    return build


def _directory_copy(d: Path):
    _write(d / ".env", CUT)
    (d / COPY).mkdir()


def _dangling_link(d: Path):
    _write(d / ".env", CUT)
    (d / COPY).symlink_to(d / "gone")


def _link_to_equal(d: Path):
    _write(d / ".env", CUT)
    _write(d / "other", CUT)
    (d / COPY).symlink_to(d / "other")


def _empty_suffix(d: Path):
    _write(d / ".env", CUT)
    _write(d / ".env.bak-write-", WHOLE)


def _env_is_a_directory(d: Path):
    (d / ".env").mkdir()
    _write(d / COPY, WHOLE)


def _oldest_is_last_by_name(d: Path):
    _write(d / ".env", CUT)
    _write(d / ".env.bak-write-zzz111", WHOLE, 1_700_000_000)
    _write(d / ".env.bak-write-aaa222", CUT, 1_700_000_100)


CASES = {
    "nothing": (_case(CUT), []),
    "differs": (_case(CUT, write_abc123=WHOLE), [COPY]),
    "equal": (_case(CUT, write_abc123=CUT), []),
    "two equal": (_case(CUT, write_a=CUT, write_b=CUT), []),
    "one of two differs: both": (_case(CUT, write_a=CUT, write_b=WHOLE),
                                 [".env.bak-write-a", ".env.bak-write-b"]),
    "env gone": (_case(None, write_abc123=WHOLE), [COPY]),
    "env gone, empty copy": (_case(None, write_abc123=""), [COPY]),
    "env gone, no copy": (_case(None), []),
    "both empty": (_case("", write_abc123=""), []),
    "env empty": (_case("", write_abc123=WHOLE), [COPY]),
    "only a final newline": (_case("A=fake", write_abc123="A=fake\n"), [COPY]),
    "only CR": (_case("A=fake\n", write_abc123="A=fake\r\n"), [COPY]),
    "other backups": (_case(CUT, new_abc=WHOLE, kept_abc=WHOLE, n8n_abc=WHOLE,
                            **{"20260101-000000": WHOLE}), []),
    "a directory": (_directory_copy, []),
    "a dangling link": (_dangling_link, []),
    "a link to an equal file": (_link_to_equal, []),
    "nothing after the dash": (_empty_suffix, [".env.bak-write-"]),
    "env is a directory": (_env_is_a_directory, [COPY]),
    "oldest first, not by name": (_oldest_is_last_by_name,
                                  [".env.bak-write-zzz111", ".env.bak-write-aaa222"]),
}


def _shell_pending(env: Path):
    """env_file_pending: the copies it lists, oldest first ([] when not pending)."""
    script = ('source "$1"; rc=0; env_file_pending "$2" || rc=$?; '
              '(( rc )) || printf "%s\\n" "${ENV_FILE_PENDING[@]##*/}"; exit $rc')
    run = subprocess.run(["bash", "-c", script, "_", str(LIB), str(env)],
                         capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    names = run.stdout.split()
    assert (run.returncode, bool(names)) in ((0, True), (1, False)), run.stderr
    return names


needs_bash = pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs bash")


@needs_bash
@pytest.mark.parametrize("name", CASES)
def test_shell_and_python_agree_on_what_is_pending(envfile, tmp_path, name):
    build, expected = CASES[name]
    build(tmp_path)
    before = sorted(p.name for p in tmp_path.iterdir())
    assert _shell_pending(tmp_path / ".env") == expected
    assert [c.name for c in envfile.pending_copies(tmp_path / ".env")] == \
        [f"docker/{n}" for n in expected]
    assert sorted(p.name for p in tmp_path.iterdir()) == before     # neither changes anything


@needs_bash
def test_an_unreadable_copy_is_pending_for_both(envfile, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads any file")
    _case(CUT, write_abc123=CUT)(tmp_path)
    (tmp_path / COPY).chmod(0)
    assert _shell_pending(tmp_path / ".env") == [COPY]
    assert [c.name for c in envfile.pending_copies(tmp_path / ".env")] == [f"docker/{COPY}"]


def test_what_is_said_about_the_copies(envfile, tmp_path):
    _oldest_is_last_by_name(tmp_path)
    copies = envfile.pending_copies(tmp_path / ".env")
    assert [(c.size, c.same_as_env) for c in copies] == [(len(WHOLE), False), (len(CUT), True)]
    message = envfile.pending_message(copies)
    for copy in copies:
        assert f"{copy.name} ({copy.size} bytes, written {copy.modified}" in message
    assert "did not finish" in message and envfile.PENDING_COMMAND in message
    assert "several copies" in message and "fake" not in message
    # no command that restores one of them
    assert "cat " not in message and "&& rm" not in message
    assert "several" not in envfile.pending_message(copies[:1])


@needs_bash
def test_the_command_given_prints_the_steps(envfile, tmp_path):
    """PENDING_COMMAND, run in a repository directory, is env_file_complete."""
    (tmp_path / "scripts" / "lib").mkdir(parents=True)
    shutil.copy(LIB, tmp_path / "scripts" / "lib")
    (tmp_path / "docker").mkdir()
    _case(CUT, write_abc123=WHOLE)(tmp_path / "docker")
    run = subprocess.run(envfile.PENDING_COMMAND, shell=True, cwd=tmp_path,
                         capture_output=True, text=True)
    assert run.returncode == 1
    copy, env = tmp_path / "docker" / COPY, tmp_path / "docker" / ".env"
    assert f"test -s {copy} && cat {copy} > {env} && rm {copy}" in run.stderr
    assert f"rm {copy}" in run.stderr and "fake" not in run.stderr


# ── the gate under every command ─────────────────────────────────────────────

_PREFIX = ["docker", "compose", "--ansi", "never", "--project-directory", "/srv/docker",
           "--env-file", "/compose/.env", "--profile", "*", "-f", "/compose/compose.x.yml"]


@pytest.mark.parametrize("argv, starts", [
    (_PREFIX + ["up", "-d", "svc"], True),
    (_PREFIX + ["up", "--no-start", "svc"], True),
    (_PREFIX + ["pull"], True),
    (_PREFIX + ["restart", "svc"], True),
    (_PREFIX + ["start", "svc"], True),
    (_PREFIX + ["run", "svc"], True),
    (_PREFIX + ["create"], True),
    (_PREFIX + ["something-new"], True),
    (_PREFIX, True),
    (["docker", "compose", "--new-flag", "value", "ps"], True),     # not understood: refused
    (["docker", "start", "c"], True),
    (["docker", "restart", "c"], True),
    (["docker", "container", "restart", "c"], True),
    (_PREFIX + ["down", "--remove-orphans"], False),
    (_PREFIX + ["stop", "svc"], False),
    (_PREFIX + ["ps", "-q", "--status", "running", "svc"], False),
    (_PREFIX + ["config", "--hash", "svc"], False),
    (_PREFIX + ["logs", "svc"], False),
    (["docker", "compose", "version", "--short"], False),
    (["docker", "stop", "c"], False),
    (["docker", "inspect", "c"], False),
    (["docker", "container", "inspect", "c"], False),
    (["docker", "exec", "-i", "db", "psql"], False),
    (["docker", "tag", "a", "b"], False),
    (["systemctl", "start", "x"], False),
    (["wg", "show"], False),
])
def test_which_commands_the_gate_refuses(main_module, argv, starts):
    from api import secrets
    assert secrets.starts_containers(argv) is starts


# ── the paths ────────────────────────────────────────────────────────────────

@pytest.fixture
def host(api, lm, monkeypatch):
    """The api harness with a cut docker/.env; ``host.fail_write()`` leaves the
    copy of a host write that did not finish."""
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    monkeypatch.setattr(api.secrets, "HOST_COMPOSE_DIR", "/srv/beta-workstation/docker")
    api.env_file.write_text(CUT)
    api.lm = lm

    def fail_write(*_):     # None: a FakeDocker rule that returns it runs the command
        (api.env_file.parent / COPY).write_text(WHOLE)

    api.fail_write = fail_write
    return api


@pytest.fixture
def pending(host):
    host.fail_write()
    return host


def _commands(api):
    return api.exec.calls + [c.cmd for c in api.docker.calls]


def _started(api):
    """The commands run that apply a stack or start a container."""
    return [c for c in _commands(api)
            if (c[:2] == ["docker", "compose"]
                and {"up", "pull", "start", "restart", "run", "create"} & set(c))
            or c[:2] in (["docker", "start"], ["docker", "restart"], ["docker", "tag"])]


def _refusal(detail, text=None):
    assert detail["code"] == "env_write_pending", detail
    assert [c["name"] for c in detail["copies"]] == [f"docker/{COPY}"]
    assert detail["copies"][0]["size"] == len(WHOLE) and detail["copies"][0]["modified"]
    assert "did not finish" in detail["message"] and f"docker/{COPY}" in detail["message"]
    assert detail["command"] in detail["message"]
    assert "fake" not in (text or json.dumps(detail))


def _refused(response):
    assert response.status_code == 409, response.text
    _refusal(response.json()["detail"], response.text)


# loadout activation

def test_activation_is_refused_and_nothing_is_stopped(pending):
    lm = pending.lm
    lm.main.state.update(active_profile="inference-pair-a", running_services=["vllm-pair-a"])
    _refused(pending.client.post("/activate/inference-4gpu"))
    assert _started(pending) == [] and pending.docker.downs == []
    assert lm.main.state["switching"] is False
    assert lm.main.state["active_profile"] == "inference-pair-a"


def test_activating_idle_is_a_stop_and_stays_possible(pending):
    r = pending.client.post("/activate/idle")
    assert r.status_code == 200, r.text
    assert pending.docker.downs and _started(pending) == []
    assert pending.lm.main.state["last_error"] is None


def test_stop_all_stays_possible(pending):
    r = pending.client.post("/stop")
    assert r.status_code == 200, r.text
    assert pending.docker.downs and pending.lm.main.state["last_error"] is None


def test_the_scheduler_and_assistant_gate_refuses(pending):
    main = pending.lm.main
    reason = main.validate_activation("inference-4gpu", main.load_profiles())
    assert "did not finish" in reason and f"docker/{COPY}" in reason
    assert main.validate_activation("idle", main.load_profiles()) is None


def test_a_confirmed_assistant_switch_is_refused_and_can_be_retried(pending, monkeypatch):
    # an assistant served from outside the managed stacks, so that it may switch
    monkeypatch.setattr(pending.lm.main.assistant_api, "switch_refusal", lambda *_: None)
    proposal = pending.lm.main.assistant_api.create_proposal("activate", "inference-4gpu", "x")
    for _ in range(2):      # the proposal is kept
        _refused(pending.client.post("/api/assistant/confirm", json={"id": proposal["id"]}))
    assert _started(pending) == [] and pending.docker.downs == []


def test_a_write_that_fails_during_the_pull_leaves_the_loadout_running(host):
    main = host.lm.main
    main.state.update(active_profile="inference-pair-a", running_services=["vllm-pair-a"])
    host.docker.rules.append(lambda c: host.fail_write() if c.verb == "pull" else None)
    r = host.client.post("/activate/inference-pair-b")
    assert r.status_code == 200, r.text
    assert host.docker.downs == [] and host.docker.starts == []
    assert main.state["active_profile"] == "inference-pair-a" and not main.state["switching"]
    assert "did not finish" in main.state["last_error"]
    assert f"docker/{COPY}" in main.state["last_error"]


def test_a_write_that_fails_during_the_teardown_starts_nothing(host):
    """Past every check: the `up` itself is refused, and so is a rollback."""
    main = host.lm.main
    main.state.update(active_profile="inference-pair-a", running_services=["vllm-pair-a"])
    host.docker.rules.append(lambda c: host.fail_write() if c.verb == "down" else None)
    r = host.client.post("/activate/inference-pair-b")
    assert r.status_code == 200, r.text
    assert host.docker.starts == []
    assert main.state["active_profile"] is None
    assert "did not finish" in main.state["last_error"]
    assert "'inference-pair-a' was not restarted" in main.state["last_error"]


def test_the_compose_runner_of_the_switch_refuses_on_its_own(pending):
    main = pending.lm.main
    from api.envfile import EnvPendingError
    with pytest.raises(EnvPendingError):
        asyncio.run(main._run_blocking(main._compose("compose.inference.yml") + ["up", "-d"]))
    assert pending.docker.calls == []
    asyncio.run(main._run_blocking(main._compose("compose.inference.yml") + ["down"]))
    assert len(pending.docker.downs) == 1


def test_the_command_launcher_refuses_on_its_own(pending):
    """What a new path gets that asks no one first."""
    from api.envfile import EnvPendingError
    for launch in (pending.secrets.start_process(*_PREFIX, "up", "-d"),
                   pending.secrets._run(_PREFIX + ["up", "-d"]),
                   pending.secrets._run(["docker", "restart", "c"])):
        with pytest.raises(EnvPendingError):
            asyncio.run(launch)
    assert pending.exec.calls == []
    assert asyncio.run(pending.secrets._run(_PREFIX + ["ps"]))[0] == 0


# Tools

class _Container:
    def __init__(self, status="exited"):
        self.status = status
        self.start = MagicMock()
        self.stop = MagicMock()
        self.restart = MagicMock()

    def reload(self):
        self.status = "running"


@pytest.fixture
def tools(host, monkeypatch):
    from api import services
    monkeypatch.setattr(services, "docker_client", object())
    monkeypatch.setattr(services, "_COMPOSE_DIR", DOCKER)
    monkeypatch.setattr(services, "_ENV_FILE", host.env_file)
    host.services = services
    host.container = _Container()
    monkeypatch.setattr(services, "_sdk_find", lambda name: host.container)
    return host


@pytest.mark.parametrize("exists", [True, False])
def test_tools_start_is_refused(tools, exists):
    tools.fail_write()
    container = tools.container
    if not exists:
        tools.container = None
    _refused(tools.client.post("/api/services/grafana/start"))
    container.start.assert_not_called()
    assert _started(tools) == []


def test_tools_stop_stays_possible(tools):
    tools.fail_write()
    tools.container.status = "running"
    r = tools.client.post("/api/services/open-webui/stop")
    assert r.status_code == 409, r.text         # a system service, as always
    r = tools.client.post("/api/services/n8n/stop")
    assert r.status_code == 200, r.text
    tools.container.stop.assert_called_once()


def test_tools_start_looks_again_after_the_database_wait(tools, monkeypatch):
    from api import progress

    async def waited(*args):
        tools.fail_write()

    monkeypatch.setattr(tools.services, "_missing_secrets", lambda name: [])

    monkeypatch.setattr(progress, "wait_for_databases", waited)
    _refused(tools.client.post("/api/services/grafana/start"))
    tools.container.start.assert_not_called()


# Operations restart

@pytest.fixture
def running(monkeypatch):
    from api import runtime

    async def states():
        return {name: {"status": "running", "health": None, "restarts": 0, "oom_killed": False}
                for name in ("grafana", "postgres")}

    monkeypatch.setattr(runtime, "container_states", states)


@pytest.mark.parametrize("service", ["grafana", "postgres"])     # recreate, `docker restart`
def test_operations_restart_is_refused(pending, running, service):
    _refused(pending.client.post("/api/operations/restart-service", json={"service": service}))
    assert _started(pending) == []


def test_a_streamed_restart_that_waited_ends_with_the_refusal(host, running, monkeypatch):
    from api import db_gate

    async def held_back(compose_dir, compose_file, service, report=None, *args):
        report("waiting for a database")
        host.fail_write()

    monkeypatch.setattr(db_gate, "held_back", held_back)
    r = host.client.post("/api/operations/restart-service", json={"service": "grafana"},
                         headers={"Accept": "text/event-stream"})
    result = json.loads(r.text.split("event: result\ndata: ")[1])
    assert result["status"] == 409, r.text
    _refusal(result["detail"])
    assert _started(host) == []


# Stack update and rollback

@pytest.fixture
def stack(host, monkeypatch):
    from api import stack as stack_mod
    monkeypatch.setattr(stack_mod, "docker_client", object())
    monkeypatch.setattr(stack_mod, "_stack_lock", asyncio.Lock())
    monkeypatch.setattr(stack_mod, "PREVIOUS_IMAGES_PATH", str(host.tmp / "previous.json"))
    host.stack = stack_mod
    return host


def _lines(response):
    return [l[len("data: "):] for l in response.text.splitlines() if l.startswith("data: ")]


def test_stack_update_is_refused_before_anything_is_pulled(stack):
    stack.fail_write()
    _refused(stack.client.post("/api/stack/update"))
    assert _commands(stack) == []


@pytest.mark.parametrize("during", ["pull", "ps"])
def test_stack_update_stops_when_a_write_fails_while_it_runs(stack, during):
    stack.exec.on(lambda a: during in a, lines=["c0ffee"], effect=stack.fail_write)
    lines = _lines(stack.client.post("/api/stack/update"))
    errors = [l for l in lines if l.startswith("ERROR: ") and f"docker/{COPY}" in l]
    assert errors, lines
    assert lines[-1].startswith("Update finished with 1 error(s): docker/.env has an unfinished")
    after = stack.exec.calls[next(i for i, c in enumerate(stack.exec.calls) if during in c) + 1:]
    assert not [c for c in after if "up" in c or "pull" in c]
    assert not stack.stack._stack_lock.locked()


OLD, NEW = "sha256:" + "a" * 64, "sha256:" + "b" * 64
REF = "grafana/grafana:11.0"


def _record(stack):
    Path(stack.stack.PREVIOUS_IMAGES_PATH).write_text(json.dumps(
        {"compose.monitoring.yml:grafana": {"image_id": OLD, "image_ref": REF}}))
    stack.exec.on(lambda a: a[:2] == ["docker", "inspect"] and "com.docker.compose" in " ".join(a),
                  lines=["ai-monitoring|grafana"])
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == REF, lines=[NEW])


def test_rollback_is_refused(stack):
    _record(stack)
    stack.fail_write()
    _refused(stack.client.post("/api/stack/rollback/grafana"))
    assert _commands(stack) == []


def test_rollback_moves_no_tag_when_a_write_fails_during_its_checks(stack):
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"] and a[-1] == OLD,
                  effect=stack.fail_write)
    _record(stack)
    _refused(stack.client.post("/api/stack/rollback/grafana"))
    assert _started(stack) == []


def test_rollback_puts_the_tag_back_when_the_recreate_is_refused(stack):
    stack.exec.on(lambda a: a[:2] == ["docker", "tag"] and a[2] == OLD, effect=stack.fail_write)
    _record(stack)
    _refused(stack.client.post("/api/stack/rollback/grafana"))
    assert [c for c in _started(stack)] == [["docker", "tag", OLD, REF], ["docker", "tag", NEW, REF]]


# Setup wizard

def test_provisioning_is_refused(pending):
    _refused(pending.client.post("/api/setup/provision"))
    assert _commands(pending) == []


def test_provisioning_ends_when_a_write_fails_while_it_runs(host):
    host.exec.on(lambda a: "pull" in a, effect=host.fail_write)
    lines = _lines(host.client.post("/api/setup/provision"))
    assert lines[-1].startswith("✗ A write of docker/.env did not finish"), lines
    assert len([c for c in host.exec.calls if "pull" in c]) == 1


@pytest.mark.parametrize("route", ["/api/setup/generate-secrets", "/api/setup/network"])
def test_setup_writes_answer_with_the_code(pending, monkeypatch, route):
    monkeypatch.setattr(pending.setup, "_wireguard_keypair", lambda: ("fake-key", "fake-pub"))
    body = pending.client.post(route, json={})
    assert body.status_code == 409, body.text
    assert body.json()["detail"]["code"] == "env_write_pending"
    assert pending.env_file.read_text() == CUT


# Secrets and Settings

@pytest.mark.parametrize("route", ["/api/secrets/LANGFUSE_NEXTAUTH_SECRET/rotate",
                                   "/api/secrets/rotate-all"])
def test_rotation_is_refused(pending, route):
    _refused(pending.client.post(route))
    assert pending.exec.calls == [] and pending.env_file.read_text() == CUT
    assert pending.lm.main.state["rotating"] is False


@pytest.mark.parametrize("state, verb", [("running", "up"), ("exited", "--no-start")])
def test_a_recreate_after_rotation_is_held_back(host, state, verb):
    """The value is saved; a write fails before the consumer is recreated."""
    host.env_file.write_text(WHOLE)
    host.exec.on(lambda a: "ps" in a and state in a, lines=["c0ffee"], effect=host.fail_write)
    r = host.client.post("/api/secrets/LANGFUSE_NEXTAUTH_SECRET/rotate")
    assert r.status_code == 200, r.text
    (service,) = r.json()["services"]
    assert r.json()["status"] == "partial" and service["status"] == "held back"
    assert "did not finish" in service["detail"]
    assert _started(host) == [] and not [c for c in host.exec.calls if verb in c]


def test_a_settings_change_is_refused_and_not_saved(pending):
    r = pending.client.patch("/api/config/HUGGINGFACE_TOKEN", json={"value": "hf_fake_new"})
    _refused(r)
    assert pending.env_file.read_text() == CUT and _started(pending) == []


def test_saving_an_unchanged_reference_recreates_nothing(pending):
    """Such a value is not written again, so no writer refuses it."""
    pending.env_file.write_text("HUGGINGFACE_TOKEN=${FAKE_TOKEN}\n")
    r = pending.client.patch("/api/config/HUGGINGFACE_TOKEN", json={"value": "${FAKE_TOKEN}"})
    _refused(r)
    assert _commands(pending) == []


# ── what stays readable ──────────────────────────────────────────────────────

def test_status_says_why_actions_are_refused(pending):
    state = pending.client.get("/status").json()["env_write_pending"]
    assert set(state) == {"message", "copies", "command"}
    assert [c["name"] for c in state["copies"]] == [f"docker/{COPY}"]
    assert "fake" not in json.dumps(state)


@pytest.mark.parametrize("copy", [None, CUT])      # none, or restored by hand / left over
def test_status_is_silent_when_nothing_is_pending(host, copy):
    if copy is not None:
        (host.env_file.parent / COPY).write_text(copy)
    assert host.client.get("/status").json()["env_write_pending"] is None


@pytest.mark.parametrize("route", ["/status", "/loadouts", "/health", "/api/config",
                                   "/api/secrets", "/api/setup/status"])
def test_reads_keep_working(pending, route):
    r = pending.client.get(route)
    assert r.status_code == 200, r.text


def test_the_services_list_and_logs_keep_working(tools, monkeypatch):
    tools.fail_write()
    monkeypatch.setattr(tools.services, "_get_container", lambda name: tools.container)
    tools.services.docker_client = MagicMock()
    tools.services.docker_client.containers.list.return_value = []
    r = tools.client.get("/api/services")
    assert r.status_code == 200, r.text
    tools.container.logs = lambda **_: b"a line\n"
    r = tools.client.get("/api/services/grafana/logs")
    assert r.status_code == 200 and r.json() == {"logs": ["a line"]}, r.text


# ── a new way of launching something has to be looked at ─────────────────────

# (file, function, call) of everything that can start a process or a container,
# and why it needs no gate or where it has one.
LAUNCHES = {
    ("api/secrets.py", "start_process", "create_subprocess_exec"),      # the gate
    ("main.py", "_run_blocking", "subprocess.run"),                     # the gate
    ("api/setup.py", "_compose_output", "create_subprocess_exec"),      # the gate
    ("api/services.py", "_start", "container.start"),                   # asks first
    ("api/whisper_watch.py", "_restart_to_free_memory", "container.restart"),   # asks first
    ("api/backup.py", "_execute", "create_subprocess_exec"),            # backup.sh helper
    ("api/backup.py", "delete_backup", "create_subprocess_exec"),       # rm helper
    ("api/hostpath.py", "mounted_source", "subprocess.run"),             # docker inspect
    ("api/setup.py", "_detect_nvlink_pairs", "subprocess.run"),          # nvidia-smi
    ("api/setup.py", "_run_wg", "subprocess.run"),                       # wg
    ("main.py", "_running_containers", "subprocess.run"),               # docker ps
}


def _launches():
    found = set()
    for path in [LM_DIR / "main.py", *sorted((LM_DIR / "api").glob("*.py"))]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        functions = [n for n in ast.walk(tree)
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)):
                continue
            owner, attr = node.value.id, node.attr
            if attr.startswith("create_subprocess"):
                call = attr
            elif (owner, attr) in {("subprocess", a) for a in
                                   ("run", "Popen", "call", "check_call", "check_output")} \
                    | {("os", "system"), ("os", "popen")}:
                call = f"{owner}.{attr}"
            elif attr in ("start", "restart", "unpause") and ("container" in owner or owner == "orphan"):
                call = f"container.{attr}"
            else:
                continue
            inside = [f for f in functions if f.lineno <= node.lineno <= f.end_lineno]
            name = max(inside, key=lambda f: f.lineno).name if inside else ""
            found.add((path.relative_to(LM_DIR).as_posix(), name, call))
    return found


def test_every_launch_site_is_listed():
    """A new one is added here once it goes through secrets.start_process or
    asks secrets.refuse_if_env_pending() itself, or needs neither."""
    assert _launches() == LAUNCHES
