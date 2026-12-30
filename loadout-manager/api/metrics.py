"""Metrics and monitoring API endpoints."""

import asyncio
import logging
import math
import time
from typing import Dict, List, Optional, Tuple
import httpx
import psutil
from fastapi import APIRouter

try:
    from config import PROMETHEUS_URL
except ImportError:
    from ..config import PROMETHEUS_URL
from . import operations, runtime
from .env_number import env_number
from .errors import unavailable
from .gpu import cached_gpu_telemetry
from .log_limit import warn_occasionally
from .upstream import SSL_CONTEXT, PrometheusUnavailable, ask_prometheus, no_answer

router = APIRouter()
logger = logging.getLogger(__name__)

# One CPU reading for all clients. psutil (interval=None) measures since the
# previous call, so a client polling a moment after another would get a few
# milliseconds of noise: a reading this young is handed out again.
_CPU_REUSE_SECONDS = 1.0
# With nobody polling, "since the previous call" keeps growing and stops being
# the current load: from this age on, take a new short sample instead.
_CPU_STALE_SECONDS = 30.0
_CPU_SAMPLE_SECONDS = 0.2
_cpu_lock = asyncio.Lock()
_cpu_reading: Optional[Tuple[float, List[float]]] = None   # (time.monotonic(), per core)


async def _cpu_percent_per_core() -> List[float]:
    """Per-core CPU load in percent, shared by all requests.

    Covers the time since the previous reading, or a sample of
    _CPU_SAMPLE_SECONDS for the first one and after a pause. Keep the psutil
    calls on the event loop: psutil remembers its previous call per thread.
    """
    global _cpu_reading
    async with _cpu_lock:           # requests that arrive together measure once
        age = None if _cpu_reading is None else time.monotonic() - _cpu_reading[0]
        if age is not None and age < _CPU_REUSE_SECONDS:
            return _cpu_reading[1]
        if age is None or age >= _CPU_STALE_SECONDS:
            psutil.cpu_percent(interval=None, percpu=True)     # starts the sample
            await asyncio.sleep(_CPU_SAMPLE_SECONDS)           # the loop keeps serving
        cores = psutil.cpu_percent(interval=None, percpu=True)
        _cpu_reading = (time.monotonic(), cores)
        return cores


def _read_gpus() -> Tuple[Dict[int, Dict], Optional[str], Dict[int, str]]:
    """Read NVML via the shared reader (api/gpu.py), reused for a second or
    two; blocking on a miss, so async callers use asyncio.to_thread (#274).
    Returns ({gpu_index: metrics}, error, {gpu_index: why it cannot be read}).

    error is None when the GPUs were read; otherwise the reader's error string
    and the dict is empty.
    """
    telemetry = cached_gpu_telemetry()
    unreadable = {u["index"]: u["error"] for u in telemetry["unreadable"]}
    gpus = {
        g["index"]: {
            "vram_used_gb":  g["vram_used_gb"],
            "vram_total_gb": g["vram_total_gb"],
            "utilization":   g["utilization_pct"],
            "temp":          g["temp_c"],
            "power_w":       g["power_w"],
            "power_limit_w": g["power_limit_w"],
        }
        for g in telemetry["gpus"]
    }
    return gpus, telemetry["error"], unreadable


def _nvml_gpu_vram_used_gb() -> Optional[float]:
    """Return total VRAM used (GiB) across all GPUs, or None when it is unknown
    for one of them: a sum of the others would be too low."""
    gpus, _, unreadable = _read_gpus()
    if not gpus or unreadable:
        return None
    return round(sum(g["vram_used_gb"] for g in gpus.values()), 1)


@router.get("/metrics/gpu")
async def get_gpu_metrics() -> Dict:
    """Per-GPU live telemetry: VRAM, utilization, temp, power.

    History lives in GET /api/metrics/gpu/history (Prometheus, api/metrics_history.py).

    `vram_used_gb` and `vram_total_gb` are GiB (2**30 bytes) despite the names.

    Top-level `available` says whether NVML telemetry could be read. When it
    could not, `error` says why and every GPU reports null metrics rather than
    zeros. A single GPU that cannot be read has null metrics and an `error` of its
    own; `utilization` and `temp` are also null on a card that does not report them.
    """
    gpus, error, unreadable = await asyncio.to_thread(_read_gpus)
    result: Dict = {}

    # The GPUs NVML reported; when it could not be read, the slots the
    # Monitor page expects (LOADOUT_GPU_SLOTS, default 4) with null metrics.
    # A fixed range(4) hid a 5th GPU and invented slots on a smaller box (#289).
    slots = sorted({*gpus, *unreadable}) if gpus else range(env_number("LOADOUT_GPU_SLOTS", 4, minimum=1,
                                                       maximum=64, integer=True))
    for i in slots:
        g = gpus.get(i)
        if g is not None:
            result[f"GPU{i}"] = {
                **g,
                "active":       (g["utilization"] or 0) > 5 or g["vram_used_gb"] > 2.0,
            }
        else:
            # Keep the slot and keys so the Monitor page still renders; null
            # means "unknown" (the UI applies ?? fallbacks to these fields).
            result[f"GPU{i}"] = {
                "vram_used_gb":  None,
                "vram_total_gb": None,
                "utilization":   None,
                "temp":          None,
                "power_w":       None,
                "power_limit_w": None,
                "active":        False,
            }
            if i in unreadable:
                result[f"GPU{i}"]["error"] = unreadable[i]

    result["available"] = bool(gpus)
    if error is not None:
        result["error"] = error
    return result


@router.get("/metrics/system")
async def get_system_metrics() -> Dict:
    """System metrics via psutil + nvml. No Prometheus dependency.

    Units: `ram_used_gb`, `ram_total_gb` and `vram_used_gb` are GiB (bytes /
    1024**3) and `storage_used_tb` is TiB (bytes / 1024**4), despite the `_gb`
    and `_tb` in their names, which are kept because the UI and API clients read
    them. Label them GiB and TiB when showing them. The storage figures are the
    data disk's, null when it cannot be read.

    `cpu_load_pct` and `cpu_cores` are one reading shared by all clients, at most
    1 s old: the load since the reading before it, or over a 0.2 s sample when
    there was none in the last 30 s.
    """
    vm = psutil.virtual_memory()

    # The data disk as Operations reads it: /data itself is this container's own
    # filesystem, only folders below it are mounted from the host
    disk = await asyncio.to_thread(operations.read_disk)

    vram_used_gb = await asyncio.to_thread(_nvml_gpu_vram_used_gb)

    # The overall load is the mean of the same cores, so the two always agree.
    cores = [round(c, 1) for c in await _cpu_percent_per_core()]
    cpu_load = round(sum(cores) / len(cores), 1) if cores else None

    return {
        "uptime_seconds":  int(time.time() - psutil.boot_time()),
        "cpu_load_pct":    cpu_load,
        "cpu_cores":       cores,         # per-core percent, for the Monitor heatmap
        "ram_used_gb":     round(vm.used  / 1024 ** 3, 1),   # GiB
        "ram_total_gb":    round(vm.total / 1024 ** 3, 1),   # GiB
        "vram_used_gb":    vram_used_gb,  # GiB; None when NVML telemetry unavailable
        "storage_used_tb": round(disk["used"] / 1024 ** 4, 2) if disk else None,  # TiB
        "storage_used_pct": round(disk["used"] / disk["total"] * 100, 1) if disk else None,
    }


# One answer for all clients of the container list, as with the CPU reading above. A
# failure is handed out again too. The page asks every 15 s.
_CONTAINERS_REUSE_SECONDS = 5.0
_CONTAINERS_QUERY_SECONDS = 5.0     # for the whole answer to each query
_containers_reading: Optional[asyncio.Task] = None      # running, or the last one
_containers_read_at = 0.0                               # time.monotonic() at its end


async def _instant_by_name(client: httpx.AsyncClient, query: str) -> Dict[str, float]:
    """{container name: value} for a Prometheus instant query. Raises PrometheusUnavailable."""
    result = await ask_prometheus(client, f"{PROMETHEUS_URL}/api/v1/query", {"query": query},
                                  "vector", _CONTAINERS_QUERY_SECONDS)
    out: Dict[str, float] = {}
    try:
        for item in result:
            name = (item.get("metric") or {}).get("name") or "unknown"
            value = float(item["value"][1])
            if math.isfinite(value):
                out[name] = value
    except (AttributeError, KeyError, IndexError, TypeError, ValueError) as e:
        raise PrometheusUnavailable("Prometheus returned an unexpected response") from e
    return out


async def _query_containers() -> Tuple[Dict[str, float], Optional[Dict[str, float]]]:
    """(memory, cpu) by container name; cpu is None when only its query failed."""
    # connect: shorter than the whole, so that "unreachable" is not taken for "timed out"
    timeout = httpx.Timeout(_CONTAINERS_QUERY_SECONDS, connect=_CONTAINERS_QUERY_SECONDS * 0.6)
    async with httpx.AsyncClient(timeout=timeout, verify=SSL_CONTEXT) as client:
        memory, cpu = await asyncio.gather(
            _instant_by_name(client, 'max by (name) (container_memory_usage_bytes{name!=""})'),
            # percent of one core over the last minute
            _instant_by_name(
                client, '100 * sum by (name) (rate(container_cpu_usage_seconds_total{name!=""}[1m]))'),
            return_exceptions=True)
    if isinstance(memory, BaseException):
        raise memory
    if isinstance(cpu, BaseException):
        warn_occasionally(logger, "Container CPU query failed: %s", cpu)
        cpu = None
    return memory, cpu


async def _read_containers() -> Tuple[List[Dict], Optional[str]]:
    """(containers, None), or ([], why there are none)."""
    global _containers_read_at
    try:
        try:
            memory, cpu = await _query_containers()
        except Exception as e:
            if isinstance(e, PrometheusUnavailable):
                reason = str(e)
            else:
                logger.warning("Container metrics: %s: %s", type(e).__name__, e)
                reason = no_answer("Prometheus", e)
            warn_occasionally(logger, "Container metrics query failed: %s", reason)
            return [], reason
        try:
            # Only the containers Prometheus reported are looked up: inspecting
            # every container on the host cost one Docker API call each.
            states: Dict[str, Dict] = await runtime.container_states(set(memory))
        except runtime.DockerUnavailable as e:
            logger.warning("Container restart counts unavailable: %s", e)
            states = {}
        containers = []
        for name, mem_bytes in memory.items():
            st = states.get(name) or {}
            containers.append({
                "name": name,
                "memory_mb": round(mem_bytes / 1024 ** 2, 1),    # MiB
                "cpu_percent": round(cpu[name], 1) if cpu is not None and name in cpu else None,
                "restarts": st.get("restarts"),
                "oom_killed": st.get("oom_killed"),
            })
        return containers, None
    finally:
        _containers_read_at = time.monotonic()


async def _containers() -> Tuple[List[Dict], Optional[str]]:
    """_read_containers(), shared: requests that arrive while it runs wait for the same
    reading, and one that has just ended is handed out again."""
    global _containers_reading
    reading = _containers_reading
    if (reading is None or reading.get_loop() is not asyncio.get_running_loop()
            or (reading.done() and (reading.cancelled() or reading.exception() is not None
                or time.monotonic() - _containers_read_at >= _CONTAINERS_REUSE_SECONDS))):
        reading = _containers_reading = asyncio.create_task(_read_containers())
    return await asyncio.shield(reading)    # a client that leaves does not end it for the others


@router.get("/metrics/containers")
async def get_container_metrics() -> Dict:
    """Per-container memory and CPU (cAdvisor via Prometheus) plus restart count and
    OOM state (Docker).

    {"available": true, "containers": [{name, memory_mb, cpu_percent, restarts,
    oom_killed}]}. A field is null when its source did not answer (CPU: the CPU
    query failed; restarts / oom_killed: Docker unreachable or the container is not
    known to it); it is never filled with a default. Memory is the container list's
    source: when Prometheus cannot answer, 503 {"detail": {"message": ...}} (until
    #289, 200 {"available": false, "reason": ...}).

    `memory_mb` is MiB (bytes / 1024**2) despite the name.

    All clients share one reading, reused for _CONTAINERS_REUSE_SECONDS.
    """
    containers, reason = await _containers()
    if reason is not None:
        raise unavailable(reason)
    return {"available": True, "containers": containers}
