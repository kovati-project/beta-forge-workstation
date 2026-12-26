"""
docker/piper-openai/piper_openai.py: the OpenAI /v1/audio/speech adapter in
front of the Wyoming-only piper container.

A fake Wyoming server (real TCP, real framing: header line, then data_length
bytes of JSON, then payload_length bytes) stands in for piper, and the adapter's
real HTTP server is driven with urllib. Also checks that the compose wiring
(Open WebUI -> piper-openai -> piper) points at ports that exist.
"""

import importlib.util
import io
import json
import socket
import threading
import urllib.error
import urllib.request
import wave
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ADAPTER = REPO / "docker" / "piper-openai" / "piper_openai.py"

PCM = b"\x01\x00\x02\x00" * 100   # 200 frames of s16le mono
RATE = 22050


def _load_adapter():
    spec = importlib.util.spec_from_file_location("piper_openai", ADAPTER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# setting -> (module attribute, default, valid text, parsed, bad texts)
NUMBERS = {
    "PIPER_PORT": ("PIPER_PORT", 10200, " 10300 ", 10300, ["wyoming", "1.5", "0", "-1", "65536"]),
    "PORT": ("LISTEN_PORT", 8000, "9000", 9000, ["http", "8000.0", "0", "65536"]),
    "PIPER_TIMEOUT": ("TIMEOUT", 60.0, "2.5", 2.5, ["60s", "0", "-1", "inf", "nan", "3601"]),
    "MAX_INPUT_CHARS": ("MAX_INPUT_CHARS", 4096, "10", 10, ["4k", "0", "-1", "1000001"]),
    "MAX_BODY_BYTES": ("MAX_BODY_BYTES", 65536, "2048", 2048,
                       ["64KiB", "1023", "-1", "104857601", "9" * 400]),
    "CLIENT_TIMEOUT": ("CLIENT_TIMEOUT", 30.0, "5", 5.0, ["30s", "0", "-1", "inf", "nan", "3601"]),
}


@pytest.mark.parametrize("name, bad", [(n, b) for n, row in NUMBERS.items() for b in row[4]])
def test_a_bad_number_gets_the_default_and_a_warning(monkeypatch, caplog, name, bad):
    monkeypatch.setenv(name, bad)
    mod = _load_adapter()
    attr, default = NUMBERS[name][:2]
    assert getattr(mod, attr) == default
    assert [r.getMessage().split(" ", 1)[0] for r in caplog.records
            if r.name == "piper-openai" and r.levelname == "WARNING"] == [name]


@pytest.mark.parametrize("text", [None, "", "  "], ids=["unset", "empty", "blank"])
def test_missing_numbers_get_the_defaults_without_a_warning(monkeypatch, caplog, text):
    for name in NUMBERS:
        if text is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, text)
    mod = _load_adapter()
    assert {n: getattr(mod, row[0]) for n, row in NUMBERS.items()} == \
        {n: row[1] for n, row in NUMBERS.items()}
    assert not [r for r in caplog.records if r.name == "piper-openai"]


def test_valid_numbers_are_used(monkeypatch):
    for name, row in NUMBERS.items():
        monkeypatch.setenv(name, row[2])
    mod = _load_adapter()
    assert {n: getattr(mod, row[0]) for n, row in NUMBERS.items()} == \
        {n: row[3] for n, row in NUMBERS.items()}
    assert mod.Handler.timeout == 5.0


def test_the_warning_does_not_repeat_the_value(monkeypatch, caplog):
    monkeypatch.setenv("PIPER_PORT", "pasted-by-mistake")
    _load_adapter()
    assert "PIPER_PORT" in caplog.text and "pasted-by-mistake" not in caplog.text


class FakeWyoming:
    """Minimal Wyoming piper: answers describe and synthesize."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.requests = []
        self.fail_with = None
        self.raw = None         # bytes sent instead of an answer
        self.voices = [{"name": "en_US-lessac-high", "languages": ["en_US"],
                        "description": "lessac (high)"}]
        threading.Thread(target=self._serve, daemon=True).start()

    @staticmethod
    def _event(conn, etype, data=None, payload=b""):
        header = {"type": etype}
        body = json.dumps(data).encode() if data is not None else b""
        if body:
            header["data_length"] = len(body)
        if payload:
            header["payload_length"] = len(payload)
        conn.sendall(json.dumps(header).encode() + b"\n" + body + payload)

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                line = conn.makefile("rb").readline()
                if not line:
                    continue        # health probe: connect and close
                req = json.loads(line)
                self.requests.append(req)
                if self.raw is not None:
                    conn.sendall(self.raw)
                    continue
                if req["type"] == "describe":
                    self._event(conn, "info", {"tts": [{"name": "piper",
                                                        "voices": self.voices}]})
                elif req["type"] == "synthesize":
                    if self.fail_with:
                        self._event(conn, "error", {"text": self.fail_with})
                        continue
                    fmt = {"rate": RATE, "width": 2, "channels": 1}
                    self._event(conn, "audio-start", fmt)
                    self._event(conn, "audio-chunk", fmt, PCM[:200])
                    self._event(conn, "audio-chunk", fmt, PCM[200:])
                    self._event(conn, "audio-stop")

    def close(self):
        self.sock.close()


@pytest.fixture
def adapter(monkeypatch):
    mod = _load_adapter()
    wy = FakeWyoming()
    monkeypatch.setattr(mod, "PIPER_HOST", "127.0.0.1")
    monkeypatch.setattr(mod, "PIPER_PORT", wy.port)
    monkeypatch.setattr(mod, "TIMEOUT", 5.0)
    httpd = mod.ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def call(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.headers.get("Content-Type"), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read()

    yield mod, wy, call
    httpd.shutdown()
    httpd.server_close()
    wy.close()


def test_speech_returns_wav_from_wyoming_audio(adapter):
    _, wy, call = adapter
    # What Open WebUI's "openai" TTS engine sends.
    status, ctype, body = call("POST", "/v1/audio/speech",
                               {"model": "piper", "input": "Hello there", "voice": "alloy"})
    assert status == 200, body
    assert ctype == "audio/wav"
    with wave.open(io.BytesIO(body)) as w:
        assert (w.getframerate(), w.getsampwidth(), w.getnchannels()) == (RATE, 2, 1)
        assert w.readframes(w.getnframes()) == PCM
    # OpenAI voice names fall back to piper's own default: no voice sent.
    assert wy.requests == [{"type": "synthesize", "data": {"text": "Hello there"}}]


def test_speech_passes_piper_voice_names_through(adapter, monkeypatch):
    mod, wy, call = adapter
    monkeypatch.setattr(mod, "ALLOWED_VOICES", frozenset({"en_US-ryan-high"}))
    status, _, _ = call("POST", "/v1/audio/speech",
                        {"input": "Hi", "voice": "en_US-ryan-high"})
    assert status == 200
    assert wy.requests[0]["data"]["voice"] == {"name": "en_US-ryan-high"}


def test_speech_refuses_voices_that_would_be_downloaded(adapter):
    # Not allowlisted and not installed: Piper would download it (#290).
    _, wy, call = adapter
    status, _, resp = call("POST", "/v1/audio/speech",
                           {"input": "Hi", "voice": "en_US-ryan-high"})
    assert status == 400
    assert "PIPER_ALLOWED_VOICES" in json.loads(resp)["error"]["message"]
    assert [r["type"] for r in wy.requests] == ["describe"]


def test_speech_accepts_installed_voices(adapter):
    _, wy, call = adapter
    wy.voices.append({"name": "en_GB-alan-medium", "languages": ["en_GB"],
                      "description": "alan", "installed": True})
    status, _, _ = call("POST", "/v1/audio/speech",
                        {"input": "Hi", "voice": "en_GB-alan-medium"})
    assert status == 200
    assert wy.requests[-1]["data"]["voice"] == {"name": "en_GB-alan-medium"}


def test_speech_rejects_oversized_body_unread(adapter, monkeypatch):
    mod, wy, call = adapter
    monkeypatch.setattr(mod, "MAX_BODY_BYTES", 100)
    status, _, resp = call("POST", "/v1/audio/speech", {"input": "x" * 200})
    assert status == 413
    assert "larger than 100 bytes" in json.loads(resp)["error"]["message"]
    assert wy.requests == []


def test_handler_has_a_socket_timeout():
    mod = _load_adapter()
    assert mod.Handler.timeout == mod.CLIENT_TIMEOUT > 0


def test_speech_pcm_format_carries_rate(adapter):
    _, _, call = adapter
    status, ctype, body = call("POST", "/v1/audio/speech",
                               {"input": "Hi", "response_format": "pcm"})
    assert status == 200
    # Open WebUI parses rate/channels from this to transcode raw PCM.
    assert ctype == f"audio/pcm;rate={RATE};channels=1"
    assert body == PCM


@pytest.mark.parametrize("body", [{}, {"input": ""}, {"input": 5},
                                  {"input": "x", "voice": "../../etc/passwd"}])
def test_speech_rejects_bad_requests(adapter, body):
    _, wy, call = adapter
    status, _, resp = call("POST", "/v1/audio/speech", body)
    assert status == 400
    assert "error" in json.loads(resp)
    assert wy.requests == []


def test_speech_piper_error_is_502(adapter, monkeypatch):
    mod, wy, call = adapter
    monkeypatch.setattr(mod, "ALLOWED_VOICES", frozenset({"xx_XX-nope-low"}))
    wy.fail_with = "voice not found"
    status, _, resp = call("POST", "/v1/audio/speech", {"input": "Hi", "voice": "xx_XX-nope-low"})
    assert status == 502
    assert "voice not found" in json.loads(resp)["error"]["message"]


def test_voices_and_models(adapter):
    mod, wy, call = adapter
    # Listed: the default, installed and allowlisted voices; not the rest of the catalog.
    wy.voices.append({"name": "en_GB-alan-medium", "languages": ["en_GB"],
                      "description": "alan", "installed": False})
    status, _, body = call("GET", "/v1/audio/voices")
    assert status == 200
    assert json.loads(body) == {"default": mod.PIPER_VOICE, "voices": [
        {"name": "en_US-lessac-high", "languages": ["en_US"], "description": "lessac (high)"}]}
    status, _, body = call("GET", "/v1/models")
    assert status == 200
    assert [m["id"] for m in json.loads(body)["data"]] == ["piper"]


def test_health_follows_wyoming_port(adapter, monkeypatch):
    mod, wy, call = adapter
    assert call("GET", "/health")[0] == 200
    # Point the adapter at a port nothing listens on. (Closing the fake server's
    # socket is not enough on Linux: a thread blocked in accept() keeps the
    # port accepting connections until it returns.)
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()
    monkeypatch.setattr(mod, "PIPER_PORT", free_port)
    assert call("GET", "/health")[0] == 503


# ── connections ──────────────────────────────────────────────────────────────

@pytest.fixture
def raw_call(adapter):
    """send(bytes) -> [(status, headers, body)]: every answer on one connection."""
    mod, wy, _ = adapter
    httpd = mod.ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True).start()

    def send(data):
        with socket.create_connection(httpd.server_address, timeout=10) as sock:
            sock.sendall(data)
            sock.shutdown(socket.SHUT_WR)
            stream = sock.makefile("rb")
            answers = []
            while line := stream.readline():
                assert line.startswith(b"HTTP/1.1 "), line
                headers = {}
                while (h := stream.readline().strip()):
                    k, v = h.decode().split(":", 1)
                    headers[k.lower()] = v.strip()
                answers.append((int(line.split()[1]), headers,
                                stream.read(int(headers["content-length"]))))
            return answers

    yield wy, send
    httpd.shutdown()
    httpd.server_close()


# A body that is itself a request: answered only if the adapter loses its place.
INNER = b"GET /v1/models HTTP/1.1\r\nHost: x\r\n\r\n"
NEXT = b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n"


def _request(line, headers, body=b""):
    return line + b" HTTP/1.1\r\nHost: x\r\n" + b"".join(h + b"\r\n" for h in headers) + b"\r\n" + body


@pytest.mark.parametrize("line, status", [
    (b"POST /v1/nope", 404), (b"POST /v1/audio/speech", 400), (b"GET /v1/nope", 404)])
def test_the_body_is_read_and_the_connection_goes_on(raw_call, line, status):
    _, send = raw_call
    answers = send(_request(line, [b"Content-Length: %d" % len(INNER)], INNER) + NEXT)
    assert [(a[0], json.loads(a[2]).get("status")) for a in answers] == [(status, None), (200, "ok")]
    assert "connection" not in answers[0][1]


@pytest.mark.parametrize("path", [b"POST /v1/audio/speech", b"POST /v1/nope", b"GET /health"])
@pytest.mark.parametrize("headers, status", [
    ([b"Content-Length: many"], 400),
    ([b"Content-Length: -1"], 400),
    ([b"Content-Length: +5"], 400),
    ([b"Content-Length: 1_0"], 400),
    ([b"Content-Length:"], 400),
    ([b"Content-Length: 0", b"Content-Length: 40"], 400),
    ([b"Content-Length: 999999999"], 413),
    ([b"Content-Length: " + b"9" * 5000], 413),
    ([b"Transfer-Encoding: chunked"], 411),
    ([b"Content-Length: 0", b"Transfer-Encoding: chunked"], 411),
    ([b"Transfer-Encoding:"], 411),
    ([b"Transfer-Encoding:", b"Transfer-Encoding: chunked"], 411),
    ([b"Content-Length : 38"], 400),
    ([b"Transfer-Encoding : chunked"], 400),
    ([b"no header", b"Content-Length: 38"], 400),
    ([b"X-\xc3\xa9: 1", b"Content-Length: 38"], 400),
    ([b"X: a\r", b"Content-Length: 38"], 400),
    ([b"\r", b"Content-Length: 38"], 400),
], ids=["word", "negative", "plus", "underscore", "empty", "two", "large", "digits", "chunked", "both",
        "te-empty", "te-two", "length-space", "te-space", "junk-line", "non-ascii-name",
        "bare-cr", "bare-cr-line"])
def test_an_unread_body_is_not_the_next_request(raw_call, path, headers, status):
    wy, send = raw_call
    answers = send(_request(path, headers, INNER))
    assert [a[0] for a in answers] == [status]
    assert answers[0][1]["connection"] == "close"
    assert wy.requests == []


def test_a_body_that_ends_early_is_a_400(raw_call):
    wy, send = raw_call
    # valid JSON as far as it goes: it must not be spoken
    answers = send(_request(b"POST /v1/audio/speech", [b"Content-Length: 500"], b'{"input": "Hi"}'))
    assert [a[0] for a in answers] == [400]
    assert wy.requests == []


@pytest.mark.parametrize("body", [
    b'{"input": "x", "response_format": 5}', b'{"input": ' + b"[" * 60000,
], ids=["format-number", "deep"])
def test_odd_json_is_a_400(raw_call, body):
    wy, send = raw_call
    answers = send(_request(b"POST /v1/audio/speech", [b"Content-Length: %d" % len(body)], body))
    assert [a[0] for a in answers] == [400]
    assert wy.requests == []


# ── broken answers from piper ────────────────────────────────────────────────

def _audio(fmt):
    return (json.dumps({"type": "audio-start", "data": fmt}).encode()
            + b'\n{"type": "audio-stop"}\n')


GOOD = {"rate": RATE, "width": 2, "channels": 1}
BAD_EVENTS = {
    "not-json": b"hello\n",
    "not-utf8": b"\xff\xfe\n",
    "list": b"[1]\n",
    "deep": b"[" * 200000 + b"\n",
    "data-list": b'{"type": "audio-start", "data": [1]}\n',
    "data-not-json": b'{"type": "audio-start", "data_length": 3}\nabc',
    "data-block-list": b'{"type": "audio-start", "data_length": 3}\n[1]',
    "data-short": b'{"type": "audio-start", "data_length": 50}\n{}',
    "length-text": b'{"type": "audio-start", "data_length": "3"}\n{} ',
    "length-negative": b'{"type": "audio-start", "payload_length": -1}\n',
    "length-huge": b'{"type": "audio-start", "payload_length": 99999999999999999999}\n',
    "payload-short": b'{"type": "audio-chunk", "payload_length": 50}\nabc',
    "closed": b"",
}


@pytest.mark.parametrize("raw", BAD_EVENTS.values(), ids=BAD_EVENTS.keys())
@pytest.mark.parametrize("method, path, body", [
    ("POST", "/v1/audio/speech", {"input": "Hi"}), ("GET", "/v1/audio/voices", None)],
    ids=["speech", "voices"])
def test_a_broken_event_is_a_502(adapter, raw, method, path, body):
    _, wy, call = adapter
    wy.raw = raw
    status, _, resp = call(method, path, body)
    assert status == 502
    assert json.loads(resp)["error"]["type"] == "upstream_error"


def test_audio_without_an_end_is_cut_off(adapter, monkeypatch):
    mod, wy, call = adapter
    monkeypatch.setattr(mod, "MAX_AUDIO_BYTES", 100)
    status, _, resp = call("POST", "/v1/audio/speech", {"input": "Hi"})
    assert status == 502
    assert "more audio" in json.loads(resp)["error"]["message"]


def test_a_describe_error_is_passed_on(adapter):
    _, wy, call = adapter
    wy.raw = b'{"type": "error", "data": {"text": "no catalog"}}\n'
    status, _, resp = call("GET", "/v1/audio/voices")
    assert status == 502
    assert "no catalog" in json.loads(resp)["error"]["message"]


@pytest.mark.parametrize("response_format", ["wav", "pcm"])
@pytest.mark.parametrize("change", [
    {"rate": None}, {"rate": 0}, {"rate": "fast"}, {"rate": 10 ** 12}, {"width": 0}, {"width": 9},
    {"width": True}, {"channels": 0}, {"channels": -1}, {"channels": [1]}], ids=str)
def test_an_unusable_audio_format_is_a_502(adapter, change, response_format):
    _, wy, call = adapter
    wy.raw = _audio({**GOOD, **change})
    status, _, resp = call("POST", "/v1/audio/speech",
                           {"input": "Hi", "response_format": response_format})
    assert status == 502
    assert "audio format" in json.loads(resp)["error"]["message"]


@pytest.mark.parametrize("tts", [5, [5], [{"voices": 5}], [{"voices": ["x"]}],
                                 [{"voices": [{"name": ["x"]}]}], [{"voices": [{}]}]], ids=str)
def test_a_broken_voice_list_is_a_502_and_no_voice(adapter, tts):
    _, wy, call = adapter
    wy.raw = json.dumps({"type": "info", "data": {"tts": tts}}).encode() + b"\n"
    assert call("GET", "/v1/audio/voices")[0] == 502
    status, _, resp = call("POST", "/v1/audio/speech", {"input": "Hi", "voice": "en_GB-alan-medium"})
    assert status == 502
    assert "bad voice list" in json.loads(resp)["error"]["message"]


def test_a_named_voice_with_piper_down_is_not_called_missing(adapter, monkeypatch):
    # The voice may well be installed: the caller has to hear that Piper is down.
    mod, wy, call = adapter

    def refused(*args, **kwargs):
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr(mod, "_connect", refused)
    status, _, resp = call("POST", "/v1/audio/speech", {"input": "Hi", "voice": "en_GB-alan-medium"})
    error = json.loads(resp)["error"]
    assert (status, error["type"]) == (502, "upstream_error")
    assert "Connection refused" in error["message"]
    assert "not installed" not in error["message"]
    # A name that can be no voice is still the caller's mistake.
    assert call("POST", "/v1/audio/speech", {"input": "Hi", "voice": "../x"})[0] == 400


def test_a_named_voice_when_piper_refuses_to_list_them(adapter):
    _, wy, call = adapter
    wy.raw = b'{"type": "error", "data": {"text": "no catalog"}}\n'
    status, _, resp = call("POST", "/v1/audio/speech", {"input": "Hi", "voice": "en_GB-alan-medium"})
    assert status == 502
    assert "no catalog" in json.loads(resp)["error"]["message"]
    assert [r["type"] for r in wy.requests] == ["describe"]     # nothing was synthesized


# ── compose wiring ───────────────────────────────────────────────────────────

def _compose(name):
    return yaml.safe_load((REPO / "docker" / name).read_text(encoding="utf-8"))


def _env(service):
    return dict(e.split("=", 1) for e in service.get("environment", []))


def test_open_webui_audio_points_at_voice_services():
    voice = _compose("compose.voice.yml")["services"]
    webui = _env(_compose("compose.webui.yml")["services"]["open-webui"])

    assert webui["AUDIO_TTS_ENGINE"] == "openai"
    assert webui["AUDIO_TTS_OPENAI_API_BASE_URL"] == "http://piper-openai:8000/v1"
    adapter = voice["piper-openai"]
    assert _env(adapter)["PORT"] == "8000"
    assert _env(adapter)["PIPER_HOST"] == "piper" and _env(adapter)["PIPER_PORT"] == "10200"
    assert "127.0.0.1:5000:8000" in adapter["ports"]   # loopback only (#213)
    assert any(v.endswith("/app/piper_openai.py:ro") and v.startswith("./piper-openai/")
               for v in adapter["volumes"])

    assert webui["AUDIO_STT_ENGINE"] == "openai"
    assert webui["AUDIO_STT_OPENAI_API_BASE_URL"] == "http://whisper:8000/v1"
    assert webui["AUDIO_STT_MODEL"] == "whisper-1"
    # whisper is a loadout member (#250): it lives in compose.inference.yml
    assert "whisper" not in voice
    assert _compose("compose.inference.yml")["services"]["whisper"]["ports"] == ["127.0.0.1:9099:8000"]   # #213


def test_whisper_model_has_one_source_of_truth():
    whisper = _env(_compose("compose.inference.yml")["services"]["whisper"])
    assert whisper["WHISPER__MODEL"] == "${WHISPER_MODEL:-Systran/faster-whisper-large-v3}"
    # single-underscore names are ignored by faster-whisper-server
    assert not any(k.startswith("WHISPER_") and not k.startswith("WHISPER__") for k in whisper)
    pull = (REPO / "scripts" / "pull-voice-models.sh").read_text(encoding="utf-8")
    assert "env_value WHISPER_MODEL Systran/faster-whisper-large-v3" in pull


def test_open_webui_connections_cover_every_vllm_chat_server():
    """#245: no models under the Huihui loadouts because their servers were
    missing from OPENAI_API_BASE_URLS. Every vllm-* chat service must be listed
    (unreachable ones just show no models); embeddings are RAG-only."""
    webui = _env(_compose("compose.webui.yml")["services"]["open-webui"])
    urls = webui["OPENAI_API_BASE_URLS"].split(";")
    keys = webui["OPENAI_API_KEYS"].split(";")
    assert len(urls) == len(keys) and len(set(urls)) == len(urls)

    services = _compose("compose.inference.yml")["services"]
    chat = {n for n in services if n.startswith("vllm-") and n != "vllm-embed"}
    assert {"vllm-huihui-fp8", "vllm-huihui-coder-fp8"} <= chat
    assert set(urls) == {f"http://{n}:8000/v1" for n in chat}
    assert "vllm-embed" not in webui["OPENAI_API_BASE_URLS"]
    assert webui["RAG_OPENAI_API_BASE_URL"] == "http://vllm-embed:8000/v1"
