"""
Voice API — Whisper STT & Piper TTS integration
Endpoints for speech-to-text and text-to-speech

Backends:
  WHISPER_URL  faster-whisper-server, OpenAI-compatible HTTP (host port 9099).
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

from fastapi import APIRouter, HTTPException, File, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
import httpx
import os

logger = logging.getLogger(__name__)

router = APIRouter(tags=["voice"])

WHISPER_URL = os.getenv("WHISPER_URL", "http://localhost:9099").rstrip("/")
PIPER_URL = os.getenv("PIPER_URL", "http://localhost:5000").rstrip("/")

# "whisper-1" makes faster-whisper-server use its configured WHISPER__MODEL,
# so the model is chosen in one place (WHISPER_MODEL in docker/.env).
WHISPER_MODEL_ALIAS = "whisper-1"
DEFAULT_VOICE = os.getenv("PIPER_VOICE", "en_US-lessac-high")


class SynthesizeRequest(BaseModel):
    text: str
    voice: Optional[str] = None


WHISPER_SERVICE = "whisper"  # compose service name in profiles.yaml


def whisper_unavailable_reason() -> Optional[str]:
    """Why speech-to-text cannot work for a reason that is not a fault, or None
    when the active loadout includes whisper (whether or not it is up yet).
    Fails open (None) when the loadout state cannot be read, so a manager
    problem shows up as the usual "unreachable" error, not a false 'unavailable'."""
    try:
        import main
        active = main.state["active_profile"]
        profiles = main.load_profiles()
    except Exception:
        return None
    if main.state.get("switching"):
        return None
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


def _unreachable(name: str, e: Exception) -> HTTPException:
    logger.error("%s unreachable: %s", name, str(e) or type(e).__name__, exc_info=e)
    return HTTPException(status_code=502, detail=f"{name} unreachable")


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

    async with httpx.AsyncClient(timeout=3.0) as client:
        # /health is local to the server; /v1/models queries the Hugging Face
        # Hub in faster-whisper-server and can exceed the 3s timeout.
        # piper-openai's /health is 200 only when the Wyoming port answers.
        for name, url in (("whisper", WHISPER_URL), ("piper", PIPER_URL)):
            if name == "whisper" and unavailable:
                continue
            try:
                resp = await client.get(f"{url}/health")
                results[name] = "ready" if resp.status_code == 200 else f"error: HTTP {resp.status_code}"
            except Exception as e:
                logger.error("%s health check failed: %s", name, str(e) or type(e).__name__, exc_info=True)
                results[name] = "error: unreachable"

    if results["whisper"] not in ("ready", "unavailable") or results["piper"] != "ready":
        raise HTTPException(status_code=503, detail={"message": "Voice services not ready", **results})

    return results


# Largest audio upload /voice/transcribe accepts (#289): the upload is held in
# memory to forward it to Whisper. 25 MB is OpenAI's own limit for this API.
MAX_UPLOAD_BYTES = int(float(os.getenv("VOICE_MAX_UPLOAD_MB", "25")) * 1024 * 1024)
_READ_CHUNK = 1024 * 1024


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
            raise HTTPException(status_code=413, detail=(
                f"Audio file too large (limit {limit // (1024 * 1024)} MB)"))


@router.post("/voice/transcribe")
async def transcribe_audio(file: UploadFile = File(...)):
    """Transcribe audio file using Whisper."""
    _require_whisper_loadout()
    audio_data = await _read_capped(file, MAX_UPLOAD_BYTES)
    files = {"file": (file.filename or "audio.wav", audio_data,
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
    record_transcription(True)
    return resp.json()


@router.post("/voice/synthesize")
async def synthesize_speech(req: SynthesizeRequest):
    """Synthesize speech (WAV) using Piper via the OpenAI-compatible adapter.

    Body: {"text": str, "voice"?: str} (what ui/src/utils/voiceAPI.js sends).
    """
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="text must not be empty")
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

    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=_upstream_detail("Piper", resp))
    return Response(
        content=resp.content,
        media_type=resp.headers.get("content-type", "audio/wav"),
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

    body = resp.json()
    default = body.get("default") or DEFAULT_VOICE
    voices = [v for v in body.get("voices", []) if v.get("name")]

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
    return {"default": WHISPER_MODEL_ALIAS, "loaded": resp.json().get("models", [])}


# -- functional probe ---------------------------------------------------------
# The container's /health does not load a model, so a whisper that cannot reach
# CUDA still reports healthy (#246). faster-whisper-server loads the model on
# demand and unloads it after WHISPER__TTL (300 s), so "/api/ps lists no model"
# is both the normal idle state and what a failed load looks like (#403). Two
# signals tell them apart:
#
#   1. GET /api/ps every CHECK_TTL_SECONDS. Never loads a model. It fails ->
#      degraded.
#   2. NVML (#403, #131): with no model loaded, whisper's own process should
#      hold little more than its CUDA context. Holding IDLE_VRAM_LIMIT_GB or
#      more for LEAK_CONFIRM_SECONDS (so a model that is still loading is not
#      mistaken for one) is VRAM left behind by a failed load: degraded. Never
#      loads a model. Skipped when NVML cannot attribute memory to whisper's
#      pid (api/gpu.py process_vram_gb returns None).
#   3. A real transcription of 0.5 s of silence:
#      - when /api/ps shows a model already loaded (the probe adds no load);
#      - with no model loaded, only after the whisper container (re)started
#        (a new container id/StartedAt, or one this process first sees younger
#        than PROBE_TTL_SECONDS) and after /api/ps went from a model to none
#        (#403). That probe loads the model, inside the loadout's VRAM budget
#        for whisper (profiles.yaml, config.FIXED_VRAM_GB), so it runs only
#        while the active loadout includes whisper and no switch is running.
#      A success is cached for PROBE_TTL_SECONDS, longer than the model TTL, so
#      the probe alone cannot keep the model resident: the unload that follows
#      a probe's load finds a fresh verdict and probes nothing. A failed or
#      undecided probe is retried every PROBE_RETRY_SECONDS.
#   4. Real /voice/transcribe outcomes count as probes: a success proves health
#      and a CUDA/model-load failure marks degraded, with nothing loaded by us.
#   5. Otherwise, model not loaded and no recent outcome: healthy-idle.
#
# The check runs as one shared background task. Callers wait at most
# BLOCK_BUDGET_SECONDS for it and otherwise get the last known result, so the
# services list never blocks on whisper and polls cannot pile up on it.
# api/whisper_watchdog.py runs it in the background, exports the verdict as
# loadout_service_degraded and restarts whisper on a load fault.
CHECK_TTL_SECONDS = 30.0
PROBE_TTL_SECONDS = 600.0
# A failed or undecided transcription verdict is re-checked after this long. It is
# short because a restart that fixes a CUDA fault is not seen by /voice/transcribe
# when clients (Open WebUI) bypass it, so a failure must not outlive the fix by
# the full PROBE_TTL_SECONDS.
PROBE_RETRY_SECONDS = 120.0
PS_TIMEOUT_SECONDS = 3.0
PROBE_TIMEOUT_SECONDS = 8.0
# An idle probe loads the model first: large-v3 takes tens of seconds from disk.
IDLE_PROBE_TIMEOUT_SECONDS = 120.0
BLOCK_BUDGET_SECONDS = 2.0
PENDING = (None, "whisper probe pending")


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, "").strip() or default)
    except ValueError:
        value = -1.0
    if value <= 0:
        logger.warning("Ignoring invalid %s=%r; using %g", name, os.getenv(name), default)
        return default
    return value


# GiB whisper's process may hold with no model loaded before it counts as a
# leak. Its CUDA context is a few hundred MiB; a failed large-v3 load left
# ~1.4 GiB behind (#131). Override with WHISPER_IDLE_VRAM_LIMIT_GB.
IDLE_VRAM_LIMIT_GB = _env_float("WHISPER_IDLE_VRAM_LIMIT_GB", 1.0)
# Idle memory must be seen for this long first: during a load /api/ps can still
# be empty while the weights are already on the GPU.
LEAK_CONFIRM_SECONDS = 60.0

# Verdict details that mean "the model cannot load, or a load left VRAM
# behind": the ones a restart of whisper can fix (api/whisper_watchdog.py).
LEAK_DETAIL = "VRAM held with no model loaded (failed model load)"
PROBE_FAILED_DETAIL = "transcription probe failed"
FAULT_DETAIL = "transcription failed (GPU or model fault)"

_probe_cache: dict = {"at": 0.0, "result": None}          # last check() result, any outcome
_transcription: dict = {"at": 0.0, "result": None, "ttl": 0.0}  # last transcription outcome
_inflight: dict = {"task": None, "loop": None}
# What the last check saw: the container instance (id, StartedAt), whether a
# model was loaded, whether an idle probe is owed (start or loaded -> none),
# and since when idle VRAM has been over the limit.
_seen: dict = {"instance": None, "loaded": None, "probe_due": False, "leak_since": None}


def is_load_fault(detail: Optional[str]) -> bool:
    """True for a degraded verdict that a whisper restart can fix: a failed
    transcription probe, a recorded CUDA/model fault, or leaked VRAM. Not an
    unreachable whisper or a failing /api/ps (the container's own restart
    policy and the grace period cover those)."""
    return bool(detail) and detail.startswith((LEAK_DETAIL, PROBE_FAILED_DETAIL, FAULT_DETAIL))


def forget_instance() -> None:
    """Drop every verdict about the current whisper instance (after a restart):
    the next check treats the new container as just started."""
    _probe_cache.update(at=0.0, result=None)
    _transcription.update(at=0.0, result=None, ttl=0.0)
    _seen.update(loaded=None, probe_due=False, leak_since=None)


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
    if not ok:
        logger.error("whisper transcription fault: %s", detail)
    _transcription.update(at=_now(), result=(ok, "" if ok else FAULT_DETAIL),
                          ttl=PROBE_TTL_SECONDS if ok else PROBE_RETRY_SECONDS)


def _fresh(entry: dict, ttl: float, now: float) -> bool:
    return entry["result"] is not None and now - entry["at"] < ttl


async def _models_loaded(client: httpx.AsyncClient):
    """(loaded, verdict): verdict is None when /api/ps answered, else a result."""
    try:
        resp = await client.get(f"{WHISPER_URL}/api/ps", timeout=PS_TIMEOUT_SECONDS)
    except httpx.TimeoutException:
        return False, (None, "whisper /api/ps timed out")
    except httpx.HTTPError as e:
        logger.error("whisper /api/ps unreachable: %s", str(e) or type(e).__name__, exc_info=True)
        return False, (False, "whisper unreachable")
    if resp.status_code in (404, 405):
        return False, (None, "whisper has no /api/ps; cannot check without loading a model")
    if resp.status_code != 200:
        logger.error("whisper /api/ps failed: HTTP %s: %s", resp.status_code, resp.text[:120])
        return False, (False, f"whisper /api/ps failed: HTTP {resp.status_code}")
    try:
        return bool(resp.json().get("models")), None
    except ValueError:
        return False, (None, "whisper /api/ps returned invalid JSON")


async def _transcribe_probe(client: httpx.AsyncClient,
                           timeout: float = PROBE_TIMEOUT_SECONDS) -> Tuple[Optional[bool], str]:
    # Silence must be a 200: in faster-whisper-server v0.5.0 (src/.../routers/stt.py)
    # empty audio yields no segments and a 200 {"text": ""}, with vad_filter off by
    # default, so any non-200 here is a real fault.
    files = {"file": ("probe.wav", _silent_wav(), "audio/wav")}
    try:
        resp = await client.post(f"{WHISPER_URL}/v1/audio/transcriptions", files=files,
                                 data={"model": WHISPER_MODEL_ALIAS}, timeout=timeout)
    except httpx.TimeoutException:
        return None, "transcription probe timed out"
    except httpx.HTTPError as e:
        logger.error("transcription probe failed: %s", str(e) or type(e).__name__, exc_info=True)
        return False, PROBE_FAILED_DETAIL
    if resp.status_code == 200:
        return True, ""
    logger.error("transcription probe failed: HTTP %s: %s", resp.status_code, resp.text[:120])
    return False, f"{PROBE_FAILED_DETAIL}: HTTP {resp.status_code}"


def loadout_runs_whisper() -> bool:
    """True only when the active loadout includes whisper and no switch, stop,
    rotation or other container-recreating operation is running. Unlike
    whisper_unavailable_reason() this fails CLOSED: it gates actions that put
    a model on the GPU or restart the container (#250: no GPU use outside a
    loadout)."""
    try:
        import main
        st = main.state
        if st.get("switching") or st.get("rotating") or getattr(main, "_maintenance", None):
            return False
        active = st.get("active_profile")
        if not active:
            return False
        profile = main.load_profiles().get(active) or {}
    except Exception:
        return False
    return WHISPER_SERVICE in (profile.get("services") or [])


def whisper_gpu() -> int:
    """The GPU whisper runs on in the active loadout (profiles.yaml
    gpu_assignment), else config.WHISPER_GPU."""
    try:
        import main
        profile = main.load_profiles().get(main.state["active_profile"]) or {}
        return int(((profile.get("gpu_assignment") or {}).get(WHISPER_SERVICE) or [])[0])
    except Exception:
        import config
        return int(config.WHISPER_GPU)


def container_info() -> Optional[dict]:
    """The running whisper container: {"id", "started_at", "pid", "uptime"}, or
    None when there is none, it is not running, or Docker cannot be asked.
    pid is the HOST pid (State.Pid), which is what NVML reports. Blocking."""
    try:
        try:
            from . import services
        except ImportError:  # pragma: no cover
            import api.services as services
        c = services._sdk_find(services.SERVICE_MAP["whisper-stt"])
        if c is None or c.status != "running":
            return None
        st = (c.attrs or {}).get("State") or {}
        return {"id": c.id, "started_at": st.get("StartedAt"), "pid": st.get("Pid") or None,
                "uptime": services._get_uptime(c)}
    except Exception as e:
        logger.warning("whisper probe: cannot inspect the container: %s", e)
        return None


def _idle_vram_gb(info: Optional[dict]) -> Optional[float]:
    """GiB whisper's process holds on its GPU, None when unknown. Blocking."""
    if not info or not info.get("pid"):
        return None
    try:
        from . import gpu
    except ImportError:  # pragma: no cover
        import api.gpu as gpu
    return gpu.process_vram_gb(whisper_gpu(), int(info["pid"]))


def _note_instance(info: Optional[dict], loaded: bool) -> None:
    """Track the container instance and the loaded -> none transition, and set
    _seen["probe_due"] when an idle probe is owed (see 3. above)."""
    instance = (info["id"], info["started_at"]) if info else None
    if instance is not None and instance != _seen["instance"]:
        known = _seen["instance"] is not None
        if known:
            # a new container (restart): verdicts about the old one do not apply
            _transcription.update(at=0.0, result=None, ttl=0.0)
            _seen.update(leak_since=None)
        # first sight after a manager restart: only a young container is "just started"
        if known or info["uptime"] < PROBE_TTL_SECONDS:
            _seen["probe_due"] = True
        _seen["instance"] = instance
    if _seen["loaded"] is True and not loaded:
        _seen["probe_due"] = True
    _seen["loaded"] = loaded


async def _leak_verdict(info: Optional[dict], loaded: bool) -> Optional[Tuple[bool, str]]:
    """(False, LEAK_DETAIL...) once whisper has held over IDLE_VRAM_LIMIT_GB with
    no model loaded for LEAK_CONFIRM_SECONDS; None otherwise (or unknown)."""
    held = None if loaded else await asyncio.to_thread(_idle_vram_gb, info)
    if held is None or held < IDLE_VRAM_LIMIT_GB:
        _seen["leak_since"] = None
        return None
    now = _now()
    if _seen["leak_since"] is None:
        _seen["leak_since"] = now
    if now - _seen["leak_since"] < LEAK_CONFIRM_SECONDS:
        return None
    logger.error("whisper holds %.2f GiB of VRAM with no model loaded (limit %.2f): failed model load",
                 held, IDLE_VRAM_LIMIT_GB)
    return False, f"{LEAK_DETAIL}: {held:.2f} GiB"


def _store_probe(result: Tuple[Optional[bool], str]) -> None:
    _transcription.update(at=_now(), result=result,
                          ttl=PROBE_TTL_SECONDS if result[0] else PROBE_RETRY_SECONDS)


async def _check() -> Tuple[Optional[bool], str]:
    info = await asyncio.to_thread(container_info)
    async with httpx.AsyncClient() as client:
        loaded, verdict = await _models_loaded(client)
        if verdict is not None:
            return verdict
        _note_instance(info, loaded)
        leak = await _leak_verdict(info, loaded)
        if leak is not None:
            return leak            # a measurement now beats any cached verdict
        if _fresh(_transcription, _transcription["ttl"], _now()):
            if _transcription["result"][0]:
                _seen["probe_due"] = False
            return _transcription["result"]
        if loaded:
            result = await _transcribe_probe(client)
            _store_probe(result)
            return result
        if _seen["probe_due"] and loadout_runs_whisper():
            # loads the model: only inside the loadout's budget for whisper
            result = await _transcribe_probe(client, IDLE_PROBE_TIMEOUT_SECONDS)
            _store_probe(result)
            if result[0]:
                _seen["probe_due"] = False   # a failure or timeout is retried
            return result
        return True, "idle: model not loaded (loads on demand)"


async def _run_check() -> Tuple[Optional[bool], str]:
    try:
        result = await _check()
    except Exception as e:  # never let a probe bug escape the shared task
        logger.exception("whisper probe error")
        result = (None, "whisper probe error")
    # undecided results are cached too: a timeout must not trigger a new check
    # on every poll.
    _probe_cache.update(at=_now(), result=result)
    return result


async def probe_whisper() -> Tuple[Optional[bool], str]:
    """(ok, detail). ok is None when undecided (timeout, probe pending). Never
    waits longer than BLOCK_BUDGET_SECONDS; a stale or pending answer is the
    last known result. At most one check runs at a time."""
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
        return _probe_cache["result"] or PENDING
