"""The single NVML reader shared by main.py (/status, VRAM gate) and api/metrics.py.

NVML failure used to be swallowed and reported as an empty GPU list, which the
UI could not tell apart from "no GPUs" (TASK-010 / #5). read_gpu_telemetry()
returns an explicit availability flag and error string instead. `gpus` is
always a list, so consumers written against the old shape keep working.

NVML is initialised per read (init -> query -> shutdown in finally), so a
driver that becomes healthy after container start is picked up without a
restart. Polled readers (/status every 3 s per tab, /health, the metrics
endpoints) go through cached_gpu_telemetry(), which reuses one read for
GPU_TELEMETRY_TTL seconds (#274). The activation gates read fresh.

Every NVML call goes through api/nvml_thread.py, so a driver that hangs makes the
telemetry unavailable and nothing else: each reader waits a limited time.
"""

import copy
import logging
import os
import time
from typing import Any, Callable, Dict, Optional

import pynvml

from . import nvml_thread
from .filecache import LastValue
from .nvml_thread import NvmlNotAnswering

logger = logging.getLogger(__name__)

# Seconds a reader waits for the driver. A read takes tens of ms, but several
# seconds when no process holds the GPUs and the driver has to start them first.
GATE_LIMIT = 20.0       # decides about a switch: rather wait than refuse
POLL_LIMIT = 3.0        # /status, /metrics and the pages, asked again within seconds
HEALTH_LIMIT = 0.5      # /health, which says whether this process answers
# A polled reader that got no answer in time shows the reading before it, up to this old.
KEEP_READING_SECS = 20.0

NOT_ANSWERING = "the NVIDIA driver does not answer"

# Repeated polls must not flood the log with an identical failure every 3s.
_GPU_ERROR_RELOG_SECS = 300
_gpu_last_error: Optional[str] = None
_gpu_logged: Dict[str, float] = {}          # error -> when it was last logged


def _log_gpu_telemetry(error: Optional[str], exc: Optional[BaseException] = None,
                       what: str = "unavailable") -> None:
    """Log availability transitions; re-log a persisting failure only occasionally,
    also one that takes turns with another."""
    global _gpu_last_error
    if error is None:
        if _gpu_last_error is not None:
            logger.info(f"GPU telemetry recovered (was: {_gpu_last_error})")
            _gpu_last_error = None
        return
    if _gpu_last_error is None:
        _gpu_logged.clear()
    _gpu_last_error = error
    now = time.monotonic()
    if error not in _gpu_logged or now - _gpu_logged[error] >= _GPU_ERROR_RELOG_SECS:
        logger.error(f"GPU telemetry {what}: {error}", exc_info=exc)
        _gpu_logged[error] = now


_optional_warned: Dict[str, float] = {}     # what -> when it was last warned about


def _warn_occasionally(what: str, exc: BaseException) -> None:
    """For a failure that does not make the telemetry unavailable. A sensor the
    driver does not support fails on every poll, so it is re-logged only as often
    as a persisting failure of the whole read."""
    now = time.monotonic()
    if what not in _optional_warned or now - _optional_warned[what] >= _GPU_ERROR_RELOG_SECS:
        _optional_warned[what] = now
        logger.warning("%s: %s: %s", what, type(exc).__name__, exc)


# NVML error codes (NVML_ERROR_*) an operator acts on differently, in our words.
# The class name, given with them, tells the others apart.
_NVML_CAUSES = {
    4: "no permission to access the GPUs",
    9: "the NVIDIA driver is not loaded",
    12: "the NVIDIA driver library was not found",
    15: "a GPU is lost",
    16: "a GPU needs a reset",
    17: "the operating system blocks access to the GPUs",
    18: "the NVIDIA driver and library versions do not match",
}


_CARD_GONE = (15, 16)       # lost, needs a reset


def _cause(exc: Optional[BaseException]) -> str:
    """/status and /health return this without credentials (#434): fixed words and
    the error's class, never its text, which goes to the log with the traceback."""
    if isinstance(exc, getattr(pynvml, "NVMLError", ())):
        code = getattr(exc, "value", None)
        number = "" if code is None else f", NVML code {code}"
        return (f"{_NVML_CAUSES.get(code, 'NVIDIA driver error')} "
                f"({type(exc).__name__}{number}); see the loadout-manager log")
    return f"{type(exc).__name__} (see the loadout-manager log)"


def _gpu_unavailable(stage: str, exc: Optional[BaseException] = None,
                     message: Optional[str] = None) -> Dict:
    error = f"{stage}: {message or _cause(exc)}"[:300]
    _log_gpu_telemetry(error, exc)
    return _unavailable(error)


def _unavailable(error: str) -> Dict:
    return {"available": False, "gpus": [], "error": error, "unreadable": []}


def _not_answering() -> Dict:
    return _gpu_unavailable("NVML", message=NOT_ANSWERING)


def read_gpu_telemetry() -> Dict:
    """_read_nvml(), begun after this call: a fresh reading for the activation
    gates. Unavailable when the driver does not answer within GATE_LIMIT seconds.
    Blocking; async callers use asyncio.to_thread."""
    try:
        return copy.deepcopy(nvml_thread.call(_read_and_keep, GATE_LIMIT))
    except NvmlNotAnswering:
        return _not_answering()


def _read_nvml() -> Dict:
    """Read raw per-GPU metrics from NVML.

    Returns {"available": bool, "gpus": [...], "error": str | None, "unreadable":
    [{"index", "error"}]}. When NVML cannot be initialised or enumerated, or no GPU
    can be read, `available` is False, `gpus` is [] and `error` says why. Zero
    visible devices is also reported as unavailable: on this workstation it means
    the container cannot see the GPUs. A GPU that cannot be read while others can
    is in `unreadable` with the reason, and not in `gpus`.
    `utilization_pct`, `temp_c` and `power_w` are None when the card does not
    report them (unknown, not 0).
    `power_limit_w` is the card's power limit (nvidia-smi power.limit), None
    when the driver reports none.
    `name` is the model NVML reports ("NVIDIA RTX A5500"), None when it cannot be
    read.

    Units: `vram_used_gb`, `vram_total_gb` and `vram_free_gb` are GiB
    (bytes / 1024**3, rounded to 0.1) despite the `_gb` in their names, which
    are kept because the UI and API clients read them. Label them GiB when
    showing them. `vram_*_bytes` are the unrounded byte counts.
    """
    began = time.monotonic()
    try:
        pynvml.nvmlInit()
    except Exception as e:
        return _gpu_unavailable("nvmlInit", e)

    stage = "enumerate devices"
    try:
        count = pynvml.nvmlDeviceGetCount()
        if count == 0:
            return _gpu_unavailable(
                stage, message="NVML initialised but reports 0 GPU devices "
                               "(check NVIDIA_VISIBLE_DEVICES and the device reservation)")
        gpus, unreadable, first = [], [], None
        for i in range(count):
            try:
                gpus.append(_read_gpu(i))
            except Exception as e:
                unreadable.append({"index": i, "error": _cause(e)})
                if first is None:
                    first = e               # logged below, with its traceback
                else:
                    _warn_occasionally(f"GPU {i} cannot be read", e)
        if not gpus:
            return _gpu_unavailable(f"query GPU {unreadable[0]['index']}", first)
    except Exception as e:
        return _gpu_unavailable(stage, e)
    finally:
        try:
            pynvml.nvmlShutdown()
        except Exception as e:
            _warn_occasionally("nvmlShutdown failed", e)

    if unreadable:
        _log_gpu_telemetry("; ".join(f"GPU {u['index']}: {u['error']}" for u in unreadable),
                           first, what="incomplete")
    elif not (_gpu_last_error == f"NVML: {NOT_ANSWERING}" and time.monotonic() - began >= POLL_LIMIT):
        # A driver this slow answers no poll in time: it has not recovered, and
        # saying so would alternate with the error in the log.
        _log_gpu_telemetry(None)
    return {"available": True, "gpus": gpus, "error": None, "unreadable": unreadable}


def _optional(what: str, i: int, read: Callable[[], Any]) -> Any:
    """What `read` returns, None (unknown) when it fails: one sensor that a card
    does not have must not hide the card. Raises when the answer is that the card
    itself is gone: its memory may have been read a moment before."""
    try:
        return read()
    except Exception as e:
        if getattr(e, "value", None) in _CARD_GONE:
            raise
        _warn_occasionally(f"{what} of GPU {i} is unknown", e)
        return None


def _text(value: Any) -> Any:
    return value.decode("utf-8", errors="ignore") if isinstance(value, bytes) else value


def _read_gpu(i: int) -> Dict:
    """One entry of `gpus`. Raises when the card or its memory cannot be read:
    without the memory there is nothing to show or to decide with."""
    handle = pynvml.nvmlDeviceGetHandleByIndex(i)
    mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
    limit_mw = _optional("Power limit", i, lambda: pynvml.nvmlDeviceGetPowerManagementLimit(handle))
    return {
        "index": i,
        # nvidia-ml-py < 12 returned bytes for the name and the bus id
        "name": _optional("Name", i, lambda: _text(pynvml.nvmlDeviceGetName(handle))),
        "vram_used_gb": round(mem.used / 1024**3, 1),
        "vram_total_gb": round(mem.total / 1024**3, 1),
        "vram_free_gb": round(mem.free / 1024**3, 1),
        # unrounded, for GET /metrics (Prometheus wants base units)
        "vram_used_bytes": int(mem.used),
        "vram_total_bytes": int(mem.total),
        "utilization_pct": _optional(
            "Utilization", i, lambda: pynvml.nvmlDeviceGetUtilizationRates(handle).gpu),
        "temp_c": _optional("Temperature", i, lambda: pynvml.nvmlDeviceGetTemperature(
            handle, pynvml.NVML_TEMPERATURE_GPU)),
        "power_w": _optional(
            "Power", i, lambda: round(pynvml.nvmlDeviceGetPowerUsage(handle) / 1000, 1)),
        "power_limit_w": round(limit_mw / 1000, 1) if limit_mw and limit_mw > 0 else None,
        "bus_id": _optional("PCI bus id", i, lambda: _text(pynvml.nvmlDeviceGetPciInfo(handle).busId)),
    }


def _telemetry_ttl() -> float:
    """Seconds one NVML read is reused by cached_gpu_telemetry()
    (LOADOUT_GPU_TELEMETRY_TTL, default 1.5; 0 turns the cache off)."""
    try:
        return max(0.0, float(os.getenv("LOADOUT_GPU_TELEMETRY_TTL", "1.5")))
    except ValueError:
        return 1.5


# The last reading, as (when it began, telemetry).
_telemetry_cache = LastValue()


def _read_and_keep() -> Dict:
    """Runs in the NVML thread. Keeps the reading even when whoever asked for it
    has given up, so a driver that is only slow still has something to show."""
    began = time.monotonic()
    telemetry = _read_nvml()
    _telemetry_cache.put((began, telemetry))
    return telemetry


def _kept(max_age: float) -> Optional[Dict]:
    """A copy of the last reading if it is less than `max_age` seconds old."""
    kept: Any = _telemetry_cache.last()
    if kept is None or time.monotonic() - kept[0] >= max_age:
        return None
    return copy.deepcopy(kept[1])


def cached_gpu_telemetry(limit: Optional[float] = None) -> Dict:
    """The GPU readings, reused for up to LOADOUT_GPU_TELEMETRY_TTL seconds.

    For polled, display-only readers. Anything that decides whether VRAM is
    free (the activation gates) calls read_gpu_telemetry() for a fresh read.
    Waits up to `limit` seconds (POLL_LIMIT) for the driver; without an answer it returns the
    reading before, up to KEEP_READING_SECS old, else telemetry that is unavailable.
    Blocking on a cache miss; async callers use asyncio.to_thread. Returns a
    copy the caller may annotate."""
    limit = POLL_LIMIT if limit is None else limit
    telemetry = _kept(_telemetry_ttl())
    if telemetry is not None:
        return telemetry
    try:
        return copy.deepcopy(nvml_thread.call(_read_and_keep, limit, key="poll"))
    except NvmlNotAnswering as e:
        telemetry = _kept(KEEP_READING_SECS)
        if telemetry is not None:
            return telemetry
        if limit < POLL_LIMIT and e.stuck_for < POLL_LIMIT:
            # too early to blame the driver, and nothing to log
            return _unavailable("NVML: no reading yet")
        return _not_answering()


def process_vram_gb(gpu_index: int, pid: int) -> Optional[float]:
    """GiB of VRAM the process `pid` (a HOST pid, e.g. docker's State.Pid) holds
    on GPU `gpu_index`, from NVML's per-process list; None when it cannot be
    told: NVML unavailable, the pid is not listed (the driver reports host pids,
    but a container without pid=host can see a list it cannot match), or the
    driver does not expose per-process memory, or does not answer. None means
    "unknown", never 0. Blocking; call from a worker thread."""
    try:
        return nvml_thread.call(lambda: _process_vram_gb(gpu_index, pid), GATE_LIMIT)
    except NvmlNotAnswering:
        return None


def _process_vram_gb(gpu_index: int, pid: int) -> Optional[float]:
    try:
        pynvml.nvmlInit()
    except Exception:
        return None
    try:
        handle = pynvml.nvmlDeviceGetHandleByIndex(int(gpu_index))
        found = []
        for query in ("nvmlDeviceGetComputeRunningProcesses", "nvmlDeviceGetGraphicsRunningProcesses"):
            fn = getattr(pynvml, query, None)
            if fn is None:
                continue
            for proc in fn(handle):
                if getattr(proc, "pid", None) == pid and isinstance(getattr(proc, "usedGpuMemory", None), int):
                    found.append(proc.usedGpuMemory)
        if not found:
            return None
        return round(max(found) / 1024**3, 2)
    except Exception:
        return None
    finally:
        try:
            pynvml.nvmlShutdown()
        except Exception:
            pass
