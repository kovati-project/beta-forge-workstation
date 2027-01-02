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
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_backup_api import _make_run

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


def _api_copies(**copies):
    """Copies in env-pending/, where the loadout manager keeps its own."""
    def build(d: Path):
        _write(d / ".env", CUT)
        (d / "env-pending").mkdir()
        for suffix, (content, mtime) in copies.items():
            where = d if suffix.startswith("host") else d / "env-pending"
            _write(where / f".env.bak-write-{suffix}", content, mtime)
    return build


CASES = {
    "nothing": (_case(CUT), []),
    "a loadout-manager copy": (_api_copies(api1=(WHOLE, 1_700_000_000)),
                               ["env-pending/.env.bak-write-api1"]),
    "an equal loadout-manager copy": (_api_copies(api1=(CUT, 1_700_000_000)), []),
    "copies in both places, oldest first": (
        _api_copies(api1=(WHOLE, 1_700_000_000), host1=(CUT, 1_700_000_100)),
        ["env-pending/.env.bak-write-api1", ".env.bak-write-host1"]),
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
              '(( rc )) || printf "%s\\n" "${ENV_FILE_PENDING[@]#"${2%/*}/"}"; exit $rc')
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


@pytest.mark.parametrize("folder", ["", "env-pending"])
def test_a_folder_that_cannot_be_listed_is_not_taken_for_empty(envfile, tmp_path, monkeypatch, folder):
    """Then it is not known whether a write is unfinished: nothing is written or started."""
    _case(CUT, write_abc123=WHOLE)(tmp_path)
    (tmp_path / "env-pending").mkdir(exist_ok=True)
    if folder:
        (tmp_path / COPY).unlink()
    listdir = os.listdir

    def cannot_list(path):
        if Path(path) == tmp_path / folder:
            raise OSError(5, "Input/output error")
        return listdir(path)
    monkeypatch.setattr(os, "listdir", cannot_list)
    with pytest.raises(envfile.EnvUncheckedError, match="docker/.env cannot be read"):
        envfile.refuse_pending(tmp_path / ".env")
    with pytest.raises(envfile.EnvUncheckedError):
        envfile.set_env_values(tmp_path / ".env", {"GHCR_USER": "someone"})
    assert (tmp_path / ".env").read_text() == CUT


def test_a_folder_with_no_permission_to_list_it_is_not_taken_for_empty(envfile, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root lists any folder")
    _case(CUT, write_abc123=WHOLE)(tmp_path)
    tmp_path.chmod(0o100)       # the file in it can still be opened
    try:
        assert (tmp_path / ".env").read_text() == CUT
        with pytest.raises(envfile.EnvUncheckedError):
            envfile.refuse_pending(tmp_path / ".env")
    finally:
        tmp_path.chmod(0o700)


def test_no_folder_for_the_copies_is_no_unfinished_write(envfile, tmp_path):
    (tmp_path / ".env").write_text(WHOLE)
    assert not (tmp_path / "env-pending").exists()
    envfile.refuse_pending(tmp_path / ".env")
    envfile.refuse_pending(tmp_path / "missing" / ".env")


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


def test_every_command_that_only_reads_or_stops_stays_possible(main_module):
    """The others named here start a container."""
    from api import secrets
    for sub in ("config", "down", "events", "images", "kill", "logs", "ls", "port", "ps",
                "stop", "top", "version"):
        assert not secrets.starts_containers(["docker", "compose", sub]), sub
    for flag in ("--ansi", "--env-file", "--file", "--parallel", "--profile", "--progress",
                 "--project-directory", "--project-name", "-f", "-p"):
        # the flag's value is not the subcommand, whatever it looks like
        assert not secrets.starts_containers(["docker", "compose", flag, "up", "ps"]), flag
    for verb in ("create", "run", "unpause"):
        assert secrets.starts_containers(["docker", verb, "c"]), verb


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


def _cannot_look(_path):
    raise OSError(5, "Input/output error")


def test_a_rollback_that_cannot_look_for_unfinished_writes_says_so(host, envfile, monkeypatch):
    """The start failure is still named, and that nothing runs."""
    main = host.lm.main
    main.state.update(active_profile="inference-pair-a", running_services=["vllm-pair-a"])
    host.docker.rules.append(lambda c: monkeypatch.setattr(envfile, "pending_copies", _cannot_look)
                             if c.verb == "down" else None)
    r = host.client.post("/activate/inference-pair-b")
    assert r.status_code == 200, r.text
    assert host.docker.starts == []
    assert main.state["active_profile"] is None and not main.state["switching"]
    error = main.state["last_error"]
    assert "Starting 'inference-pair-b' failed" in error
    assert "'inference-pair-a' was not restarted, as docker/.env cannot be read" in error
    assert "nothing is running now" in error and "Input/output" not in error


def test_an_assistant_proposal_that_cannot_look_for_unfinished_writes_is_refused(host, envfile, monkeypatch):
    """As the tool's answer: the chat goes on."""
    main = host.lm.main
    monkeypatch.setattr(envfile, "pending_copies", _cannot_look)
    ops = next(c for c in vars(main).values() if isinstance(c, type) and "propose_activate" in vars(c))
    with pytest.raises(main.assistant_api.ToolRefused, match="docker/.env cannot be read"):
        asyncio.run(ops().propose_activate("inference-pair-b"))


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
    # why the `up` failed: the copy to deal with, not the name of an exception
    assert f"docker/{COPY}" in main.state["last_error"]
    assert "EnvPendingError" not in main.state["last_error"]


def test_the_compose_runner_of_the_switch_refuses_on_its_own(pending):
    main = pending.lm.main
    from api.envfile import EnvPendingError
    with pytest.raises(EnvPendingError):
        asyncio.run(main.switch_steps._run_blocking(
            main.switch_steps._compose("compose.inference.yml") + ["up", "-d"]))
    assert pending.docker.calls == []
    asyncio.run(main.switch_steps._run_blocking(
        main.switch_steps._compose("compose.inference.yml") + ["down"]))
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


def test_a_write_that_fails_during_rotate_all_stops_there_and_says_so(host, monkeypatch):
    """The answer still names what was rotated, and why each of the rest was not."""
    host.env_file.write_text(WHOLE)
    from api import rotation_times
    record = rotation_times.record_rotated

    def then_fail(key):
        host.fail_write()
        return record(key)

    monkeypatch.setattr(rotation_times, "record_rotated", then_fail)
    r = host.client.post("/api/secrets/rotate-all")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["rotated"]) == 1
    assert body["failed"] and all("did not finish" in f["detail"] for f in body["failed"])


@pytest.mark.parametrize("looked", [0, 1])      # refuse_pending, then _clear_finished_copies
def test_rotate_all_that_can_no_longer_look_for_copies_says_what_was_rotated(
        host, envfile, monkeypatch, looked):
    host.env_file.write_text(WHOLE)
    from api import rotation_times
    record, copies, left = rotation_times.record_rotated, envfile._copies, [looked]

    def cannot_look(path):
        if left[0]:
            left[0] -= 1
            return copies(path)
        raise OSError(24, "Too many open files", str(path.parent))

    def then_fail(key):
        monkeypatch.setattr(envfile, "_copies", cannot_look)
        return record(key)

    monkeypatch.setattr(rotation_times, "record_rotated", then_fail)
    r = host.client.post("/api/secrets/rotate-all")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["rotated"]) == 1 and body["status"] == "partial"
    assert body["failed"] and {f["detail"] for f in body["failed"]} == {envfile.ENV_UNCHECKED}
    assert "Too many" not in r.text and str(host.env_file.parent) not in r.text


def test_rotate_all_gives_no_other_os_error_text(host, monkeypatch):
    # the text of an OSError other than EnvUncheckedError names paths: the log has it
    host.env_file.write_text(WHOLE)
    from api import rotation_times
    record, real = rotation_times.record_rotated, host.secrets.check_env_values

    def cannot_read(path, keys):
        raise PermissionError(13, "Permission denied", str(path))

    def then_fail(key):
        monkeypatch.setattr(host.secrets, "check_env_values", cannot_read)
        return record(key)

    monkeypatch.setattr(host.secrets, "check_env_values", real)
    monkeypatch.setattr(rotation_times, "record_rotated", then_fail)
    r = host.client.post("/api/secrets/rotate-all")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["rotated"]) == 1 and body["status"] == "partial"
    assert body["failed"] and {f["detail"] for f in body["failed"]} == {
        "An error; see the loadout-manager log"}
    assert "Permission denied" not in r.text and str(host.env_file) not in r.text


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


# ── last_error once the write is finished ────────────────────────────────────

def _finish_write(api):
    api.env_file.write_text(WHOLE)      # as the restore command leaves it
    (api.env_file.parent / COPY).unlink()


@pytest.mark.parametrize("when, kept", [
    ("pull", "Not switching to 'inference-pair-b'"),
    ("down", "'inference-pair-a' was not restarted"),
])
def test_last_error_stops_saying_it_once_resolved(host, when, kept):
    main = host.lm.main
    main.state.update(active_profile="inference-pair-a", running_services=["vllm-pair-a"])
    host.docker.rules.append(lambda c: host.fail_write() if c.verb == when else None)
    assert host.client.post("/activate/inference-pair-b").status_code == 200
    host.docker.rules.clear()
    said = host.client.get("/status").json()["last_error"]
    assert "did not finish" in said                   # still pending: unchanged

    _finish_write(host)
    after = host.client.get("/status").json()["last_error"]
    assert "did not finish" not in after and "resolved since" in after
    assert kept in after and after.endswith("see the loadout-manager log")
    assert COPY not in after
    assert main._state_event()["last_error"] == after


def test_the_event_stream_supersedes_it_too(host):
    main = host.lm.main
    host.docker.rules.append(lambda c: host.fail_write() if c.verb == "pull" else None)
    assert host.client.post("/activate/inference-pair-b").status_code == 200
    _finish_write(host)
    assert "resolved since" in main._state_event()["last_error"]


def test_another_last_error_is_left_alone(host):
    main = host.lm.main
    main.state["last_error"] = "Stop failed: compose.inference.yml: exit 1"
    assert host.client.get("/status").json()["last_error"] == main.state["last_error"] == \
        "Stop failed: compose.inference.yml: exit 1"


@pytest.mark.parametrize("newer", ["Stop failed: compose.inference.yml: exit 1", None,
                                   "same text"])
def test_a_newer_last_error_is_not_overwritten_by_the_rewording(main_module, monkeypatch, newer):
    """A switch or stop ends while /status, in its thread, reads docker/.env."""
    main = main_module
    old = f"Not restarted, {main._ROLLBACK_PENDING}; see the log"
    if newer == "same text":
        newer = "".join(list(old))          # equal, but set again: a new failure
    main.state["last_error"] = old

    def meanwhile():
        main.state["last_error"] = newer

    monkeypatch.setattr(main.switch_steps, "_env_write_pending_state", meanwhile)
    main._supersede_pending_error()
    assert main.state["last_error"] is newer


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


def test_backups_still_run_and_can_be_deleted(pending):
    r = pending.client.post("/api/backup/run")
    assert r.status_code == 200 and "Backup complete" in r.text, r.text
    _make_run(pending, "20261001-020000")
    r = pending.client.delete("/api/backup/20261001-020000")
    assert r.status_code == 200, r.text
    assert [c[:2] for c in pending.exec.calls] == [["docker", "run"]] * 2


# ── a new way of launching something has to be looked at ─────────────────────

# Method names that start a process or a container, whatever they are called on:
# docker SDK objects, clients, the low-level API, subprocess, asyncio.
_LAUNCH_ATTRS = frozenset({
    "start", "restart", "unpause", "run", "create", "create_container", "exec_run", "exec_start",
    "Popen", "create_subprocess_exec", "create_subprocess_shell", "subprocess_exec",
    "subprocess_shell",
})
# names that are only one of these on the module that has them
_MODULE_LAUNCHERS = {
    "subprocess": frozenset({"run", "Popen", "call", "check_call", "check_output", "getoutput",
                             "getstatusoutput"}),
    "os": frozenset({"system", "popen", "fork", "forkpty", "posix_spawn", "posix_spawnp"}
                    | {f"exec{s}" for s in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}
                    | {f"spawn{s}" for s in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}),
    "asyncio": frozenset({"run", "create_subprocess_exec", "create_subprocess_shell"}),
}
# take a callable (or a name), so a launcher can be run without being called here
_INDIRECT = frozenset({"to_thread", "run_in_executor", "partial", "submit", "Thread", "Timer",
                       "add_task", "map", "call_soon"})
# `build` runs containers on these: docker's client.images.build() and client.api.build()
_BUILDERS = frozenset({"images", "api"})
# a request posted to the docker API by hand, where the path is written out
_RAW_POSTS = frozenset({"post", "_post", "_post_json", "request"})
_RAW_PATHS = re.compile(r"/(containers|exec)/|/build\b")


# (file, function, expression): (how often, why it needs no gate or where it has one)
_GATE = "a gate: asks before it starts anything"
_REGEX = "a regex match position, starts nothing"
_LOCKED = "service_locks.run: runs a coroutine under a lock; what that launches is listed or gated"
LAUNCHES = {
    ("api/secrets.py", "start_process", "asyncio.create_subprocess_exec"): (1, _GATE),
    ("api/switch_steps.py", "_run_in_group", "subprocess.Popen"):
        (1, "the runner of _run_blocking, which asks first (checked below)"),
    ("api/container_watch.py", "start", "_thread.start"):
        (1, "a thread in this process that reads Docker's oom events"),
    ("api/services.py", "_start", "container.start"): (1, "SDK start: asks first"),
    ("api/storage.py", "_shut_down_after", "timer.start"):
        (1, "a thread in this process that shuts down a socket whose answer takes too long"),
    ("api/whisper_watch.py", "_restart_to_free_memory", "container.restart"):
        (1, "SDK restart: asks first"),
    ("api/nvml_thread.py", "_add", "thread.start"):
        (1, "a thread in this process that reads the GPUs"),
    ("api/hostpath.py", "mounted_source", "subprocess.run"): (1, "docker inspect: reads"),
    ("api/setup.py", "_detect_nvlink_pairs", "subprocess.run"): (1, "nvidia-smi: reads"),
    ("main.py", "_running_containers", "subprocess.run"): (1, "docker ps: reads"),
    ("main.py", "", "uvicorn.run"): (1, "serves this API"),
    ("main.py", "_start_alert_queue", "notify.start"): (1, "tasks in this process that send alert messages"),
    ("main.py", "_start_alert_ends", "alert_ends.start"):
        (1, "a polling task in this process; it only asks Alertmanager and Prometheus"),
    ("api/notify.py", "_send_email_blocking",
     "threading.Thread(target=_cut_off, args=(smtp, ended, cut), daemon=True, name='alert-mail-limit').start"):
        (1, "a thread in this process that closes a mail connection after a time limit"),
    ("api/notify.py", "_in_a_thread", "threading.Thread(target=run, name='alert-mail').start"):
        (1, "a thread in this process that sends one alert mail"),
    ("main.py", "_start_job_watch", "job_watch.start"):
        (1, "a polling task in this process; it only reads from Docker"),
    ("main.py", "_start_leftover_cleanup", "leftovers.start"):
        (1, "a task in this process that removes temporary files; it starts nothing"),
    ("main.py", "_start_container_watch", "container_watch.start"):
        (1, "a polling task in this process; it only reads from Docker"),
    ("main.py", "_start_service_probe", "service_probe.start"): (1, "a polling task in this process"),
    ("main.py", "_start_whisper_watch", "whisper_watch.start"):
        (1, "a polling task in this process; its restart is listed above"),
    ("api/models.py", "download_vllm_model", "threading.Thread(target=_run, daemon=True).start"):
        (1, "a download thread in this process"),
    ("api/hf_download.py", "__enter__",
     "threading.Thread(target=self._read, daemon=True, name='hf-request').start"):
        (1, "a thread in this process that sends one Hugging Face request and reads its answer"),
    ("api/operations.py", "_restart_request", "service_locks.run"): (1, _LOCKED),
    ("api/services.py", "_gated_start", "service_locks.run"): (1, _LOCKED),
    ("api/services.py", "stop_service", "service_locks.run"): (1, _LOCKED),
    ("api/envfile.py", "_references", "m.start"): (1, _REGEX),
    ("api/receiver_mask.py", "_read_whole", "positions.start"): (1, "a slice bound"),
    ("api/receiver_mask.py", "apply", "m.start"): (1, _REGEX),
    ("api/receiver_mask.py", "find", "ends.start"): (1, _REGEX),
    ("api/receiver_mask.py", "find", "m.start"): (2, _REGEX),
    ("api/secrets.py", "_blank_url_credentials", "m.start"): (2, _REGEX),
    ("api/traced.py", "_find", "ends.start"): (1, _REGEX),
    ("api/traced.py", "sub", "m.start"): (1, _REGEX),
}

def _launch_sites(source: str):
    """(function, expression) of every place in ``source`` that names a launcher.

    A reference counts as much as a call, so a callable handed to to_thread,
    run_in_executor, partial, submit or Thread(target=) is seen. Known gaps:

    - a method whose name is built at run time, unless what getattr returns is
      called there, or is itself an argument of a call named in _INDIRECT;
    - exec/eval, __import__ and importlib;
    - a module aliased other than by `import as` or `name = module` (through a
      container, an attribute, a parameter or tuple unpacking);
    - a raw docker API request whose path is not written in the call (built
      earlier, or from parts such as "containers" alone), or sent with a method
      not in _RAW_POSTS;
    - `build` on a receiver not named images or api."""
    tree = ast.parse(source)
    modules, imported = {}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update({a.asname or a.name: a.name for a in node.names})
        elif isinstance(node, ast.ImportFrom) and not node.level:
            launchers = _MODULE_LAUNCHERS.get(node.module, frozenset())
            for a in node.names:
                if a.name == "*":
                    imported |= launchers
                elif a.name in launchers:
                    imported.add(a.asname or a.name)
    # `sp = subprocess`, and aliases of such an alias
    assigned = [(t.id, n.value.id) for n in ast.walk(tree)
                if isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr))
                and isinstance(n.value, ast.Name)
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
                if isinstance(t, ast.Name)]
    for _ in assigned:
        modules.update({new: modules[old] for new, old in assigned if old in modules})
    functions = [n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]

    def last_name(node):
        return getattr(node, "attr", getattr(node, "id", None))

    def module_of(node):
        return modules.get(last_name(node), last_name(node))

    def texts(node):
        return [n.value for a in [*node.args, *(k.value for k in node.keywords)]
                for n in ast.walk(a) if isinstance(n, ast.Constant) and isinstance(n.value, str)]

    def is_getattr(node):
        return (isinstance(node, ast.Call) and last_name(node.func) == "getattr"
                and len(node.args) >= 2)

    found = []

    def add(node):
        inside = [f for f in functions if f.lineno <= node.lineno <= f.end_lineno]
        name = max(inside, key=lambda f: f.lineno).name if inside else ""
        found.append((name, ast.unparse(node)))

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if (node.attr in _LAUNCH_ATTRS
                    or node.attr in _MODULE_LAUNCHERS.get(module_of(node.value), ())
                    or (node.attr == "build" and last_name(node.value) in _BUILDERS)):
                add(node)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in imported:
            add(node)
        elif isinstance(node, ast.Call):
            if is_getattr(node):
                if isinstance(node.args[1], ast.Constant):
                    owner, wanted = node.args[0], node.args[1].value
                    if (wanted in _LAUNCH_ATTRS
                            or wanted in _MODULE_LAUNCHERS.get(module_of(owner), ())
                            or (wanted == "build" and last_name(owner) in _BUILDERS)):
                        add(node)
            elif last_name(node.func) in ("methodcaller", "attrgetter"):
                if any(isinstance(a, ast.Constant) and a.value in _LAUNCH_ATTRS
                       for a in node.args):
                    add(node)
            if (last_name(node.func) in _RAW_POSTS
                    and any(_RAW_PATHS.search(t) for t in texts(node))):
                add(node.func)
            # a method picked at run time and used on the spot
            used = [node.func]
            if last_name(node.func) in _INDIRECT:
                used += [*node.args, *(k.value for k in node.keywords)]
            for target in used:
                if is_getattr(target) and not isinstance(target.args[1], ast.Constant):
                    add(target)
    return found


def _launches():
    found = Counter()
    for path in [*sorted(LM_DIR.glob("*.py")), *sorted((LM_DIR / "api").rglob("*.py"))]:
        for name, expression in _launch_sites(path.read_text(encoding="utf-8")):
            found[path.relative_to(LM_DIR).as_posix(), name, expression] += 1
    return dict(found)

def test_only_the_backup_helpers_start_without_the_env_gate():
    """start_process(env_gate=False) runs a command whatever docker/.env is like."""
    found = set()
    for path in [*sorted(LM_DIR.glob("*.py")), *sorted((LM_DIR / "api").rglob("*.py"))]:
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if (isinstance(node, ast.keyword) and node.arg == "env_gate"
                        and not (isinstance(node.value, ast.Constant) and node.value.value is True)):
                    found.add((path.relative_to(LM_DIR).as_posix(), function.name))
    assert found == {("api/backup.py", "_execute"), ("api/backup.py", "delete_backup")}


def test_every_launch_site_is_listed():
    """A new one is added to LAUNCHES once it goes through secrets.start_process
    or asks secrets.refuse_if_env_pending() itself, or needs neither (say why)."""
    assert _launches() == {site: count for site, (count, _) in LAUNCHES.items()}


def test_only_the_gated_runner_uses_the_switchs_process_runner():
    """switch_steps._run_in_group has no gate of its own: nothing but _run_blocking,
    which has, may name it."""
    users = []
    for path in [*sorted(LM_DIR.glob("*.py")), *sorted((LM_DIR / "api").rglob("*.py"))]:
        for top in ast.parse(path.read_text(encoding="utf-8")).body:
            users += [(path.name, getattr(top, "name", "")) for n in ast.walk(top)
                      if getattr(n, "attr", getattr(n, "id", None)) == "_run_in_group"]
    assert users == [("switch_steps.py", "_run_blocking")]


@pytest.mark.parametrize("source", [
    "client.containers.run('x')",
    "client.containers.create('x')",
    "client.api.start('x')",
    "client.api.create_container('x')",
    "c.start()",
    "c.unpause()",
    "_sdk_find(x).restart()",
    "client.containers.get(x).start()",
    "found[0].start()",
    "getattr(container, 'start')()",
    "getattr(container, action)()",
    "asyncio.to_thread(getattr(container, action))",
    "methodcaller('restart')(container)",
    "from subprocess import run\nrun(['docker'])",
    "from subprocess import Popen as P\nP(['docker'])",
    "from subprocess import check_output\ncheck_output(['docker'])",
    "import subprocess as sp\nsp.check_call(['docker'])",
    "from os import system\nsystem('docker')",
    "os.execvp('docker', [])",
    "from asyncio import create_subprocess_exec as spawn\nspawn('docker')",
    "asyncio.to_thread(container.start)",
    "asyncio.to_thread(subprocess.run, ['docker'])",
    "loop.run_in_executor(None, container.restart)",
    "loop.run_in_executor(None, partial(client.containers.run, 'x'))",
    "threading.Thread(target=container.start)",
    "go = container.start",
    "loop.subprocess_exec(protocol, 'docker')",
    "getattr(subprocess, 'check_output')(['docker'])",
    "getattr(os, 'system')('docker')",
    "import subprocess as sp\ngetattr(sp, 'call')(['docker'])",
    "threading.Thread(target=getattr(c, a))",
    "threading.Timer(1, getattr(c, a))",
    "pool.submit(getattr(c, a))",
    "asyncio.to_thread(func=getattr(c, a))",
    "background_tasks.add_task(getattr(c, a))",
    "pool.map(getattr(c, a), names)",
    "loop.call_soon(getattr(c, a))",
    "import subprocess\nsp = subprocess\nsp.run(['docker'])",
    "import subprocess\nsp = subprocess\nsp.check_output(['docker'])",
    "import os\no: object = os\np = o\np.system('docker')",
    "from subprocess import *\nrun(['docker'])",
    "from subprocess import *\ncheck_output(['docker'])",
    "from os import *\nsystem('docker')",
    "client.images.build(path='.')",
    "client.api.build(path='.')",
    "getattr(client.images, 'build')(path='.')",
    "client.api._post(client.api._url('/containers/{0}/start', name))",
    "http.post(f'http://docker/containers/{name}/restart')",
    "http.request('POST', '/exec/abc/start')",
    "client.api._post_json(url=base + '/build')",
])
def test_the_launch_matcher_sees(source):
    assert _launch_sites(source), source


@pytest.mark.parametrize("source", [
    "secrets_api.start_process('docker')",          # the gate itself
    "container.stop()",
    "self.run = 1",
    "getattr(container, 'status', None)",
    "getattr(pynvml, query, None)",
    "def run():\n    pass\nrun()",
    "match.call()",
    "from subprocess import *\nPIPE",
    "x = other\nx.check_output()",
    "builder.build()",
    "client.post(f'{URL}/v1/audio/speech', json=payload)",
    "pool.submit(next_line, it)",
])
def test_the_launch_matcher_leaves_alone(source):
    assert _launch_sites(source) == [], source


def test_a_second_launch_in_a_listed_function_is_counted():
    once = "def f():\n    c.start()\n"
    assert _launch_sites(once + "    c.start()\n") == 2 * _launch_sites(once)
