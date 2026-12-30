"""
One GPU that cannot be read, or one sensor, does not hide the others (api/gpu.py).

NVML is conftest's stub with the real library's error codes. Not proven here:
which calls a real driver fails when a card is lost.
"""

import logging

import pynvml
import pytest

LOST = "a GPU is lost (GpuIsLost, NVML code 15); see the loadout-manager log"


class GpuIsLost(Exception):
    value = 15


@pytest.fixture
def lose(lm, monkeypatch):
    """lose(2): GPU 2's memory cannot be read any more. lose(): all are back."""
    from api import gpu
    monkeypatch.setattr(gpu, "_gpu_last_error", None)
    monkeypatch.setenv("LOADOUT_GPU_TELEMETRY_TTL", "0")
    monkeypatch.setattr(pynvml, "NVMLError", GpuIsLost, raising=False)
    lost, real = set(), pynvml.nvmlDeviceGetMemoryInfo

    def memory(handle):
        if handle in lost:
            raise GpuIsLost("secret text of the driver")
        return real(handle)

    monkeypatch.setattr(pynvml, "nvmlDeviceGetMemoryInfo", memory)

    def lose(*indices):
        lost.clear()
        lost.update(indices)
    return lose


def _no_sensor(*_args):
    raise RuntimeError("Not Supported")


def test_status_shows_the_others_and_names_the_lost_one(lm, lose):
    lose(2)
    body = lm.client.get("/status").json()
    assert [g["index"] for g in body["gpus"]] == [0, 1, 3]
    assert body["gpu_telemetry"] == {"available": True, "error": None,
                                     "unreadable": [{"index": 2, "error": LOST,
                                                     "nvlink_bridge": "Bridge B"}]}


def test_a_handle_that_cannot_be_had_is_the_same(lm, lose, monkeypatch):
    def handle(i):
        if i == 0:
            raise GpuIsLost()
        return i
    monkeypatch.setattr(pynvml, "nvmlDeviceGetHandleByIndex", handle)
    body = lm.client.get("/status").json()
    assert [g["index"] for g in body["gpus"]] == [1, 2, 3]
    assert [(u["index"], u["error"]) for u in body["gpu_telemetry"]["unreadable"]] == [(0, LOST)]


def test_all_lost_is_unavailable(lm, lose):
    lose(0, 1, 2, 3)
    body = lm.client.get("/status").json()
    assert body["gpus"] == []
    assert body["gpu_telemetry"] == {"available": False, "error": f"query GPU 0: {LOST}",
                                     "unreadable": []}


def test_the_metrics_page_has_a_slot_for_it(lm, lose):
    lose(3)
    body = lm.client.get("/api/metrics/gpu").json()
    assert body["available"] is True and "error" not in body
    assert body["GPU3"] == {"vram_used_gb": None, "vram_total_gb": None, "utilization": None,
                            "temp": None, "power_w": None, "power_limit_w": None,
                            "active": False, "error": LOST}
    assert body["GPU0"]["vram_total_gb"] == 24.0 and "error" not in body["GPU0"]


def test_the_sum_over_all_gpus_is_unknown(lm, lose):
    assert lm.client.get("/api/metrics/system").json()["vram_used_gb"] == 0.0
    lose(3)
    assert lm.client.get("/api/metrics/system").json()["vram_used_gb"] is None


def test_prometheus_gets_the_others(lm, lose):
    lose(1)
    text = lm.client.get("/metrics").text
    assert "loadout_gpu_telemetry_available 1" in text
    assert 'loadout_gpu_vram_used_bytes{gpu="0"}' in text
    assert 'loadout_gpu_vram_used_bytes{gpu="1"}' not in text


def test_the_diagnostics_fail_and_name_it(lm, lose):
    lose(1)
    checks = {c["check"]: c for c in lm.client.get("/api/operations/diagnostics").json()["diagnostics"]}
    gpu = checks["GPU Memory"]
    assert gpu["status"] == "fail"
    assert gpu["detail"].startswith(f"GPU 1 cannot be read: {LOST}. 3 GPU(s) visible, 72.0 GiB")


def test_the_assistant_is_told(lm, lose):
    lose(2)
    said = lm.main._AssistantOps().status()
    assert said["gpu_telemetry_available"] is True and said["gpus_without_reading"] == [2]


def test_it_is_logged_once_and_so_is_its_return(lm, lose, caplog):
    with caplog.at_level(logging.INFO, logger="api.gpu"):
        lose(2)
        for _ in range(3):
            lm.client.get("/status")
        lose()
        lm.client.get("/status")
    assert [r.levelname for r in caplog.records] == ["ERROR", "INFO"]
    assert f"incomplete: GPU 2: {LOST}" in caplog.records[0].getMessage()


def test_the_driver_text_of_each_lost_gpu_is_in_the_log(lm, lose, monkeypatch, caplog):
    from api import gpu
    monkeypatch.setattr(gpu, "_optional_warned", {})

    def handle(i):
        if i in (1, 2):
            raise RuntimeError(f"text-of-{i}")
        return i
    monkeypatch.setattr(pynvml, "nvmlDeviceGetHandleByIndex", handle)
    with caplog.at_level(logging.INFO, logger="api.gpu"):
        said = lm.client.get("/status").text
    assert "text-of-1" in caplog.text and "text-of-2" in caplog.text
    assert "text-of" not in said


# ── Sensors ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("call,field,metric", [
    ("nvmlDeviceGetUtilizationRates", "utilization_pct", "utilization"),
    ("nvmlDeviceGetTemperature", "temp_c", "temp"),
])
def test_a_sensor_the_card_does_not_have_is_unknown(lm, lose, monkeypatch, call, field, metric):
    real = getattr(pynvml, call)
    monkeypatch.setattr(pynvml, call, lambda h, *a: _no_sensor() if h == 1 else real(h, *a))
    body = lm.client.get("/status").json()
    assert body["gpu_telemetry"]["unreadable"] == []
    assert [g[field] is None for g in body["gpus"]] == [False, True, False, False]
    r = lm.client.get("/api/metrics/gpu")
    assert r.status_code == 200, r.text
    assert r.json()["GPU1"][metric] is None and r.json()["GPU1"]["active"] is False
    assert lm.activate("inference-pair-b").status_code == 200


@pytest.mark.parametrize("call", ["nvmlDeviceGetUtilizationRates", "nvmlDeviceGetTemperature",
                                  "nvmlDeviceGetPowerUsage", "nvmlDeviceGetName"])
def test_a_sensor_that_says_the_card_is_gone_counts_as_lost(lm, lose, monkeypatch, call):
    """The memory was still read a moment before."""
    real = getattr(pynvml, call)

    def read(handle, *args):
        if handle == 0:
            raise GpuIsLost()
        return real(handle, *args)
    monkeypatch.setattr(pynvml, call, read)
    body = lm.client.get("/status").json()
    assert [g["index"] for g in body["gpus"]] == [1, 2, 3]
    assert body["gpu_telemetry"]["unreadable"][0]["error"] == LOST
    assert lm.activate("inference-pair-a").status_code == 409
    assert lm.activate("inference-pair-b").status_code == 200


# ── Switches ─────────────────────────────────────────────────────────────────

def test_a_loadout_that_does_not_need_it_starts(lm, lose):
    lose(2)
    r = lm.activate("inference-pair-a")         # GPUs 0 and 3, and 1 for embeddings
    assert r.status_code == 200, r.text
    assert lm.state["active_profile"] == "inference-pair-a"


@pytest.mark.parametrize("lost", [0, 1])
def test_a_loadout_that_needs_it_is_refused_with_the_reason(lm, lose, lost):
    """GPU 1 is not in its exclusive_gpus: gpu_assignment puts a service there."""
    lose(lost)
    r = lm.activate("inference-pair-a")
    assert r.status_code == 409
    assert f"Cannot verify VRAM for 'inference-pair-a': GPU {lost}: {LOST}" in r.text
    assert lm.state["active_profile"] is None


def _gate(lose, profile):
    from api import activation_gates, gpu
    lose(2)
    return activation_gates._check_vram("x", profile, gpu.read_gpu_telemetry(), False)


@pytest.mark.parametrize("profile", [
    {"vram_required_gb": 4},                                        # means every GPU
    {"vram_required_gb": 4, "exclusive_gpus": ["two"]},
    {"exclusive_gpus": [1, 2]},                                     # no amount declared
])
def test_the_gate_refuses_when_in_doubt(lm, lose, profile):
    assert f"GPU 2: {LOST}" in _gate(lose, profile)


@pytest.mark.parametrize("profile", [
    {"exclusive_gpus": [0, 1]}, {"vram_required_gb": 0}, {"vram_required_gb": 4, "exclusive_gpus": [0]}])
def test_the_gate_lets_the_others_through(lm, lose, profile):
    assert _gate(lose, profile) is None
