"""
Docker that accepts the connection and then fails (api/runtime.py, #682): the
Operations page is told that Docker cannot be queried and nothing is guessed. A
daemon that cannot be connected to at all is in test_no_fabricated_data.py.

The Docker SDK is a stand-in. Not proven here: which exceptions a real daemon
makes docker-py raise.
"""

from types import SimpleNamespace

import pytest

from test_no_fabricated_data import FakeDockerHost, dk  # noqa: F401  (dk is a fixture)

SECRET_PATH = "/var/run/docker-7c1e.sock"
UNAVAILABLE = {"detail": {"message": "Docker cannot be queried; see the loadout-manager log"}}


def _boom(*_args, **_kwargs):
    raise RuntimeError(f"500 Server Error at {SECRET_PATH}")


@pytest.fixture
def broken(dk, monkeypatch):
    """A connected client on which one call (or close) can be made to fail."""
    closed = []

    def install(failing=(), host=None):
        host = host or dk.host
        connect = FakeDockerHost.from_env

        def from_env(**options):
            client = connect(host)

            def close():
                closed.append(True)
                if "close" in failing:
                    _boom()

            client.close = close
            if "list" in failing:
                client.containers.list = _boom
            if "version" in failing:
                client.version = _boom
            return client

        monkeypatch.setattr(dk.runtime.docker, "from_env", from_env)

    return SimpleNamespace(api=dk, install=install, closed=closed)


def test_a_failed_container_list_is_unavailable_not_all_undeployed(broken):
    broken.install(failing={"list"})

    r = broken.api.client.get("/api/operations/services")

    assert r.status_code == 503 and r.json() == UNAVAILABLE
    assert broken.closed, "the client is closed after a failure too"


def test_a_failed_log_read_is_unavailable_without_dockers_text(broken):
    broken.api.host.add("grafana").logs = _boom
    broken.install()

    r = broken.api.client.get("/api/operations/logs", params={"service": "grafana"})

    assert r.status_code == 503 and r.json() == UNAVAILABLE
    assert broken.closed


def test_a_daemon_that_does_not_answer_the_version_call_fails_diagnostics(broken):
    broken.install(failing={"version"})

    body = broken.api.client.get("/api/operations/diagnostics").json()

    check = {c["check"]: c for c in body["diagnostics"]}["Docker Daemon"]
    assert check["status"] == "fail" and "did not answer" in check["detail"]


def test_a_client_that_cannot_be_closed_does_not_spoil_the_answer(broken):
    broken.api.host.add("grafana", logs=b"2026-11-28T10:00:00Z hello\n")
    broken.install(failing={"close"})
    client = broken.api.client

    services = client.get("/api/operations/services")
    logs = client.get("/api/operations/logs", params={"service": "grafana"})
    checks = client.get("/api/operations/diagnostics").json()["diagnostics"]

    assert services.status_code == 200 and services.json()["running"] == 1
    assert logs.status_code == 200 and logs.json()["logs"][0]["message"] == "hello"
    assert {c["check"]: c["status"] for c in checks}["Docker Daemon"] == "pass"
    assert len(broken.closed) >= 3
