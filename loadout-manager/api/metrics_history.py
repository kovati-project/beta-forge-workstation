"""Metric history for the Monitor page, read from Prometheus.

  GET /api/metrics/gpu/history?range=1h|4h|8h|12h|24h
  GET /api/metrics/system/history?range=1h|4h|8h|12h|24h

The browser never talks to Prometheus. Each endpoint runs a fixed, allow-listed
set of `query_range` queries (the query text is built here from constants; no
caller input reaches PromQL) and returns one line per GPU / mount point.

* The range is one of RANGES and the step is fixed per range, so a series is at
  most 289 points however Prometheus is configured.
* Every upstream call has a timeout. When no metric has data (Prometheus cannot be
  reached, answers with errors, or has none), the response is 503
  {"detail": {"message": ...}} (until #289 it was 200 {"available": false,
  "reason": ...}). When only some queries fail, those metrics carry `error`.
  Nothing is filled in or made up.
* Because the data comes from Prometheus (dcgm-exporter every 5 s, 90 days of
  retention, docker/compose.monitoring.yml), history exists for times when the
  Monitor page was closed and survives a loadout-manager restart.

Access: deliberately NOT in api/access.py OPEN_READ_PATHS. The live endpoints
next to it are open because the dashboard polls them before sign-in; history is
only read by the Monitor page, which already needs credentials for /api/alerts.
"""

import asyncio
import logging
import math
import re
import time
from typing import Any, Dict, List, Literal, Optional, Tuple

import httpx
from fastapi import APIRouter, Query

try:
    from config import PROMETHEUS_URL
except ImportError:
    from ..config import PROMETHEUS_URL

from .errors import unavailable
from .gpu import cached_gpu_telemetry

router = APIRouter()
logger = logging.getLogger(__name__)

# range -> (span seconds, step seconds). 120 to 288 points per series.
RANGES: Dict[str, Tuple[int, int]] = {
    "1h":  (3600,  30),
    "4h":  (14400, 60),
    "8h":  (28800, 120),
    "12h": (43200, 180),
    "24h": (86400, 300),
}
RangeName = Literal["1h", "4h", "8h", "12h", "24h"]

# Both per query: the connect and each read, and a ceiling for all of it.
QUERY_TIMEOUT_S = 5.0
REQUEST_TIMEOUT_S = 10.0
# Never relay more series than this per metric. The chart has four line colours
# (4 GPUs; the first four mount points by name, "/" first).
MAX_SERIES = 4

# Reference lines. Each value is the one in configs/prometheus/alerts.yml
# (tests/test_metrics_history.py parses that file and fails if they drift).
# Power is not here: alerts.yml deliberately has no power alert (a busy card sits
# at its limit), and the line is the limit NVML reports (_power_thresholds).
GPU_THRESHOLDS: Dict[str, List[Dict[str, Any]]] = {
    "temperature": [
        {"value": 83, "label": "GPUHighTemperature 83 °C", "severity": "warning"},
        {"value": 90, "label": "GPUCriticalTemperature 90 °C", "severity": "critical"},
    ],
}
SYSTEM_THRESHOLDS: Dict[str, List[Dict[str, Any]]] = {
    "ram": [{"value": 90, "label": "SystemMemoryLow (under 10% available)", "severity": "warning"}],
    "storage": [{"value": 90, "label": "FilesystemCritical 90%", "severity": "critical"}],
}

_FS = 'fstype=~"ext4|xfs"'   # the same filesystems the FilesystemCritical alert watches


def _spec(query: str, unit: str, agg: str, label: str,
          group: Optional[str] = None, scale: float = 1.0) -> Dict[str, Any]:
    """`query` may use {step} (seconds) and {rate_window} (seconds, at least 60)."""
    return {"query": query, "unit": unit, "agg": agg, "label": label,
            "group": group, "scale": scale}


# Every query aggregates away everything but the identifying label (`by (gpu)`,
# `by (mountpoint)`, or a single series). dcgm-exporter also labels each sample
# with Hostname/UUID/..., and those change when the container is recreated, so
# without the aggregation a window spanning a recreate has two series per GPU.
#
# DCGM reports framebuffer in MiB (scale 1/1024 gives GiB, the unit the live
# /api/metrics/gpu uses). Aggregation is per step window: avg for rates of work,
# max for the values you want a spike to show up in.
GPU_METRICS: Dict[str, Dict[str, Any]] = {
    "utilization": _spec("avg by (gpu) (avg_over_time(DCGM_FI_DEV_GPU_UTIL[{step}s]))",
                         "%", "avg", "Utilization", group="gpu"),
    "vram_used":   _spec("max by (gpu) (max_over_time(DCGM_FI_DEV_FB_USED[{step}s]))",
                         "GiB", "max", "VRAM used", group="gpu", scale=1 / 1024),
    "temperature": _spec("max by (gpu) (max_over_time(DCGM_FI_DEV_GPU_TEMP[{step}s]))",
                         "°C", "max", "Temperature", group="gpu"),
    "power":       _spec("avg by (gpu) (avg_over_time(DCGM_FI_DEV_POWER_USAGE[{step}s]))",
                         "W", "avg", "Power draw", group="gpu"),
}

# node-exporter. `group=None`: one series for the whole host, keyed "host".
SYSTEM_METRICS: Dict[str, Dict[str, Any]] = {
    # Idle as a share of all CPU time counted in the same window, not of the window's
    # length: beside a gap only part of the window has samples, and the rest would
    # count as load (configs/prometheus/tests/history_test.yml).
    "cpu":     _spec('100 * (1 - sum(rate(node_cpu_seconds_total{mode="idle"}[{rate_window}s]))'
                     " / sum(rate(node_cpu_seconds_total[{rate_window}s])))",
                     "%", "avg", "CPU"),
    "ram":     _spec("100 * max(1 - min_over_time(node_memory_MemAvailable_bytes[{step}s])"
                     " / node_memory_MemTotal_bytes)",
                     "%", "max", "RAM"),
    "storage": _spec(f"100 * max by (mountpoint) (1 - node_filesystem_avail_bytes{{{_FS}}}"
                     f" / node_filesystem_size_bytes{{{_FS}}})",
                     "%", "max", "Storage", group="mountpoint"),
}

_GPU_INDEX = re.compile(r"^\d{1,2}$")


class PrometheusUnavailable(Exception):
    """Prometheus could not give a usable answer. str() is the reason shown to the user."""


def _now() -> float:
    return time.time()


def _series_key(metric: Dict[str, str], group: Optional[str]) -> Optional[str]:
    if group is None:
        return "host"
    value = metric.get(group)
    if not isinstance(value, str) or not value:
        return None
    if group == "gpu":
        return value if _GPU_INDEX.fullmatch(value) else None
    return value[:64]


def _points(values: Any, scale: float) -> List[List[float]]:
    out: List[List[float]] = []
    for item in values or []:
        try:
            ts, raw = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if not (math.isfinite(ts) and math.isfinite(raw)):   # Prometheus can say "NaN"
            continue
        out.append([int(ts), round(raw * scale, 2)])
    return out


def _parse_matrix(body: Any, spec: Dict[str, Any]) -> Tuple[Dict[str, List[List[float]]], List[str]]:
    """(series, the keys left out because of MAX_SERIES)."""
    if not isinstance(body, dict):
        raise PrometheusUnavailable("Prometheus returned an unexpected response")
    if body.get("status") != "success":
        raise PrometheusUnavailable(
            f"Prometheus query failed ({body.get('errorType') or 'error'})")
    data = body.get("data")
    if not isinstance(data, dict) or data.get("resultType") != "matrix":
        raise PrometheusUnavailable("Prometheus returned an unexpected response")
    series: Dict[str, List[List[float]]] = {}
    for item in data.get("result") or []:
        key = _series_key(item.get("metric") or {}, spec["group"])
        if key is None:
            continue
        points = _points(item.get("values"), spec["scale"])
        if not points:
            continue
        if key in series:
            # Same line under another label set (the queries aggregate these away,
            # so this is only a guard): join them by time, first sample wins.
            merged = {p[0]: p for p in points}
            merged.update({p[0]: p for p in series[key]})
            points = [merged[t] for t in sorted(merged)]
        series[key] = points
    keys = sorted(series, key=lambda k: (not k.isdigit(), int(k) if k.isdigit() else 0, k))
    return {k: series[k] for k in keys[:MAX_SERIES]}, keys[MAX_SERIES:]


async def _query_range(client: httpx.AsyncClient, spec: Dict[str, Any],
                       start: int, end: int, step: int) -> Tuple[Dict[str, List[List[float]]], List[str]]:
    # str.replace, not format(): the queries contain PromQL braces
    query = (spec["query"].replace("{step}", str(step))
             .replace("{rate_window}", str(max(step, 60))))
    try:
        r = await client.get(
            f"{PROMETHEUS_URL}/api/v1/query_range",
            params={"query": query, "start": start, "end": end, "step": step})
    except httpx.TimeoutException:
        raise PrometheusUnavailable("Prometheus timed out")
    except httpx.HTTPError as e:
        raise PrometheusUnavailable(f"Prometheus is unreachable ({type(e).__name__})")
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code != 200 and not (isinstance(body, dict) and body.get("status") == "error"):
        raise PrometheusUnavailable(f"Prometheus returned HTTP {r.status_code}")
    return _parse_matrix(body, spec)


async def _answer(client: httpx.AsyncClient, spec: Dict[str, Any], start: int, end: int,
                  step: int, what: str) -> Dict[str, Any]:
    """{series, not_shown, error} of one metric. Never raises: a query that fails
    must not take the other graphs with it."""
    try:
        series, not_shown = await asyncio.wait_for(
            _query_range(client, spec, start, end, step), timeout=REQUEST_TIMEOUT_S)
        return {"series": series, "not_shown": not_shown, "error": None}
    except PrometheusUnavailable as e:
        error = str(e)
    except asyncio.TimeoutError:
        error = "Prometheus timed out"
    except Exception as e:   # a failure here must degrade to "unavailable", not a 500
        logger.warning("%s history query failed: %s", what, e)
        error = f"Prometheus query failed ({type(e).__name__})"
    return {"series": {}, "not_shown": [], "error": error}


async def _history(range_name: str, metrics: Dict[str, Dict[str, Any]],
                   thresholds: Dict[str, List[Dict[str, Any]]], what: str) -> Dict[str, Any]:
    span, step = RANGES[range_name]
    end = int(_now())
    start = end - span
    try:
        client = httpx.AsyncClient(timeout=QUERY_TIMEOUT_S)
    except Exception as e:   # e.g. a malformed proxy variable
        logger.warning("%s history: no HTTP client: %s", what, type(e).__name__)
        raise unavailable(f"Prometheus query failed ({type(e).__name__})")
    async with client:
        answers = await asyncio.gather(*(_answer(client, spec, start, end, step, what)
                                         for spec in metrics.values()))
    if not any(a["series"] for a in answers):
        failed = next((a["error"] for a in answers if a["error"]), None)
        raise unavailable(failed or f"Prometheus has no {what} data for the last {range_name}")

    return {
        "available": True,
        "range": range_name,
        "step": step,
        "start": start,
        "end": end,
        "metrics": {
            name: {
                "label": spec["label"],
                "unit": spec["unit"],
                "agg": spec["agg"],
                "thresholds": thresholds.get(name, []),
                **answer,
            }
            for (name, spec), answer in zip(metrics.items(), answers)
        },
    }


def _power_thresholds(charted: List[str]) -> List[Dict[str, Any]]:
    """The power limit of the GPUs in the chart, as one line. None when they
    differ or one of them has no reading: a line would be wrong for some card."""
    limits = {str(g["index"]): g["power_limit_w"] for g in cached_gpu_telemetry()["gpus"]}
    found = {limits.get(key) for key in charted}
    if len(found) != 1 or None in found:
        return []
    limit = found.pop()
    return [{"value": limit, "label": f"Power limit {limit:g} W", "severity": "info"}]


@router.get("/metrics/gpu/history")
async def get_gpu_history(range: RangeName = Query("1h")) -> Dict[str, Any]:
    """Utilization, VRAM, temperature and power per GPU over the last `range`.

    `metrics.<name>.series` maps a GPU index ("0".."3") to [[unix_seconds, value], ...].
    Points are missing where Prometheus has no sample (scrape gaps); the series
    are not interpolated. A metric whose query failed has no series and its reason in
    `error`; only when none has data is the answer a 503. `not_shown` lists the series
    left out beyond MAX_SERIES. The power reference line is the limit NVML reports now,
    and is left out unless every GPU in that chart has the same one.
    """
    result = await _history(range, GPU_METRICS, GPU_THRESHOLDS, "GPU")
    power = result["metrics"]["power"]
    power["thresholds"] = await asyncio.to_thread(_power_thresholds, list(power["series"]))
    return result


@router.get("/metrics/system/history")
async def get_system_history(range: RangeName = Query("1h")) -> Dict[str, Any]:
    """CPU, RAM and storage (percent) over the last `range`, from node-exporter.

    CPU and RAM are one series keyed "host"; storage has one per mount point.
    `error` and `not_shown` as in /metrics/gpu/history.
    """
    return await _history(range, SYSTEM_METRICS, SYSTEM_THRESHOLDS, "system")
