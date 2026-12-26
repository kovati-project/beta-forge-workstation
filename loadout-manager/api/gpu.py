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
"""

import copy
import logging
import os
import time
from typing import Dict, Optional

import pynvml

from .filecache import TTLCache

logger = logging.getLogger(__name__)

# Repeated polls must not flood the log with an identical failure every 3s.
_GPU_ERROR_RELOG_SECS = 300
_gpu_last_error: Optional[str] = None
_gpu_last_error_logged = 0.0


def _log_gpu_telemetry(error: Optional[str], exc: Optional[BaseException] = None) -> None:
    """Log availability transitions; re-log a persisting failure only occasionally."""
    global _gpu_last_error, _gpu_last_error_logged
    if error is None:
        if _gpu_last_error is not None:
            logger.info(f"GPU telemetry recovered (was: {_gpu_last_error})")
            _gpu_last_error = None
        return
    now = time.monotonic()
    if error != _gpu_last_error or now - _gpu_last_error_logged >= _GPU_ERROR_RELOG_SECS:
        logger.error(f"GPU telemetry unavailable: {error}", exc_info=exc)
        _gpu_last_error = error
        _gpu_last_error_logged = now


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


def _gpu_unavailable(stage: str, exc: Optional[BaseException] = None,
                     message: Optional[str] = None) -> Dict:
    if message is None:
        # /status and /health return this without credentials (#434): fixed words
        # and the error's class, never its text, which is in the traceback logged below.
        if isinstance(exc, getattr(pynvml, "NVMLError", ())):
            code = getattr(exc, "value", None)
            number = "" if code is None else f", NVML code {code}"
            message = (f"{_NVML_CAUSES.get(code, 'NVIDIA driver error')} "
                       f"({type(exc).__name__}{number}); see the loadout-manager log")
        else:
            message = f"{type(exc).__name__} (see the loadout-manager log)"
    error = f"{stage}: {message}"[:300]
    _log_gpu_telemetry(error, exc)
    return {"available": False, "gpus": [], "error": error}


def read_gpu_telemetry() -> Dict:
    """Read raw per-GPU metrics from NVML.

    Returns {"available": bool, "gpus": [...], "error": str | None}. When NVML
    cannot be initialised, enumerated or queried, `available` is False, `gpus`
    is [] and `error` says why. Zero visible devices is also reported as
    unavailable: on this workstation it means the container cannot see the GPUs.
    `power_w` is None when the power sensor is unsupported (unknown, not 0 W).
    `power_limit_w` is the card's power limit (nvidia-smi power.limit), None
    when the driver reports none.
    `name` is the model NVML reports ("NVIDIA RTX A5500"), None when it cannot be
    read.

    Units: `vram_used_gb`, `vram_total_gb` and `vram_free_gb` are GiB
    (bytes / 1024**3, rounded to 0.1) despite the `_gb` in their names, which
    are kept because the UI and API clients read them. Label them GiB when
    showing them. `vram_*_bytes` are the unrounded byte counts.
    """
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
        gpus = []
        for i in range(count):
            stage = f"query GPU {i}"
            handle = pynvml.nvmlDeviceGetHandleByIndex(i)
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            util = pynvml.nvmlDeviceGetUtilizationRates(handle)
            temp = pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
            try:
                power_w = round(pynvml.nvmlDeviceGetPowerUsage(handle) / 1000, 1)
            except Exception as e:
                _warn_occasionally(f"Power of GPU {i} is unknown", e)
                power_w = None
            try:
                limit_mw = pynvml.nvmlDeviceGetPowerManagementLimit(handle)
                power_limit_w = round(limit_mw / 1000, 1) if limit_mw > 0 else None
            except Exception as e:
                _warn_occasionally(f"Power limit of GPU {i} is unknown", e)
                power_limit_w = None
            try:
                _pci = pynvml.nvmlDeviceGetPciInfo(handle)
                bus_id = _pci.busId.decode() if isinstance(_pci.busId, bytes) else _pci.busId
            except Exception as e:
                _warn_occasionally(f"PCI bus id of GPU {i} is unknown", e)
                bus_id = None
            try:
                name = pynvml.nvmlDeviceGetName(handle)
                if isinstance(name, bytes):  # nvidia-ml-py < 12 returned bytes
                    name = name.decode("utf-8", errors="ignore")
            except Exception as e:
                _warn_occasionally(f"Name of GPU {i} is unknown", e)
                name = None
            gpus.append({
                "index": i,
                "name": name,
                "vram_used_gb": round(mem.used / 1024**3, 1),
                "vram_total_gb": round(mem.total / 1024**3, 1),
                "vram_free_gb": round(mem.free / 1024**3, 1),
                # unrounded, for GET /metrics (Prometheus wants base units)
                "vram_used_bytes": int(mem.used),
                "vram_total_bytes": int(mem.total),
                "utilization_pct": util.gpu,
                "temp_c": temp,
                "power_w": power_w,
                "power_limit_w": power_limit_w,
                "bus_id": bus_id,
            })
    except Exception as e:
        return _gpu_unavailable(stage, e)
    finally:
        try:
            pynvml.nvmlShutdown()
        except Exception as e:
            _warn_occasionally("nvmlShutdown failed", e)

    _log_gpu_telemetry(None)
    return {"available": True, "gpus": gpus, "error": None}


def _telemetry_ttl() -> float:
    """Seconds one NVML read is reused by cached_gpu_telemetry()
    (LOADOUT_GPU_TELEMETRY_TTL, default 1.5; 0 turns the cache off)."""
    try:
        return max(0.0, float(os.getenv("LOADOUT_GPU_TELEMETRY_TTL", "1.5")))
    except ValueError:
        return 1.5


_telemetry_cache = TTLCache(_telemetry_ttl)


def cached_gpu_telemetry() -> Dict:
    """read_gpu_telemetry(), reused for up to LOADOUT_GPU_TELEMETRY_TTL seconds.

    For polled, display-only readers. Anything that decides whether VRAM is
    free (the activation gates) calls read_gpu_telemetry() for a fresh read.
    Blocking on a cache miss; async callers use asyncio.to_thread. Returns a
    copy the caller may annotate."""
    return copy.deepcopy(_telemetry_cache.get(read_gpu_telemetry))


def process_vram_gb(gpu_index: int, pid: int) -> Optional[float]:
    """GiB of VRAM the process `pid` (a HOST pid, e.g. docker's State.Pid) holds
    on GPU `gpu_index`, from NVML's per-process list; None when it cannot be
    told: NVML unavailable, the pid is not listed (the driver reports host pids,
    but a container without pid=host can see a list it cannot match), or the
    driver does not expose per-process memory. None means "unknown", never 0.
    Blocking; call from a worker thread."""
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
