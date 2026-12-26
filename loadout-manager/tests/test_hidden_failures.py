"""
Failures that api/stack.py, services.py, gpu.py and setup.py used to swallow are
now logged, and where they change the answer, reported to the caller.

Nothing from ``api`` is imported at module level.
"""

import importlib.util
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_stack_rollback import stack, _labels, _record, _rollback  # noqa: F401

API_DIR = Path(__file__).resolve().parents[1] / "api"
SECRET = "internal-host-9f3a"


def _raise(exc):
    def fn(*_a, **_kw):
        raise exc
    return fn


def _logged(caplog, logger, level=logging.WARNING):
    return [r for r in caplog.records if r.name == logger and r.levelno >= level]


def _copy_of(module_file, name):
    """A fresh execution of an api module under another name, so that what it does
    at import can be tested without reloading the one the app uses."""
    spec = importlib.util.spec_from_file_location(name, API_DIR / module_file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── no Docker client at import ───────────────────────────────────────────────

@pytest.mark.parametrize("module", ["stack", "services"])
def test_missing_docker_client_is_logged(api, monkeypatch, caplog, module):
    import docker
    monkeypatch.setattr(docker, "from_env", _raise(RuntimeError("no socket")))
    name = f"api.{module}_without_docker"
    with caplog.at_level(logging.WARNING, logger=name):
        copy = _copy_of(f"{module}.py", name)
    assert copy.docker_client is None
    assert "no socket" in caplog.text
    assert name not in sys.modules


# ── stack.py ─────────────────────────────────────────────────────────────────

def _one_container(monkeypatch, stack_mod):
    containers = [SimpleNamespace(name=n, attrs={"Config": {"Image": f"{n}:1"}, "Image": f"sha256:{n}"})
                  for n in ("grafana", "prometheus")]
    client = SimpleNamespace(containers=SimpleNamespace(list=lambda **_kw: containers))
    monkeypatch.setattr(stack_mod, "docker_client", client)


def test_stack_images_without_docker_is_503_not_an_empty_list(stack, monkeypatch):
    monkeypatch.setattr(stack.stack, "docker_client", None)
    r = stack.client.get("/api/stack/images")
    assert r.status_code == 503
    assert r.json()["detail"]["message"] == "Docker cannot be queried; see the loadout-manager log"


def test_stack_images_logs_an_unreadable_record(stack, monkeypatch, caplog):
    _one_container(monkeypatch, stack.stack)
    stack.record_path.parent.mkdir(parents=True, exist_ok=True)
    stack.record_path.write_text("{ not json")
    with caplog.at_level(logging.WARNING, logger="api.stack"):
        r = stack.client.get("/api/stack/images")
    assert r.status_code == 200
    assert [i["previous_digest"] for i in r.json()["images"]] == [None, None]
    (record,) = _logged(caplog, "api.stack")
    assert "recorded previous images cannot be read" in record.getMessage()


def test_stack_images_logs_a_failing_compose_lookup_once(stack, monkeypatch, caplog):
    _one_container(monkeypatch, stack.stack)
    monkeypatch.setattr(stack.stack.runtime, "find_service", _raise(AttributeError(SECRET)))
    with caplog.at_level(logging.WARNING, logger="api.stack"):
        r = stack.client.get("/api/stack/images")
    assert r.status_code == 200
    assert len(r.json()["images"]) == 2
    assert SECRET not in r.text
    (record,) = _logged(caplog, "api.stack")            # not one per container
    assert "compose files cannot be read" in record.getMessage()
    assert SECRET in caplog.text                        # the traceback


def _check_catalog_error(response, caplog):
    assert response.status_code == 500, response.text
    assert response.json()["detail"]["message"] == \
        "Could not read the compose files; see the loadout-manager log"
    assert SECRET not in response.text
    assert SECRET in caplog.text


def test_rollback_with_a_failing_compose_lookup_is_not_not_found(stack, monkeypatch, caplog):
    monkeypatch.setattr(stack.stack.runtime, "find_service", _raise(AttributeError(SECRET)))
    with caplog.at_level(logging.ERROR, logger="api.stack"):
        r = _rollback(stack)
    _check_catalog_error(r, caplog)
    assert stack.exec.calls == []


def test_rollback_stops_when_a_companion_cannot_be_looked_up(stack, monkeypatch, caplog):
    real = stack.stack.runtime.find_service

    def find(name):
        if name == "authentik-worker":
            raise AttributeError(SECRET)
        return real(name)
    monkeypatch.setattr(stack.stack.runtime, "find_service", find)
    with caplog.at_level(logging.ERROR, logger="api.stack"):
        r = _rollback(stack, "authentik")
    _check_catalog_error(r, caplog)
    assert stack.exec.calls == []                       # nothing was touched


# ── services.py ──────────────────────────────────────────────────────────────

def test_start_with_env_a_directory_does_not_call_secrets_missing(
        api, monkeypatch, tmp_path, caplog):
    # A directory gets past the auth middleware and the opt-out check, which also
    # read this file: all of them are pointed at it, as on a host.
    from api import access, services
    env = tmp_path / ".env"
    env.mkdir()
    monkeypatch.setattr(access, "ENV_FILE", env)
    monkeypatch.setattr(api.secrets, "ENV_FILE", env)
    monkeypatch.setattr(services, "_ENV_FILE", env)
    monkeypatch.setattr(services, "docker_client", object())    # never reached
    with caplog.at_level(logging.ERROR, logger="api.services"):
        r = api.client.post("/api/services/postgres/start")
    assert r.status_code == 503, r.text
    message = r.json()["detail"]["message"]
    assert message.startswith("docker/.env cannot be read")
    assert "Missing" not in message and str(tmp_path) not in r.text
    assert "Cannot read docker/.env to check the secrets of postgres" in caplog.text


def test_log_stream_close_failure_is_a_warning(api, monkeypatch, caplog):
    from api import services

    class Stream:
        def __iter__(self):
            return iter([b"2026-01-01T00:00:00Z hello\n"])

        def close(self):
            raise OSError("still open")

    container = SimpleNamespace(logs=lambda **_kw: Stream())
    monkeypatch.setattr(services, "_get_container", lambda name: container)
    with caplog.at_level(logging.WARNING, logger="api.services"):
        r = api.client.get("/api/services/grafana/logs/stream")
    assert "hello" in r.text
    (record,) = _logged(caplog, "api.services")
    assert record.getMessage() == "Closing the log stream of grafana failed"
    assert "still open" in caplog.text


# ── gpu.py ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("call, message", [
    ("nvmlDeviceGetPowerUsage", "Power of GPU 0 is unknown"),
    ("nvmlDeviceGetPciInfo", "PCI bus id of GPU 0 is unknown"),
    ("nvmlShutdown", "nvmlShutdown failed"),
])
def test_optional_gpu_readings_are_logged_but_not_on_every_poll(
        lm, monkeypatch, caplog, call, message):
    import pynvml
    from api import gpu
    monkeypatch.setattr(pynvml, call, _raise(RuntimeError("Not Supported")))

    def lines():
        return [r.getMessage() for r in _logged(caplog, "api.gpu") if r.getMessage().startswith(message)]

    with caplog.at_level(logging.WARNING, logger="api.gpu"):
        first, second = gpu.read_gpu_telemetry(), gpu.read_gpu_telemetry()
        assert first["available"] and second["available"]
        assert len(lines()) == 1 and "Not Supported" in lines()[0]
        monkeypatch.setattr(gpu, "_GPU_ERROR_RELOG_SECS", 0)    # the interval has passed
        gpu.read_gpu_telemetry()
    assert len(lines()) == 2


# ── setup.py ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("outcome, expected", [
    (FileNotFoundError("nvidia-smi"), "nvidia-smi"),
    (subprocess.TimeoutExpired("nvidia-smi", 10), "timed out"),
    (subprocess.CompletedProcess([], 9, "", "driver mismatch"), "exit 9: driver mismatch"),
])
def test_failed_nvlink_detection_is_logged(api, caplog, outcome, expected):
    api.docker.rules.insert(0, lambda call: outcome if call.cmd[0] == "nvidia-smi" else None)
    with caplog.at_level(logging.WARNING, logger="api.setup"):
        assert api.setup._detect_nvlink_pairs() == []
    (record,) = _logged(caplog, "api.setup")
    assert record.getMessage().startswith("NVLink detection failed")
    assert expected in record.getMessage()


def test_failed_shutdown_after_the_hardware_probe_is_logged(api, monkeypatch, caplog):
    import pynvml
    monkeypatch.setattr(pynvml, "nvmlDeviceGetName", lambda h: "GPU", raising=False)
    monkeypatch.setattr(pynvml, "nvmlShutdown", _raise(RuntimeError("uninitialized")))
    with caplog.at_level(logging.WARNING, logger="api.setup"):
        r = api.client.post("/api/setup/probe")
    assert r.status_code == 200, r.text
    assert "nvmlShutdown failed after the hardware probe: uninitialized" in caplog.text
