"""
Follow-ups of the database definition-change check of "Update stack" (#379).

1. HOST_COMPOSE_DIR is the mounted checkout, not only what REPO_ROOT said.
2. A "definition changed" line names a Compose version difference.
3. Rotating a database superuser password says which database to recreate.
5. A database docker cannot inspect is said, not treated as absent.

docker is FakeExec (and a stubbed subprocess.run for the mounts); nothing real runs.
"""

import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from conftest import ENV_SAMPLE

DOCKER = Path(__file__).resolve().parents[2] / "docker"
CONFIGURED = "/home/kasemo/share/src/beta-workstation/docker"   # the compose fallback
MOUNTED = "/srv/elsewhere/beta-workstation/docker"

pytestmark = pytest.mark.usefixtures("main_module")


# ── 1. host path of docker/ ──────────────────────────────────────────────────

@pytest.fixture
def paths(api, monkeypatch):
    """Every module that passes the host path on starts with the configured one."""
    from api import backup, hostpath, secrets, services
    monkeypatch.setattr(secrets, "HOST_COMPOSE_DIR", CONFIGURED)
    monkeypatch.setattr(services, "_HOST_COMPOSE_DIR", CONFIGURED)
    monkeypatch.setattr(backup, "HOST_COMPOSE_DIR", CONFIGURED)
    seen = []

    def current():
        return {secrets.HOST_COMPOSE_DIR, services._HOST_COMPOSE_DIR, backup.HOST_COMPOSE_DIR}

    def docker_says(rc=0, out="", error=None):
        def run(argv, **kwargs):
            seen.append(argv)
            if error:
                raise error
            return subprocess.CompletedProcess(argv, rc, stdout=out, stderr="")
        monkeypatch.setattr(hostpath.subprocess, "run", run)

    return SimpleNamespace(hostpath=hostpath, secrets=secrets, current=current,
                           docker_says=docker_says, seen=seen)


def _mounts(source, destination, kind="bind"):
    return json.dumps([
        {"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"},
        {"Type": "bind", "Source": source + "/.env", "Destination": destination + "/.env"},
        {"Type": kind, "Source": source, "Destination": destination},
    ])


def test_the_mounted_checkout_replaces_the_configured_path(paths):
    paths.docker_says(out=_mounts(MOUNTED, str(paths.secrets.COMPOSE_DIR)))
    paths.hostpath.apply()
    assert paths.current() == {MOUNTED}
    argv = paths.secrets._compose("compose.storage.yml")
    assert argv[argv.index("--project-directory") + 1] == MOUNTED
    assert paths.seen[0][:3] == ["docker", "container", "inspect"]


@pytest.mark.parametrize("answer", [
    {"rc": 1, "out": "Error: No such container"},       # run outside a container
    {"out": "not json"},
    {"out": "[]"},
    {"error": FileNotFoundError("docker")},
    {"error": subprocess.TimeoutExpired("docker", 10)},
])
def test_the_configured_path_stays_when_the_mount_cannot_be_read(paths, answer):
    paths.docker_says(**answer)
    paths.hostpath.apply()
    assert paths.current() == {CONFIGURED}


def test_only_a_bind_mount_of_the_compose_dir_counts(paths):
    paths.docker_says(out=_mounts(MOUNTED, str(paths.secrets.COMPOSE_DIR), kind="volume"))
    paths.hostpath.apply()
    assert paths.current() == {CONFIGURED}


def test_the_path_is_resolved_before_anything_at_startup_runs_compose(main_module, paths):
    import asyncio
    startup = main_module.app.router.on_startup
    assert startup[0] is main_module._resolve_host_compose_dir
    paths.docker_says(out=_mounts(MOUNTED, str(paths.secrets.COMPOSE_DIR)))
    asyncio.run(startup[0]())
    assert paths.current() == {MOUNTED}


# ── 2 and 5. the stack update's database lines ───────────────────────────────

@pytest.fixture
def stack(api, monkeypatch):
    from api import stack as stack_mod
    monkeypatch.setattr(stack_mod, "docker_client", object())
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", DOCKER)
    api.env_file.write_text("X=1\n")
    return api


def _is_inspect(what, container="postgres"):
    return lambda a: a[:2] == ["docker", "inspect"] and what in a[-2] and a[-1] == container


def _update(api):
    r = api.client.post("/api/stack/update")
    lines = re.findall(r"^data: (.*)$", r.text, re.M)
    assert lines[-1] == "Update complete"
    return lines


def _about(lines, container="postgres"):
    return [l for l in lines
            if l.startswith((f"Note: {container} ", f"Manual update needed: {container} "))]


def _changed_postgres(api, made="2.29.1", here="2.40.3", want="h2"):
    api.exec.on(lambda a: "--hash" in a and a[-1] == "postgres" and a[-4].endswith("storage.yml"),
                lines=[f"postgres {want}"])
    api.exec.on(lambda a: "--hash" in a and a[-1] == "postgres", lines=[f"postgres {want}"])
    api.exec.on(_is_inspect("{{.Image}}"), lines=["sha256:aa postgres:16-alpine"])
    api.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"], lines=["sha256:aa"])
    api.exec.on(_is_inspect("config-hash"), lines=["h1"])
    api.exec.on(_is_inspect("com.docker.compose.version"), lines=[made])
    api.exec.on(lambda a: a[:3] == ["docker", "compose", "version"], lines=[here])


def test_a_changed_definition_names_a_compose_version_difference(stack):
    _changed_postgres(stack)
    (note,) = _about(_update(stack))
    assert "definition changed" in note
    assert "created by Docker Compose 2.29.1" in note and "checked here with 2.40.3" in note
    assert note.endswith("-f docker/compose.storage.yml up -d --no-deps postgres")


@pytest.mark.parametrize("made,here", [
    ("2.40.3", "2.40.3"), ("2.40.3", "v2.40.3"),   # the same version
    ("", "2.40.3"), ("2.40.3", ""), ("<no value>", "2.40.3"),
])
def test_no_version_sentence_without_a_known_difference(stack, made, here):
    _changed_postgres(stack, made=made, here=here)
    (note,) = _about(_update(stack))
    assert "definition changed" in note and "created by Docker Compose" not in note


@pytest.mark.parametrize("listing", [
    {"lines": ["grafana", "postgres"]},                  # docker lists it
    {"rc": 1, "lines": ["Cannot connect to the Docker daemon"]},   # docker cannot say
])
def test_a_database_docker_cannot_inspect_is_said(stack, listing):
    stack.exec.on(_is_inspect("{{.Image}}"), rc=1, lines=["Error response from daemon: boom"])
    stack.exec.on(lambda a: a[:3] == ["docker", "ps", "-a"], **listing)
    (note,) = _about(_update(stack))
    assert "could not inspect it" in note
    assert "bash scripts/backup.sh volumes" in note
    assert note.endswith("-f docker/compose.storage.yml up -d --no-deps postgres")
    assert "boom" not in note
    assert not [c for c in stack.exec.calls if "up" in c and c[-1] == "postgres"]


def test_an_absent_database_is_not_mentioned(stack):
    stack.exec.on(_is_inspect("{{.Image}}"), rc=1, lines=["Error: No such object: postgres"])
    # a container whose name only contains it is not this one
    stack.exec.on(lambda a: a[:3] == ["docker", "ps", "-a"], lines=["authentik-postgres"])
    assert not _about(_update(stack))


# ── 3. rotation says what to recreate ────────────────────────────────────────

@pytest.fixture
def seeded(api):
    api.env_file.write_text(ENV_SAMPLE + "".join(
        f"{k}=old-{k.lower()}\n" for k in
        ("POSTGRES_ADMIN_PASSWORD", "LANGFUSE_DB_PASSWORD", "DIFY_DB_PASSWORD",
         "AUTHENTIK_PG_PASSWORD") if f"{k}=" not in ENV_SAMPLE))
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    return api


def _recovery(container):
    return ("If the recreate fails after the stop, the database stays down: "
            f"`docker start {container}` brings the old container back. If compose had already "
            f"created the new container, this starts that one: check `docker logs {container}`. "
            "If it was the old one, the container has not been recreated yet: fix the error and run the "
            "command again. If there is no such container, it was removed (its data is kept "
            f"outside it), or `docker ps -a` shows it under a name like `<hash>_{container}`: fix "
            "the error, then run the `docker compose` part of the command again, in the "
            "repository directory.")


def _by_hand(container, compose_file, up):
    return {"container": container,
            "command": f"docker stop -t 60 {container} && docker compose --env-file docker/.env "
                       f"-f docker/{compose_file} up -d --no-deps {up}",
            "recovery": _recovery(container)}


POSTGRES = _by_hand("postgres", "compose.storage.yml", "postgres")
DIFY = _by_hand("dify-db", "compose.agentic.yml", "dify-db")
AUTHENTIK = _by_hand("authentik-postgres", "compose.auth.yml", "postgres")


@pytest.mark.parametrize("unknown,says", [
    ({"rc": 1, "lines": ["Error response from daemon: boom"]}, "could not inspect it"),
    ({"lines": ["sha256:aa postgres:16-alpine"]}, "could not be checked"),
])
def test_an_unchecked_database_says_how_to_recover(stack, unknown, says):
    stack.exec.on(_is_inspect("{{.Image}}"), **unknown)
    stack.exec.on(lambda a: a[:3] == ["docker", "ps", "-a"], lines=["postgres"])
    stack.exec.on(lambda a: a[:3] == ["docker", "image", "inspect"], rc=1)
    (note,) = _about(_update(stack))
    assert says in note and _recovery("postgres") in note
    assert note.endswith("-f docker/compose.storage.yml up -d --no-deps postgres")


def test_the_host_scripts_say_the_same_about_recovery():
    """databases.sh recovery_hint against stack.recovery_hint."""
    from api.stack import recovery_hint
    lib = DOCKER.parent / "scripts" / "lib" / "databases.sh"
    out = subprocess.run(["bash", "-c", '. "$1"; recovery_hint dify-db', "bash", str(lib)],
                         capture_output=True, text=True, check=True).stdout
    assert out == recovery_hint("dify-db") + "\n" == _recovery("dify-db") + "\n"


@pytest.mark.parametrize("key,expected", [
    ("POSTGRES_ADMIN_PASSWORD", [POSTGRES]),
    ("DIFY_DB_PASSWORD", [DIFY]),          # not postgres: only a role there
    ("AUTHENTIK_PG_PASSWORD", [AUTHENTIK]),
    ("LANGFUSE_DB_PASSWORD", []),
    ("MINIO_ROOT_PASSWORD", []),
])
def test_rotation_names_the_databases_left_to_recreate(seeded, key, expected):
    r = seeded.client.post(f"/api/secrets/{key}/rotate")
    assert r.status_code == 200, r.text
    assert r.json()["recreate_by_hand"] == expected
    assert not [c for c in seeded.exec.calls
                if "up" in c and c[-1] in ("postgres", "dify-db")]


def test_a_database_that_was_never_created_needs_no_recreate(seeded):
    seeded.exec.rules.insert(0, lambda a: (1, ["Error response from daemon: No such container: dify-db"])
                             if a[:3] == ["docker", "container", "inspect"] and a[-1] == "dify-db"
                             else None)
    body = seeded.client.post("/api/secrets/DIFY_DB_PASSWORD/rotate").json()
    assert body["not_deployed"] == ["dify-db"]
    assert body["recreate_by_hand"] == []


def test_rotate_all_names_each_database_once(seeded):
    body = seeded.client.post("/api/secrets/rotate-all").json()
    assert sorted(body["recreate_by_hand"], key=lambda d: d["container"]) == [AUTHENTIK, DIFY, POSTGRES]


def test_the_named_databases_are_those_compose_gives_the_password_to():
    """The rule in secrets._recreate_by_hand (superuser role) against the compose files."""
    from api.stack import REPORT_ONLY
    from config import MANAGED_SECRETS
    for container, (compose_file, svc) in REPORT_ONLY.items():
        env = yaml.safe_load((DOCKER / compose_file).read_text())["services"][svc].get("environment", [])
        env = [f"{k}={v}" for k, v in env.items()] if isinstance(env, dict) else env
        referenced = {m.group(1) for e in env
                      if (m := re.match(r"POSTGRES_PASSWORD=\$\{([A-Z_]+)", e))}
        superuser_of = {k for k, spec in MANAGED_SECRETS.items()
                        if any(c == container and admin == role
                               for c, admin, _db, role in spec["db_roles"])}
        assert superuser_of == referenced, container
