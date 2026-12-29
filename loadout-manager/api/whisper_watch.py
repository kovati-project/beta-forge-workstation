"""Watch the active loadout's whisper for a failed model load (#403).

Open WebUI talks to whisper directly, so a failed load never reaches
/voice/transcribe and /health stays green. /api/ps does not tell either (#463):
it lists a model while it loads and still after the load failed, so only a
transcription that worked on this container start shows a loaded model
(api/voice.py). Every WATCH_INTERVAL_SECONDS, and only while the active loadout
includes whisper and no switch is running:

* a transcription of silence (voice.transcription_probe) once per container
  start, after the loadout's other services report healthy (_others_ready). It
  loads the model, which whisper unloads again after its own TTL. It is repeated
  after voice.PROBE_TTL_SECONDS while there is no verdict or the last one was a
  failure, and while /api/ps lists a model that is not known to work (without
  waiting for the other services, unless it has already failed: a client asked
  for the model). At most one is under way, however long the load takes; one that
  has run for SLOW_CHECK_SECONDS is logged. A connection that drops with no HTTP
  answer is no verdict once; the next drop, on this container start or a later
  one, is a failed load (a crash during the load does that, one network error
  does not).
* after a failed load, and while /api/ps lists nothing, the GPU memory of
  whisper's processes. A failed load leaves about 1.4 GiB behind that the idle
  unload never frees. It is read with nvidia-smi INSIDE the whisper container:
  the driver only lists processes of the caller's PID namespace, so NVML in this
  container sees none of them.

The verdict goes to the services list (api/voice.py) and to
loadout_service_degraded on /metrics. On /metrics an idle whisper counts as
healthy only once this container start's load check has finished (or a
transcription worked). Until then there is no series, unless it was degraded:
that stands, also across a restart. A whisper that does not answer /api/ps is
degraded for as long as it does not answer, and no longer; an answer that is not
a list of models does not end it:

* requests that fail: from STARTUP_GRACE_SECONDS after the container started,
  or after it last answered, whichever comes first. So a crash loop that never
  answers does not get a new grace time (and a gap in the alert) at each start.
* requests that time out: after HANG_SECONDS of silence, and only if this
  container start was healthy before. A first load is never counted.

Memory that stays held after a failed load, or with nothing listed, is freed by
restarting the container. A restart never happens while a load could be under
way: not while a probe is, and for a listed model only after one more
transcription, which waits behind any load of it, was answered with an error
(one that a client starts after that answer can still be cut off). It is rate
limited and never runs during a loadout switch, a secret rotation or another
operation that recreates containers. While another service of the loadout is
starting it waits, for at most START_WAIT_SECONDS: freed memory can abort a vLLM
start, and held memory can be why vLLM does not start. A failed load that holds
no memory restarts nothing: a restart does not fix a wrong model name.

A model that worked and now answers with errors looks the same as a failed load
once its proof expired, and is restarted too: right for a broken CUDA state, but
a passing error (out of memory during a long transcription) costs that job. The
logs say which of the two it was (voice.worked).

Settings (docker/.env, read on every pass):
  LOADOUT_WHISPER_AUTORESTART   false: detect and alert only
  LOADOUT_WHISPER_LEAK_GB       memory held with no loaded model that counts as
                                left behind (default 1.0; 0 turns the check off)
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
from . import service_locks
from . import services as services_api
from . import voice
from .activity import log_event
from .envfile import EnvPendingError
from .log_limit import warn_occasionally

logger = logging.getLogger(__name__)

WATCH_INTERVAL_SECONDS = 30.0
# A container younger than this may not be listening yet.
STARTUP_GRACE_SECONDS = 60
# The load probe waits for a whole model load (and a first-time download).
LOAD_PROBE_TIMEOUT_SECONDS = 180.0
# Memory must stay held this long, with no load known to be under way, before it
# counts; also the pause after a restart was given up.
LEAK_CONFIRM_SECONDS = 120.0
DEFAULT_LEAK_GB = 1.0
# /api/ps loads nothing, so a whisper that leaves it unanswered this long hangs.
HANG_SECONDS = 300.0
# A load check still under way after this long is logged.
SLOW_CHECK_SECONDS = 600.0
# At most one restart per hour and three per day: a restart that did not help
# (the next load fails the same way) must not turn into a loop.
RESTART_MIN_INTERVAL_SECONDS = 3600.0
RESTARTS_PER_DAY = 3
# The longest a restart waits for another service of the loadout to start. One
# vLLM start stays "starting" for up to about 13 minutes (healthcheck in
# compose.inference.yml: start_period 600s, then 5 checks 30s apart).
START_WAIT_SECONDS = 900.0
_DAY = 86400.0
# A `docker exec` can fail once for reasons of its own.
MEMORY_READ_ATTEMPTS = 3

_MEMORY_QUERY = ["nvidia-smi", "--query-compute-apps=used_memory", "--format=csv,noheader,nounits"]

# About one container start; reset when State.StartedAt changes.
# load_tried: when the load was last checked. leak_since: since when memory has
# been held. held_back: why a restart was last withheld, so that is logged once.
# waiting_since: since when a restart has waited for another service to start.
# memory_checked / memory_unread: nvidia-smi was asked about a loaded model / how
# often it could not answer.
_PER_START: Dict = {"load_tried": None, "leak_since": None, "held_back": None,
                    "waiting_since": None, "memory_checked": False, "memory_unread": 0}
# About whisper for as long as it stays up in the loadout: a new container
# start, also each one of a crash loop, keeps these.
# degraded: the last verdict on the model, None while unknown (only a 1 is kept
# for a new start). silent_since: since when /api/ps has not answered;
# unreachable: that silence counts as degraded. hang_logged, slow_logged: the
# silence / the slow load check was logged. A malformed answer ends the silence
# but leaves unreachable set.
_CARRIED: Dict = {"degraded": None, "silent_since": None, "unreachable": False,
                  "hang_logged": False, "slow_logged": False}
# started: State.StartedAt of the container _PER_START is about. server: the last
# one seen, and alive_at: when it last answered /api/ps. Both are kept while
# whisper is not expected, so that a probe under way is only given up when its
# server is gone.
_seen: Dict = {"started": None, "server": None, "alive_at": 0.0, **_PER_START, **_CARRIED}
_restarts: list = []   # monotonic times of automatic restarts


def _now() -> float:
    return time.monotonic()  # a seam for tests


def _forget() -> None:
    """Whisper is not expected or not up: nothing seen so far still applies."""
    _seen.update(_PER_START, **_CARRIED, started=None)
    voice.forget_probe()
    voice.clear_faults()


def _new_start(started: Optional[str]) -> None:
    """"degraded" stands until the new start has a verdict of its own, so the
    alert does not resolve just because whisper restarted. "Healthy" does not:
    the new container may have another model (#445)."""
    _seen.update(_PER_START, started=started)
    # a failure that arrived after the last pass, e.g. the load that crashed whisper
    if voice.fault("load"):
        _seen["degraded"] = 1
    elif _seen["degraded"] != 1:
        _seen["degraded"] = None
    if _seen["server"] not in (None, started):  # what was seen was another process
        voice.new_server(_seen["alive_at"])
        voice.clear_faults()
    _seen["server"] = started


def _expected() -> bool:
    """True while the active loadout includes whisper, the host has not opted
    out of it and no switch is running. False when that cannot be told: nothing
    is probed or restarted then."""
    lm = services_api._loadout_main()
    if lm is None or lm.state["switching"] or not lm.state["active_profile"]:
        return False
    try:
        profile = lm.load_profiles().get(lm.state["active_profile"])
    except Exception as e:
        logger.warning("whisper watch: cannot read profiles: %s", e)
        return False
    services = (profile or {}).get("services") or []
    return (voice.WHISPER_SERVICE in services
            and voice.WHISPER_SERVICE not in lm.left_out_now(services))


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
    """(listed, verdict) from /api/ps; verdict is None when it answered."""
    async with httpx.AsyncClient() as client:
        return await voice._models_loaded(client)


def _leak_threshold() -> float:
    try:
        return float(api_access._setting("LOADOUT_WHISPER_LEAK_GB", str(DEFAULT_LEAK_GB)))
    except ValueError:      # the name only: the value may be anything
        warn_occasionally(logger, "LOADOUT_WHISPER_LEAK_GB cannot be read as a number; using %s",
                          DEFAULT_LEAK_GB)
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


def _no_leak() -> None:
    _seen["leak_since"] = None
    voice.set_fault("memory", None)


async def _check_memory() -> None:
    """Call only when no loaded model accounts for the memory."""
    threshold = _leak_threshold()
    held = await _held_gb() if threshold > 0 else None
    if held is None or held < threshold:
        _no_leak()
        # A measured release ends the wait, so that a later leak gets a whole one.
        # An unreadable query says nothing and must not stretch the wait.
        if held is not None:
            _seen["waiting_since"] = None
        return
    if _seen["leak_since"] is None:
        _seen["leak_since"] = _now()
    elif _now() - _seen["leak_since"] >= LEAK_CONFIRM_SECONDS:
        by = ("by a model that worked earlier and now fails" if voice.worked()
              else "with no model loaded (left by a failed load)")
        voice.set_fault("memory", f"{held:.1f} GiB of GPU memory held {by}")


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


def _others():
    """(status, health) of each other container of the active loadout. Blocking
    (docker SDK)."""
    lm = services_api._loadout_main()
    profile = lm.load_profiles().get(lm.state["active_profile"]) or {}
    for name in profile.get("services") or []:
        if name == voice.WHISPER_SERVICE:
            continue
        other = services_api._sdk_find(name)
        if other is None:
            continue
        health = (((other.attrs or {}).get("State") or {}).get("Health") or {}).get("Status")
        yield other.status, health


def _others_ready() -> bool:
    """False while another service of the active loadout is not up and healthy.
    vLLM aborts its start when GPU memory on its card is released while it
    measures what is free, and the model the load probe loads is released a few
    minutes later, in the middle of a vLLM load. Blocking."""
    return not any(status == "restarting" or (status == "running" and health not in (None, "healthy"))
                   for status, health in _others())


def _others_starting() -> bool:
    """True while one of them is starting. Not while it is "unhealthy": that
    start is over. Blocking."""
    return any(status == "restarting" or (status == "running" and health == "starting")
               for status, health in _others())


async def _wait_for_start() -> bool:
    """True while the restart should wait for another service to start. The wait
    is counted from the first time it held the restart, so a crash loop, which
    starts over and over, does not extend it."""
    if not await asyncio.to_thread(_others_starting):
        _seen["waiting_since"] = None
        return False
    if _seen["waiting_since"] is None:
        _seen["waiting_since"] = _now()
    if _now() - _seen["waiting_since"] >= START_WAIT_SECONDS:
        return False
    _held_back(f"another service of the loadout is starting (waiting up to "
               f"{START_WAIT_SECONDS / 60:.0f} minutes for it)")
    return True


def _load_check_due(listed: int) -> bool:
    if voice.probe_age() is not None:  # one at a time
        return False
    tried = _seen["load_tried"]
    if tried is None:
        return True
    return (_now() - tried >= voice.PROBE_TTL_SECONDS
            and (not voice.probe_checked() or voice.fault("load") is not None
                 or bool(listed) and not voice.proven()))


async def _check_load() -> None:
    _seen["load_tried"] = _now()
    await voice.transcription_probe(LOAD_PROBE_TIMEOUT_SECONDS)  # goes on if slower


def _log_slow_check() -> None:
    age = voice.probe_age()
    if age is None:
        _seen["slow_logged"] = False
    elif age >= SLOW_CHECK_SECONDS and not _seen["slow_logged"]:
        _seen["slow_logged"] = True
        logger.warning("whisper's model load check has not finished after %.0f minutes: the model "
                       "may never load; see docker logs whisper", age / 60)


def _listen(ps, uptime: float) -> None:
    """Take one /api/ps question into silent_since and unreachable. `ps` is None
    when it answered, else voice._models_loaded's verdict."""
    timed_out = ps == voice.PS_TIMED_OUT
    if not timed_out and (ps is None or ps[0] is None):  # it answered
        _seen.update(silent_since=None, hang_logged=False)
        if ps != voice.PS_INVALID:  # a malformed answer is no recovery
            _seen["unreachable"] = False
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


async def _still_failing() -> bool:
    """For a listed model, right before a restart. Listed is not loaded (#463),
    and a client may be loading it again. One more transcription waits behind
    that load: only an error answer to it says that no load is left to wait for."""
    result = await voice.transcription_probe(LOAD_PROBE_TIMEOUT_SECONDS)
    return result is not None and result[0] is False and result[1] != voice.PROBE_DROPPED


async def _restart_to_free_memory() -> None:
    now = _now()
    if _seen["leak_since"] is None or now - _seen["leak_since"] < LEAK_CONFIRM_SECONDS:
        return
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
    busy = _busy(lm)
    if busy:
        _held_back(busy)
        return
    if voice.probe_age() is not None:  # a load may be under way
        return
    if await _wait_for_start():  # before the check below, which can load the model
        return
    listed, verdict = await _models()
    if verdict is not None:
        return
    if listed > 1:  # the check asks for the configured model only
        _held_back("another model is listed, which may still be loading")
        return
    # Read before the check below: a load that a client starts after its answer is
    # cut off while whisper stays listed, so no `docker exec` may follow it. The
    # docker SDK lookups (other services, whisper's container) and /api/ps do.
    held = await _held_gb()
    if held is None or held < _leak_threshold():
        return
    if listed and not await _still_failing():
        _seen["leak_since"] = _now()  # not again before another confirmation time
        return
    if not _expected():  # the check can take long enough for a whole switch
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
    release = None
    try:
        # held over the last looks too: a stop from the API would be undone
        running = service_locks.current(voice.WHISPER_SERVICE)
        if running:
            _held_back(f"{running} is in progress on it")
            return
        release = service_locks.claim("an automatic restart", voice.WHISPER_SERVICE)
        if await _wait_for_start():  # the check can take long enough for one
            return
        listed_now, verdict = await _models()
        if verdict is not None or listed_now != listed:
            return  # something asked for a model, or whisper stopped answering
        # The last look, with nothing awaited between it and the restart. A pass
        # can outlast a whole switch, the operator may have stopped or recreated
        # whisper, and our claim keeps a rotation out but not other maintenance.
        container = await asyncio.to_thread(services_api._sdk_find, voice.WHISPER_SERVICE)
        busy = _busy(lm, label)
        if busy:
            _held_back(busy)
            return
        try:
            # a Docker SDK restart, so no command is refused for it
            secrets_api.refuse_if_env_pending()
        except EnvPendingError:
            _held_back("a write of docker/.env did not finish")
            return
        if voice.probe_age() is not None or voice.proven():
            return
        if getattr(container, "status", None) != "running" or _started(container) != _seen["started"]:
            return
        _restarts.append(_now())
        if voice.worked():
            logger.warning("Restarting whisper: its model worked earlier and now fails. A broken "
                           "GPU state needs this; if it was a passing error, such as out of memory "
                           "during a long transcription, a transcription still running is lost")
            log_event("service", "whisper restarted: its model worked earlier and now fails")
        else:
            logger.warning("Restarting whisper to free GPU memory left by a failed model load")
            log_event("service", "whisper restarted to free GPU memory left by a failed model load")
        # restart(), unlike stop(), always sends a timeout: docker's 10 s if unset
        grace = services_api.stop_grace(container)
        await asyncio.to_thread(container.restart, timeout=10 if grace is None else grace)
    except Exception:
        logger.exception("whisper watch: restart failed")
    finally:
        if release:
            release()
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
    _log_slow_check()
    # asked during the grace time too: only a silence is counted then
    listed, verdict = await _models()
    _listen(verdict, uptime)
    if uptime < STARTUP_GRACE_SECONDS:
        return
    if verdict is None:
        _seen["alive_at"] = _now()
        # the services list or /voice/transcribe may have got there first
        if _seen["load_tried"] is None and (voice.probe_checked() or voice.probe_age() is not None):
            _seen["load_tried"] = _now()
        if _load_check_due(listed) and (
                (listed and voice.fault("load") is None) or await asyncio.to_thread(_others_ready)):
            await _check_load()  # memory is looked at from the next pass
        elif listed and voice.proven():  # loaded: nothing left behind
            _no_leak()
            _seen["waiting_since"] = None  # no restart is wanted any more
            await _check_memory_visible()
        elif voice.fault("load") or (not listed and voice.probe_age() is None):
            await _check_memory()
        else:  # a load may be under way, and it holds memory
            _no_leak()
        # The verdict the services list shows. Asking for it can send a probe, so
        # a failed load and a start with no verdict yet are left to the check
        # above: never a second request on the heels of the first.
        failed = voice.fault("load")
        if failed:
            verdict = (False, failed)
        elif voice.probe_checked():
            verdict = await voice.probe_whisper()
        else:
            verdict = voice.PENDING
    ok = verdict[0]  # an undecided one keeps the last value
    # not ok without a model fault is an unanswered /api/ps: _listen's business
    if ok is False and voice.model_fault():
        _seen["degraded"] = 1
    # "Idle" proves nothing until this start's load check has finished (#445)
    elif ok and voice.probe_checked():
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
        except Exception as e:  # one bad pass must not end the watch
            if services_api.docker_unreachable(e):
                warn_occasionally(logger, "whisper watch: Docker unavailable (%s), whisper not watched",
                                  type(e).__name__)
            else:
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
    voice.new_server(float("inf"))  # drop a probe still waiting
