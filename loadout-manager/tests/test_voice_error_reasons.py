"""/api/voice/* tell apart the ways Whisper or Piper gave no answer, and say
what the speech limit is (ticket voice-error-reasons).

- no answer in time: 504 "<name> did not answer within <limit> s; it may be busy"
- the connection closed, before or during the answer: 502 "<name> closed the
  connection without a complete answer"
- no connection: 502 "<name> unreachable" (as before)

The `upstream` fixture (test_voice_api.py) puts voice.py's httpx on a
MockTransport, so nothing leaves the process.
"""

import json
import logging

import httpx
import pytest

from test_voice_api import upstream, WAV  # noqa: F401

SECRET = "internal-host-9f3a:9000"
WHISPER = "http://whisper.test"
PIPER = "http://piper.test"
UPLOAD = {"file": ("clip.wav", WAV, "audio/wav")}

# verb, path, request, upstream method and url, name, that call's time limit
CALLS = [
    ("post", "/api/voice/transcribe", {"files": UPLOAD}, "POST",
     f"{WHISPER}/v1/audio/transcriptions", "Whisper", 120),
    ("post", "/api/voice/synthesize", {"json": {"text": "hi"}}, "POST",
     f"{PIPER}/v1/audio/speech", "Piper", 60),
    ("get", "/api/voice/voices", {}, "GET", f"{PIPER}/v1/audio/voices", "Piper", 10),
    ("get", "/api/voice/models", {}, "GET", f"{WHISPER}/api/ps", "Whisper", 5),
]
IDS = ["transcribe", "synthesize", "voices", "models"]


def _raise(kind):
    def handler(request):
        raise kind(f"failed at http://{SECRET}", request=request)
    return handler


class _CutOff(httpx.AsyncByteStream):
    """An answer whose body breaks off half way."""

    async def __aiter__(self):
        yield b'{"text": "hal'
        raise httpx.RemoteProtocolError(f"peer closed at {SECRET}")


def _cut_off(_request):
    return httpx.Response(200, headers={"content-type": "application/json"}, stream=_CutOff())


def _call(api, verb, path, kw):
    return getattr(api.client, verb)(path, **kw)


@pytest.mark.parametrize("verb, path, kw, method, url, name, limit", CALLS, ids=IDS)
def test_no_answer_in_time_is_a_504_naming_the_limit(api, upstream, caplog, verb, path, kw,
                                                     method, url, name, limit):
    upstream.routes[(method, url)] = _raise(httpx.ReadTimeout)
    with caplog.at_level(logging.ERROR, logger="api.voice"):
        r = _call(api, verb, path, kw)
    assert r.status_code == 504, r.text
    assert r.json()["detail"]["message"] == f"{name} did not answer within {limit} s; it may be busy"
    assert SECRET not in r.text
    assert SECRET in caplog.text


@pytest.mark.parametrize("kind", [httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError])
@pytest.mark.parametrize("verb, path, kw, method, url, name, limit", CALLS, ids=IDS)
def test_a_closed_connection_is_not_called_unreachable(api, upstream, caplog, verb, path, kw,
                                                       method, url, name, limit, kind):
    upstream.routes[(method, url)] = _raise(kind)
    with caplog.at_level(logging.ERROR, logger="api.voice"):
        r = _call(api, verb, path, kw)
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["message"] == f"{name} closed the connection without a complete answer"
    assert SECRET not in r.text
    assert SECRET in caplog.text


def test_an_answer_cut_off_half_way_is_a_closed_connection(api, upstream):
    upstream.routes[("POST", f"{WHISPER}/v1/audio/transcriptions")] = _cut_off
    r = api.client.post("/api/voice/transcribe", files=UPLOAD)
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["message"] == "Whisper closed the connection without a complete answer"


def test_each_way_of_no_answer_has_its_own_text(api, upstream):
    """A connection that was never made (refused, or not within the connect
    limit) is still "unreachable"; slow and closed are not."""
    said = {}
    for kind in (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout,
                 httpx.RemoteProtocolError):
        upstream.routes[("POST", f"{PIPER}/v1/audio/speech")] = _raise(kind)
        r = api.client.post("/api/voice/synthesize", json={"text": "hi"})
        said[kind.__name__] = (r.status_code, r.json()["detail"]["message"])
    assert said == {
        "ConnectError": (502, "Piper unreachable"),
        "ConnectTimeout": (502, "Piper unreachable"),
        "ReadTimeout": (504, "Piper did not answer within 60 s; it may be busy"),
        "RemoteProtocolError": (502, "Piper closed the connection without a complete answer"),
    }


@pytest.mark.parametrize("kind, said", [
    (httpx.ReadTimeout, "error: did not answer within 3 s; it may be busy"),
    (httpx.RemoteProtocolError, "error: closed the connection without a complete answer"),
], ids=["slow", "closed"])
def test_status_says_how_health_got_no_answer(api, upstream, caplog, kind, said):
    upstream.routes[("GET", f"{WHISPER}/health")] = _raise(kind)
    upstream.routes[("GET", f"{PIPER}/health")] = _raise(kind)
    with caplog.at_level(logging.ERROR, logger="api.voice"):
        r = api.client.get("/api/voice/status")
    assert r.status_code == 503, r.text
    detail = r.json()["detail"]
    assert (detail["whisper"], detail["piper"]) == (said, said)
    assert SECRET not in r.text


# ── the length of the text to speak (V1 of the run) ──────────────────────────

def test_text_over_the_adapters_limit_is_refused_naming_it_and_not_sent(api, upstream):
    """4096 characters is what the piper-openai adapter takes (MAX_INPUT_CHARS)."""
    upstream.routes[("POST", f"{PIPER}/v1/audio/speech")] = \
        httpx.Response(200, content=WAV, headers={"content-type": "audio/wav"})
    r = api.client.post("/api/voice/synthesize", json={"text": "a" * 4097})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["message"] == (
        "text is too long to speak: 4097 characters, the limit is 4096")
    assert upstream.seen == []

    r = api.client.post("/api/voice/synthesize", json={"text": "a" * 4096})
    assert r.status_code == 200, r.text
    assert len(json.loads(upstream.seen[0].content)["input"]) == 4096


def _adapter_400(message):
    """The piper-openai adapter's 400 (docker/piper-openai/piper_openai.py _error)."""
    return httpx.Response(400, json={"error": {"message": message,
                                               "type": "invalid_request_error"}})


@pytest.mark.parametrize("said, status, message", [
    ("'input' is longer than 1000 characters", 422,
     "text is too long to speak: Piper takes at most 1000 characters"),
    ("voice 'xx_XX-none-low' is not installed and not in PIPER_ALLOWED_VOICES", 422,
     "Piper does not have this voice: it is not installed and not in PIPER_ALLOWED_VOICES"),
    ("invalid voice name: '../x'", 422,
     "Piper does not have this voice: it is not installed and not in PIPER_ALLOWED_VOICES"),
], ids=["too long", "not installed", "invalid name"])
def test_adapter_refusal_gets_a_fixed_text(api, upstream, caplog, said, status, message):
    upstream.routes[("POST", f"{PIPER}/v1/audio/speech")] = _adapter_400(said)
    with caplog.at_level(logging.ERROR, logger="api.voice"):
        r = api.client.post("/api/voice/synthesize", json={"text": "hi", "voice": "xx_XX-none-low"})
    assert r.status_code == status, r.text
    assert r.json()["detail"]["message"] == message
    assert SECRET not in r.text
    assert said in caplog.text      # the adapter's own words go to the log


def test_only_the_adapters_known_refusals_get_a_fixed_text(api, upstream):
    """Another 400, or one that is not the adapter's JSON, stays "returned HTTP
    400", without its words; a known one does not."""
    said = []
    for answer in (_adapter_400(f"something else at {SECRET}"),
                   httpx.Response(400, text=f"<html>{SECRET}</html>"),
                   _adapter_400("'input' is longer than 10 characters")):
        upstream.routes[("POST", f"{PIPER}/v1/audio/speech")] = answer
        r = api.client.post("/api/voice/synthesize", json={"text": "hi"})
        said.append((r.status_code, r.json()["detail"]["message"]))
    assert said == [(502, "Piper returned HTTP 400"), (502, "Piper returned HTTP 400"),
                    (422, "text is too long to speak: Piper takes at most 10 characters")]
