"""The Voice page (GET /api/voice/status) and Tools (GET /api/services) say the
same about whisper after a transcription: both read the one known failure
(voice.known_fault), and a new outcome is not hidden by a cached verdict.

Whisper is FakeWhisper behind a MockTransport (see test_whisper_health_probe);
no network, no Docker."""

import httpx
import pytest

from tests.test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401
from tests.test_whisper_health_probe import probe  # noqa: F401

CUDA_OOM = "CUDA failed with error out of memory"


@pytest.fixture
def voice_page(probe, monkeypatch):  # noqa: F811
    # #261 refuses transcription outside a loadout with whisper; not under test here
    monkeypatch.setattr(probe.voice, "_require_whisper_loadout", lambda: None)
    # piper-openai's /health answer; faster-whisper-server takes it too
    probe.routes["/health"] = httpx.Response(200, json={"status": "ok"})
    return probe


def _tools(svc):  # noqa: F811
    svc.install(FakeContainer("whisper", "running"))
    body = svc.api.client.get("/api/services").json()["whisper-stt"]
    return body["status"], body["status_detail"]


def _voice(svc):  # noqa: F811
    r = svc.api.client.get("/api/voice/status")
    body = r.json()
    return (body["detail"] if r.status_code == 503 else body)["whisper"]


def _transcribe(svc, voice_page, answer):  # noqa: F811
    voice_page.routes["/v1/audio/transcriptions"] = answer
    return svc.api.client.post("/api/voice/transcribe",
                               files={"file": ("a.wav", b"RIFF", "audio/wav")})


def test_a_failed_transcription_reads_the_same_on_both(lm, svc, voice_page):  # noqa: F811
    assert _tools(svc) == ("running", None) and _voice(svc) == "ready"  # a verdict is cached

    r = _transcribe(svc, voice_page, httpx.Response(500, text=CUDA_OOM))
    assert r.status_code == 502 and r.json()["detail"]["message"] == "Whisper returned HTTP 500"

    status, detail = _tools(svc)
    assert status == "degraded" and detail == "transcription failed (GPU or model fault)"
    assert _voice(svc) == f"error: {detail}"


def test_a_transcription_that_works_again_reads_ready_on_both(lm, svc, voice_page):  # noqa: F811
    _transcribe(svc, voice_page, httpx.Response(500, text=CUDA_OOM))
    assert _tools(svc)[0] == "degraded" and _voice(svc).startswith("error: ")

    r = _transcribe(svc, voice_page, httpx.Response(200, json={"text": "hello"}))
    assert r.status_code == 200

    # not the degraded verdict cached CHECK_TTL_SECONDS ago
    assert _tools(svc) == ("running", None)
    assert _voice(svc) == "ready"


def test_a_failure_that_expired_reads_ready_on_both(lm, svc, voice_page):  # noqa: F811
    _transcribe(svc, voice_page, httpx.Response(500, text=CUDA_OOM))
    voice_page.routes.pop("/v1/audio/transcriptions")
    voice_page.clock["t"] += voice_page.voice.PROBE_RETRY_SECONDS + 1
    assert _tools(svc) == ("running", None)
    assert _voice(svc) == "ready"


def test_bad_audio_is_no_fault_on_either(lm, svc, voice_page):  # noqa: F811
    _tools(svc)
    r = _transcribe(svc, voice_page, httpx.Response(400, text="Invalid data found when processing input"))
    assert r.status_code == 502
    assert _tools(svc) == ("running", None)
    assert _voice(svc) == "ready"


@pytest.mark.parametrize("kind", ["load", "memory"])
def test_a_known_fault_reads_the_same_on_both(lm, svc, voice_page, kind):  # noqa: F811
    voice_page.idle()
    voice_page.voice.set_fault(kind, "the model failed to load (HTTP 500)")
    assert _tools(svc) == ("degraded", "the model failed to load (HTTP 500)")
    assert _voice(svc) == "error: the model failed to load (HTTP 500)"
