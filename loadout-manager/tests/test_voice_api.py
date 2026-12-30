"""
/api/voice/* request shapes against Whisper (faster-whisper-server) and the
piper-openai adapter. httpx.AsyncClient is swapped for one on a MockTransport,
so nothing leaves the process; each test asserts what voice.py sends upstream.
"""

import json

import httpx
import pytest

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt fake"


def PIPER_OK(_request):
    """What piper-openai's GET /health answers (docker/piper-openai/piper_openai.py)."""
    return httpx.Response(200, json={"status": "ok"})


def WHISPER_OK(_request):
    """What faster-whisper-server v0.5.0's GET /health answers."""
    return httpx.Response(200, text="OK")


@pytest.fixture
def upstream(lm, main_module, monkeypatch):
    """Route voice.py's outbound HTTP to a handler; record every request."""
    # Imported here, not at module level: importing the `api` package pulls in
    # api/gpu.py (the shared NVML reader), which must see conftest's pynvml stub
    # that main_module installs. A collection-time import binds the real pynvml
    # for the whole session and breaks the GPU gate tests.
    from api import voice
    lm.make_active("inference-4gpu")      # a loadout that includes whisper (#250)
    seen = []
    routes = {}
    real = httpx.AsyncClient

    def handler(request):
        seen.append(request)
        key = (request.method, str(request.url))
        if key not in routes:
            return httpx.Response(404, text=f"no fake for {key}")
        r = routes[key]
        return r(request) if callable(r) else r

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(voice, "WHISPER_URL", "http://whisper.test")
    monkeypatch.setattr(voice, "PIPER_URL", "http://piper.test")
    monkeypatch.setattr(voice.httpx, "AsyncClient", factory)

    class U:
        pass
    u = U()
    u.seen = seen
    u.routes = routes
    u.voice = voice
    return u


def test_transcribe_posts_multipart_with_whisper1(api, upstream):
    upstream.routes[("POST", "http://whisper.test/v1/audio/transcriptions")] = \
        httpx.Response(200, json={"text": "hello world"})

    r = api.client.post("/api/voice/transcribe",
                        files={"file": ("clip.wav", WAV, "audio/wav")})

    assert r.status_code == 200, r.text
    assert r.json() == {"text": "hello world"}
    (req,) = upstream.seen
    body = req.content
    assert req.headers["content-type"].startswith("multipart/form-data")
    # whisper-1 resolves to the server's WHISPER__MODEL: the single source of truth.
    assert b'name="model"\r\n\r\nwhisper-1' in body
    assert b'name="file"; filename="clip.wav"' in body
    assert WAV in body


def test_transcribe_upstream_error_is_502(api, upstream):
    upstream.routes[("POST", "http://whisper.test/v1/audio/transcriptions")] = \
        httpx.Response(500, text="cuda oom")
    r = api.client.post("/api/voice/transcribe",
                        files={"file": ("clip.wav", WAV, "audio/wav")})
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == "Whisper returned HTTP 500"  # body is logged, not returned (#317)


def test_synthesize_accepts_ui_json_body_and_calls_openai_speech(api, upstream):
    upstream.routes[("POST", "http://piper.test/v1/audio/speech")] = \
        httpx.Response(200, content=WAV, headers={"content-type": "audio/wav"})

    # Exactly what ui/src/utils/voiceAPI.js sends.
    r = api.client.post("/api/voice/synthesize",
                        json={"text": "Hi there", "voice": "en_US-ryan-high"})

    assert r.status_code == 200, r.text
    assert r.content == WAV
    assert r.headers["content-type"].startswith("audio/wav")
    (req,) = upstream.seen
    assert json.loads(req.content) == {
        "model": "piper", "input": "Hi there",
        "voice": "en_US-ryan-high", "response_format": "wav",
    }


def test_synthesize_defaults_voice(api, upstream):
    upstream.routes[("POST", "http://piper.test/v1/audio/speech")] = \
        httpx.Response(200, content=WAV, headers={"content-type": "audio/wav"})
    r = api.client.post("/api/voice/synthesize", json={"text": "Hi"})
    assert r.status_code == 200
    assert json.loads(upstream.seen[0].content)["voice"] == upstream.voice.DEFAULT_VOICE


def test_synthesize_rejects_empty_text_without_calling_piper(api, upstream):
    r = api.client.post("/api/voice/synthesize", json={"text": "   "})
    assert r.status_code == 400
    assert upstream.seen == []


def test_synthesize_upstream_error_is_502(api, upstream):
    upstream.routes[("POST", "http://piper.test/v1/audio/speech")] = \
        httpx.Response(502, json={"error": {"message": "piper synthesis failed"}})
    r = api.client.post("/api/voice/synthesize", json={"text": "Hi"})
    assert r.status_code == 502


def test_status_probes_health_on_both(api, upstream):
    upstream.routes[("GET", "http://whisper.test/health")] = httpx.Response(200, text="OK")
    upstream.routes[("GET", "http://piper.test/health")] = httpx.Response(200, json={"status": "ok"})
    r = api.client.get("/api/voice/status")
    assert r.status_code == 200
    assert r.json() == {"whisper": "ready", "piper": "ready"}
    assert [str(q.url) for q in upstream.seen] == [
        "http://whisper.test/health", "http://piper.test/health"]


def test_status_503_names_the_failing_service(api, upstream):
    upstream.routes[("GET", "http://whisper.test/health")] = httpx.Response(200, text="OK")
    upstream.routes[("GET", "http://piper.test/health")] = httpx.Response(503)
    r = api.client.get("/api/voice/status")
    assert r.status_code == 503
    detail = r.json()["detail"]
    assert detail["whisper"] == "ready"
    assert detail["piper"] == "error: HTTP 503"


def test_voices_default_first_then_english(api, upstream):
    upstream.routes[("GET", "http://piper.test/v1/audio/voices")] = httpx.Response(200, json={
        "default": "en_US-lessac-high",
        "voices": [
            {"name": "ar_JO-kareem-low", "languages": ["ar_JO"], "description": ""},
            {"name": "en_US-ryan-high", "languages": ["en_US"], "description": ""},
            {"name": "en_US-lessac-high", "languages": ["en_US"], "description": ""},
        ],
    })
    r = api.client.get("/api/voice/voices")
    assert r.status_code == 200
    assert list(r.json()) == ["en_US-lessac-high", "en_US-ryan-high", "ar_JO-kareem-low"]


def test_models_reports_loaded_not_hub_listing(api, upstream):
    upstream.routes[("GET", "http://whisper.test/api/ps")] = \
        httpx.Response(200, json={"models": ["Systran/faster-whisper-large-v3"]})
    r = api.client.get("/api/voice/models")
    assert r.status_code == 200
    assert r.json() == {"default": "whisper-1", "loaded": ["Systran/faster-whisper-large-v3"]}
    assert [str(q.url) for q in upstream.seen] == ["http://whisper.test/api/ps"]


# ── whisper is a loadout member (#250): unavailable, not an error ───────────

@pytest.mark.parametrize("active", ["inference-pair-b", "image-studio", "idle", None])
def test_status_says_unavailable_when_the_loadout_has_no_whisper(api, upstream, lm, active):
    lm.state["active_profile"] = active
    upstream.routes[("GET", "http://piper.test/health")] = PIPER_OK
    r = api.client.get("/api/voice/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["whisper"] == "unavailable"
    assert body["piper"] == "ready"
    assert "unavailable" in body["whisper_reason"]
    assert (f"'{active}'" in body["whisper_reason"]) if active else ("no loadout" in body["whisper_reason"])
    assert "inference-4gpu" in body["whisper_reason"]            # names loadouts that have it
    assert not [s for s in upstream.seen if "whisper.test" in str(s.url)]   # never probed


def test_status_is_still_503_when_piper_is_down_and_whisper_unavailable(api, upstream, lm):
    lm.state["active_profile"] = "inference-pair-b"
    upstream.routes[("GET", "http://piper.test/health")] = httpx.Response(503)
    r = api.client.get("/api/voice/status")
    assert r.status_code == 503
    assert r.json()["detail"]["whisper"] == "unavailable"


def test_transcribe_and_models_are_409_outside_a_whisper_loadout(api, upstream, lm):
    lm.state["active_profile"] = "inference-pair-b"
    r = api.client.post("/api/voice/transcribe", files={"file": ("clip.wav", WAV, "audio/wav")})
    assert r.status_code == 409 and "not in the active loadout" in r.json()["detail"]["message"]
    assert api.client.get("/api/voice/models").status_code == 409
    assert upstream.seen == []


def test_a_down_whisper_in_its_own_loadout_is_still_an_error(api, upstream):
    upstream.routes[("GET", "http://piper.test/health")] = PIPER_OK
    r = api.client.get("/api/voice/status")           # no fake for whisper: 404
    assert r.status_code == 503
    assert r.json()["detail"]["whisper"].startswith("error")


def test_tts_does_not_depend_on_the_loadout(api, upstream, lm):
    lm.state["active_profile"] = None
    upstream.routes[("POST", "http://piper.test/v1/audio/speech")] = httpx.Response(200, content=WAV)
    r = api.client.post("/api/voice/synthesize", json={"text": "hi"})
    assert r.status_code == 200


NOT_JSON = {"a page": b"<html>upstream-secret</html>", "empty": b"", "not text": b"\xff\xfe\x00",
            "deeply nested": b"[" * 200000, "a list": b'["upstream-secret"]',
            "a text": b'"upstream-secret"'}
JSON_ROUTES = {
    "transcribe": ("Whisper", "POST", "http://whisper.test/v1/audio/transcriptions",
                   "/api/voice/transcribe", {"files": {"file": ("clip.wav", WAV, "audio/wav")}}),
    "models": ("Whisper", "GET", "http://whisper.test/api/ps", "/api/voice/models", {}),
    "voices": ("Piper", "GET", "http://piper.test/v1/audio/voices", "/api/voice/voices", {}),
}


@pytest.mark.parametrize("content", NOT_JSON.values(), ids=NOT_JSON.keys())
@pytest.mark.parametrize("route", JSON_ROUTES.values(), ids=JSON_ROUTES.keys())
def test_an_answer_that_is_not_a_json_object_is_502(api, upstream, caplog, route, content):
    name, method, url, path, kwargs = route
    upstream.routes[(method, url)] = httpx.Response(200, content=content)

    r = api.client.request("POST" if "files" in kwargs else "GET", path, **kwargs)

    assert r.status_code == 502, r.text
    assert r.json() == {"detail": {"message": f"{name} returned an invalid response"}}
    assert "upstream-secret" not in caplog.text   # a transcript is private


@pytest.mark.parametrize("voices", [None, "x", {"a": 1}, ["x"]], ids=["null", "a text", "an object", "a list of text"])
def test_a_voice_list_of_another_shape_is_502(api, upstream, voices):
    upstream.routes[("GET", "http://piper.test/v1/audio/voices")] = \
        httpx.Response(200, json={"voices": voices})

    r = api.client.get("/api/voice/voices")

    assert r.status_code == 502, r.text
    assert r.json() == {"detail": {"message": "Piper returned an invalid response"}}


@pytest.mark.parametrize("name", [5, True, ["x"], {"a": 1}, None, ""],
                         ids=["a number", "a boolean", "a list", "an object", "null", "empty"])
def test_a_voice_without_a_text_name_is_skipped(api, upstream, name):
    upstream.routes[("GET", "http://piper.test/v1/audio/voices")] = \
        httpx.Response(200, json={"voices": [{"name": name}, {"name": "en_US-ryan-high"}]})

    r = api.client.get("/api/voice/voices")

    assert r.status_code == 200, r.text
    assert r.json() == {"en_US-ryan-high": {"languages": [], "description": ""}}


@pytest.mark.parametrize("models", [None, "upstream-secret", {"a": 1}, 3],
                         ids=["null", "a text", "an object", "a number"])
def test_a_loaded_model_list_of_another_shape_is_502(api, upstream, caplog, models):
    upstream.routes[("GET", "http://whisper.test/api/ps")] = \
        httpx.Response(200, json={"models": models})

    r = api.client.get("/api/voice/models")

    assert r.status_code == 502, r.text
    assert r.json() == {"detail": {"message": "Whisper returned an invalid response"}}
    assert "upstream-secret" not in caplog.text


def test_models_is_empty_when_whisper_lists_none(api, upstream):
    upstream.routes[("GET", "http://whisper.test/api/ps")] = httpx.Response(200, json={})

    r = api.client.get("/api/voice/models")

    assert r.status_code == 200, r.text
    assert r.json() == {"default": "whisper-1", "loaded": []}


def test_an_unreadable_transcription_does_not_count_as_a_working_model(api, upstream):
    upstream.voice.forget_probe()
    upstream.routes[("POST", "http://whisper.test/v1/audio/transcriptions")] = \
        httpx.Response(200, text="<html></html>")

    api.client.post("/api/voice/transcribe", files={"file": ("clip.wav", WAV, "audio/wav")})

    assert not upstream.voice.worked()


# ── what a real transcription and a loadout switch change ───────────────────

def _upload(api, content=WAV):
    return api.client.post("/api/voice/transcribe",
                           files={"file": ("clip.wav", content, "audio/wav")})


def _healthy(upstream):
    upstream.routes[("GET", "http://whisper.test/health")] = WHISPER_OK
    upstream.routes[("GET", "http://piper.test/health")] = PIPER_OK
    upstream.routes[("POST", "http://whisper.test/v1/audio/transcriptions")] = \
        httpx.Response(200, json={"text": "hi"})


def test_a_transcription_that_works_ends_a_remembered_fault(api, upstream):
    _healthy(upstream)
    upstream.voice.set_fault("load", "the model failed to load")
    upstream.voice.set_fault("memory", "leaked memory")
    assert api.client.get("/api/voice/status").status_code == 503

    assert _upload(api).status_code == 200

    assert api.client.get("/api/voice/status").json() == {"whisper": "ready", "piper": "ready"}


def test_status_reports_leaked_memory_only_where_whisper_is_expected(api, upstream, lm):
    _healthy(upstream)
    upstream.voice.set_fault("memory", "leaked memory")
    r = api.client.get("/api/voice/status")
    assert r.status_code == 503
    assert "leaked memory" in r.json()["detail"]["whisper"]

    lm.state["active_profile"] = "inference-pair-b"
    r = api.client.get("/api/voice/status")
    assert r.status_code == 200 and r.json()["whisper"] == "unavailable", r.text


def test_a_loadout_switch_in_progress_is_not_a_refusal(api, upstream, lm):
    """The active loadout is about to change: whisper is tried, not ruled out."""
    _healthy(upstream)
    lm.state["active_profile"] = "inference-pair-b"
    lm.state["switching"] = True
    assert _upload(api).status_code == 200


@pytest.mark.parametrize("path, url, send", [
    ("/api/voice/transcribe", "http://whisper.test/v1/audio/transcriptions",
     {"files": {"file": ("clip.wav", WAV, "audio/wav")}}),
    ("/api/voice/synthesize", "http://piper.test/v1/audio/speech", {"json": {"text": "hi"}}),
], ids=["transcribe", "synthesize"])
def test_long_audio_is_given_more_time_than_a_health_check(api, upstream, path, url, send):
    upstream.routes[("POST", url)] = (
        httpx.Response(200, content=WAV, headers={"content-type": "audio/wav"}) if "speech" in url
        else httpx.Response(200, json={"text": "hi"}))
    assert api.client.post(path, **send).status_code == 200
    assert upstream.seen[0].extensions["timeout"]["read"] >= 60


# ── a 200 from something else than the service (B8, B10) ───────────────────

def _real_wav():
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(b"\x01\x00" * 2205)
    return buf.getvalue()


@pytest.mark.parametrize("content_type", ["audio/wav", "audio/x-wav", "audio/wav; codecs=1", None])
def test_synthesize_passes_real_wav_through(api, upstream, content_type):
    audio = _real_wav()
    headers = {"content-type": content_type} if content_type else {}
    upstream.routes[("POST", "http://piper.test/v1/audio/speech")] = \
        httpx.Response(200, content=audio, headers=headers)

    r = api.client.post("/api/voice/synthesize", json={"text": "Hi"})

    assert r.status_code == 200, r.text
    assert r.content == audio
    assert r.headers["content-type"] == "audio/wav"
    assert r.headers["content-disposition"] == "attachment; filename=speech.wav"


NOT_WAV = {
    "an html page": (b"<html><body>upstream-secret login</body></html>", "text/html; charset=utf-8",
                     "text/html"),
    "an empty answer": (b"", "audio/wav", "an empty answer"),
    "json": (b'{"error": "upstream-secret"}', "application/json", "application/json"),
    "a page sent as audio": (b"<html>upstream-secret</html>", "audio/wav", "audio/wav"),
    "riff but not wave": (b"RIFF\x24\x00\x00\x00AVI LIST upstream-secret", "audio/wav", "audio/wav"),
    "a page with no type": (b"<html>upstream-secret</html>", None, "no content type"),
    "an odd type": (_real_wav(), "text/html<script>x", "an unrecognised content type"),
}


@pytest.mark.parametrize("content, content_type, named", NOT_WAV.values(), ids=NOT_WAV.keys())
def test_synthesize_answer_that_is_not_wav_is_502(api, upstream, caplog, content, content_type, named):
    headers = {"content-type": content_type} if content_type else {}
    upstream.routes[("POST", "http://piper.test/v1/audio/speech")] = \
        httpx.Response(200, content=content, headers=headers)

    r = api.client.post("/api/voice/synthesize", json={"text": "Hi"})

    assert r.status_code == 502, r.text
    assert r.json() == {"detail": {"message": (
        f"Piper returned a response that is not WAV audio ({named}); "
        "check that PIPER_URL points at the piper-openai adapter")}}
    assert "upstream-secret" not in r.text
    assert "upstream-secret" not in caplog.text
    assert "content-disposition" not in r.headers


@pytest.mark.parametrize("answer", [
    lambda _r: httpx.Response(200, text="OK"),
    lambda _r: httpx.Response(200, text="ok\n"),
    lambda _r: httpx.Response(200, json={"status": "ok"}),
    lambda _r: httpx.Response(200, json={"message": "OK"}),
], ids=["v0.5.0 text", "lower case", "json status", "json message"])
def test_status_takes_whisper_health_answers(api, upstream, answer):
    upstream.routes[("GET", "http://whisper.test/health")] = answer
    upstream.routes[("GET", "http://piper.test/health")] = PIPER_OK
    r = api.client.get("/api/voice/status")
    assert r.status_code == 200, r.text
    assert r.json() == {"whisper": "ready", "piper": "ready"}


BAD_HEALTH = {
    "an html page": (b"<html>upstream-secret</html>", "text/html", "text/html"),
    "an empty answer": (b"", None, "an empty answer"),
    "other json": (b'{"status": "upstream-secret"}', "application/json", "application/json"),
    "a json list": (b'["ok"]', "application/json", "application/json"),
    "a json text": (b'"ok"', "application/json", "application/json"),
    "plain text": (b"upstream-secret", "text/plain", "text/plain"),
}


@pytest.mark.parametrize("content, content_type, named", BAD_HEALTH.values(), ids=BAD_HEALTH.keys())
@pytest.mark.parametrize("service", ["whisper", "piper"])
def test_status_is_not_ready_on_a_200_that_is_not_a_health_answer(
        api, upstream, caplog, service, content, content_type, named):
    headers = {"content-type": content_type} if content_type else {}
    other = "piper" if service == "whisper" else "whisper"
    upstream.routes[("GET", f"http://{other}.test/health")] = PIPER_OK if other == "piper" else WHISPER_OK
    upstream.routes[("GET", f"http://{service}.test/health")] = \
        httpx.Response(200, content=content, headers=headers)

    r = api.client.get("/api/voice/status")

    assert r.status_code == 503, r.text
    detail = r.json()["detail"]
    assert detail[service] == f"error: /health answered 200 with an unexpected response ({named})"
    assert detail[other] == "ready"
    assert "upstream-secret" not in r.text
    assert "upstream-secret" not in caplog.text


def test_piper_health_must_be_its_json(api, upstream):
    """The text "OK" is whisper's answer, not piper-openai's."""
    upstream.routes[("GET", "http://whisper.test/health")] = WHISPER_OK
    upstream.routes[("GET", "http://piper.test/health")] = httpx.Response(200, text="OK")
    r = api.client.get("/api/voice/status")
    assert r.status_code == 503
    assert r.json()["detail"]["piper"].startswith("error: /health answered 200")
