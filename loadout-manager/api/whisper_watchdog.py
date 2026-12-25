"""Background whisper probe, degraded metric and restart on a failed model load (#403).

Every INTERVAL_SECONDS, while the active loadout includes whisper and its
container runs, this runs the functional probe of api/voice.py (it shares the
probe's cache and single flight with the services list) and records the
verdict. GET /metrics exports it as loadout_service_degraded{service="whisper"};
the WhisperDegraded alert (configs/prometheus/alerts.yml) fires on it.

When the verdict is a load fault (voice.is_load_fault: a failed transcription
probe, a recorded CUDA/model fault, or VRAM held with no model loaded), it
restarts the whisper container, which frees the leaked VRAM and lets the next
load start clean. GPU rules (#250, #131):

* Only while the active loadout includes whisper, no switch, stop, rotation or
  other maintenance runs (voice.loadout_runs_whisper), and the restart is
  registered with main._claim_maintenance, so a switch cannot start meanwhile.
* Only a whisper container that is already running is restarted (docker
  restart keeps its GPU and settings); a stopped one is never started, and no
  other container (vLLM above all) is touched.
* At most RESTART_LIMIT restarts per RESTART_WINDOW_SECONDS, at least
  RESTART_MIN_GAP_SECONDS apart. A fault a restart does not fix (a wrong
  WHISPER_MODEL) stays degraded and the alert fires.
* WHISPER_AUTO_RESTART=0 turns restarts off; the probe and the metric stay.
"""

import asyncio
import logging
import os
from typing import Dict, List, Optional, Tuple

from . import voice

logger = logging.getLogger(__name__)

SERVICE = voice.WHISPER_SERVICE           # metric label: compose service / container name
INTERVAL_SECONDS = voice.CHECK_TTL_SECONDS
# A container younger than this may still be loading: not degraded yet. Same
# grace as the services list (api/services.py _PROBE_GRACE_SECONDS).
GRACE_SECONDS = 30
# The metric is dropped when the loop has not refreshed it for this long, so a
# dead loop shows as missing data, not as a frozen verdict.
STALE_SECONDS = 5 * INTERVAL_SECONDS


def _int_env(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.getenv(name, "").strip() or default))
    except ValueError:
        logger.warning("Ignoring invalid %s=%r; using %d", name, os.getenv(name), default)
        return default


RESTART_LIMIT = _int_env("WHISPER_RESTART_LIMIT", 3, 0)
RESTART_WINDOW_SECONDS = float(_int_env("WHISPER_RESTART_WINDOW_SECONDS", 3600, 60))
# Longer than the grace period plus an idle probe's model load, so the
# restarted container is judged before another restart can happen.
RESTART_MIN_GAP_SECONDS = float(_int_env("WHISPER_RESTART_MIN_GAP_SECONDS", 600, 60))
RESTART_TIMEOUT_SECONDS = 10

_state: Dict = {"degraded": None, "detail": None, "at": None}
_restarts: List[float] = []
_limited_logged: Dict = {"at": None}
_task: Dict = {"task": None}
_sleep = asyncio.sleep          # a seam for tests


def auto_restart_enabled() -> bool:
    return os.getenv("WHISPER_AUTO_RESTART", "1").strip().lower() not in ("0", "false", "no", "off")


def _main():
    try:
        import main
        return main
    except ImportError:  # pragma: no cover
        return None


def degraded_samples() -> List[Tuple[Dict, int]]:
    """Samples for loadout_service_degraded: one for whisper while the loop has
    a current verdict for it (in the active loadout, container running), none
    otherwise."""
    at = _state["at"]
    if _state["degraded"] is None or at is None or voice._now() - at > STALE_SECONDS:
        return []
    return [({"service": SERVICE}, 1 if _state["degraded"] else 0)]


def status() -> Dict:
    return {"degraded": _state["degraded"], "detail": _state["detail"],
            "restarts_in_window": len(_recent_restarts(voice._now()))}


def _recent_restarts(now: float) -> List[float]:
    _restarts[:] = [t for t in _restarts if now - t < RESTART_WINDOW_SECONDS]
    return _restarts


def _rate_limited(now: float) -> Optional[str]:
    recent = _recent_restarts(now)
    if len(recent) >= RESTART_LIMIT:
        return f"{len(recent)} restarts in the last {int(RESTART_WINDOW_SECONDS)} s (limit {RESTART_LIMIT})"
    if recent and now - recent[-1] < RESTART_MIN_GAP_SECONDS:
        return f"last restart {int(now - recent[-1])} s ago (minimum gap {int(RESTART_MIN_GAP_SECONDS)} s)"
    return None


def _clear() -> None:
    _state.update(degraded=None, detail=None, at=voice._now())


async def _restart(detail: str) -> bool:
    """Restart the running whisper container, inside the loadout gate. True if
    it was restarted."""
    if not auto_restart_enabled():
        return False
    now = voice._now()
    limited = _rate_limited(now)
    if limited:
        last = _limited_logged["at"]
        if last is None or now - last >= RESTART_WINDOW_SECONDS:
            logger.error("whisper is degraded (%s) but is not restarted: %s", detail, limited)
            _limited_logged["at"] = now
        return False
    lm = _main()
    if lm is None or not voice.loadout_runs_whisper():
        return False
    label = "restarting whisper (failed model load)"
    if not lm._claim_maintenance(label):          # atomic: refused while a switch runs
        return False
    try:
        try:
            from . import services
        except ImportError:  # pragma: no cover
            import api.services as services
        container = await asyncio.to_thread(services._sdk_find, services.SERVICE_MAP["whisper-stt"])
        if container is None or container.status != "running":
            return False                          # never start a stopped whisper
        logger.warning("Restarting whisper: %s", detail)
        await asyncio.to_thread(container.restart, timeout=RESTART_TIMEOUT_SECONDS)
        _restarts.append(voice._now())
        voice.forget_instance()
        try:
            from .activity import log_event
            log_event("service", f"whisper restarted by the loadout-manager: {detail}")
        except Exception:  # pragma: no cover - the activity log is best effort
            pass
        return True
    except Exception as e:
        logger.error("Restarting whisper failed: %s", e)
        return False
    finally:
        lm._release_maintenance(label)


async def tick() -> None:
    """One probe round: refresh the verdict, restart on a load fault."""
    if voice.whisper_unavailable_reason() is not None:
        _clear()                                   # not in the active loadout: no series
        return
    lm = _main()
    if lm is not None and lm.state.get("switching"):
        _clear()
        return
    info = await asyncio.to_thread(voice.container_info)
    if info is None:
        _clear()                                   # stopped: ProfileServiceDown's job, not ours
        return
    ok, detail = await voice.probe_whisper()
    degraded = ok is False and info["uptime"] >= GRACE_SECONDS
    _state.update(degraded=degraded, detail=detail if degraded else None, at=voice._now())
    if degraded and voice.is_load_fault(detail):
        await _restart(detail)


async def run_forever() -> None:
    while True:
        try:
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("whisper watchdog error")
        await _sleep(INTERVAL_SECONDS)


def start() -> None:
    task = _task["task"]
    if task is None or task.done():
        _task["task"] = asyncio.create_task(run_forever())
