"""#403: a failed whisper model load must show as degraded, not "idle healthy";
VRAM a failed load leaves behind must be noticed; whisper is restarted only
inside its loadout and rate-limited; loadout_service_degraded is exported.

httpx is a MockTransport, Docker a fake client and NVML the conftest stub; no
network, no GPU. What this cannot prove: that faster-whisper-server's /api/ps
stays empty after a real failed load, that NVML inside the loadout-manager
container lists whisper's host pid, and what an idle whisper really holds
(host checks; see the PR)."""

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from tests.test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401
from tests.test_whisper_health_probe import IDLE, LOADED, OK, probe  # noqa: F401

PID = 4242
GPU = 2   # whisper's GPU in every loadout that includes it (profiles.yaml)


class Whisper(FakeContainer):
    """The whisper container: a host pid and a start time, restartable."""

    def __init__(self, status="running", age=120, pid=PID):
        super().__init__("whisper", status)
        self.restarted = 0
        self.attrs["State"].update(Pid=pid, StartedAt=self._ago(age))

    @staticmethod
    def _ago(seconds):
        return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()

    def restart(self, timeout=10):
        self.restarted += 1
        self.id = f"{self.restarted:064d}"                 # a new instance
        self.attrs["State"]["StartedAt"] = self._ago(0)


@pytest.fixture
def wd(probe, monkeypatch):
    from api import whisper_watchdog
    monkeypatch.setattr(whisper_watchdog, "_state", {"degraded": None, "detail": None, "at": None})
    monkeypatch.setattr(whisper_watchdog, "_restarts", [])
    monkeypatch.setattr(whisper_watchdog, "_limited_logged", {"at": None})
    monkeypatch.delenv("WHISPER_AUTO_RESTART", raising=False)
    return whisper_watchdog


def _status(svc):
    return svc.api.client.get("/api/services").json()["whisper-stt"]


def _tick(wd):
    asyncio.run(wd.tick())


def _advance(probe, seconds):
    probe.clock["t"] += seconds


def _leak(lm, gb):
    lm.nvml.processes = {GPU: [(PID, gb), (999, 18.0)]}      # 999: a vLLM worker on the same card


# -- 1. failed load: silent-WAV probe after a start / a model drop -----------

def test_failed_load_after_start_is_degraded_not_idle_healthy(lm, svc, probe):
    """#246's Verify case: the model cannot load (CUDA OOM or a wrong
    WHISPER_MODEL), /api/ps stays empty, and every transcription is a 500."""
    probe.routes["/api/ps"] = IDLE
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="CUDA failed with error out of memory")
    svc.install(Whisper(age=120))
    body = _status(svc)
    assert body["status"] == "degraded"
    assert "transcription probe failed" in body["status_detail"]
    assert "out of memory" not in body["status_detail"]        # the body is logged, not returned
    (req,) = probe.posts()
    assert req.url.path == "/v1/audio/transcriptions" and b"RIFF" in req.content


def test_wrong_model_name_is_degraded(lm, svc, probe):
    probe.routes["/api/ps"] = IDLE
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(
        500, text="Repository Not Found for url: https://huggingface.co/api/models/Systran/nope")
    svc.install(Whisper(age=120))
    assert _status(svc)["status"] == "degraded"


def test_start_probe_that_loads_is_healthy_and_cached(lm, svc, probe):
    probe.routes["/api/ps"] = IDLE
    svc.install(Whisper(age=120))
    assert _status(svc)["status"] == "running"
    for _ in range(30):                     # 15 min of polls: no second load
        _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
        assert _status(svc)["status"] == "running"
    assert len(probe.posts()) == 1


def test_long_running_whisper_first_seen_is_not_probed(lm, svc, probe):
    """A loadout-manager restart must not load the model: a container older
    than PROBE_TTL that this process sees for the first time is not "just
    started"."""
    probe.routes["/api/ps"] = IDLE
    svc.install(Whisper(age=int(probe.voice.PROBE_TTL_SECONDS) + 60))
    assert _status(svc)["status"] == "running"
    assert probe.posts() == []


def test_failed_load_after_the_model_drops_is_degraded(lm, svc, probe):
    svc.install(Whisper(age=3600))
    assert _status(svc)["status"] == "running"              # loaded model, probe ok
    probe.routes["/api/ps"] = IDLE
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="CUDA failed with error out of memory")
    _advance(probe, probe.voice.PROBE_TTL_SECONDS + 1)
    body = _status(svc)
    assert body["status"] == "degraded" and "probe failed" in body["status_detail"]
    assert len(probe.posts()) == 2


def test_a_failed_idle_probe_is_retried_and_recovers(lm, svc, probe):
    probe.routes["/api/ps"] = IDLE
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="CUDA error")
    svc.install(Whisper(age=120))
    assert _status(svc)["status"] == "degraded"
    probe.routes["/v1/audio/transcriptions"] = OK            # VRAM was freed meanwhile
    _advance(probe, probe.voice.PROBE_RETRY_SECONDS + 1)
    assert _status(svc)["status"] == "running"
    _advance(probe, probe.voice.PROBE_RETRY_SECONDS + 1)
    _status(svc)
    assert len(probe.posts()) == 2                           # success: no more idle probes


def test_idle_probe_times_out_undecided_not_degraded(lm, svc, probe):
    probe.routes["/api/ps"] = IDLE
    probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("loading")
    svc.install(Whisper(age=120))
    assert _status(svc)["status"] == "running"
    assert probe.voice.IDLE_PROBE_TIMEOUT_SECONDS > probe.voice.PROBE_TIMEOUT_SECONDS


@pytest.mark.parametrize("busy", ["switching", "rotating", "maintenance"])
def test_idle_probe_never_loads_a_model_during_a_switch_or_maintenance(lm, svc, probe, main_module,
                                                                       monkeypatch, busy):
    probe.routes["/api/ps"] = IDLE
    if busy == "maintenance":
        main_module._maintenance.append("a config update")
    else:
        monkeypatch.setitem(main_module.state, busy, True)
    svc.install(Whisper(age=120))
    asyncio.run(probe.voice.probe_whisper())
    assert probe.posts() == []


def test_idle_probe_fails_closed_when_profiles_cannot_be_read(lm, svc, probe, main_module, monkeypatch):
    probe.routes["/api/ps"] = IDLE

    def broken():
        raise OSError("profiles.yaml unreadable")

    monkeypatch.setattr(main_module, "load_profiles", broken)
    svc.install(Whisper(age=120))
    asyncio.run(probe.voice.probe_whisper())
    assert probe.posts() == []


# -- 2. leak detection: NVML memory with no model loaded ---------------------

def test_vram_held_with_no_model_is_degraded(lm, svc, probe):
    """#131: a failed load left ~1.4 GiB on the GPU while /api/ps is empty."""
    probe.routes["/api/ps"] = IDLE
    svc.install(Whisper(age=3600))
    _leak(lm, 1.4)
    assert _status(svc)["status"] == "running"                 # not confirmed yet
    _advance(probe, probe.voice.LEAK_CONFIRM_SECONDS + 1)
    body = _status(svc)
    assert body["status"] == "degraded"
    assert body["status_detail"].startswith(probe.voice.LEAK_DETAIL) and "1.40 GiB" in body["status_detail"]
    assert probe.posts() == []                                  # detected without loading anything


def test_leak_overrides_a_cached_success(lm, svc, probe):
    svc.install(Whisper(age=3600))
    assert _status(svc)["status"] == "running"                  # loaded, probe ok (cached 10 min)
    probe.routes["/api/ps"] = IDLE
    _leak(lm, 1.4)
    for _ in range(3):
        _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
        body = _status(svc)
    assert body["status"] == "degraded"


def test_memory_during_a_load_is_not_a_leak(lm, svc, probe):
    """/api/ps can be empty while the weights are already on the GPU."""
    probe.routes["/api/ps"] = IDLE
    svc.install(Whisper(age=3600))
    _leak(lm, 1.8)
    assert _status(svc)["status"] == "running"
    probe.routes["/api/ps"] = LOADED                             # load finished
    _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
    assert _status(svc)["status"] == "running"
    probe.routes["/api/ps"] = IDLE                               # unloaded; context only
    _leak(lm, 0.4)
    _advance(probe, probe.voice.LEAK_CONFIRM_SECONDS + 1)
    assert _status(svc)["status"] == "running"


# -- 3. healthy idle stays healthy -------------------------------------------

def test_healthy_idle_whisper_stays_healthy(lm, svc, probe):
    probe.routes["/api/ps"] = IDLE
    svc.install(Whisper(age=3600))
    _leak(lm, 0.4)                                               # CUDA context only
    for _ in range(40):
        _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
        body = _status(svc)
        assert body["status"] == "running", body
    assert probe.posts() == []


def test_unknown_per_process_memory_is_not_a_leak(lm, svc, probe):
    """NVML that cannot match whisper's pid (no pid=host) is "unknown", not 0
    and not a leak."""
    probe.routes["/api/ps"] = IDLE
    svc.install(Whisper(age=3600))
    lm.nvml.processes = {GPU: [(999, 18.0)]}
    _advance(probe, 3600)
    assert _status(svc)["status"] == "running"


# -- 4. restart: only inside the loadout -------------------------------------

def _leaking(lm, svc, probe, **kw):
    probe.routes["/api/ps"] = IDLE
    _leak(lm, 1.4)
    w = Whisper(age=3600, **kw)
    vllm = FakeContainer("vllm-4gpu", "running")
    vllm.restart = lambda **_: pytest.fail("vLLM must never be touched")
    svc.install(w, vllm)
    return w, vllm


def _until_degraded(wd, probe):
    _tick(wd)
    _advance(probe, probe.voice.LEAK_CONFIRM_SECONDS + 1)
    _tick(wd)


def test_watchdog_restarts_a_leaking_whisper_in_its_loadout(lm, svc, probe, wd):
    w, vllm = _leaking(lm, svc, probe)
    _until_degraded(wd, probe)
    assert w.restarted == 1
    assert vllm.started == vllm.stopped == 0
    assert w.started == 0                                        # restart, not start
    assert not lm.main._maintenance                              # the claim was released
    # the restarted container is judged afresh: in grace, then its start probe
    lm.nvml.processes = {}
    _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
    _tick(wd)
    assert wd.status()["degraded"] is False                      # in grace: not degraded


def test_watchdog_restarts_after_a_failed_load_probe(lm, svc, probe, wd):
    probe.routes["/api/ps"] = IDLE
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="CUDA failed with error out of memory")
    w = Whisper(age=120)
    svc.install(w)
    _tick(wd)
    assert w.restarted == 1


@pytest.mark.parametrize("active", ["inference-pair-a", "training-unsloth", None])
def test_no_restart_when_the_active_loadout_lacks_whisper(lm, svc, probe, wd, main_module,
                                                          monkeypatch, active):
    w, _ = _leaking(lm, svc, probe)
    monkeypatch.setitem(main_module.state, "active_profile", active)
    _until_degraded(wd, probe)
    _advance(probe, 3600)
    _tick(wd)
    assert w.restarted == 0 and w.started == 0
    assert probe.calls == []                                     # not even probed


def test_no_restart_while_switching(lm, svc, probe, wd, main_module, monkeypatch):
    w, _ = _leaking(lm, svc, probe)
    _tick(wd)
    _advance(probe, probe.voice.LEAK_CONFIRM_SECONDS + 1)
    monkeypatch.setitem(main_module.state, "switching", True)
    _tick(wd)
    assert w.restarted == 0


def test_no_restart_during_maintenance(lm, svc, probe, wd, main_module):
    w, _ = _leaking(lm, svc, probe)
    _tick(wd)
    _advance(probe, probe.voice.LEAK_CONFIRM_SECONDS + 1)
    asyncio.run(probe.voice.probe_whisper())                     # degraded verdict cached
    main_module._maintenance.append("a config update")
    asyncio.run(wd._restart(probe.voice.LEAK_DETAIL))
    assert w.restarted == 0


def test_a_stopped_whisper_is_never_started(lm, svc, probe, wd):
    w = Whisper(status="exited")
    svc.install(w)
    _tick(wd)
    asyncio.run(wd._restart(probe.voice.LEAK_DETAIL))
    assert w.started == 0 and w.restarted == 0


def test_unreachable_whisper_is_degraded_but_not_restarted(lm, svc, probe, wd):
    probe.routes["/api/ps"] = httpx.ConnectError("refused")
    w = Whisper(age=3600)
    svc.install(w)
    _tick(wd)
    assert wd.status()["degraded"] is True and w.restarted == 0


def test_auto_restart_can_be_turned_off(lm, svc, probe, wd, monkeypatch):
    monkeypatch.setenv("WHISPER_AUTO_RESTART", "0")
    w, _ = _leaking(lm, svc, probe)
    _until_degraded(wd, probe)
    assert w.restarted == 0 and wd.status()["degraded"] is True


# -- 5. rate limit -----------------------------------------------------------

def _keep_leaking_after_restarts(w, lm, probe, wd, rounds, gap):
    for _ in range(rounds):
        _advance(probe, gap)
        w.attrs["State"]["StartedAt"] = Whisper._ago(3600)   # past grace, not a young start
        _leak(lm, 1.4)
        _tick(wd)
        _advance(probe, probe.voice.LEAK_CONFIRM_SECONDS + 1)
        _tick(wd)


def test_restarts_are_at_least_the_minimum_gap_apart(lm, svc, probe, wd):
    w, _ = _leaking(lm, svc, probe)
    _until_degraded(wd, probe)
    assert w.restarted == 1
    _keep_leaking_after_restarts(w, lm, probe, wd, rounds=3, gap=60)
    assert w.restarted == 1                                      # well inside the 10 min gap
    _keep_leaking_after_restarts(w, lm, probe, wd, rounds=1, gap=wd.RESTART_MIN_GAP_SECONDS)
    assert w.restarted == 2


def test_restarts_are_capped_per_window(lm, svc, probe, wd):
    w, _ = _leaking(lm, svc, probe)
    _until_degraded(wd, probe)
    # restarts at 0, ~661 s, ~1322 s; the rounds at ~1983, ~2644 and ~3305 s are refused
    _keep_leaking_after_restarts(w, lm, probe, wd, rounds=5, gap=wd.RESTART_MIN_GAP_SECONDS)
    assert w.restarted == wd.RESTART_LIMIT == 3
    assert wd.status()["degraded"] is True                       # stays degraded: the alert fires
    _advance(probe, wd.RESTART_WINDOW_SECONDS)                   # the window moves on
    _keep_leaking_after_restarts(w, lm, probe, wd, rounds=1, gap=1)
    assert w.restarted == 4


# -- 6. metric ---------------------------------------------------------------

def _degraded_metric(lm):
    text = lm.client.get("/metrics").text
    assert "# TYPE loadout_service_degraded gauge" in text
    return [l for l in text.splitlines() if l.startswith("loadout_service_degraded")]


def test_metric_reports_degraded_whisper(lm, svc, probe, wd, monkeypatch):
    monkeypatch.setenv("WHISPER_AUTO_RESTART", "0")
    _leaking(lm, svc, probe)
    _until_degraded(wd, probe)
    assert _degraded_metric(lm) == ['loadout_service_degraded{service="whisper"} 1']


def test_metric_reports_healthy_whisper(lm, svc, probe, wd):
    probe.routes["/api/ps"] = IDLE
    svc.install(Whisper(age=3600))
    _tick(wd)
    assert _degraded_metric(lm) == ['loadout_service_degraded{service="whisper"} 0']


def test_metric_has_no_series_outside_the_loadout(lm, svc, probe, wd, main_module, monkeypatch):
    _leaking(lm, svc, probe)
    _until_degraded(wd, probe)
    monkeypatch.setitem(main_module.state, "active_profile", "inference-pair-b")
    _tick(wd)
    assert _degraded_metric(lm) == []


def test_metric_has_no_series_before_the_first_probe_or_when_stale(lm, svc, probe, wd):
    assert _degraded_metric(lm) == []
    probe.routes["/api/ps"] = IDLE
    svc.install(Whisper(age=3600))
    _tick(wd)
    assert len(_degraded_metric(lm)) == 1
    _advance(probe, wd.STALE_SECONDS + 1)                        # the loop stopped refreshing it
    assert _degraded_metric(lm) == []


def test_scrape_never_probes(lm, svc, probe, wd):
    probe.routes["/api/ps"] = IDLE
    svc.install(Whisper(age=120))
    lm.client.get("/metrics")
    assert probe.calls == []


def test_young_container_is_not_reported_degraded(lm, svc, probe, wd):
    probe.routes["/api/ps"] = httpx.ConnectError("refused")
    svc.install(Whisper(age=5))
    _tick(wd)
    assert _degraded_metric(lm) == ['loadout_service_degraded{service="whisper"} 0']


def test_watchdog_loop_survives_a_probe_bug(lm, probe, wd, monkeypatch):
    calls = []

    async def boom():
        calls.append(1)
        raise ValueError("bug")

    async def stop(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(wd, "tick", boom)
    monkeypatch.setattr(wd, "_sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(wd.run_forever())
    assert calls == [1]


def test_watchdog_starts_with_the_app(main_module):
    assert any(h.__name__ == "_start_whisper_watchdog" for h in main_module.app.router.on_startup)
