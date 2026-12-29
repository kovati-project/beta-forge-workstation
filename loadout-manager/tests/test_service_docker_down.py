"""
The routes for one service (details, start, stop, logs, log stream) when the
Docker daemon cannot be reached: the same 503 that GET /api/services gives
(#289), never a general 500, and no socket path or Docker text in the answer.

Docker is faked. Not proven here: which exceptions a real docker-py raises for
a daemon that is down. The fakes raise what it is documented to raise: its
DockerException, and requests' ConnectionError, which is an OSError.
"""

import logging

import docker.errors
import pytest

from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401

SOCKET = "/var/run/docker-7c1e.sock"


class FakeConnectionError(OSError):
    """requests.exceptions.ConnectionError: an OSError, as all of requests' errors."""


def _refused():
    return FakeConnectionError(f"('Connection aborted.', FileNotFoundError(2, 'No such file or directory')) {SOCKET}")


def _sdk_error():
    return docker.errors.DockerException(f"Error while fetching server API version: {SOCKET}")


ROUTES = [("get", "/api/services/minio"),
          ("post", "/api/services/minio/start"),
          ("post", "/api/services/minio/stop"),
          ("get", "/api/services/minio/logs"),
          ("get", "/api/services/minio/logs?download=1"),
          ("get", "/api/services/minio/logs/stream")]


@pytest.fixture(autouse=True)
def _minio_secret(svc):
    with svc.mod._ENV_FILE.open("a") as f:
        f.write("MINIO_ROOT_PASSWORD=x\n")


def _is_docker_down(svc, r, caplog):
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": {"message": svc.mod.DOCKER_UNAVAILABLE}}
    assert "7c1e" not in r.text and "sock" not in r.text
    assert SOCKET in caplog.text, "the cause is logged"


@pytest.mark.parametrize("error", [_refused, _sdk_error], ids=["connection-refused", "docker-exception"])
@pytest.mark.parametrize("method,path", ROUTES)
def test_a_container_list_that_fails_is_the_lists_503(svc, caplog, method, path, error):
    box = FakeContainer("minio", "running")
    client = svc.install(box)
    client.list_error = error()

    with caplog.at_level(logging.WARNING, logger="api.services"):
        r = getattr(svc.api.client, method)(path)

    _is_docker_down(svc, r, caplog)
    assert (box.started, box.stopped) == (0, 0)


def test_the_list_answers_the_same(svc, caplog):
    client = svc.install()
    client.list_error = _refused()

    with caplog.at_level(logging.WARNING, logger="api.services"):
        listed = svc.api.client.get("/api/services")
        one = svc.api.client.get("/api/services/minio")

    assert listed.status_code == one.status_code == 503
    assert listed.json() == one.json()


# ── Docker goes away between the lookup and the action ───────────────────────

def test_a_start_docker_does_not_answer_is_503(svc, caplog):
    box = FakeContainer("minio", "exited")
    box.fail_start = _refused()
    svc.install(box)

    with caplog.at_level(logging.WARNING, logger="api.services"):
        r = svc.api.client.post("/api/services/minio/start")

    _is_docker_down(svc, r, caplog)


def test_a_reload_before_the_start_that_fails_is_503(svc, caplog, monkeypatch):
    box = FakeContainer("minio", "exited")
    svc.install(box)

    def reload():
        raise _refused()
    monkeypatch.setattr(box, "reload", reload)

    with caplog.at_level(logging.WARNING, logger="api.services"):
        r = svc.api.client.post("/api/services/minio/start")

    _is_docker_down(svc, r, caplog)
    assert box.started == 0


def test_a_stop_docker_does_not_answer_is_503(svc, caplog, monkeypatch):
    box = FakeContainer("minio", "running")
    svc.install(box)

    def stop(timeout=None):
        raise _refused()
    monkeypatch.setattr(box, "stop", stop)

    with caplog.at_level(logging.WARNING, logger="api.services"):
        r = svc.api.client.post("/api/services/minio/stop")

    _is_docker_down(svc, r, caplog)


@pytest.mark.parametrize("path", ["/api/services/minio/logs", "/api/services/minio/logs?download=1"])
def test_a_log_read_docker_does_not_answer_is_503(svc, caplog, monkeypatch, path):
    box = FakeContainer("minio", "running")
    svc.install(box)

    def logs(**kwargs):
        raise _refused()
    monkeypatch.setattr(box, "logs", logs)

    with caplog.at_level(logging.WARNING, logger="api.services"):
        r = svc.api.client.get(path)

    _is_docker_down(svc, r, caplog)


def test_an_api_error_on_stop_is_still_a_500_of_its_own(svc, caplog, monkeypatch):
    """The daemon answered, with an error: not 'Docker cannot be queried'."""
    box = FakeContainer("minio", "running")
    svc.install(box)

    def stop(timeout=None):
        error = docker.errors.APIError("500 Server Error")
        error.explanation = f"cannot stop: {SOCKET}"
        raise error
    monkeypatch.setattr(box, "stop", stop)

    r = svc.api.client.post("/api/services/minio/stop")

    assert r.status_code == 500
    assert r.json()["detail"]["message"] == "Docker could not stop minio; see the loadout-manager log"
    assert "7c1e" not in r.text


# ── Docker goes away for the look 2 s after the start ────────────────────────

def _reload_fails_after_the_start(box, monkeypatch, error):
    """The reload before the start answers; the one after it raises ``error``."""
    def reload():
        if box.started:
            raise error
    monkeypatch.setattr(box, "reload", reload)


@pytest.mark.parametrize("error", [_refused, _sdk_error], ids=["connection-refused", "docker-exception"])
def test_a_check_after_the_start_docker_does_not_answer_leaves_it_starting(svc, caplog, monkeypatch, error):
    box = FakeContainer("minio", "exited")
    svc.install(box)
    _reload_fails_after_the_start(box, monkeypatch, error())

    with caplog.at_level(logging.WARNING, logger="api.services"):
        r = svc.api.client.post("/api/services/minio/start")

    # Docker took the start: a 503 would read as if nothing had been started
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "starting", "service": "minio"}
    assert box.started == 1
    assert "Cannot check minio after its start: Docker unavailable" in caplog.text
    assert "7c1e" not in r.text


def test_an_api_error_on_the_check_after_the_start_is_still_its_500(svc, caplog, monkeypatch):
    """The daemon answered, with an error: not 'Docker cannot be queried'."""
    box = FakeContainer("minio", "exited")
    svc.install(box)
    error = docker.errors.APIError("500 Server Error")
    error.explanation = f"cannot inspect: {SOCKET}"
    _reload_fails_after_the_start(box, monkeypatch, error)

    r = svc.api.client.post("/api/services/minio/start")

    assert r.status_code == 500
    assert r.json()["detail"]["message"] == "Docker could not start minio; see the loadout-manager log"
    assert "7c1e" not in r.text
