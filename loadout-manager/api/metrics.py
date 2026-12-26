"""Metrics and monitoring API endpoints."""

import asyncio
import logging
import math
import time
from typing import Dict, Optional, Tuple
import httpx
import psutil
from fastapi import APIRouter

try:
    from config import PROMETHEUS_URL
except ImportError:
    from ..config import PROMETHEUS_URL
from . import runtime
from .env_number import env_number
from .errors import unavailable
from .gpu import cached_gpu_telemetry
from .log_limit import warn_occasionally

router = APIRouter()
logger = logging.getLogger(__name__)

# Prime psutil's CPU counters once at import, so the first /metrics/system
# request (interval=None, usage since the last call) reports a real value
# instead of 0.0. Each later request reports usage since the previous one.
psutil.cpu_percent(percpu=True)


def _read_gpus() -> Tuple[Dict[int, Dict], Optional[str]]:
    """Read NVML via the shared reader (api/gpu.py), reused for a second or
    two; blocking on a miss, so async callers use asyncio.to_thread (#274). Returns ({gpu_index: metrics}, error).

    error is None when the GPUs were read; otherwise the reader's error string
    and the dict is empty.
    """
    telemetry = cached_gpu_telemetry()
    gpus = {
        g["index"]: {
            "vram_used_gb":  g["vram_used_gb"],
            "vram_total_gb": g["vram_total_gb"],
            "utilization":   g["utilization_pct"],
            "temp":          g["temp_c"],
            "power_w":       g["power_w"],
        }
        for g in telemetry["gpus"]
    }
    return gpus, telemetry["error"]


def _nvml_gpu_vram_used_gb() -> Optional[float]:
    """Return total VRAM used (GiB) across all GPUs, or None when unavailable."""
    gpus, _ = _read_gpus()
    if not gpus:
        return None
    return round(sum(g["vram_used_gb"] for g in gpus.values()), 1)


@router.get("/metrics/gpu")
async def get_gpu_metrics() -> Dict:
    """Per-GPU live telemetry: VRAM, utilization, temp, power.

    History lives in GET /api/metrics/gpu/history (Prometheus, api/metrics_history.py).

    `vram_used_gb` and `vram_total_gb` are GiB (2**30 bytes) despite the names.

    Top-level `available` says whether NVML telemetry could be read. When it
    could not, `error` says why and every GPU reports null metrics rather than
    zeros.
    """
    gpus, error = await asyncio.to_thread(_read_gpus)
    result: Dict = {}

    # The GPUs NVML reported; when it could not be read, the slots the
    # Monitor page expects (LOADOUT_GPU_SLOTS, default 4) with null metrics.
    # A fixed range(4) hid a 5th GPU and invented slots on a smaller box (#289).
    slots = sorted(gpus) if gpus else range(env_number("LOADOUT_GPU_SLOTS", 4, minimum=1,
                                                       maximum=64, integer=True))
    for i in slots:
        g = gpus.get(i)
        if g is not None:
            result[f"GPU{i}"] = {
                **g,
                "active":       g["utilization"] > 5 or g["vram_used_gb"] > 2.0,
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
                "active":        False,
            }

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
    them. Label them GiB and TiB when showing them.
    """
    vm = psutil.virtual_memory()

    # Storage: prefer /data (mounted data volume), fall back to root
    try:
        disk = psutil.disk_usage("/data")
    except Exception as e:
        if not isinstance(e, FileNotFoundError):    # no /data is expected outside the box
            warn_occasionally(logger, "Cannot read the usage of /data (%s); the storage figures "
                              "are those of the root filesystem", type(e).__name__)
        disk = psutil.disk_usage("/")

    vram_used_gb = await asyncio.to_thread(_nvml_gpu_vram_used_gb)

    # No sampling window: interval=None reports usage since the last call (the
    # counters were primed at import), so the async handler never stalls the
    # event loop. The overall load is the mean of the cores (the value
    # psutil.cpu_percent() gives).
    cores = [round(c, 1) for c in psutil.cpu_percent(interval=None, percpu=True)]
    cpu_load = round(sum(cores) / len(cores), 1) if cores else None

    return {
        "uptime_seconds":  int(time.time() - psutil.boot_time()),
        "cpu_load_pct":    cpu_load,
        "cpu_cores":       cores,         # per-core percent, for the Monitor heatmap
        "ram_used_gb":     round(vm.used  / 1024 ** 3, 1),   # GiB
        "ram_total_gb":    round(vm.total / 1024 ** 3, 1),   # GiB
        "vram_used_gb":    vram_used_gb,  # GiB; None when NVML telemetry unavailable
        "storage_used_tb": round(disk.used  / 1024 ** 4, 2),  # TiB
        "storage_used_pct": round(disk.percent, 1),
    }


async def _prometheus_scalar(query: str) -> float:
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            r = await client.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query})
            data = r.json()
            if data.get("data", {}).get("result"):
                return float(data["data"]["result"][0]["value"][1])
    except Exception:
        pass
    return 0.0


async def _instant_by_name(client: httpx.AsyncClient, query: str) -> Dict[str, float]:
    """{container name: value} for a Prometheus instant query. Raises on any failure."""
    r = await client.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query})
    r.raise_for_status()
    body = r.json()
    if body.get("status") != "success":
        raise ValueError(f"Prometheus query failed ({body.get('errorType') or 'error'})")
    out: Dict[str, float] = {}
    for item in body["data"]["result"]:
        name = (item.get("metric") or {}).get("name") or "unknown"
        value = float(item["value"][1])
        if math.isfinite(value):
            out[name] = value
    return out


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
    """
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            memory = await _instant_by_name(
                client, 'max by (name) (container_memory_usage_bytes{name!=""})')
            try:   # percent of one core over the last minute
                cpu: Optional[Dict[str, float]] = await _instant_by_name(
                    client,
                    '100 * sum by (name) (rate(container_cpu_usage_seconds_total{name!=""}[1m]))')
            except Exception as e:
                logger.warning("Container CPU query failed: %s", e)
                cpu = None
    except Exception as e:
        logger.warning("Container metrics query failed: %s", e)
        raise unavailable(
            f"Prometheus could not be queried for container metrics ({type(e).__name__})")

    try:
        # Only the containers Prometheus reported are looked up: inspecting
        # every container on the host cost one Docker API call each.
        states: Optional[Dict[str, Dict]] = await runtime.container_states(set(memory))
    except runtime.DockerUnavailable as e:
        logger.warning("Container restart counts unavailable: %s", e)
        states = None

    containers = []
    for name, mem_bytes in memory.items():
        st = (states or {}).get(name) or {}
        containers.append({
            "name": name,
            "memory_mb": round(mem_bytes / 1024 ** 2, 1),    # MiB
            "cpu_percent": round(cpu[name], 1) if cpu is not None and name in cpu else None,
            "restarts": st.get("restarts"),
            "oom_killed": st.get("oom_killed"),
        })
    return {"available": True, "containers": containers}
