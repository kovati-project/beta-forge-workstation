"""
An NVIDIA driver that hangs costs the GPU readings, not the API (api/nvml_thread.py).

The hang is a stub: nvmlInit blocks until the test lets it go. Not proven here:
how a real driver hangs. The time limits are shortened.
"""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pynvml
import pytest

from api.nvml_thread import NvmlNotAnswering, NvmlThread

SAID = "the NVIDIA driver does not answer"


class Hang:
    """Blocks whoever calls it while `on`."""

    def __init__(self, real):
        self.real, self.on, self.calls = real, False, 0
        self.go = threading.Event()

    def __call__(self, *args):
        self.calls += 1
        if self.on:
            assert self.go.wait(30), "the test did not end the hang"
        return self.real(*args)

    def end(self):
        self.on = False
        self.go.set()


@pytest.fixture
def driver(lm, monkeypatch):
    from api import gpu, nvml_thread
    monkeypatch.setattr(gpu, "GATE_LIMIT", 0.6)
    monkeypatch.setattr(gpu, "POLL_LIMIT", 0.3)
    monkeypatch.setattr(gpu, "HEALTH_LIMIT", 0.1)
    monkeypatch.setattr(gpu, "_gpu_last_error", None)
    monkeypatch.setenv("LOADOUT_GPU_TELEMETRY_TTL", "0")
    monkeypatch.setattr(lm.main, "HEALTH_LIMIT", 0.1)
    hang = Hang(pynvml.nvmlInit)
    monkeypatch.setattr(pynvml, "nvmlInit", hang)
    yield hang
    hang.end()
    nvml_thread.call(lambda: None, 10)      # the thread is free for the next test


def _took(fn):
    began = time.monotonic()
    fn()
    return time.monotonic() - began


# ── The thread ───────────────────────────────────────────────────────────────

@pytest.fixture
def blocked():
    """(thread, release): an NvmlThread with a call that is stuck."""
    nvml, release, started = NvmlThread(), threading.Event(), threading.Event()

    def stuck():
        started.set()
        release.wait(30)
        return "late"

    with pytest.raises(NvmlNotAnswering):
        nvml.call(stuck, 0.05, key="poll")
    assert started.is_set()
    yield nvml, release
    release.set()


def test_a_result_and_an_error_reach_the_caller():
    nvml = NvmlThread()
    assert nvml.call(lambda: 7, 5) == 7
    with pytest.raises(ZeroDivisionError):
        nvml.call(lambda: 1 / 0, 5)
    assert nvml.call(lambda: threading.current_thread().name, 5) == "nvml"


def test_a_caller_during_a_hang_is_told_at_once(blocked):
    nvml, _ = blocked
    time.sleep(0.1)

    def ask():
        with pytest.raises(NvmlNotAnswering) as e:
            nvml.call(lambda: 1, 0.1)
        assert e.value.stuck_for >= 0.1
    assert _took(ask) < 0.08


def test_what_nobody_waits_for_any_more_is_not_run(blocked):
    nvml, release = blocked
    ran = []
    with pytest.raises(NvmlNotAnswering):
        nvml.call(lambda: ran.append("given up"), 0.3)
    release.set()
    assert nvml.call(lambda: "again", 5) == "again"
    assert ran == []


def test_a_call_that_is_running_is_shared_by_its_key_only(blocked):
    nvml, release = blocked
    with ThreadPoolExecutor(2) as pool:
        shared = pool.submit(nvml.call, lambda: "own", 5, "poll")
        fresh = pool.submit(nvml.call, lambda: "own", 5)
        time.sleep(0.1)
        release.set()
        assert shared.result(5) == "late"
        assert fresh.result(5) == "own"


# ── The API during a hang ────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/status", "/health", "/metrics", "/api/metrics/gpu",
                                  "/api/metrics/system"])
def test_an_endpoint_answers_while_the_driver_hangs(lm, driver, path):
    driver.on = True
    first = _took(lambda: lm.client.get("/status"))
    assert first < 2
    r = []
    assert _took(lambda: r.append(lm.client.get(path))) < 2
    assert r[0].status_code == 200, r[0].text


def test_the_answers_name_the_driver(lm, driver):
    driver.on = True
    for path in ("/status", "/health"):
        time.sleep(0.05)
        telemetry = lm.client.get(path).json()["gpu_telemetry"]
        assert telemetry == {"available": False, "error": f"NVML: {SAID}", "unreadable": []}, path
    assert SAID in lm.client.get("/api/metrics/gpu").json()["error"]


def test_many_pollers_do_not_use_up_the_threads(lm, driver):
    """60 requests: more than the 40 threads the sync endpoints share."""
    driver.on = True
    with ThreadPoolExecutor(60) as pool:
        began = time.monotonic()
        codes = {f.result(20).status_code
                 for f in [pool.submit(lm.client.get, "/status") for _ in range(60)]}
        assert codes == {200}
        assert lm.client.get("/loadouts").status_code == 200
        assert time.monotonic() - began < 10
    assert driver.calls == 1


def test_health_does_not_blame_a_driver_it_barely_waited_for(lm, driver, caplog):
    driver.on = True
    with caplog.at_level(logging.INFO, logger="api.gpu"):
        body = lm.client.get("/health").json()
    assert body["status"] == "ok"
    assert body["gpu_telemetry"] == {"available": False, "error": "NVML: no reading yet",
                                     "unreadable": []}
    assert caplog.records == []


def test_the_last_reading_stays_for_a_while(lm, driver, monkeypatch):
    from api import gpu
    assert len(lm.client.get("/status").json()["gpus"]) == 4
    driver.on = True
    body = lm.client.get("/status").json()
    assert body["gpu_telemetry"]["available"] is True and len(body["gpus"]) == 4
    monkeypatch.setattr(gpu, "KEEP_READING_SECS", 0.0)
    assert lm.client.get("/status").json()["gpu_telemetry"]["error"] == f"NVML: {SAID}"


def test_a_slow_answer_is_kept_for_the_next_poll(lm, driver):
    from api import nvml_thread
    driver.on = True
    assert lm.client.get("/status").json()["gpus"] == []
    driver.go.set()                              # answers after the poll gave up
    nvml_thread.call(lambda: None, 10)
    driver.go.clear()
    assert len(lm.client.get("/status").json()["gpus"]) == 4


def test_it_recovers_by_itself_and_says_so_once(lm, driver, caplog):
    driver.on = True
    with caplog.at_level(logging.INFO, logger="api.gpu"):
        for _ in range(3):
            lm.client.get("/status")
        driver.end()
        from api import nvml_thread
        nvml_thread.call(lambda: None, 10)
        assert lm.client.get("/status").json()["gpu_telemetry"]["available"] is True
    assert [r.levelname for r in caplog.records] == ["ERROR", "INFO"]


def test_a_driver_that_is_always_too_slow_is_logged_once(lm, driver, monkeypatch, caplog):
    """It answers every read, each after the poll gave up."""
    from api import gpu, nvml_thread
    monkeypatch.setattr(gpu, "KEEP_READING_SECS", 0.0)
    real = driver.real
    driver.real = lambda: (time.sleep(0.5), real())
    with caplog.at_level(logging.INFO, logger="api.gpu"):
        for _ in range(3):
            assert lm.client.get("/status").json()["gpus"] == []
            nvml_thread.call(lambda: None, 10)
        assert [r.levelname for r in caplog.records] == ["ERROR"]
        driver.real = real
        assert len(lm.client.get("/status").json()["gpus"]) == 4
    assert [r.levelname for r in caplog.records] == ["ERROR", "INFO"]


# ── Switches ─────────────────────────────────────────────────────────────────

def test_a_switch_is_refused_with_the_reason(lm, driver):
    lm.make_active("inference-pair-b")
    driver.on = True
    r = lm.activate("training-unsloth")
    assert r.status_code == 409 and SAID in r.text, r.text
    assert lm.state["active_profile"] == "inference-pair-b"
    assert lm.state["switching"] is False


def test_the_gate_does_not_use_the_kept_reading(lm, driver):
    assert lm.client.get("/status").json()["gpus"]
    driver.on = True
    r = lm.activate("training-unsloth")
    assert r.status_code == 409 and SAID in r.text, r.text


def test_the_gate_does_not_join_a_poll_that_already_runs(lm, driver, monkeypatch):
    """What it began to read may be older than the question."""
    from api import gpu
    monkeypatch.setattr(gpu, "GATE_LIMIT", 10.0)
    driver.on = True
    lm.client.get("/status")                    # gives up; its read is still running
    assert driver.calls == 1
    with ThreadPoolExecutor(1) as pool:
        gate = pool.submit(gpu.read_gpu_telemetry)
        time.sleep(0.1)
        lm.set_free(1)
        driver.end()
        assert [g["vram_free_gb"] for g in gate.result(20)["gpus"]] == [1.0] * 4
    assert driver.calls == 2


def test_a_hang_after_the_teardown_ends_the_switch(lm, driver, monkeypatch):
    lm.make_active("inference-pair-b")
    real = lm.main.switch_steps.stop_all_services

    async def stop_then_hang(*args, **kwargs):
        result = await real(*args, **kwargs)
        driver.on = True
        return result

    monkeypatch.setattr(lm.main.switch_steps, "stop_all_services", stop_then_hang)
    assert lm.activate("training-unsloth").status_code == 200
    assert lm.state["switching"] is False and lm.state["phase"] is None
    assert SAID in lm.state["last_error"]


def test_idle_can_still_be_activated(lm, driver):
    driver.on = True
    assert lm.activate("idle").status_code == 200


# ── The other readers ────────────────────────────────────────────────────────

def test_the_process_memory_is_unknown(lm, driver):
    from api import gpu
    driver.on = True
    answers = []
    assert _took(lambda: answers.append(gpu.process_vram_gb(1, 4242))) < 2
    assert answers == [None]


def test_the_setup_probe_says_so(lm, driver, monkeypatch):
    from api import setup
    monkeypatch.setattr(setup, "GATE_LIMIT", 0.3)
    driver.on = True
    r = lm.client.post("/api/setup/probe")
    assert r.status_code == 503 and SAID in r.text, r.text


def test_the_diagnostics_say_so(lm, driver):
    driver.on = True
    checks = {c["check"]: c for c in lm.client.get("/api/operations/diagnostics").json()["diagnostics"]}
    assert checks["GPU Memory"]["status"] == "fail" and SAID in checks["GPU Memory"]["detail"]
