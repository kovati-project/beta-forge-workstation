"""
The 200 answers of the health and diagnostics routes, and the reasons of
GET /api/network, carry no exception or command text: fixed words say which step
failed and how, and the text goes to the log, once while the failure lasts. The
GPU telemetry error in them is covered here and in test_open_error_text_434.py.
"""

import logging
import sys
from types import SimpleNamespace

import pytest
import requests

from test_no_fabricated_data import dk  # noqa: F401

MARKER = "internal-host-9f3a"
SEE_LOG = "see the loadout-manager log"


def _as_docker_py(dk, inner):
    """``inner`` wrapped as docker-py does: by requests, then in DockerException."""
    try:
        try:
            try:
                raise inner
            except OSError:
                raise requests.ConnectionError(f"Connection aborted. {MARKER}")
        except requests.ConnectionError as e:
            raise dk.host.DockerException(f"Error while fetching server API version: {e}") from e
    except dk.host.DockerException as e:
        return e


def _api_error(dk):
    response = requests.Response()
    response.status_code = 500
    try:
        try:
            raise requests.HTTPError(f"500 Server Error for {MARKER}", response=response)
        except requests.HTTPError:
            raise KeyError("ApiVersion")
    except KeyError as e:
        wrapped = dk.host.DockerException(f"Invalid response from docker daemon {MARKER}")
        wrapped.__cause__ = e
        return wrapped


KINDS = {
    "no-socket": (lambda dk: _as_docker_py(dk, FileNotFoundError(2, MARKER)), "not reachable"),
    "refused": (lambda dk: _as_docker_py(dk, ConnectionRefusedError(111, MARKER)), "not reachable"),
    "permission": (lambda dk: _as_docker_py(dk, PermissionError(13, MARKER)), "permission denied"),
    "socket-timeout": (lambda dk: _as_docker_py(dk, TimeoutError(MARKER)), "timed out"),
    "read-timeout": (lambda dk: requests.ReadTimeout(MARKER), "timed out"),
    "api-error": (_api_error, "HTTP 500"),
    "other": (lambda dk: RuntimeError(MARKER), "RuntimeError"),
}


def _answers(dk):
    """What the three routes say about Docker, and their whole bodies."""
    replies = [dk.client.get(path) for path in
               ("/api/operations/health", "/api/operations/diagnostics", "/api/network")]
    assert [r.status_code for r in replies] == [200] * 3
    health, diagnostics, network = (r.json() for r in replies)
    check = {c["check"]: c for c in diagnostics["diagnostics"]}["Docker Daemon"]
    reason = next(r for r in health["reasons"] if r.startswith("Docker"))
    assert check["status"] == "fail" and health["status"] == "degraded"
    return (reason, check["detail"], network["caddy_reason"]), "".join(r.text for r in replies)


@pytest.mark.parametrize("error,kind", KINDS.values(), ids=KINDS.keys())
def test_docker_cannot_be_connected_to(dk, caplog, error, kind):
    dk.host.error = error(dk)
    with caplog.at_level(logging.WARNING):
        (health, check, caddy), raw = _answers(dk)
    what = f"cannot connect to Docker: {kind}"
    assert health == f"Docker daemon unavailable: {what} ({SEE_LOG})"
    assert check == f"{what} ({SEE_LOG})"
    assert caddy == f"{what}; {SEE_LOG}"
    assert MARKER not in raw
    assert MARKER in caplog.text


def test_docker_fails_after_connecting(dk, monkeypatch, caplog):
    """The words say which call failed: the version call, or the container list."""
    connect = dk.runtime.docker.from_env

    def from_env(**options):
        client = connect()

        def version():
            raise requests.ReadTimeout(MARKER)

        def listing(all=False):
            raise requests.ConnectionError(MARKER)

        client.version, client.containers.list = version, listing
        return client

    monkeypatch.setattr(dk.runtime.docker, "from_env", from_env)
    with caplog.at_level(logging.WARNING):
        (health, check, caddy), raw = _answers(dk)
    assert health == f"Docker daemon unavailable: Docker did not answer: timed out ({SEE_LOG})"
    assert check == f"Docker did not answer: timed out ({SEE_LOG})"
    assert caddy == f"cannot list containers: not reachable; {SEE_LOG}"
    assert MARKER not in raw
    assert MARKER in caplog.text


def test_a_lasting_docker_failure_is_logged_once_per_route(dk, caplog):
    dk.host.error = dk.host.DockerException(MARKER)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            _answers(dk)
    said = [r.getMessage() for r in caplog.records if MARKER in r.getMessage()]
    assert sorted(m.split(":")[0] for m in said) == ["Diagnostics", "Health", "Network status"]


def test_unreadable_data_disk_names_the_probed_path_and_the_error_class(
        dk, monkeypatch, tmp_path, caplog):
    from api import operations

    def disk_usage(path):
        raise PermissionError(13, f"Permission denied {MARKER}")

    monkeypatch.setattr(operations, "DATA_PROBE_PATHS", (str(tmp_path),))
    monkeypatch.setattr(operations.shutil, "disk_usage", disk_usage)
    with caplog.at_level(logging.WARNING, logger=operations.__name__):
        first = dk.client.get("/api/operations/diagnostics")
        dk.client.get("/api/operations/diagnostics")
    check = {c["check"]: c for c in first.json()["diagnostics"]}["Storage Capacity"]
    assert check["status"] == "unknown"
    assert check["detail"] == f"cannot read {tmp_path}: PermissionError ({SEE_LOG})"
    assert MARKER not in first.text
    assert len([r for r in caplog.records if MARKER in r.getMessage()]) == 1


def test_gpu_failure_in_diagnostics_and_in_a_refused_activation(dk, lm, caplog):
    """The diagnostics check and the VRAM refusal quote the telemetry error."""
    lm.nvml.init_error = OSError(MARKER)
    with caplog.at_level(logging.ERROR, logger="api.gpu"):
        diagnostics = dk.client.get("/api/operations/diagnostics")
        refused = lm.activate("inference-pair-a")
    check = {c["check"]: c for c in diagnostics.json()["diagnostics"]}["GPU Memory"]
    said = f"nvmlInit: OSError ({SEE_LOG})"
    assert check["detail"] == f"GPU telemetry unavailable: {said}"
    assert refused.status_code == 409 and said in refused.json()["detail"]["message"]
    assert MARKER not in diagnostics.text and MARKER not in refused.text
    assert MARKER in caplog.text


# ── GET /api/network: commands, Caddy's config, interfaces ───────────────────

def _network_twice(dk, caplog):
    """The body, after checking that MARKER is logged once and not answered."""
    with caplog.at_level(logging.WARNING, logger="api.network"):
        first = dk.client.get("/api/network")
        dk.client.get("/api/network")
    assert first.status_code == 200 and MARKER not in first.text
    assert len([r for r in caplog.records if MARKER in r.getMessage()]) == 1
    return first.json()


ENDS = [(1, "exit 1"), (124, "timed out after 180s")]


@pytest.mark.parametrize("rc,end", ENDS)
def test_a_failed_wg_show_says_how_it_ended(dk, caplog, rc, end):
    dk.exec.on(lambda a: a[0] == "wg", rc=rc, lines=[f"Unable to access interface: {MARKER}"])
    body = _network_twice(dk, caplog)
    assert body["wireguard_reason"] == f"wg show failed ({end}); {SEE_LOG}"


# the exec is a Docker read: its limit is the reads', not _run's default
@pytest.mark.parametrize("rc,end", [(1, "exit 1"), (124, "timed out after 10s")])
def test_a_failed_admin_api_read_says_how_it_ended(dk, caplog, rc, end):
    dk.host.add("caddy", "running")
    dk.exec.on(lambda a: "wget" in a, rc=rc, lines=[f"wget: {MARKER}"])
    body = _network_twice(dk, caplog)
    assert body["routes_reason"] == (
        f"could not read Caddy's admin API in the caddy container ({end}); {SEE_LOG}")


def test_an_unexpected_caddy_config_is_named_without_the_error(dk, monkeypatch, caplog):
    from api import network

    def walk(servers):
        raise TypeError(MARKER)

    dk.host.add("caddy", "running")
    dk.exec.on(lambda a: "wget" in a, lines=["{}"])
    monkeypatch.setattr(network, "_routes_from_servers", walk)
    body = _network_twice(dk, caplog)
    assert body["routes_reason"] == f"Caddy's config has an unexpected shape; {SEE_LOG}"


def test_unreadable_interfaces_name_the_error_class(dk, monkeypatch, caplog):
    def fail():
        raise PermissionError(MARKER)

    monkeypatch.setitem(sys.modules, "psutil",
                        SimpleNamespace(net_if_addrs=fail, net_if_stats=fail))
    body = _network_twice(dk, caplog)
    assert body["interfaces"]["reason"] == f"cannot read interfaces: PermissionError; {SEE_LOG}"
