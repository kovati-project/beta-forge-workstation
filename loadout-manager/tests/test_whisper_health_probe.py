"""#246: whisper-stt must report degraded when transcription fails, not just
container state. httpx is swapped for a MockTransport; no network, no Docker."""

import httpx
import pytest

from tests.test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401


@pytest.fixture
def probe(main_module, monkeypatch):
    from api import voice
    calls = []
    behaviour = {"resp": httpx.Response(200, json={"text": ""})}
    real = httpx.AsyncClient

    def handler(request):
        calls.append(request)
        r = behaviour["resp"]
        if isinstance(r, Exception):
            raise r
        return r

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(voice, "WHISPER_URL", "http://whisper.test")
    monkeypatch.setattr(voice.httpx, "AsyncClient", factory)
    monkeypatch.setitem(voice._probe_cache, "result", None)
    clock = {"t": 1000.0}
    monkeypatch.setattr(voice.time, "monotonic", lambda: clock["t"])
    return type("P", (), {"calls": calls, "set": behaviour, "clock": clock, "voice": voice})


def _whisper(svc, status="running"):
    svc.install(FakeContainer("whisper", status))
    return svc.api.client.get("/api/services").json()["whisper-stt"]


def test_working_transcription_is_running(lm, svc, probe):
    body = _whisper(svc)
    assert body["status"] == "running" and body["status_detail"] is None
    (req,) = probe.calls
    assert req.url.path == "/v1/audio/transcriptions"
    assert b"RIFF" in req.content


def test_failing_transcription_is_degraded(lm, svc, probe):
    probe.set["resp"] = httpx.Response(500, text="CUDA failed with error out of memory")
    body = _whisper(svc)
    assert body["status"] == "degraded"
    assert "HTTP 500" in body["status_detail"] and "out of memory" in body["status_detail"]


def test_unreachable_whisper_is_degraded(lm, svc, probe):
    probe.set["resp"] = httpx.ConnectError("refused")
    assert _whisper(svc)["status"] == "degraded"


def test_slow_probe_is_not_called_degraded(lm, svc, probe):
    probe.set["resp"] = httpx.ReadTimeout("cold model load")
    assert _whisper(svc)["status"] == "running"


def test_stopped_whisper_is_stopped_and_not_probed(lm, svc, probe):
    body = _whisper(svc, "exited")
    assert body["status"] == "stopped" and body["status_detail"] is None
    assert probe.calls == []


def test_missing_whisper_container_is_stopped_and_not_probed(lm, svc, probe):
    svc.install()
    assert svc.api.client.get("/api/services").json()["whisper-stt"]["status"] == "stopped"
    assert probe.calls == []


def test_young_container_is_not_degraded_while_it_loads(lm, svc, probe):
    probe.set["resp"] = httpx.ConnectError("refused")
    c = FakeContainer("whisper", "running")
    from datetime import datetime, timezone
    c.attrs["State"]["StartedAt"] = datetime.now(timezone.utc).isoformat()
    svc.install(c)
    assert svc.api.client.get("/api/services").json()["whisper-stt"]["status"] == "running"


def test_result_is_cached_for_a_minute_then_reprobed(lm, svc, probe):
    _whisper(svc)
    _whisper(svc)
    assert len(probe.calls) == 1
    probe.clock["t"] += probe.voice.PROBE_TTL_SECONDS + 1
    probe.set["resp"] = httpx.Response(500, text="boom")
    assert _whisper(svc)["status"] == "degraded"
    assert len(probe.calls) == 2


def test_single_service_endpoint_reports_degraded_too(lm, svc, probe):
    probe.set["resp"] = httpx.Response(500, text="boom")
    svc.install(FakeContainer("whisper", "running"))
    body = svc.api.client.get("/api/services/whisper-stt").json()
    assert body["status"] == "degraded"


def test_other_services_are_never_probed(lm, svc, probe):
    svc.install(FakeContainer("vllm-huihui", "running"))
    assert svc.api.client.get("/api/services").json()["vllm-huihui"]["status"] == "running"
    assert probe.calls == []
