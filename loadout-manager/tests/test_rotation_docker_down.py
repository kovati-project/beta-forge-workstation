"""
A rotation with the Docker daemon down, or not answering, is refused before
anything is written: the recreates would fail, and a secret with no database
role would be changed in docker/.env while its containers keep the old value.
"""

import asyncio
import logging

import pytest

from api.errors import DOCKER_UNAVAILABLE
from conftest import ENV_SAMPLE

# names the socket, which must stay in the log (#364)
DOWN = ("failed to connect to the docker API at unix:///var/run/docker.sock: dial unix "
        "/var/run/docker.sock: connect: no such file or directory")

# one rotation of each kind: every key, a plain one, one with a database role
ROUTES = ["/api/secrets/rotate-all",
          "/api/secrets/MINIO_ROOT_PASSWORD/rotate",
          "/api/secrets/LANGFUSE_DB_PASSWORD/rotate"]


def _is_check(argv):
    # the server's version: the client's alone needs no daemon
    return argv == ["docker", "version", "--format", "{{.Server.Version}}"]


@pytest.fixture
def seeded(api):
    api.env_file.write_text(ENV_SAMPLE)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    return api


def _daemon_down(api):
    api.exec.rules.insert(0, lambda a: (1, [DOWN]) if a[0] == "docker" else None)


def _hanging_check(api, monkeypatch, answer=None):
    """``docker version`` does not answer until ``answer`` (an Event) is set;
    without one, never."""
    fake = asyncio.create_subprocess_exec

    async def start(*argv, **kwargs):
        proc = await fake(*argv, **kwargs)
        if _is_check(list(argv)):
            done = proc.communicate

            async def later(input=None):
                await (answer or asyncio.Event()).wait()
                return await done(input)

            proc.communicate = later
        return proc

    monkeypatch.setattr(api.secrets.asyncio, "create_subprocess_exec", start)


def _refused(api, r, before):
    assert r.status_code == 503, r.text
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_NO_DOCKER
    assert api.secrets.ROTATION_NO_DOCKER.startswith(DOCKER_UNAVAILABLE)
    assert "nothing was changed" in api.secrets.ROTATION_NO_DOCKER.lower()
    assert api.env_file.read_text() == before
    # the check, and no other command: nothing inspected, altered or recreated
    assert [c for c in api.exec.calls if not _is_check(c)] == []


@pytest.mark.parametrize("url", ROUTES)
def test_with_the_daemon_down_a_rotation_is_refused_and_writes_nothing(seeded, caplog, url):
    _daemon_down(seeded)
    before = seeded.env_file.read_text()
    with caplog.at_level(logging.DEBUG):
        r = seeded.client.post(url)
    _refused(seeded, r, before)
    assert "docker.sock" not in r.text
    assert DOWN in caplog.text
    assert len(seeded.exec.calls) == 1
    listed = seeded.client.get("/api/secrets").json()["secrets"]
    assert {s["rotation_record"] for s in listed} == {"not_recorded"}
    # the claim was given up: the next one is refused for Docker again, not as busy
    assert seeded.client.post(url).status_code == 503


@pytest.mark.parametrize("url", ROUTES)
def test_a_daemon_that_does_not_answer_in_time_is_refused(seeded, monkeypatch, caplog, url):
    _hanging_check(seeded, monkeypatch)
    monkeypatch.setattr(seeded.secrets, "DAEMON_CHECK_TIMEOUT", 0.05)
    before = seeded.env_file.read_text()
    _refused(seeded, seeded.client.post(url), before)
    assert "timed out after 0.05s" in caplog.text
    assert seeded.client.post(url).status_code == 503


@pytest.mark.anyio
async def test_while_the_check_waits_the_api_answers_and_the_rotation_is_claimed(
        seeded, async_client, monkeypatch):
    """A slow daemon that does answer: the rotation goes on, and meanwhile the
    loop is free and no second rotation gets in."""
    answer = asyncio.Event()
    _hanging_check(seeded, monkeypatch, answer)
    before = seeded.env_file.read_text()
    first = asyncio.ensure_future(async_client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate"))
    while not any(_is_check(c) for c in seeded.exec.calls):
        assert not first.done(), first.result().text
        await asyncio.sleep(0)

    assert seeded.env_file.read_text() == before
    assert (await async_client.get("/api/secrets")).status_code == 200
    assert (await async_client.post("/api/secrets/rotate-all")).status_code == 409

    answer.set()
    r = await first
    assert r.status_code == 200 and r.json()["status"] == "rotated", r.text
    assert seeded.env_file.read_text() != before
