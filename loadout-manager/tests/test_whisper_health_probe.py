"""#246: whisper-stt must report degraded when transcription fails, not just
container state, without loading a model or blocking the services list.
httpx is swapped for a MockTransport; no network, no Docker."""

import asyncio

import httpx
import pytest

from tests.test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401

LOADED = httpx.Response(200, json={"models": ["Systran/faster-whisper-large-v3"]})
IDLE = httpx.Response(200, json={"models": []})
OK = httpx.Response(200, json={"text": ""})


@pytest.fixture
def probe(main_module, monkeypatch):
    from api import voice
    calls = []
    # path -> Response | Exception | callable(request) -> Response
    routes = {"/api/ps": LOADED, "/v1/audio/transcriptions": OK}
    real = httpx.AsyncClient

    async def handler(request):
        calls.append(request)
        r = routes[request.url.path]
        if callable(r):
            r = r(request)
            if asyncio.iscoroutine(r):
                r = await r
        if isinstance(r, Exception):
            raise r
        return r

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(voice, "WHISPER_URL", "http://whisper.test")
    monkeypatch.setattr(voice.httpx, "AsyncClient", factory)
    monkeypatch.setitem(voice._probe_cache, "result", None)
    monkeypatch.setitem(voice._transcription, "result", None)
    monkeypatch.setitem(voice._inflight, "task", None)
    monkeypatch.setattr(voice, "_seen", {"instance": None, "loaded": None,
                                         "probe_due": False, "leak_since": None})
    # whisper is only probed while the active loadout includes it (#250)
    monkeypatch.setitem(main_module.state, "active_profile", "inference-4gpu")
    monkeypatch.setitem(main_module.state, "switching", False)
    clock = {"t": 1000.0}
    monkeypatch.setattr(voice, "_now", lambda: clock["t"])

    def posts():
        return [c for c in calls if c.method == "POST"]

    return type("P", (), {"calls": calls, "routes": routes, "clock": clock,
                          "voice": voice, "posts": staticmethod(posts)})


def _whisper(svc, status="running"):
    svc.install(FakeContainer("whisper", status))
    return svc.api.client.get("/api/services").json()["whisper-stt"]


def _advance(probe, seconds):
    probe.clock["t"] += seconds


# -- status ------------------------------------------------------------------

def test_loaded_model_that_transcribes_is_running(lm, svc, probe):
    body = _whisper(svc)
    assert body["status"] == "running" and body["status_detail"] is None
    (req,) = probe.posts()
    assert req.url.path == "/v1/audio/transcriptions" and b"RIFF" in req.content


def test_failing_transcription_is_degraded(lm, svc, probe):
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="CUDA failed with error out of memory")
    body = _whisper(svc)
    assert body["status"] == "degraded"
    assert "HTTP 500" in body["status_detail"] and "out of memory" not in body["status_detail"]


def test_unreachable_whisper_is_degraded(lm, svc, probe):
    probe.routes["/api/ps"] = httpx.ConnectError("refused")
    assert _whisper(svc)["status"] == "degraded"


def test_ps_error_is_degraded(lm, svc, probe):
    probe.routes["/api/ps"] = httpx.Response(500, text="boom")
    assert _whisper(svc)["status"] == "degraded"


def test_missing_ps_endpoint_is_undecided_not_degraded(lm, svc, probe):
    probe.routes["/api/ps"] = httpx.Response(404)
    assert _whisper(svc)["status"] == "running"
    assert probe.posts() == []


def test_slow_transcription_is_not_called_degraded(lm, svc, probe):
    probe.routes["/v1/audio/transcriptions"] = httpx.ReadTimeout("slow")
    assert _whisper(svc)["status"] == "running"


def test_stopped_whisper_is_stopped_and_not_probed(lm, svc, probe):
    # also what a whisper left stopped outside its loadout (#261) looks like
    body = _whisper(svc, "exited")
    assert body["status"] == "stopped" and body["status_detail"] is None
    assert probe.calls == []


def test_missing_whisper_container_is_stopped_and_not_probed(lm, svc, probe):
    svc.install()
    assert svc.api.client.get("/api/services").json()["whisper-stt"]["status"] == "stopped"
    assert probe.calls == []


def test_young_container_is_not_degraded_while_it_loads(lm, svc, probe):
    probe.routes["/api/ps"] = httpx.ConnectError("refused")
    c = FakeContainer("whisper", "running")
    from datetime import datetime, timezone
    c.attrs["State"]["StartedAt"] = datetime.now(timezone.utc).isoformat()
    svc.install(c)
    assert svc.api.client.get("/api/services").json()["whisper-stt"]["status"] == "running"


def test_single_service_endpoint_reports_degraded_too(lm, svc, probe):
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="boom")
    svc.install(FakeContainer("whisper", "running"))
    body = svc.api.client.get("/api/services/whisper-stt").json()
    assert body["status"] == "degraded"


def test_other_services_are_never_probed(lm, svc, probe):
    svc.install(FakeContainer("vllm-huihui", "running"))
    assert svc.api.client.get("/api/services").json()["vllm-huihui"]["status"] == "running"
    assert probe.calls == []


# -- no model load -----------------------------------------------------------

def test_probe_never_transcribes_when_no_model_is_loaded(lm, svc, probe):
    probe.routes["/api/ps"] = IDLE
    body = _whisper(svc)
    assert body["status"] == "running"
    assert probe.posts() == []          # a transcription would load the model


def test_probe_cannot_keep_the_model_resident(lm, svc, probe):
    """Transcriptions are at least PROBE_TTL apart, which is longer than the
    5 min model TTL. The unload after a model was seen loaded is probed once
    (#403: a model that drops to none may not load again); the probe's own
    load then unloads inside PROBE_TTL, so it is not probed again."""
    assert probe.voice.PROBE_TTL_SECONDS >= 300
    _whisper(svc)
    assert len(probe.posts()) == 1
    for _ in range(5):                   # polls inside the TTL: ps only
        _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
        _whisper(svc)
    assert len(probe.posts()) == 1
    probe.routes["/api/ps"] = IDLE       # model unloaded by faster-whisper-server
    _advance(probe, probe.voice.PROBE_TTL_SECONDS + 1)
    _whisper(svc)
    assert len(probe.posts()) == 2       # loaded -> none: one idle probe
    probe.routes["/api/ps"] = LOADED     # the probe loaded it ...
    _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
    _whisper(svc)
    probe.routes["/api/ps"] = IDLE       # ... and it unloads after the 5 min TTL
    for _ in range(40):
        _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
        _whisper(svc)
    assert len(probe.posts()) == 2


def test_loaded_model_is_reprobed_after_the_long_ttl(lm, svc, probe):
    _whisper(svc)
    _advance(probe, probe.voice.PROBE_TTL_SECONDS + 1)
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="CUDA error")
    assert _whisper(svc)["status"] == "degraded"
    assert len(probe.posts()) == 2


def test_real_cuda_failure_marks_degraded_without_loading(lm, svc, probe):
    probe.routes["/api/ps"] = IDLE
    probe.voice.record_transcription(False, "RuntimeError: CUDA failed with error out of memory")
    body = _whisper(svc)
    assert body["status"] == "degraded" and "GPU or model fault" in body["status_detail"]
    assert probe.posts() == []


def test_fault_verdict_expires_quickly_after_a_restart_fixes_it(lm, svc, probe):
    """Clients that bypass /voice/transcribe never clear a recorded fault, so it
    must age out on its own well before the 10 min success TTL."""
    probe.routes["/api/ps"] = IDLE
    probe.voice.record_transcription(False, "CUDA failed with error out of memory")
    assert _whisper(svc)["status"] == "degraded"
    assert probe.voice.PROBE_RETRY_SECONDS < probe.voice.PROBE_TTL_SECONDS
    _advance(probe, probe.voice.PROBE_RETRY_SECONDS + 1)
    assert _whisper(svc)["status"] == "running"


def test_failed_probe_is_retried_after_the_short_ttl(lm, svc, probe):
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="CUDA error")
    assert _whisper(svc)["status"] == "degraded"
    probe.routes["/v1/audio/transcriptions"] = OK            # restart fixed it
    _advance(probe, probe.voice.PROBE_RETRY_SECONDS + 1)
    assert _whisper(svc)["status"] == "running"
    assert len(probe.posts()) == 2


def test_success_verdict_keeps_the_long_ttl(lm, svc, probe):
    probe.voice.record_transcription(True)
    _advance(probe, probe.voice.PROBE_RETRY_SECONDS + 1)
    _whisper(svc)
    assert probe.posts() == []


def test_bad_audio_failure_does_not_mark_degraded(lm, svc, probe):
    probe.routes["/api/ps"] = IDLE
    probe.voice.record_transcription(False, "Invalid data found when processing input")
    assert _whisper(svc)["status"] == "running"


def test_real_success_replaces_the_probe(lm, svc, probe):
    probe.voice.record_transcription(True)
    _whisper(svc)
    assert probe.posts() == []


def test_transcribe_endpoint_feeds_the_probe(lm, svc, probe, monkeypatch):
    # #261 refuses transcription outside a loadout with whisper; not under test here
    monkeypatch.setattr(probe.voice, "_require_whisper_loadout", lambda: None, raising=False)
    probe.routes["/v1/audio/transcriptions"] = httpx.Response(500, text="CUDA failed")
    r = svc.api.client.post("/api/voice/transcribe", files={"file": ("a.wav", b"RIFF", "audio/wav")})
    assert r.status_code == 502
    probe.routes["/api/ps"] = IDLE
    assert _whisper(svc)["status"] == "degraded"


# -- caching, latency, single flight -----------------------------------------

def test_result_is_cached_then_rechecked(lm, svc, probe):
    _whisper(svc)
    _whisper(svc)
    assert len(probe.calls) == 2         # one ps + one transcription, not four
    _advance(probe, probe.voice.CHECK_TTL_SECONDS + 1)
    _whisper(svc)
    assert len(probe.calls) == 3         # ps again, transcription still cached


@pytest.mark.parametrize("path", ["/api/ps", "/v1/audio/transcriptions"])
def test_timeouts_are_cached_too(lm, svc, probe, path):
    probe.routes[path] = httpx.ReadTimeout("slow")
    assert _whisper(svc)["status"] == "running"
    n = len(probe.calls)
    for _ in range(3):
        _whisper(svc)
    assert len(probe.calls) == n


def test_slow_whisper_does_not_block_the_services_list(probe, monkeypatch):
    voice = probe.voice
    monkeypatch.setattr(voice, "BLOCK_BUDGET_SECONDS", 0.05)

    async def slow(request):
        await asyncio.sleep(0.5)
        return httpx.Response(200, json={"models": []})

    probe.routes["/api/ps"] = slow

    async def go():
        t0 = asyncio.get_running_loop().time()
        first = await voice.probe_whisper()
        elapsed = asyncio.get_running_loop().time() - t0
        await asyncio.sleep(0.6)             # the background check finishes
        return first, elapsed, await voice.probe_whisper()

    first, elapsed, later = asyncio.run(go())
    assert first == voice.PENDING and elapsed < 0.3
    assert later[0] is True


def test_concurrent_polls_share_one_check(probe):
    voice = probe.voice
    gate = {}

    async def ps(request):
        await gate.setdefault("e", asyncio.Event()).wait()
        return IDLE

    probe.routes["/api/ps"] = ps

    async def go():
        gate["e"] = asyncio.Event()
        polls = [asyncio.create_task(voice.probe_whisper()) for _ in range(10)]
        await asyncio.sleep(0.05)
        gate["e"].set()
        return await asyncio.gather(*polls)

    results = asyncio.run(go())
    assert len(probe.calls) == 1
    assert all(r[0] is True for r in results)


def test_probe_bug_is_contained(probe, monkeypatch):
    async def boom():
        raise ValueError("bug")

    monkeypatch.setattr(probe.voice, "_check", boom)
    ok, detail = asyncio.run(probe.voice.probe_whisper())
    assert ok is None and detail == "whisper probe error"


# -- not in the active loadout (#250) ----------------------------------------

@pytest.mark.parametrize("active", ["inference-pair-a", "training-unsloth", None])
def test_whisper_outside_the_active_loadout_is_never_probed_or_degraded(lm, svc, probe, main_module,
                                                                       monkeypatch, active):
    """A leftover whisper container (not a member of the loadout) is not a fault."""
    monkeypatch.setitem(main_module.state, "active_profile", active)
    probe.routes["/api/ps"] = httpx.ConnectError("refused")     # would be degraded if probed
    _advance(probe, 3600)
    body = _whisper(svc)
    assert body["status"] != "degraded" and body["status_detail"] is None
    assert probe.calls == []
