"""Watch the active loadout's whisper for a failed model load (#403).

Open WebUI talks to whisper directly, so a failed load never reaches
/voice/transcribe, /health stays green and /api/ps lists no model, exactly as
when whisper is merely idle. Every WATCH_INTERVAL_SECONDS, and only while the
active loadout includes whisper and no switch is running:

* once per container start, a transcription of silence (voice.load_probe),
  after the loadout's other services report healthy (_others_ready). It loads
  the model, which whisper unloads again after its own TTL. A failed
  or unfinished one is repeated after voice.PROBE_TTL_SECONDS; a success is not.
  A connection that drops with no HTTP answer counts as unfinished once; the
  next drop, on this container start or a later one, is a failed load (a crash
  during the load does that, one network error does not). Checks that keep
  running out of time are logged.
* while /api/ps lists no model, the GPU memory of whisper's processes. A failed
  load leaves about 1.4 GiB behind that the idle unload never frees. It is read
  with nvidia-smi INSIDE the whisper container: the driver only lists processes
  of the caller's PID namespace, so NVML in this container sees none of them.

The verdict goes to the services list (api/voice.py) and to
loadout_service_degraded on /metrics. On /metrics an idle whisper counts as
healthy only once this container start's load check has finished (or a model was
seen loaded). Until then there is no series, unless it was degraded: that stands,
also across a restart. A whisper that does not answer /api/ps is degraded for as
long as it does not answer, and no longer:

* requests that fail: from STARTUP_GRACE_SECONDS after the container started,
  or after it last answered, whichever comes first. So a crash loop that never
  answers does not get a new grace time (and a gap in the alert) at each start.
* requests that time out: after HANG_SECONDS of silence, and only if this
  container start was healthy before. A first load is never counted.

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
# /api/ps loads nothing, so a whisper that leaves it unanswered this long hangs.
HANG_SECONDS = 300.0
# Load checks that ran out of time in a row before the log says so.
UNFINISHED_LOG_AFTER = 3
# At most one restart per hour and three per day: a restart that did not help
# (the next load fails the same way) must not turn into a loop.
RESTART_MIN_INTERVAL_SECONDS = 3600.0
RESTARTS_PER_DAY = 3
_DAY = 86400.0
# A `docker exec` can fail once for reasons of its own.
MEMORY_READ_ATTEMPTS = 3

_MEMORY_QUERY = ["nvidia-smi", "--query-compute-apps=used_memory", "--format=csv,noheader,nounits"]

# About one container start; reset when State.StartedAt changes.
# load_tried: when the load probe last ran; undecided: it gave no verdict.
# leak_since: since when memory has been held with no model. held_back: why a
# restart was last withheld, so that is logged once. memory_checked /
# memory_unread: nvidia-smi was asked about a loaded model / how often it could
# not answer.
_PER_START: Dict = {"load_tried": None, "undecided": False, "leak_since": None,
                    "held_back": None, "memory_checked": False, "memory_unread": 0}
# About whisper for as long as it stays up in the loadout: a new container
# start, also each one of a crash loop, keeps these.
# degraded: the last verdict on the model, None while unknown (only a 1 is kept
# for a new start). silent_since: since when /api/ps has not answered;
# unreachable: that silence counts as degraded; hang_logged: it was logged.
# dropped: the last load probe to end without running out of time lost its
# connection; unfinished: load probes in a row that ran out of time.
_CARRIED: Dict = {"degraded": None, "silent_since": None, "unreachable": False,
                  "hang_logged": False, "dropped": False, "unfinished": 0}
# started: State.StartedAt of the container _PER_START is about.
_seen: Dict = {"started": None, **_PER_START, **_CARRIED}
_restarts: list = []   # monotonic times of automatic restarts


def _now() -> float:
    return time.monotonic()  # a seam for tests


def _forget() -> None:
    """Whisper is not expected or not up: nothing seen so far still applies."""
    _seen.update(_PER_START, **_CARRIED, started=None)
    voice.clear_faults()


def _new_start(started: Optional[str]) -> None:
    """"degraded" stands until the new start has a verdict of its own, so the
    alert does not resolve just because whisper restarted. "Healthy" does not:
    the new container may have another model (#445)."""
    _seen.update(_PER_START, started=started)
    if _seen["degraded"] != 1:
        _seen["degraded"] = None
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
    ok, dropped = await voice.load_probe(LOAD_PROBE_TIMEOUT_SECONDS, trust_drop=_seen["dropped"])
    _seen["undecided"] = ok is None
    if ok is not None or dropped:
        _seen["dropped"] = dropped
    if ok is not None:
        _seen["unfinished"] = 0
    elif not dropped:
        _seen["unfinished"] += 1
        if _seen["unfinished"] == UNFINISHED_LOG_AFTER:
            logger.warning("whisper's model load check ran out of time %d times in a row (%.0f s "
                           "each): the model may never load; see docker logs whisper",
                           UNFINISHED_LOG_AFTER, LOAD_PROBE_TIMEOUT_SECONDS)


def _listen(ps, uptime: float) -> None:
    """Take one /api/ps question into silent_since and unreachable. `ps` is None
    when it answered, else voice._models_loaded's verdict."""
    timed_out = ps == voice.PS_TIMED_OUT
    if not timed_out and (ps is None or ps[0] is None):  # it answered
        _seen.update(silent_since=None, unreachable=False, hang_logged=False)
        return
    if _seen["silent_since"] is None:
        _seen["silent_since"] = _now()
    silent = _now() - _seen["silent_since"]
    if silent >= HANG_SECONDS and not _seen["hang_logged"]:
        _seen["hang_logged"] = True
        logger.warning("whisper has not answered /api/ps for %.0f minutes", silent / 60)
    if timed_out:
        # Only for a whisper this start showed healthy: a first load (and
        # download) must never read as degraded, however long it takes.
        if silent >= HANG_SECONDS and _seen["degraded"] == 0:
            _seen["unreachable"] = True
    elif max(uptime, silent) >= STARTUP_GRACE_SECONDS:
        _seen["unreachable"] = True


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
        _new_start(started)
    uptime = _uptime(started)
    # asked during the grace time too: only a silence is counted then
    loaded, verdict = await _models()
    _listen(verdict, uptime)
    if uptime < STARTUP_GRACE_SECONDS:
        return
    if verdict is None:
        if loaded:  # a load worked: nothing to verify, nothing left behind
            _seen.update(leak_since=None, undecided=False, dropped=False, unfinished=0)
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
    # not ok without a model fault is an unanswered /api/ps: _listen's business
    if ok is False and voice.model_fault():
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
