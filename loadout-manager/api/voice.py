"""
Voice API — Whisper STT & Piper TTS integration
Endpoints for speech-to-text and text-to-speech

Backends:
  WHISPER_URL  faster-whisper-server, OpenAI-compatible HTTP (compose sets
               http://whisper:8000; host port 9099 is loopback only, #213).
               It uses GPU memory, so it is part of the loadouts (docker/
               compose.inference.yml, profiles.yaml) and only runs while the
               active loadout includes it (#250).
  PIPER_URL    piper-openai, an OpenAI-compatible /v1/audio/speech adapter in
               front of the Wyoming-only piper container (host port 5000;
               docker/compose.voice.yml, CPU, always on)
"""

import asyncio
import io
import logging
import re
import time
import wave
from typing import Optional, Tuple

from fastapi import APIRouter, HTTPException, File, Request, UploadFile
from fastapi.responses import Response
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel, Field
import httpx
import os

from . import limits
from .env_number import env_number
from .errors import DISK_FULL_ADVICE, disk_full

logger = logging.getLogger(__name__)

router = APIRouter(tags=["voice"])

WHISPER_URL = os.getenv("WHISPER_URL", "http://localhost:9099").rstrip("/")
PIPER_URL = os.getenv("PIPER_URL", "http://localhost:5000").rstrip("/")

# "whisper-1" makes faster-whisper-server use its configured WHISPER__MODEL,
# so the model is chosen in one place (WHISPER_MODEL in docker/.env).
WHISPER_MODEL_ALIAS = "whisper-1"
DEFAULT_VOICE = os.getenv("PIPER_VOICE", "en_US-lessac-high")


class SynthesizeRequest(BaseModel):
    # Its length is checked by the route, which names the limit (_too_long).
    text: str
    voice: Optional[str] = Field(None, max_length=limits.MAX_ID)


WHISPER_SERVICE = "whisper"  # compose service name in profiles.yaml


def whisper_unavailable_reason() -> Optional[str]:
    """Why speech-to-text cannot work for a reason that is not a fault, or None
    when the active loadout includes whisper (whether or not it is up yet). A
    host that opted out of whisper (DISABLED_SERVICES) is such a reason, unless
    the running loadout was started with it.
    Fails open (None) when the loadout state cannot be read, so a manager
    problem shows up as the usual "unreachable" error, not a false 'unavailable'."""
    try:
        import main
        active = main.state["active_profile"]
        profiles = main.load_profiles()
    except Exception:
        return None
    # An unusable entry of the active loadout cannot say whether whisper is in it.
    if main.state.get("switching") or active in main.custom_loadouts.unusable():
        return None
    if (main.left_out_now([WHISPER_SERVICE])
            and WHISPER_SERVICE not in main.state["running_services"]):
        return "unavailable: this host has opted out of whisper (DISABLED_SERVICES in docker/.env)"
    owners = sorted(n for n, p in profiles.items() if WHISPER_SERVICE in ((p or {}).get("services") or []))
    if active and WHISPER_SERVICE in ((profiles.get(active) or {}).get("services") or []):
        return None
    where = f"not in the active loadout ('{active}')" if active else "no loadout is active"
    return f"unavailable: {where}" + (f"; switch to one that includes it: {', '.join(owners)}" if owners else "")


def _require_whisper_loadout() -> None:
    """409 (not a 502 'unreachable') when the active loadout has no whisper."""
    reason = whisper_unavailable_reason()
    if reason:
        raise HTTPException(status_code=409, detail=f"Whisper {reason}")


def _upstream_detail(name: str, resp: httpx.Response) -> str:
    # The body can name internal hosts and paths: log it, do not return it (#317).
    logger.error("%s returned HTTP %s: %s", name, resp.status_code, resp.text[:200])
    return f"{name} returned HTTP {resp.status_code}"


def _invalid(name: str, resp: httpx.Response) -> HTTPException:
    # Not the body: it can be a transcript.
    logger.error("%s answered 200 with an invalid response (%s, %d bytes)", name,
                 resp.headers.get("content-type", "no content type"), len(resp.content))
    return HTTPException(status_code=502, detail=f"{name} returned an invalid response")


def _json_object(name: str, resp: httpx.Response) -> dict:
    """The JSON object of a 200 answer; 502 when it is something else."""
    try:
        body = resp.json()
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise _invalid(name, resp)
    return body


_MEDIA_TYPE_RE = re.compile(r"[A-Za-z0-9!#$&^_.+-]{1,40}/[A-Za-z0-9!#$&^_.+-]{1,60}")


def _media_type(resp: httpx.Response) -> str:
    """The answer's media type without parameters, for a message: only when it
    is a plain type/subtype token, else a fixed text (the header is not echoed)."""
    value = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if not value:
        return "no content type"
    return value if _MEDIA_TYPE_RE.fullmatch(value) else "an unrecognised content type"


# piper-openai sends WAV as audio/wav (docker/piper-openai/piper_openai.py);
# the other names are the ones in use for the same format.
_WAV_TYPES = ("audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave")


def _is_wav(resp: httpx.Response) -> bool:
    """True when a 200 answer is WAV audio: a WAV content type (or none) and a
    RIFF/WAVE header. A proxy or captive page answering 200 with HTML is not."""
    media = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    body = resp.content
    return (media in _WAV_TYPES + ("",)
            and len(body) >= 12 and body[:4] == b"RIFF" and body[8:12] == b"WAVE")


def _health_problem(name: str, resp: httpx.Response) -> Optional[str]:
    """None when a 200 from GET /health is that service's own answer, else why not.

    piper-openai answers {"status": "ok"} (application/json). faster-whisper-server
    v0.5.0 answers the text "OK"; a JSON {"status"|"message": "ok"} is taken too.
    Anything else (an HTML page from a proxy, an empty answer, other JSON) is some
    other server on that address, not a working service."""
    text = resp.text.strip()
    if name == "whisper" and text.lower() == "ok":
        return None
    try:
        body = resp.json()
    except (ValueError, RecursionError):
        body = None
    if isinstance(body, dict):
        keys = ("status",) if name == "piper" else ("status", "message")
        if any(isinstance(body.get(k), str) and body[k].lower() == "ok" for k in keys):
            return None
    # Not the body: it can name internal hosts.
    logger.error("%s /health answered 200 with an unexpected response (%s, %d bytes)",
                 name, resp.headers.get("content-type", "no content type"), len(resp.content))
    what = "an empty answer" if not resp.content else _media_type(resp)
    return f"error: /health answered 200 with an unexpected response ({what})"


def _no_answer_reason(e: Exception) -> str:
    """Why a request got no (whole) answer, in fixed words: it did not answer in
    time (a busy service), it closed the connection, or it could not be reached
    (not running). The seconds are the request's own time limit."""
    if isinstance(e, httpx.TimeoutException) and not isinstance(e, httpx.ConnectTimeout):
        kind = {"WriteTimeout": "write", "PoolTimeout": "pool"}.get(type(e).__name__, "read")
        try:
            seconds = e.request.extensions["timeout"][kind]
        except (RuntimeError, KeyError, TypeError):
            seconds = None
        within = f"within {seconds:g} s" if isinstance(seconds, (int, float)) else "in time"
        return f"did not answer {within}; it may be busy"
    if isinstance(e, (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)):
        return "closed the connection without a complete answer"
    return "unreachable"


def _unreachable(name: str, e: Exception) -> HTTPException:
    """The error for a request to `name` that got no answer: 504 when it did not
    answer in time, else 502. Fixed text; the exception, which can name internal
    hosts, goes to the log (#317)."""
    why = _no_answer_reason(e)
    logger.error("%s %s: %s", name, why, str(e) or type(e).__name__, exc_info=e)
    return HTTPException(status_code=504 if why.startswith("did not answer") else 502,
                         detail=f"{name} {why}")


@router.get("/voice/status")
async def get_voice_status():
    """Check Whisper and Piper availability."""
    results = {
        "whisper": None,
        "piper": None,
    }
    # A loadout without whisper is a normal state, not an error: report it as
    # "unavailable" with the reason, and do not let it turn the response into 503.
    unavailable = whisper_unavailable_reason()
    if unavailable:
        results["whisper"] = "unavailable"
        results["whisper_reason"] = unavailable

    # /health stays 200 after a failed model load, which the watch sees (#403),
    # and after a transcription that failed with a GPU or model fault: the same
    # known failure, in the same words, that turns Tools' whisper-stt degraded.
    broken = None if unavailable else known_fault()
    if broken:
        results["whisper"] = f"error: {broken}"

    async with httpx.AsyncClient(timeout=3.0) as client:
        # /health is local to the server; /v1/models queries the Hugging Face
        # Hub in faster-whisper-server and can exceed the 3s timeout.
        # piper-openai's /health is 200 only when the Wyoming port answers.
        for name, url in (("whisper", WHISPER_URL), ("piper", PIPER_URL)):
            if name == "whisper" and (unavailable or broken):
                continue
            try:
                resp = await client.get(f"{url}/health")
                if resp.status_code != 200:
                    results[name] = f"error: HTTP {resp.status_code}"
                else:
                    results[name] = _health_problem(name, resp) or "ready"
            except Exception as e:
                logger.error("%s health check failed: %s", name, str(e) or type(e).__name__, exc_info=True)
                results[name] = f"error: {_no_answer_reason(e)}"

    if results["whisper"] not in ("ready", "unavailable") or results["piper"] != "ready":
        raise HTTPException(status_code=503, detail={"message": "Voice services not ready", **results})

    return results


# Largest audio upload /voice/transcribe accepts (#289): the upload is held in
# memory to forward it to Whisper. 25 MB is OpenAI's own limit for this API.
MAX_UPLOAD_BYTES = int(env_number("VOICE_MAX_UPLOAD_MB", 25, minimum=0.001,
                                  maximum=1_000_000) * 1024 * 1024)
_READ_CHUNK = 1024 * 1024
# Room in the request body for the form around the audio: the boundaries, the
# part headers and the file name.
_FORM_OVERHEAD = 64 * 1024


def _too_large(limit: int) -> HTTPException:
    return HTTPException(status_code=413, detail=(
        f"Audio file too large (limit {limit / (1024 * 1024):g} MB)"))


async def _read_capped(file: UploadFile, limit: int) -> bytes:
    """The upload's bytes, read in chunks; 413 as soon as it passes `limit`,
    so an oversized file is never read into memory whole."""
    buf = bytearray()
    while True:
        chunk = await file.read(_READ_CHUNK)
        if not chunk:
            return bytes(buf)
        buf += chunk
        if len(buf) > limit:
            raise _too_large(limit)


class _UploadSizeRoute(APIRoute):
    """Checks the upload size while receiving. The form is read, and its file
    stored in a temp file, before the route runs, so the route's own check
    (_read_capped) comes too late to keep an oversized upload from being
    stored. Here a Content-Length over the limit is refused before the body is
    read, and a body that passes the limit is cut off there: what came past it
    is never handed to the form parser. The parser removes its partial temp
    file when reading stops.

    A temp disk that fills while the form is stored is reported as such, not
    as the framework's "There was an error parsing the body" (400)."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def checked(request: Request) -> Response:
            limit = MAX_UPLOAD_BYTES
            body_limit = limit + _FORM_OVERHEAD
            length = request.headers.get("content-length", "")
            if length.isdigit() and int(length) > body_limit:
                raise _too_large(limit)
            received = 0
            receive = request.receive

            async def counted():
                nonlocal received
                message = await receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > body_limit:
                        raise _too_large(limit)
                return message

            try:
                return await handler(Request(request.scope, counted))
            except StarletteHTTPException as e:
                # The framework's 400 for a form it could not store keeps the
                # write error as its cause.
                if e.status_code == 400 and disk_full(e.__cause__):
                    raise HTTPException(status_code=507, detail=(
                        f"The audio upload could not be stored. {DISK_FULL_ADVICE}")) from e
                raise

        return checked


async def transcribe_audio(file: UploadFile = File(...)):
    """Transcribe audio file using Whisper."""
    _require_whisper_loadout()
    audio_data = await _read_capped(file, MAX_UPLOAD_BYTES)
    # Cut to its end, so that the extension Whisper goes by is kept; "ignore"
    # drops what is left of a character the cut went through.
    name = (file.filename or "audio.wav").encode("utf-8", "replace")
    filename = name[-limits.MAX_FILE_NAME_BYTES:].decode("utf-8", "ignore")
    files = {"file": (filename, audio_data,
                      file.content_type or "application/octet-stream")}
    data = {"model": WHISPER_MODEL_ALIAS}
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(f"{WHISPER_URL}/v1/audio/transcriptions", files=files, data=data)
    except httpx.HTTPError as e:
        raise _unreachable("Whisper", e)

    if resp.status_code != 200:
        record_transcription(False, resp.text[:200])  # body is matched, never returned
        raise HTTPException(status_code=502, detail=_upstream_detail("Whisper", resp))
    result = _json_object("Whisper", resp)
    record_transcription(True)
    return result


router.add_api_route("/voice/transcribe", transcribe_audio, methods=["POST"],
                     route_class_override=_UploadSizeRoute)


def _too_long(length: int, limit: int) -> HTTPException:
    return HTTPException(status_code=422, detail=(
        f"text is too long to speak: {length} characters, the limit is {limit}"))


# The piper-openai adapter's 400s (docker/piper-openai/piper_openai.py), by its text.
_PIPER_TOO_LONG_RE = re.compile(r"'input' is longer than (\d{1,9}) characters")
_PIPER_VOICE_RE = re.compile(r"is not installed|invalid voice name|voice must be a string")


def _piper_refusal(resp: httpx.Response) -> HTTPException:
    """A fixed text for the adapter's 400: the text is longer than its limit
    (set lower than this API's), or the voice is not one it has. Its own words
    are logged, not returned (#317)."""
    detail = _upstream_detail("Piper", resp)
    try:
        error = resp.json().get("error")
        said = error.get("message") if isinstance(error, dict) else None
    except (ValueError, RecursionError, AttributeError):
        said = None
    said = said if isinstance(said, str) else ""
    longer = _PIPER_TOO_LONG_RE.search(said)
    if longer:
        return HTTPException(status_code=422, detail=(
            f"text is too long to speak: Piper takes at most {int(longer.group(1))} characters"))
    if _PIPER_VOICE_RE.search(said):
        return HTTPException(status_code=422, detail=(
            "Piper does not have this voice: it is not installed and not in PIPER_ALLOWED_VOICES"))
    return HTTPException(status_code=502, detail=detail)


@router.post("/voice/synthesize")
async def synthesize_speech(req: SynthesizeRequest):
    """Synthesize speech (WAV) using Piper via the OpenAI-compatible adapter.

    Body: {"text": str, "voice"?: str} (what ui/src/utils/voiceAPI.js sends).
    """
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="text must not be empty")
    if len(req.text) > limits.MAX_SPEECH_CHARS:
        raise _too_long(len(req.text), limits.MAX_SPEECH_CHARS)
    payload = {
        "model": "piper",
        "input": req.text,
        "voice": req.voice or DEFAULT_VOICE,
        "response_format": "wav",
    }
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{PIPER_URL}/v1/audio/speech", json=payload)
    except httpx.HTTPError as e:
        raise _unreachable("Piper", e)

    if resp.status_code == 400:
        raise _piper_refusal(resp)
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=_upstream_detail("Piper", resp))
    if not _is_wav(resp):
        # Not the body: it is no audio, and a page can name internal hosts.
        logger.error("Piper answered 200 with something that is not WAV audio (%s, %d bytes)",
                     resp.headers.get("content-type", "no content type"), len(resp.content))
        what = "an empty answer" if not resp.content else _media_type(resp)
        raise HTTPException(status_code=502, detail=(
            f"Piper returned a response that is not WAV audio ({what}); "
            "check that PIPER_URL points at the piper-openai adapter"))
    return Response(
        content=resp.content,
        media_type="audio/wav",
        headers={"Content-Disposition": "attachment; filename=speech.wav"},
    )


@router.get("/voice/voices")
async def list_voices():
    """List Piper voices as {name: {languages, description}}.

    The configured default voice comes first, then English voices, then the
    rest, so a UI that shows the first few keys shows useful ones.
    """
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{PIPER_URL}/v1/audio/voices")
    except httpx.HTTPError as e:
        raise _unreachable("Piper", e)
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=_upstream_detail("Piper", resp))

    body = _json_object("Piper", resp)
    default = body.get("default") or DEFAULT_VOICE
    listed = body.get("voices", [])
    if not isinstance(listed, list) or not all(isinstance(v, dict) for v in listed):
        raise _invalid("Piper", resp)
    # The name is the key of the answer and is sorted on: one that is not text is skipped.
    voices = [v for v in listed if isinstance(v.get("name"), str) and v["name"]]

    def rank(v):
        name = v["name"]
        return (name != default, not name.startswith("en_"), name)

    return {
        v["name"]: {"languages": v.get("languages", []), "description": v.get("description", "")}
        for v in sorted(voices, key=rank)
    }


@router.get("/voice/models")
async def list_models():
    """Whisper models currently loaded on the GPU.

    Uses /api/ps, not /v1/models: in faster-whisper-server /v1/models lists
    Hugging Face Hub models by download count, which is not what is running.
    A model loads on first request and unloads after WHISPER__TTL (300 s).
    """
    _require_whisper_loadout()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{WHISPER_URL}/api/ps")
    except httpx.HTTPError as e:
        raise _unreachable("Whisper", e)
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=_upstream_detail("Whisper", resp))
    loaded = _json_object("Whisper", resp).get("models", [])
    if not isinstance(loaded, list):
        raise _invalid("Whisper", resp)
    return {"default": WHISPER_MODEL_ALIAS, "loaded": loaded}


# -- functional probe ---------------------------------------------------------
# The container's /health does not load a model, so a whisper that cannot reach
# CUDA still reports healthy (#246). The probe must not make things worse:
# faster-whisper-server loads the model on demand and unloads it after
# WHISPER__TTL (300 s), so a probe that transcribes on every poll would keep
# ~2 GiB resident on a GPU shared with vLLM (#131) and defeat the VRAM gate.
#
# /api/ps does not say that a model is loaded (#463): v0.5.0 lists a model from
# the moment it is asked for, so also while it loads or downloads, and after the
# load failed (model_manager.py; only a successful unload removes it). Only a
# transcription that worked shows a loaded model.
#
#   1. GET /api/ps every CHECK_TTL_SECONDS. Never loads a model. It fails ->
#      degraded. A timeout, a server without /api/ps (404/405) and an answer
#      that is not an object with a list of models say nothing: undecided, but a
#      failure already known stands.
#   2. A real transcription of 0.5 s of silence only when /api/ps lists a model.
#      After a success it runs at most once per PROBE_TTL_SECONDS, longer than
#      the model TTL, so a healthy probe alone cannot keep the model resident
#      (a success is forgotten once /api/ps lists nothing).
#      After a failed or undecided probe it retries every PROBE_RETRY_SECONDS
#      (shorter than the model TTL), so while a loaded model keeps failing the
#      probe may keep it resident until it recovers. At most one is under way
#      (transcription_probe).
#   3. Real /voice/transcribe outcomes count as probes: a success proves health
#      and a CUDA/model-load failure marks degraded, with nothing loaded by us.
#   4. No model listed and no recent outcome: healthy-idle, unless the watch
#      (api/whisper_watch.py, #403) has seen a failed load: a transcription of
#      silence after each container start, and GPU memory held after it failed.
#
# The check runs as one shared background task. Callers wait at most
# BLOCK_BUDGET_SECONDS for it and otherwise get the last known result, so the
# services list never blocks on whisper and polls cannot pile up on it.
CHECK_TTL_SECONDS = 30.0
PROBE_TTL_SECONDS = 600.0
# A failed or undecided transcription verdict is re-checked after this long. It is
# short because a restart that fixes a CUDA fault is not seen by /voice/transcribe
# when clients (Open WebUI) bypass it, so a failure must not outlive the fix by
# the full PROBE_TTL_SECONDS.
PROBE_RETRY_SECONDS = 120.0
PS_TIMEOUT_SECONDS = 3.0
PROBE_TIMEOUT_SECONDS = 8.0   # how long the check waits for the transcription
BLOCK_BUDGET_SECONDS = 2.0
PENDING = (None, "whisper probe pending")
# Two verdicts the watch (api/whisper_watch.py) tells apart from the others.
PS_TIMED_OUT = (None, "whisper /api/ps timed out")
PS_INVALID = (None, "whisper /api/ps returned an invalid response")
PROBE_DROPPED = "transcription probe failed"   # no HTTP answer at all

_probe_cache: dict = {"at": 0.0, "result": None}          # last check() result, any outcome
_transcription: dict = {"at": 0.0, "result": None, "ttl": 0.0}  # last transcription outcome
_inflight: dict = {"task": None, "loop": None}
# Unlike a transcription outcome these do not expire. "load": the probe failed on
# a model that was not known to work. "memory": api/whisper_watch.py found GPU
# memory held with no loaded model. Cleared by a successful transcription.
_fault: dict = {"load": None, "memory": None}
# The one transcription probe, and what has been seen of the running server.
# task, sent_at: the probe under way. checked: a probe or a real transcription
# gave a verdict. worked_at: the last success since /api/ps last listed nothing.
# dropped: the last probe to finish lost its connection.
_probe: dict = {"task": None, "sent_at": 0.0, "checked": False, "worked_at": None,
                "dropped": False}

# A failed real transcription only counts against whisper when it looks like a
# GPU/model fault; bad audio from a user must not mark the service degraded.
_FAULT_RE = re.compile(r"cuda|out of memory|cublas|cudnn|failed to load|load model", re.I)


def _now() -> float:
    return time.monotonic()  # a seam for tests; patching time.monotonic stalls asyncio


def _silent_wav(seconds: float = 0.5, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return buf.getvalue()


def record_transcription(ok: bool, detail: str = "") -> None:
    """Feed a real /voice/transcribe outcome to the probe (see 3. above)."""
    if not ok and not _FAULT_RE.search(detail):
        return
    if ok:
        _probe.update(checked=True, worked_at=_now(), dropped=False)
        clear_faults()
    else:
        logger.error("whisper transcription fault: %s", detail)
    _transcription.update(at=_now(), result=(ok, "" if ok else "transcription failed (GPU or model fault)"),
                          ttl=PROBE_TTL_SECONDS if ok else PROBE_RETRY_SECONDS)
    _probe_cache["result"] = None  # the cached verdict is out of date


def fault(kind: str) -> Optional[str]:
    return _fault[kind]


def set_fault(kind: str, detail: Optional[str]) -> None:
    if _fault[kind] != detail:
        if detail:
            logger.error("whisper is degraded: %s", detail)
        _fault[kind] = detail
        _probe_cache["result"] = None  # the cached verdict is out of date


def clear_faults() -> None:
    set_fault("load", None)
    set_fault("memory", None)


def model_fault() -> bool:
    """True while something says the model is broken: a failed load or
    transcription, or leaked memory. An unanswered /api/ps says no such thing."""
    failed = (_fresh(_transcription, _transcription["ttl"], _now())
              and _transcription["result"][0] is False)
    return failed or any(_fault.values())


def probe_age() -> Optional[float]:
    """Seconds the probe under way has been waiting; None when there is none."""
    task = _probe["task"]
    if task is None or task.done() or task.get_loop().is_closed():
        return None
    return _now() - _probe["sent_at"]


def probe_checked() -> bool:
    return _probe["checked"]


def proven() -> bool:
    """True while a listed model is known to be loaded: a transcription worked
    lately and /api/ps has not listed nothing since."""
    at = _probe["worked_at"]
    return at is not None and _now() - at < PROBE_TTL_SECONDS


def worked() -> bool:
    """True when a transcription worked and no look at /api/ps since has found
    nothing listed, however long ago that was (proven() expires). A model that
    now fails is then probably still loaded, not one whose load failed."""
    return _probe["worked_at"] is not None


def forget_probe() -> None:
    """What was seen no longer counts. A probe under way stays the only one."""
    _probe.update(checked=False, worked_at=None, dropped=False)


def new_server(old_alive_at: float) -> None:
    """Another whisper process than the one last seen answering at
    `old_alive_at`. A probe sent before that went to the old one and is given up
    (a broken connection usually ends it first). A later one may be at the new
    process and stays the only one. `dropped` stays, so a crash during each load
    counts (#456)."""
    task = _probe["task"]
    if task is not None and _probe["sent_at"] <= old_alive_at:
        if not task.done() and not task.get_loop().is_closed():
            task.cancel()
        _probe["task"] = None
    _probe.update(checked=False, worked_at=None)
    _transcription["result"] = None
    _probe_cache["result"] = None


def _record(ok: Optional[bool], detail: str) -> Tuple[Optional[bool], str]:
    """Take the outcome of a finished probe; ok None when it says nothing."""
    if ok is None:
        return None, detail
    dropped = detail == PROBE_DROPPED
    once = dropped and not _probe["dropped"]
    _probe["dropped"] = dropped
    if once:  # one network error says nothing about the model (#456)
        return None, detail
    _transcription.update(at=_now(), result=(ok, detail),
                          ttl=PROBE_TTL_SECONDS if ok else PROBE_RETRY_SECONDS)
    _probe_cache["result"] = None
    _probe["checked"] = True
    if ok:
        _probe["worked_at"] = _now()
        clear_faults()
    elif not proven():  # a model that worked lately is loaded: no failed load
        what = "worked earlier and now fails" if worked() else "failed to load"
        set_fault("load", f"the model {what} ({detail})")
    return ok, detail


async def _send_probe() -> Tuple[Optional[bool], str]:
    try:
        async with httpx.AsyncClient() as client:
            result = await _transcribe_probe(client)
    except Exception:
        logger.exception("whisper probe error")
        return None, "whisper probe error"
    return _record(*result)


async def transcription_probe(wait: float) -> Optional[Tuple[Optional[bool], str]]:
    """Transcribe silence, which makes whisper load its model, and record the
    outcome. Returns it, or None when it is not there after `wait` seconds.

    At most one is under way, whoever asks (#463): it waits on the server's load
    lock and holds a server thread even after a client gave up, so the request is
    never given up. A later caller waits for the same one."""
    loop = asyncio.get_running_loop()
    task = _probe["task"]
    if task is None or task.done() or task.get_loop().is_closed():
        task = _probe["task"] = loop.create_task(_send_probe())
        _probe["sent_at"] = _now()
    elif task.get_loop() is not loop:
        return None
    try:
        return await asyncio.wait_for(asyncio.shield(task), wait)
    except asyncio.TimeoutError:
        return None
    except asyncio.CancelledError:
        if task.cancelled():  # new_server()
            return None
        raise


def _fresh(entry: dict, ttl: float, now: float) -> bool:
    return entry["result"] is not None and now - entry["at"] < ttl


async def _models_loaded(client: httpx.AsyncClient):
    """(listed, verdict): how many models /api/ps lists, loaded or not (see
    above). verdict is None when it answered, else a result."""
    try:
        resp = await client.get(f"{WHISPER_URL}/api/ps", timeout=PS_TIMEOUT_SECONDS)
    except httpx.TimeoutException:
        return 0, PS_TIMED_OUT
    except httpx.HTTPError as e:
        logger.error("whisper /api/ps unreachable: %s", str(e) or type(e).__name__, exc_info=True)
        return 0, (False, "whisper unreachable")
    if resp.status_code in (404, 405):
        return 0, (None, "whisper has no /api/ps; cannot check without loading a model")
    if resp.status_code != 200:
        logger.error("whisper /api/ps failed: HTTP %s: %s", resp.status_code, resp.text[:120])
        return 0, (False, f"whisper /api/ps failed: HTTP {resp.status_code}")
    try:
        body = resp.json()
    except (ValueError, RecursionError):
        body = None
    # As /voice/models reads it: no "models" key is none loaded, any other
    # shape is not an answer (a text would be counted by its length).
    models = body.get("models", []) if isinstance(body, dict) else None
    if not isinstance(models, list):
        _invalid("Whisper", resp)  # for its log line
        return 0, PS_INVALID
    listed = len(models)
    if not listed:  # unloaded: what a success showed is over, the next load is new
        _probe["worked_at"] = None
        if _transcription["result"] and _transcription["result"][0]:
            _transcription["result"] = None
    return listed, None


async def _transcribe_probe(client: httpx.AsyncClient) -> Tuple[Optional[bool], str]:
    # Silence must be a 200: in faster-whisper-server v0.5.0 (src/.../routers/stt.py)
    # empty audio yields no segments and a 200 {"text": ""}, with vad_filter off by
    # default, so any non-200 here is a real fault.
    files = {"file": ("probe.wav", _silent_wav(), "audio/wav")}
    try:
        resp = await client.post(f"{WHISPER_URL}/v1/audio/transcriptions", files=files,
                                 data={"model": WHISPER_MODEL_ALIAS},
                                 # no read timeout: see transcription_probe
                                 timeout=httpx.Timeout(None, connect=PS_TIMEOUT_SECONDS))
    except httpx.TimeoutException:
        return None, "transcription probe timed out"
    except httpx.HTTPError as e:
        logger.error("transcription probe failed: %s", str(e) or type(e).__name__, exc_info=True)
        return False, PROBE_DROPPED
    if resp.status_code == 200:
        return True, ""
    logger.error("transcription probe failed: HTTP %s: %s", resp.status_code, resp.text[:120])
    return False, f"transcription probe failed: HTTP {resp.status_code}"


def known_fault() -> Optional[str]:
    """Why whisper is known to be broken (model_fault), else None. The one
    source for both /voice/status and the services list's degraded detail."""
    if not model_fault():
        return None
    return fault("load") or fault("memory") or _transcription["result"][1]


def _known_failure() -> Optional[Tuple[bool, str]]:
    """What to report when a look at whisper says nothing while a failure is
    known (model_fault), else None."""
    broken = known_fault()
    return None if broken is None else (False, broken)


async def _check() -> Tuple[Optional[bool], str]:
    async with httpx.AsyncClient() as client:
        listed, verdict = await _models_loaded(client)
    if verdict is not None:
        if verdict[0] is None:
            return _known_failure() or verdict
        return verdict
    broken = fault("load") or fault("memory")
    if broken and not listed:  # seen after any outcome still cached
        return False, broken
    if _fresh(_transcription, _transcription["ttl"], _now()):
        result = _transcription["result"]
    elif not listed:
        return True, "idle: model not loaded (loads on demand)"
    else:
        result = await transcription_probe(PROBE_TIMEOUT_SECONDS)
    if result is None or result[0] is None:
        # no new answer: a failure already known stands
        return _known_failure() or (
            None, result[1] if result else "whisper transcription probe still under way")
    if not result[0] and fault("load"):
        return False, fault("load")
    return result


async def _run_check() -> Tuple[Optional[bool], str]:
    try:
        result = await _check()
    except Exception:  # never let a probe bug escape the shared task
        logger.exception("whisper probe error")
        result = (None, "whisper probe error")
    # undecided results are cached too: a timeout must not trigger a new check
    # on every poll.
    _probe_cache.update(at=_now(), result=result)
    return result


async def probe_whisper() -> Tuple[Optional[bool], str]:
    """(ok, detail). ok is None when undecided (timeout, probe pending). Never
    waits longer than BLOCK_BUDGET_SECONDS; while the check is still under way
    the answer is a known failure, else the last known result. At most one check
    runs at a time."""
    now = _now()
    if _fresh(_probe_cache, CHECK_TTL_SECONDS, now):
        return _probe_cache["result"]
    loop = asyncio.get_running_loop()
    task = _inflight["task"]
    # a task bound to another (closed) event loop can never finish: replace it
    if task is None or task.done() or _inflight["loop"] is not loop:
        task = _inflight["task"] = asyncio.create_task(_run_check())
        _inflight["loop"] = loop
    try:
        return await asyncio.wait_for(asyncio.shield(task), BLOCK_BUDGET_SECONDS)
    except asyncio.TimeoutError:
        return _known_failure() or _probe_cache["result"] or PENDING
