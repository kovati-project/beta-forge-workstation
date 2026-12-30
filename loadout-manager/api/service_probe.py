"""Functional health probes for vLLM and Piper (#467, follow-up to #246).

A running container is not proof the service works. vLLM's healthcheck asks
/health, which answers while the server serves no model or the wrong one, and
Piper's adapter (piper-openai) stays up while the Wyoming server behind it
produces no audio. This watch asks each service to do a cheap piece of its job
and keeps the verdict, which the services list (status "degraded" with a
status_detail) and loadout_service_degraded on /metrics (LoadoutServiceDegraded)
read. Detection only: nothing is ever restarted.

Every WATCH_INTERVAL_SECONDS, and never during a loadout switch, a secret
rotation or other maintenance that recreates containers (the last verdicts are
kept then, except during a switch, which clears them):

* vLLM: each vLLM service of the active loadout whose container is running and
  past its healthcheck's start period gets GET /v1/models (no GPU work). It is
  degraded when the request fails, the list is empty, or a name the compose
  file gives it with --served-model-name is missing. A container whose Docker
  health is still "starting" is loading its model and is not probed.
  LOADOUT_VLLM_COMPLETION_PROBE=true (docker/.env, off by default) adds a
  1-token completion on the chat servers, at most once per PROBE_TTL_SECONDS
  after a success and PROBE_RETRY_SECONDS after a failure; it costs GPU time,
  so it is not the default.
* Piper: while the piper container runs (it is CPU-only and always on, so it
  belongs to no loadout), a short phrase is synthesised through PIPER_URL and
  the answer must be a WAV with at least one frame. Once per PROBE_TTL_SECONDS
  after a success, PROBE_RETRY_SECONDS after a failure.

A service counts as degraded after FAILS_TO_DEGRADE failed probes in a row, so
one dropped request does not flip the Dashboard; one success clears it. The
probes run in this background task only: the services list reads the cache and
never waits on a probe.
"""

import asyncio
import contextlib
import io
import logging
import re
import time
import wave
from typing import Dict, List, Optional, Tuple

import httpx
import yaml

from . import access as api_access
from . import secrets as secrets_api
from . import services as services_api
from . import voice
from .log_limit import warn_occasionally

try:
    from config import VLLM_URLS
except ImportError:
    from ..config import VLLM_URLS

logger = logging.getLogger(__name__)

WATCH_INTERVAL_SECONDS = 30.0
MODELS_TIMEOUT_SECONDS = 5.0
COMPLETION_TIMEOUT_SECONDS = 30.0
SPEECH_TIMEOUT_SECONDS = 15.0
PROBE_TTL_SECONDS = voice.PROBE_TTL_SECONDS        # after a success
PROBE_RETRY_SECONDS = voice.PROBE_RETRY_SECONDS    # after a failure
FAILS_TO_DEGRADE = 2
COMPLETION_SETTING = "LOADOUT_VLLM_COMPLETION_PROBE"
PROBE_PHRASE = "ok"

PIPER_SERVICE = "piper"            # container name, = the metric's service label
PIPER_UI_NAME = "piper-tts"        # its key in config.SERVICE_MAP
# vLLM services that serve embeddings: a completion probe would fail there.
EMBED_SERVICES = {"vllm-embed"}

_SERVED_RE = re.compile(r"--served-model-name[ =]+((?:(?!--)\S+\s*)+)")

# container name -> {"fails": failed probes in a row, "degraded": 0/1/None,
#   "detail": str|None, "at": last probe (monotonic), "completion_due": when the
#   optional completion probe runs next, "completion_failed": its last outcome}
_state: Dict[str, Dict] = {}


def _now() -> float:
    return time.monotonic()  # a seam for tests


def _entry(name: str) -> Dict:
    return _state.setdefault(name, {"fails": 0, "degraded": None, "detail": None, "at": None,
                                    "completion_due": None, "completion_failed": False})


def _record(name: str, ok: bool, detail: Optional[str] = None) -> None:
    e = _entry(name)
    e["at"] = _now()
    if ok:
        if e["degraded"] == 1:
            logger.info("%s works again", name)
        e.update(fails=0, degraded=0, detail=None)
        return
    e["fails"] += 1
    if e["fails"] >= FAILS_TO_DEGRADE:
        if e["degraded"] != 1 or e["detail"] != detail:
            logger.warning("%s is degraded: %s", name, detail)
        e.update(degraded=1, detail=detail)


def _forget(keep=()) -> None:
    for name in list(_state):
        if name not in keep:
            del _state[name]


def _completion_probe_on() -> bool:
    return api_access._setting(COMPLETION_SETTING, "false").lower() in ("1", "true", "yes", "on")


def served_names(command) -> List[str]:
    """The names after --served-model-name in a compose `command` (string or
    list). Names with a ${VAR} are left out: compose resolves them at start."""
    if isinstance(command, list):
        command = " ".join(str(c) for c in command)
    m = _SERVED_RE.search(command) if isinstance(command, str) else None
    if not m:
        return []
    return [n for n in m.group(1).split() if "${" not in n and "$" not in n]


_expected_cache: Dict = {"key": None, "names": {}}


def _expected_names(profile: Dict) -> Dict[str, List[str]]:
    """vLLM service -> the served names its compose file gives it. Blocking
    (reads the compose files); cached while the files do not change."""
    files = [secrets_api.COMPOSE_DIR / cf.split("/")[-1] for cf in profile.get("compose_files") or []]
    try:
        key = tuple((str(f), f.stat().st_mtime) for f in files)
    except OSError:
        key = None
    if key is not None and key == _expected_cache["key"]:
        return _expected_cache["names"]
    names: Dict[str, List[str]] = {}
    for f in files:
        try:
            doc = yaml.safe_load(f.read_text()) or {}
        except Exception as e:     # the type only: a YAML error quotes the file
            warn_occasionally(logger, "service probe: cannot read %s (%s); the model names its "
                              "servers should serve are not checked", f.name, type(e).__name__)
            continue
        for svc, spec in (doc.get("services") or {}).items():
            if svc in VLLM_URLS:
                names[svc] = served_names(spec.get("command") if isinstance(spec, dict) else None)
    _expected_cache.update(key=key, names=names)
    return names


def _blocked(lm) -> Optional[str]:
    """Why no probe may run now, or None."""
    if lm is None:
        return "no loadout state"
    if lm.state.get("switching"):
        return "switching"
    if lm.state.get("rotating") or list(getattr(lm, "_maintenance", []) or []):
        return "maintenance"
    return None


def _container_state(name: str) -> Tuple[Optional[str], Optional[str]]:
    """(status, health) of the container. Blocking (docker SDK)."""
    c = services_api._sdk_find(name)
    if c is None:
        return None, None
    health = (((c.attrs or {}).get("State") or {}).get("Health") or {}).get("Status")
    return c.status, health


def _short(e: Exception) -> str:
    return type(e).__name__


async def _probe_vllm(client: httpx.AsyncClient, name: str, expected: List[str],
                      completion: bool) -> None:
    url = VLLM_URLS[name]
    try:
        r = await client.get(f"{url}/v1/models", timeout=MODELS_TIMEOUT_SECONDS)
    except httpx.HTTPError as e:
        _record(name, False, f"vLLM /v1/models did not answer ({_short(e)})")
        return
    if r.status_code != 200:
        _record(name, False, f"vLLM /v1/models failed: HTTP {r.status_code}")
        return
    try:
        listed = [m.get("id") for m in (r.json().get("data") or []) if isinstance(m, dict)]
    except (ValueError, AttributeError):
        _record(name, False, "vLLM /v1/models returned invalid JSON")
        return
    listed = [m for m in listed if m]
    if not listed:
        _record(name, False, "vLLM serves no model")
        return
    missing = [n for n in expected if n not in listed]
    if missing:
        _record(name, False, f"vLLM serves {', '.join(listed)}, not the expected "
                             f"{', '.join(missing)}")
        return
    if completion and name not in EMBED_SERVICES:
        e = _entry(name)
        if e["completion_due"] is not None and _now() < e["completion_due"]:
            # not due: the last completion's outcome stands (a failed one is
            # not cleared by /v1/models answering, nor counted twice)
            if not e["completion_failed"]:
                _record(name, True)
            return
        body = {"model": listed[0], "prompt": PROBE_PHRASE, "max_tokens": 1}
        try:
            c = await client.post(f"{url}/v1/completions", json=body,
                                  timeout=COMPLETION_TIMEOUT_SECONDS)
            failed = None if c.status_code == 200 else f"HTTP {c.status_code}"
        except httpx.HTTPError as ex:
            failed = _short(ex)
        e["completion_failed"] = failed is not None
        e["completion_due"] = _now() + (PROBE_RETRY_SECONDS if failed else PROBE_TTL_SECONDS)
        if failed:
            _record(name, False, f"vLLM completion probe failed ({failed})")
            return
    _record(name, True)


def valid_wav(data: bytes) -> Optional[str]:
    """None when `data` is a WAV with at least one frame, else what is wrong."""
    if not data:
        return "no audio"
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getnframes() <= 0:
                return "empty audio"
    except (wave.Error, EOFError):
        return "audio is not a valid WAV"
    return None


async def _probe_piper(client: httpx.AsyncClient) -> None:
    payload = {"model": "piper", "input": PROBE_PHRASE, "voice": voice.DEFAULT_VOICE,
               "response_format": "wav"}
    try:
        r = await client.post(f"{voice.PIPER_URL}/v1/audio/speech", json=payload,
                              timeout=SPEECH_TIMEOUT_SECONDS)
    except httpx.HTTPError as e:
        _record(PIPER_SERVICE, False, f"Piper speech probe did not answer ({_short(e)})")
        return
    if r.status_code != 200:
        _record(PIPER_SERVICE, False, f"Piper speech probe failed: HTTP {r.status_code}")
        return
    wrong = valid_wav(r.content)
    _record(PIPER_SERVICE, wrong is None, wrong and f"Piper speech probe: {wrong}")


def _piper_due() -> bool:
    e = _state.get(PIPER_SERVICE)
    if e is None or e["at"] is None:
        return True
    wait = PROBE_TTL_SECONDS if e["fails"] == 0 else PROBE_RETRY_SECONDS
    return _now() - e["at"] >= wait


async def check_once() -> None:
    """One pass of the watch."""
    lm = services_api._loadout_main()
    blocked = _blocked(lm)
    if blocked == "switching" or blocked == "no loadout state":
        _forget()
        return
    if blocked:
        return  # maintenance: keep the last verdicts, probe nothing
    vllm: List[str] = []
    expected: Dict[str, List[str]] = {}
    active = lm.state.get("active_profile")
    if active:
        try:
            profile = (lm.load_profiles().get(active) or {})
        except Exception as e:
            logger.warning("service probe: cannot read profiles: %s", e)
            profile = {}
        vllm = [s for s in (profile.get("services") or []) if s in VLLM_URLS]
        if vllm:
            expected = await asyncio.to_thread(_expected_names, profile)
    states = await asyncio.gather(*(asyncio.to_thread(_container_state, n)
                                    for n in [*vllm, PIPER_SERVICE]))
    status = dict(zip([*vllm, PIPER_SERVICE], states))
    # running and past their start: the ones probed now (a "starting" vLLM is
    # loading its model; an "unhealthy" one is probed and will fail)
    probed = [n for n in vllm if status[n][0] == "running" and status[n][1] != "starting"]
    keep = set(probed)
    piper_up = status[PIPER_SERVICE][0] == "running"
    if piper_up:
        keep.add(PIPER_SERVICE)
    _forget(keep)
    completion = _completion_probe_on()
    async with httpx.AsyncClient() as client:
        jobs = [_probe_vllm(client, n, expected.get(n) or [], completion) for n in probed]
        if piper_up and _piper_due():
            jobs.append(_probe_piper(client))
        await asyncio.gather(*jobs)


def degraded() -> Dict[str, int]:
    """{container name: 0 or 1} for /metrics; services without a verdict yet
    have no series."""
    return {n: e["degraded"] for n, e in _state.items() if e["degraded"] is not None}


def verdict(ui_name: str) -> Optional[str]:
    """The status_detail of a degraded service (by its config.SERVICE_MAP key),
    else None. Reads the cache only, never probes."""
    name = PIPER_SERVICE if ui_name == PIPER_UI_NAME else ui_name
    e = _state.get(name)
    if e and e["degraded"] == 1:
        return e["detail"] or "functional probe failed"
    return None


def probed(ui_name: str) -> bool:
    return ui_name == PIPER_UI_NAME or ui_name in VLLM_URLS


async def _run() -> None:
    while True:
        await asyncio.sleep(WATCH_INTERVAL_SECONDS)
        try:
            await check_once()
        except Exception as e:  # one bad pass must not end the watch
            if services_api.docker_unreachable(e):
                warn_occasionally(logger, "service probe: Docker unavailable (%s), nothing probed",
                                  type(e).__name__)
            else:
                logger.exception("service probe failed")


_task: Optional[asyncio.Task] = None


def start() -> None:
    global _task
    _task = asyncio.create_task(_run())


async def stop() -> None:
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _task
