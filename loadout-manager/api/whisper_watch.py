"""Watch the active loadout's whisper for a failed model load (#403).

Open WebUI talks to whisper directly, so a failed load never reaches
/voice/transcribe, /health stays green and /api/ps lists no model, exactly as
when whisper is merely idle. Every WATCH_INTERVAL_SECONDS, and only while the
active loadout includes whisper and no switch is running:

* once per container start, a transcription of silence (voice.load_probe),
  after the loadout's other services report healthy (_others_ready). It loads
  the model, which whisper unloads again after its own TTL. A failed
  or unfinished one is repeated after voice.PROBE_TTL_SECONDS; a success is not.
* while /api/ps lists no model, the GPU memory of whisper's processes. A failed
  load leaves about 1.4 GiB behind that the idle unload never frees. It is read
  with nvidia-smi INSIDE the whisper container: the driver only lists processes
  of the caller's PID namespace, so NVML in this container sees none of them.

The verdict goes to the services list (api/voice.py) and to
loadout_service_degraded on /metrics. On /metrics an idle whisper counts as
healthy only once this container start's load check has finished (or a model was
seen loaded). Until then there is no series, unless it was degraded: that stands,
also across a restart. A whisper that does not answer /api/ps is degraded for as
long as it does not answer, and no longer.
Memory that stays held with no model loaded is freed by restarting the
container: nothing is loaded, so nothing working is interrupted. A restart is
rate limited and never runs during a loadout switch, a secret rotation or
another operation that recreates containers. A failed probe alone restarts
nothing: a restart does not fix a wrong model name or a card that is full.

Settings (docker/.env, read on every pass):
  LOADOUT_WHISPER_AUTORESTART   false: detect and alert only
  LOADOUT_WHISPER_LEAK_GB       memory held with no model that counts as left
                                behind (default 1.0; 0 turns the check off)
"""

import asyncio
import contextlib
import logging
import time
from datetime import datetime
from typing import Dict, Optional

import httpx

from . import access as api_access
from . import secrets as secrets_api
from . import services as services_api
from . import voice
from .activity import log_event

logger = logging.getLogger(__name__)

WATCH_INTERVAL_SECONDS = 30.0
# A container younger than this may not be listening yet.
STARTUP_GRACE_SECONDS = 60
# The load probe waits for a whole model load (and a first-time download).
LOAD_PROBE_TIMEOUT_SECONDS = 180.0
# A load in progress also holds memory while /api/ps lists nothing, so the
# memory must stay held this long before it counts.
LEAK_CONFIRM_SECONDS = 120.0
DEFAULT_LEAK_GB = 1.0
# At most one restart per hour and three per day: a restart that did not help
# (the next load fails the same way) must not turn into a loop.
RESTART_MIN_INTERVAL_SECONDS = 3600.0
RESTARTS_PER_DAY = 3
_DAY = 86400.0
# A `docker exec` can fail once for reasons of its own.
MEMORY_READ_ATTEMPTS = 3

_MEMORY_QUERY = ["nvidia-smi", "--query-compute-apps=used_memory", "--format=csv,noheader,nounits"]

# started: State.StartedAt of the container the rest is about. load_tried: when
# the load probe last ran for it; undecided: it did not finish. leak_since: since
# when memory has been held with no model. degraded: the last verdict on the
# model, None while unknown; unreachable: /api/ps is not answering, which reads
# as degraded on /metrics but is not kept. held_back: why a restart was last
# withheld, so that is logged once. memory_checked / memory_unread: nvidia-smi
# was asked about a loaded model / how often it could not answer.
_seen: Dict = {"started": None, "load_tried": None, "undecided": False,
               "leak_since": None, "degraded": None, "unreachable": False,
               "held_back": None, "memory_checked": False, "memory_unread": 0}
_restarts: list = []   # monotonic times of automatic restarts


def _now() -> float:
    return time.monotonic()  # a seam for tests


def _forget(started: Optional[str] = None, degraded: Optional[int] = None) -> None:
    _seen.update(started=started, load_tried=None, undecided=False, leak_since=None,
                 degraded=degraded, unreachable=False, held_back=None,
                 memory_checked=False, memory_unread=0)
    voice.clear_faults()


def _expected() -> bool:
    """True while the active loadout includes whisper and no switch is running.
    False when that cannot be told: nothing is probed or restarted then."""
    lm = services_api._loadout_main()
    if lm is None or lm.state["switching"] or not lm.state["active_profile"]:
        return False
    try:
        profile = lm.load_profiles().get(lm.state["active_profile"])
    except Exception as e:
        logger.warning("whisper watch: cannot read profiles: %s", e)
        return False
    return voice.WHISPER_SERVICE in ((profile or {}).get("services") or [])


def degraded() -> Dict[str, int]:
    """{container name: 0 or 1} for /metrics; empty while unknown or not expected."""
    value = 1 if _seen["unreachable"] else _seen["degraded"]
    if value is None or not _expected():
        return {}
    return {voice.WHISPER_SERVICE: value}


def _started(container) -> Optional[str]:
    return ((container.attrs or {}).get("State") or {}).get("StartedAt")


def _uptime(started: str) -> float:
    try:
        at = datetime.fromisoformat(started.replace("Z", "+00:00"))
        return (datetime.now(at.tzinfo) - at).total_seconds()
    except (ValueError, TypeError, AttributeError):
        return STARTUP_GRACE_SECONDS  # unreadable: do not wait forever


async def _models():
    """(loaded, verdict) from /api/ps; verdict is None when it answered."""
    async with httpx.AsyncClient() as client:
        return await voice._models_loaded(client)


def _leak_threshold() -> float:
    try:
        return float(api_access._setting("LOADOUT_WHISPER_LEAK_GB", str(DEFAULT_LEAK_GB)))
    except ValueError:
        return DEFAULT_LEAK_GB


def _autorestart() -> bool:
    return api_access._setting("LOADOUT_WHISPER_AUTORESTART", "true").lower() not in (
        "0", "false", "no", "off")


async def _held_gb() -> Optional[float]:
    """GiB of GPU memory whisper's processes hold; None when it cannot be told."""
    rc, out = await secrets_api._run(["docker", "exec", voice.WHISPER_SERVICE, *_MEMORY_QUERY])
    if rc != 0:
        logger.debug("whisper watch: cannot read GPU memory (exit %s): %s", rc, out[-200:])
        return None
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    values = [int(line) for line in lines if line.isdigit()]
    if lines and not values:  # "[N/A]" or an error text with exit 0: unknown, not 0
        return None
    return sum(values) / 1024


async def _check_memory() -> None:
    """Call only while no model is loaded."""
    threshold = _leak_threshold()
    held = await _held_gb() if threshold > 0 else None
    if held is None or held < threshold:
        _seen["leak_since"] = None
        voice.set_fault("memory", None)
        return
    if _seen["leak_since"] is None:
        _seen["leak_since"] = _now()
    elif _now() - _seen["leak_since"] >= LEAK_CONFIRM_SECONDS:
        voice.set_fault("memory", f"{held:.1f} GiB of GPU memory held with no model loaded "
                                  f"(left by a failed load)")


async def _check_memory_visible() -> None:
    """With a model loaded nvidia-smi must list whisper. When it does not, the
    leak check reads 0 GiB whatever is held (#445): say so, once per start."""
    if _seen["memory_checked"] or _leak_threshold() <= 0:
        return
    held = await _held_gb()
    if held is None:    # unreadable: ask again on a later pass before saying so
        _seen["memory_unread"] += 1
        if _seen["memory_unread"] < MEMORY_READ_ATTEMPTS:
            return
    _seen["memory_checked"] = True
    if not held:        # an empty list (0), or never readable
        logger.warning("whisper watch: nvidia-smi in the whisper container shows no GPU memory "
                       "while a model is loaded, so memory left by a failed load would go "
                       "unnoticed")


def _others_ready() -> bool:
    """False while another service of the active loadout is still starting.
    vLLM aborts its start when GPU memory on its card is released while it
    measures what is free, and the model the load probe loads is released a few
    minutes later, in the middle of a vLLM load. Blocking (docker SDK)."""
    lm = services_api._loadout_main()
    profile = lm.load_profiles().get(lm.state["active_profile"]) or {}
    for name in profile.get("services") or []:
        if name == voice.WHISPER_SERVICE:
            continue
        other = services_api._sdk_find(name)
        if other is None:
            continue
        health = (((other.attrs or {}).get("State") or {}).get("Health") or {}).get("Status")
        if other.status == "restarting" or (other.status == "running" and health not in (None, "healthy")):
            return False
    return True


def _load_check_due() -> bool:
    tried = _seen["load_tried"]
    if tried is None:
        return True
    # repeated only after a failure or an unfinished probe, never back to back:
    # a second request during a slow load could load the model twice
    return ((voice.fault("load") is not None or _seen["undecided"])
            and _now() - tried >= voice.PROBE_TTL_SECONDS)


async def _check_load() -> None:
    _seen["load_tried"] = _now()
    _seen["undecided"] = await voice.load_probe(LOAD_PROBE_TIMEOUT_SECONDS) is None


def _held_back(reason: str) -> None:
    """Say why a degraded whisper is left running: once, not every pass."""
    if _seen["held_back"] != reason:
        _seen["held_back"] = reason
        logger.warning("whisper is degraded but not restarted: %s", reason)


def _busy(lm, own: Optional[str] = None) -> Optional[str]:
    """The operation in progress that forbids a restart, or None. `own` is the
    watch's claim. A switch or stop is refused by _claim_maintenance() itself."""
    if lm.state["rotating"]:
        return "a secret rotation is running"
    return next((f"{label} is running" for label in lm._maintenance if label != own), None)


async def _restart_to_free_memory() -> None:
    now = _now()
    _restarts[:] = [t for t in _restarts if now - t < _DAY]
    if len(_restarts) >= RESTARTS_PER_DAY:
        _held_back(f"it was already restarted {RESTARTS_PER_DAY} times in the last 24 hours")
        return
    if _restarts and now - _restarts[-1] < RESTART_MIN_INTERVAL_SECONDS:
        _held_back(f"it was restarted less than {RESTART_MIN_INTERVAL_SECONDS / 60:.0f} minutes ago")
        return
    lm = services_api._loadout_main()
    label = "a whisper restart"
    if not _expected():
        return
    # no await between these checks and the claim
    busy = _busy(lm)
    if busy:
        _held_back(busy)
        return
    # claim_maintenance refuses during a switch or stop, and they refuse while
    # it is held
    if not lm._claim_maintenance(label):
        return
    try:
        loaded, verdict = await _models()
        if loaded or verdict is not None:
            return  # a load finished or whisper stopped answering: leave it
        # The last look, with nothing awaited between it and the restart. A pass
        # can outlast a whole switch (the load probe), the operator may have
        # stopped or recreated whisper, and our claim does not keep a rotation or
        # other maintenance from starting.
        container = await asyncio.to_thread(services_api._sdk_find, voice.WHISPER_SERVICE)
        busy = _busy(lm, label)
        if busy:
            _held_back(busy)
            return
        if getattr(container, "status", None) != "running" or _started(container) != _seen["started"]:
            return
        _restarts.append(now)
        logger.warning("Restarting whisper to free GPU memory left by a failed model load")
        log_event("service", "whisper restarted to free GPU memory left by a failed model load")
        await asyncio.to_thread(container.restart, timeout=10)
    except Exception:
        logger.exception("whisper watch: restart failed")
    finally:
        lm._release_maintenance(label)


async def check_once() -> None:
    """One pass of the watch."""
    if not _expected():
        _forget()
        return
    container = await asyncio.to_thread(services_api._sdk_find, voice.WHISPER_SERVICE)
    status = getattr(container, "status", None)
    if status == "restarting":  # crash loop
        _seen.update(degraded=1, unreachable=False)
        return
    if status != "running":  # stopped or absent: the services list says so
        _forget()
        return
    started = _started(container)
    if started != _seen["started"]:
        # "degraded" stands until the new start has a verdict of its own, so the
        # alert does not resolve just because whisper restarted. "Healthy" does
        # not: the new container may have another model (#445).
        _forget(started, 1 if _seen["degraded"] == 1 else None)
    if _uptime(started) < STARTUP_GRACE_SECONDS:
        return
    loaded, verdict = await _models()
    if verdict is None:
        if loaded:  # a load worked: nothing to verify, nothing left behind
            _seen["leak_since"] = None
            _seen["undecided"] = False
            voice.set_fault("memory", None)
            if _seen["load_tried"] is None:
                _seen["load_tried"] = _now()
            await _check_memory_visible()
        elif _load_check_due() and await asyncio.to_thread(_others_ready):
            await _check_load()  # memory is looked at from the next pass
        else:
            await _check_memory()
        # the verdict the services list shows
        verdict = await voice.probe_whisper()
    ok = verdict[0]  # an undecided one keeps the last value
    if ok is not None:
        fault = not ok and voice.model_fault()
        # not ok without a fault: /api/ps did not answer (now, or cached)
        _seen["unreachable"] = not ok and not fault
        if fault:
            _seen["degraded"] = 1
        # "Idle" proves nothing until this start's load check has finished (#445)
        elif ok and _seen["load_tried"] is not None and not _seen["undecided"]:
            _seen["degraded"] = 0
    if voice.fault("memory") is None:
        _seen["held_back"] = None   # a later leak is logged anew
    elif _autorestart():
        await _restart_to_free_memory()


async def _run() -> None:
    while True:
        await asyncio.sleep(WATCH_INTERVAL_SECONDS)
        try:
            await check_once()
        except Exception:  # one bad pass must not end the watch
            logger.exception("whisper watch failed")


_task: Optional[asyncio.Task] = None


def start() -> None:
    global _task
    _task = asyncio.create_task(_run())


async def stop() -> None:
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _task
