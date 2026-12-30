"""
api/gpu.py when NVML fails part of the way (#682). The per-process figure the
whisper watch reads must be "unknown" (None) and never 0, and a failure that
comes back after a recovery must be logged again.

NVML is conftest's stub. Not proven here: which calls a real driver fails.
"""

import logging

import pynvml
import pytest


@pytest.fixture
def gpu(lm, monkeypatch):
    from api import gpu
    monkeypatch.setattr(gpu, "_gpu_last_error", None)
    lm.nvml.processes = {1: [(4242, 1.5)]}
    return gpu


def _fails(*_args):
    raise RuntimeError("GPU is lost")


def test_process_vram_is_unknown_when_nvml_cannot_start(gpu, lm):
    lm.telemetry_down()
    assert gpu.process_vram_gb(1, 4242) is None


def test_process_vram_is_unknown_when_the_process_query_fails(gpu, monkeypatch):
    monkeypatch.setattr(pynvml, "nvmlDeviceGetComputeRunningProcesses", _fails)
    assert gpu.process_vram_gb(1, 4242) is None


def test_process_vram_is_still_reported_when_nvml_shutdown_fails(gpu, monkeypatch):
    monkeypatch.setattr(pynvml, "nvmlShutdown", _fails)
    assert gpu.process_vram_gb(1, 4242) == pytest.approx(1.5)


def test_process_vram_is_read_from_a_library_without_the_graphics_query(gpu, monkeypatch):
    monkeypatch.delattr(pynvml, "nvmlDeviceGetGraphicsRunningProcesses")
    assert gpu.process_vram_gb(1, 4242) == pytest.approx(1.5)


@pytest.mark.parametrize("reported", ["NVIDIA GeForce RTX 4090", b"NVIDIA GeForce RTX 4090"])
def test_each_gpu_carries_the_name_nvml_reports(gpu, lm, monkeypatch, reported):
    monkeypatch.setattr(pynvml, "nvmlDeviceGetName", lambda h: reported)
    assert [g["name"] for g in gpu.read_gpu_telemetry()["gpus"]] == ["NVIDIA GeForce RTX 4090"] * 4


def test_a_name_that_cannot_be_read_does_not_make_the_telemetry_unavailable(gpu, lm, monkeypatch):
    monkeypatch.setattr(pynvml, "nvmlDeviceGetName", _fails)
    telemetry = gpu.read_gpu_telemetry()
    assert telemetry["available"] is True
    assert [g["name"] for g in telemetry["gpus"]] == [None] * 4


def test_a_failure_that_returns_after_a_recovery_is_logged_again(gpu, lm, caplog):
    with caplog.at_level(logging.INFO, logger="api.gpu"):
        lm.telemetry_down()
        gpu.read_gpu_telemetry()
        lm.nvml.init_error = None
        assert gpu.read_gpu_telemetry()["available"] is True
        lm.telemetry_down()
        gpu.read_gpu_telemetry()        # well inside the re-log interval

    assert [r.levelname for r in caplog.records] == ["ERROR", "INFO", "ERROR"]
    assert "recovered" in caplog.records[1].getMessage()


def test_two_failures_that_take_turns_are_logged_once_each(gpu, lm, caplog):
    with caplog.at_level(logging.INFO, logger="api.gpu"):
        for _ in range(3):
            lm.nvml.init_error = RuntimeError()
            gpu.read_gpu_telemetry()
            lm.nvml.init_error = ValueError()
            gpu.read_gpu_telemetry()
    assert ["RuntimeError" in r.getMessage() for r in caplog.records] == [True, False]


def test_a_cache_lifetime_that_is_no_number_falls_back_to_the_default(gpu, monkeypatch):
    monkeypatch.setenv("LOADOUT_GPU_TELEMETRY_TTL", "soon")
    assert gpu._telemetry_ttl() == 1.5
