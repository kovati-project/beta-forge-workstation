"""
What needs no credentials carries no exception or compose text (issue #434,
follows #364 / #409): last_error and the GPU telemetry error in /status,
/health and /api/metrics/gpu, and the reason in /api/training/status. Each says
which step failed; the text itself goes to the log.
"""

import logging
import subprocess

import pytest

from test_no_fabricated_data import dk  # noqa: F401

SECRET = "internal-host-9f3a"
SECRET_TEXT = f"open /srv/{SECRET}/compose/.env: permission denied"
SEE_LOG = "see the loadout-manager log"


def _oserror(*_a, **_kw):
    raise OSError(SECRET_TEXT)


def _open_last_error(lm, caplog, *, logged=SECRET) -> str:
    """last_error as an unauthenticated client gets it."""
    err = lm.client.get("/status").json()["last_error"]
    assert err == lm.state["last_error"]
    assert SECRET not in err and '"' not in err      # shell scripts cut at a quote
    assert err.endswith(SEE_LOG)
    assert logged in caplog.text
    return err


def _fail(lm, verb, how, compose_file=None):
    def rule(c):
        if c.verb == verb and (compose_file is None or compose_file in c.compose_files):
            if how == "exit":
                return subprocess.CompletedProcess(c.cmd, 17, "", SECRET_TEXT)
            if how == "timeout":
                return subprocess.TimeoutExpired(["docker", SECRET_TEXT], 1)
            return OSError(SECRET_TEXT)
    lm.docker.rules.append(rule)


HOW = [("exit", "exit 17"), ("timeout", "timed out"), ("oserror", "OSError")]


@pytest.mark.parametrize("how,kind", HOW)
def test_failed_up_and_failed_rollback(lm, caplog, how, kind):
    lm.make_active("inference-pair-b")
    _fail(lm, "up", how)
    with caplog.at_level(logging.WARNING):
        lm.activate("training-unsloth")
    err = _open_last_error(lm, caplog)
    assert f"docker compose up for compose.training.yml: {kind}" in err
    assert "Rolling back to 'inference-pair-b' failed too" in err
    assert f"docker compose up for compose.inference.yml: {kind}" in err


@pytest.mark.parametrize("how,kind", HOW)
def test_failed_up_and_failed_cleanup(lm, caplog, how, kind):
    def rule(c):
        if c.verb == "up":
            _fail(lm, "down", how)          # teardown works, the cleanup does not
    lm.docker.rules.append(rule)
    _fail(lm, "up", "exit")
    lm.make_active("inference-pair-b")
    with caplog.at_level(logging.WARNING):
        lm.activate("training-unsloth")
    err = _open_last_error(lm, caplog)
    assert "cleanup also failed" in err and f"compose.studio.yml: {kind}" in err
    assert "/stop it" in err


@pytest.mark.parametrize("how,kind", HOW)
def test_partial_teardown_and_stop(lm, caplog, how, kind):
    lm.make_active("inference-pair-b")
    _fail(lm, "down", how, "compose.studio.yml")
    # a teardown timeout was always reported as just that, in the log too
    logged = "Timeout stopping compose.studio.yml" if how == "timeout" else SECRET
    with caplog.at_level(logging.WARNING):
        lm.activate("training-unsloth")
    err = _open_last_error(lm, caplog, logged=logged)
    assert "Teardown partly failed" in err and f"compose.studio.yml: {kind}" in err

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        lm.client.post("/stop")
    err = _open_last_error(lm, caplog, logged=logged)
    assert err.startswith("Stop failed") and f"compose.studio.yml: {kind}" in err


@pytest.mark.parametrize("target,says", [
    ("load_profiles", "Cannot load profile 'training-unsloth' (OSError)"),
    ("_start_plan", "Cannot plan 'training-unsloth' (compose files: OSError)"),
    ("stop_all_services", "Switch to 'training-unsloth' failed during stopping (OSError)"),
])
@pytest.mark.anyio
async def test_unexpected_error_in_a_switch(lm, monkeypatch, caplog, target, says):
    lm.make_active("inference-pair-b")

    async def async_oserror():
        _oserror()

    with monkeypatch.context() as m:
        owner = lm.main if target == "load_profiles" else lm.main.switch_steps
        m.setattr(owner, target, async_oserror if target == "stop_all_services" else _oserror)
        with caplog.at_level(logging.WARNING):
            await lm.main.do_switch("training-unsloth")
    assert says in _open_last_error(lm, caplog)


@pytest.mark.anyio
async def test_unexpected_error_in_a_stop(lm, monkeypatch, caplog):
    async def broken():
        _oserror()

    monkeypatch.setattr(lm.main.switch_steps, "stop_all_services", broken)
    with caplog.at_level(logging.WARNING):
        await lm.main.do_stop()
    assert _open_last_error(lm, caplog) == f"Stop failed: OSError; {SEE_LOG}"


def test_unexpected_error_in_the_rollback(lm, monkeypatch, caplog):
    real = lm.main.switch_steps._start_plan

    def plan(name, profile):
        if name == "inference-pair-b":
            _oserror()
        return real(name, profile)

    monkeypatch.setattr(lm.main.switch_steps, "_start_plan", plan)
    _fail(lm, "up", "exit")
    lm.make_active("inference-pair-b")
    with caplog.at_level(logging.WARNING):
        lm.activate("training-unsloth")
    err = _open_last_error(lm, caplog)
    assert "Rolling back to 'inference-pair-b' failed too (OSError)" in err


def test_legacy_whisper_that_cannot_be_removed(lm, monkeypatch, caplog):
    monkeypatch.setattr(lm.main.switch_steps.services_api, "_sdk_find", _oserror)
    with caplog.at_level(logging.WARNING):
        lm.client.post("/stop")
    err = _open_last_error(lm, caplog)
    assert "legacy whisper container (ai-voice): OSError" in err


# ── GPU telemetry: /status, /health, /api/metrics/gpu ────────────────────────

def _telemetry_errors(lm):
    return [lm.client.get("/status").json()["gpu_telemetry"]["error"],
            lm.client.get("/health").json()["gpu_telemetry"]["error"],
            lm.client.get("/api/metrics/gpu").json()["error"]]


@pytest.mark.parametrize("where,stage", [("init_error", "nvmlInit"), ("memory_error", "query GPU 0")])
def test_telemetry_error_keeps_the_stage_not_the_text(lm, caplog, where, stage):
    setattr(lm.nvml, where, OSError(SECRET_TEXT))
    with caplog.at_level(logging.ERROR, logger="api.gpu"):
        errors = _telemetry_errors(lm)
    assert errors == [f"{stage}: OSError ({SEE_LOG})"] * 3
    assert SECRET in caplog.text


# NVML code, class name as pynvml has it, what is said. 31 has no class of its own.
NVML_ERRORS = [
    (12, "NVMLError_LibraryNotFound", "the NVIDIA driver library was not found"),
    (9, "NVMLError_DriverNotLoaded", "the NVIDIA driver is not loaded"),
    (4, "NVMLError_NoPermission", "no permission to access the GPUs"),
    (15, "NVMLError_GpuIsLost", "a GPU is lost"),
    (16, "NVMLError_ResetRequired", "a GPU needs a reset"),
    (17, "NVMLError_OperatingSystem", "the operating system blocks access to the GPUs"),
    (18, "NVMLError_LibRmVersionMismatch", "the NVIDIA driver and library versions do not match"),
    (999, "NVMLError_Unknown", "NVIDIA driver error"),
    (31, "NVMLError", "NVIDIA driver error"),
]


@pytest.mark.parametrize("code,name,cause", NVML_ERRORS, ids=[n[1] + str(n[0]) for n in NVML_ERRORS])
def test_nvml_errors_are_told_apart_in_fixed_words(lm, monkeypatch, caplog, code, name, cause):
    import pynvml

    class NVMLError(Exception):
        def __init__(self, value):
            super().__init__(SECRET_TEXT)
            self.value = value

    kind = NVMLError if name == "NVMLError" else type(name, (NVMLError,), {})
    monkeypatch.setattr(pynvml, "NVMLError", NVMLError, raising=False)
    lm.nvml.init_error = kind(code)
    with caplog.at_level(logging.ERROR, logger="api.gpu"):
        errors = _telemetry_errors(lm)
    assert errors == [f"nvmlInit: {cause} ({name}, NVML code {code}); {SEE_LOG}"] * 3
    assert SECRET in caplog.text


@pytest.mark.parametrize("nvml", [True, False], ids=["nvml-error", "other-error"])
@pytest.mark.anyio
async def test_last_error_points_to_the_log_once(lm, monkeypatch, caplog, nvml):
    """The switch and the rollback both quote the telemetry error, which points
    to the log itself."""
    import pynvml

    class NVMLError(Exception):
        value = 9

    monkeypatch.setattr(pynvml, "NVMLError", NVMLError, raising=False)
    lm.make_active("inference-pair-b")
    lm.nvml.init_error = NVMLError(SECRET_TEXT) if nvml else OSError(SECRET_TEXT)
    with caplog.at_level(logging.WARNING):
        await lm.main.do_switch("training-unsloth")
    err = _open_last_error(lm, caplog)
    assert err.count(SEE_LOG) == 1
    assert err.count("nvmlInit: ") == 2 and "Rolling back to 'inference-pair-b' failed too" in err


# ── GET /api/training/status ─────────────────────────────────────────────────

def test_training_status_does_not_return_dockers_text(dk, caplog):
    dk.host.error = dk.host.DockerException(SECRET_TEXT)
    with caplog.at_level(logging.WARNING, logger="api.training"):
        r = dk.client.get("/api/training/status")
    assert SECRET not in r.text
    assert r.json()["reason"].endswith(f"(Docker cannot be queried; {SEE_LOG})")
    assert SECRET in caplog.text
