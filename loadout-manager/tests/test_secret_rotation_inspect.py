"""
A database container is skipped by a rotation only where Docker says there is no
such container. Any other failed or unreadable `docker container inspect` refuses
that secret before anything is changed: the container may hold a copy of the
password.

docker goes to FakeExec (conftest). What this can NOT prove: that every Docker
version words its errors like this. A wording of "no such container" that is not
matched refuses the rotation, it does not skip the database.
"""

import asyncio
import logging

import pytest

from conftest import ENV_SAMPLE

NEW = "new-password-fake-0123456789"
SOCKET = "unix:///var/run/docker.sock"

# (exit code, what the CLI prints); it also prints an empty line for the
# template it could not fill in, which _run strips
NO_ANSWER = {
    "daemon down": (1, [f"Cannot connect to the Docker daemon at {SOCKET}. "
                        "Is the docker daemon running?"]),
    "daemon down, newer CLI": (1, [
        f"failed to connect to the docker API at {SOCKET}; check if the path is correct and if "
        "the daemon is running: dial unix /var/run/docker.sock: connect: no such file or "
        "directory"]),
    "permission denied": (1, [
        "permission denied while trying to connect to the Docker daemon socket at "
        f'{SOCKET}: Get "http://%2Fvar%2Frun%2Fdocker.sock/v1.47/containers/dify-db/json": '
        "dial unix /var/run/docker.sock: connect: permission denied"]),
    "daemon error": (1, ["Error response from daemon: context deadline exceeded"]),
    "connection cut": (1, ["error during connect: unexpected EOF"]),
    "no docker CLI": (127, []),
    "killed": (137, []),
    "signalled": (-9, []),
    "nothing said": (1, []),
    "another container is missing": (1, ["Error response from daemon: No such container: dify"]),
    "a longer name is missing": (1, ["Error response from daemon: No such container: dify-db-1"]),
    "missing, other exit code": (125, ["Error response from daemon: No such container: dify-db"]),
    "only mentions it": (1, ["error during connect: No such container: dify-db may be wrong"]),
    "success without a value": (0, []),
    "success with another value": (0, ["<no value>"]),
    "success with a warning": (0, ["WARNING: Error loading config file: permission denied", "true"]),
}


@pytest.fixture
def seeded(api, monkeypatch):
    api.env_file.write_text(ENV_SAMPLE)
    # every database container exists and is running (as in test_secrets_api.py)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    monkeypatch.setattr(api.secrets.secrets, "token_urlsafe", lambda n=32: NEW)
    return api


def _inspect_of(argv, container):
    return argv[:3] == ["docker", "container", "inspect"] and argv[-1] in (
        [container] if container else ["postgres", "dify-db", "authentik-postgres"])


def _answers(api, container, rc, lines):
    """What inspect says of ``container`` (None: of every database)."""
    api.exec.rules.insert(0, lambda a: (rc, list(lines)) if _inspect_of(a, container) else None)


def _alters(api):
    """The container of every ALTER ROLE that was sent."""
    return [argv[3] for argv, _ in api.exec.procs if "psql" in argv]


def _refused(api, caplog, key="DIFY_DB_PASSWORD"):
    """Rotate ``key``, expecting a refusal that changes nothing."""
    before = api.env_file.read_text()
    with caplog.at_level(logging.DEBUG):
        r = api.client.post(f"/api/secrets/{key}/rotate")
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_DB_UNKNOWN
    assert api.env_file.read_text() == before
    assert _alters(api) == []       # not the database asked about first either
    assert api.exec.find("up") == []
    # no container or role names (#356), and no password anywhere
    for name in ("dify", "postgres"):
        assert name not in r.text
    for password in (NEW, "dify-db-old"):
        assert password not in r.text and password not in caplog.text


@pytest.mark.parametrize("rc, lines", NO_ANSWER.values(), ids=NO_ANSWER.keys())
def test_an_inspect_without_an_answer_refuses(seeded, caplog, rc, lines):
    _answers(seeded, "dify-db", rc, lines)       # the second of the two databases
    _refused(seeded, caplog)
    assert "could not tell the state of dify-db" in caplog.text
    assert f"(exit {rc})" in caplog.text


def test_an_inspect_that_times_out_refuses(seeded, monkeypatch, caplog):
    fake = asyncio.create_subprocess_exec

    async def start(*argv, **kwargs):
        proc = await fake(*argv, **kwargs)
        if _inspect_of(list(argv), "dify-db"):
            async def never(input=None):
                await asyncio.Event().wait()
            proc.communicate = never
        return proc

    monkeypatch.setattr(seeded.secrets.asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(seeded.secrets, "COMMAND_TIMEOUT", 0.1)
    _refused(seeded, caplog)
    assert "(exit 124): timed out after 0.1s" in caplog.text


@pytest.mark.parametrize("lines", [
    ["Error response from daemon: No such container: dify-db"],
    ["Error: No such container: dify-db"],                                  # older CLIs
    ["WARNING: Error loading config file: permission denied", "",
     "Error response from daemon: No such container: dify-db"],
])
def test_no_such_container_is_absent(seeded, lines):
    _answers(seeded, "dify-db", 1, lines)
    r = seeded.client.post("/api/secrets/DIFY_DB_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    assert r.json()["not_deployed"] == ["dify-db"]
    assert _alters(seeded) == ["postgres"]
    assert f"DIFY_DB_PASSWORD={NEW}" in seeded.env_file.read_text()


def test_rotate_all_leaves_out_only_the_key_that_cannot_be_checked(seeded):
    _answers(seeded, "dify-db", *NO_ANSWER["permission denied"])
    body = seeded.client.post("/api/secrets/rotate-all").json()
    assert body["status"] == "partial"
    assert body["failed"] == [{"key": "DIFY_DB_PASSWORD",
                               "detail": seeded.secrets.ROTATION_DB_UNKNOWN}]
    assert "DIFY_DB_PASSWORD" not in body["rotated"] and body["not_deployed"] == []
    env = seeded.env_file.read_text()
    assert "DIFY_DB_PASSWORD=dify-db-old" in env and f"LANGFUSE_DB_PASSWORD={NEW}" in env
    assert "dify-db" not in _alters(seeded)
    assert "dify-db" not in [c["container"] for c in body["recreate_by_hand"]]


def test_rotate_all_with_the_daemon_down_changes_no_database_password(seeded):
    _answers(seeded, None, *NO_ANSWER["daemon down"])
    body = seeded.client.post("/api/secrets/rotate-all").json()
    keys = {"POSTGRES_ADMIN_PASSWORD", "LANGFUSE_DB_PASSWORD", "DIFY_DB_PASSWORD"}
    assert {f["key"] for f in body["failed"]} == keys
    assert {f["detail"] for f in body["failed"]} == {seeded.secrets.ROTATION_DB_UNKNOWN}
    assert keys.isdisjoint(body["rotated"])
    assert _alters(seeded) == [] and body["recreate_by_hand"] == []
    env = seeded.env_file.read_text()
    for line in ("POSTGRES_ADMIN_PASSWORD=pg-admin-old", "LANGFUSE_DB_PASSWORD=langfuse-db-old",
                 "DIFY_DB_PASSWORD=dify-db-old"):
        assert line in env
