"""
Operations API - System maintenance, health checks, and runbook
Endpoints for diagnostics, backups, service control, and operations
"""

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
import logging
import asyncio
import httpx
import re
import shutil
import os
import tempfile
import json
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

try:
    import yaml
    _YAML_AVAILABLE = True
except ImportError:
    _YAML_AVAILABLE = False

try:
    from config import SERVICE_MAP, LOG_ONLY_SERVICES
except ImportError:
    from ..config import SERVICE_MAP, LOG_ONLY_SERVICES

from . import backup as backup_api
from . import db_gate
from . import optional_services  # DISABLED_SERVICES
from . import runtime
from . import service_locks
from . import secrets as secrets_api  # ENV_FILE, COMPOSE_DIR
from .assistant_providers import _echo_forms, _url_secrets
from .envfile import read_env
from .errors import DOCKER_UNAVAILABLE, unavailable
from .gpu import read_gpu_telemetry
from .url_mask import misread_userinfo

router = APIRouter(tags=["operations"])

# Paths whose filesystem the diagnostics report capacity for. /data itself is a
# directory in the container's own filesystem; /data/models is the bind mount
# of the host's data disk (docker/compose.loadout.yml), so it is tried first.
DATA_PROBE_PATHS = ("/data/models", "/data")

DISK_FULL_PERCENT = 90   # same threshold as the Storage Capacity diagnostic


def _read_uptime() -> Optional[int]:
    """Seconds since boot (the kernel's, shared with the host), None if unreadable."""
    try:
        with open("/proc/uptime") as f:
            return int(float(f.read().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def _read_disk() -> Optional[Dict]:
    """Capacity of the data disk, None if it cannot be read. Uses statvfs
    directly, not a `df` subprocess, so it cannot block or hang the event loop."""
    data_dir = next((p for p in DATA_PROBE_PATHS if os.path.isdir(p)), DATA_PROBE_PATHS[-1])
    try:
        usage = shutil.disk_usage(data_dir)
    except OSError:
        return None
    if not usage.total:
        return None
    return {"path": data_dir, "total": usage.total, "used": usage.used}


@router.get("/operations/health")
async def system_health():
    """System health, from what can be measured here.

    ``status`` is "healthy" only when the data disk could be read and is under
    90% full and the Docker daemon answers. It is "degraded" when one of those
    fails (``reasons`` says which) and "unknown" when the disk could not be
    read and nothing else is wrong. A figure that cannot be read is null, never
    0.
    """
    uptime_sec, disk = await asyncio.gather(
        asyncio.to_thread(_read_uptime), asyncio.to_thread(_read_disk))

    reasons: List[str] = []
    unknown: List[str] = []
    try:
        await runtime.docker_version()
    except runtime.DockerUnavailable as e:
        reasons.append(f"Docker daemon unavailable: {e}")
    if disk is None:
        unknown.append("data disk could not be read")
        disk_percent = None
    else:
        disk_percent = round(disk["used"] / disk["total"] * 100, 1)
        if disk_percent >= DISK_FULL_PERCENT:
            reasons.append(f"data disk {disk_percent}% full")

    status = "degraded" if reasons else ("unknown" if unknown else "healthy")
    return {
        "status": status,
        "reasons": reasons + unknown,
        "timestamp": datetime.utcnow().isoformat(),
        "uptime_seconds": uptime_sec,
        "disk_path": disk["path"] if disk else None,
        "disk_total_gb": round(disk["total"] / 1e9, 2) if disk else None,
        "disk_used_gb": round(disk["used"] / 1e9, 2) if disk else None,
        "disk_percent": disk_percent,
    }

@router.get("/operations/services")
async def service_status():
    """Status of every service defined in the compose files, from Docker.

    Each service is what Docker reports for its container (running, exited,
    restarting, ...) or ``not_deployed`` when it was never created on this host.
    When Docker cannot be queried nothing is guessed: 503
    ``{"detail": {"message": ...}}`` (until #289, 200 ``{"available": false}``).
    """
    catalog = runtime.compose_catalog()
    try:
        states = await runtime.container_states()
    except runtime.DockerUnavailable as e:
        # The Docker error can name the socket path: log it, answer fixed text (#364).
        logger.warning("Service status: Docker unavailable: %s", e)
        raise unavailable(DOCKER_UNAVAILABLE)

    services = [{
        "name": s["name"],
        "container": s["container"],
        "compose_file": s["compose_file"],
        "port": s["port"],
        "ports": s["ports"],
        "profiles": s["profiles"],
        # GPU services belong to the loadout: POST /operations/restart-service refuses them.
        "gpu": runtime.is_gpu_service(s),
        **runtime.service_status(s, states),
    } for s in catalog]
    return {
        "available": True,
        "services": services,
        "total": len(services),
        "running": len([s for s in services if s["status"] == "running"]),
        "timestamp": datetime.utcnow().isoformat(),
    }

@router.post("/operations/backup")
async def trigger_backup():
    """Run a backup now: the same run as POST /api/backup/run (scripts/backup.sh in
    a helper container), with the same SSE stream, 409 while one is running and
    503 when the host repo path is unknown.

    There is one kind of backup (``backup.sh all``: volumes, service data,
    Postgres dumps and configs; not model weights), so the old ``backup_type``
    parameter is gone. The stream ends with "Backup complete" or "Backup failed".
    """
    return await backup_api.run_backup_now()


class RestartRequest(BaseModel):
    service: Optional[str] = None


# Recreating loadout-manager from inside itself kills the compose process
# together with the container, so the new one is never created.
SELF_SERVICE = "loadout-manager"
_restart_lock = asyncio.Lock()
# config.LOG_ONLY_SERVICES by container name, which is what the catalog has
_LOG_ONLY_CONTAINERS = {SERVICE_MAP[n]: why for n, why in LOG_ONLY_SERVICES.items()}


@router.post("/operations/restart-service")
async def restart_service(
    body: Optional[RestartRequest] = None,
    service: Optional[str] = Query(None),
) -> Dict:
    """Recreate one service's container (`up -d --force-recreate --no-deps`).
    A database container (db_gate.REPORT_ONLY) is restarted as it is instead
    (`docker restart`), never recreated (#233); the response then has a ``note``.

    ``service`` is a compose service or container name, in the JSON body (what
    the UI sends) or as a query parameter. Recreate rather than `restart`, so a
    changed image or docker/.env value is picked up. Refused with 409:

    * GPU services (profiles.yaml ``gpu_assignment`` or compose ``device_ids``):
      the loadout decides what holds the GPUs; activate a loadout instead.
    * loadout-manager itself (it cannot recreate its own container).
    * a service the host opted out of (DISABLED_SERVICES).
    * a service with no container on this host (never deployed): nothing to restart.
    * a service whose database or Redis is not running and healthy.
    * a log-only service (config.LOG_ONLY_SERVICES) that is not running or
      restarting: restarting one in place is allowed, starting one is not.
    * a service another action is running on (api/service_locks.py).

    404 for a name that is not in the compose files, 502 when compose fails or
    the container is not running afterwards.
    """
    name = ((body.service if body and body.service else service) or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="service is required")
    entry = runtime.find_service(name)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{name!r} is not a service in the compose files")
    label = entry["name"]
    if label == SELF_SERVICE or entry["container"] == SELF_SERVICE:
        raise HTTPException(
            status_code=409,
            detail=f"{SELF_SERVICE} cannot recreate itself from the API (the container would be "
                   f"removed with the request). On the host: docker compose -f "
                   f"docker/{entry['compose_file']} up -d --force-recreate {label}")
    # a recreate creates and starts it
    optional_services.refuse_if_opted_out(secrets_api.ENV_FILE, label)
    if runtime.is_gpu_service(entry):
        names = {entry["name"], entry["container"]}
        loadouts = [n for n, p in runtime.load_profiles().items()
                    if names & set(p.get("gpu_assignment") or {})]
        hint = (f"Activate one of: {', '.join(loadouts)}." if loadouts
                else "Activate a loadout that includes it.")
        raise HTTPException(
            status_code=409,
            detail=f"{label} is a GPU service, owned by the active loadout; restarting it on its own "
                   f"can contend for VRAM. {hint}")

    # Recreate and verify run as a task of their own (service_locks.run): if the
    # client goes away mid-request (recreating Caddy drops the very connection the
    # UI uses) the recreate still finishes instead of being cancelled half way.
    return await service_locks.run("a restart", entry["container"],
                                   lambda: _restart(entry), name=label)


async def _restart(entry: Dict) -> Dict:
    label = entry["name"]
    try:
        before = runtime.service_status(entry, await runtime.container_states())
    except runtime.DockerUnavailable as e:
        logger.error("Docker unavailable: %s", e)
        raise HTTPException(status_code=503, detail="Docker not available")
    if before["status"] == runtime.NOT_DEPLOYED:
        raise HTTPException(status_code=409,
                            detail=f"{label} has no container on this host (not deployed); "
                                   f"there is nothing to restart")
    log_only = _LOG_ONLY_CONTAINERS.get(entry["container"])
    if log_only and before["status"] not in ("running", "restarting"):
        raise HTTPException(status_code=409,
                            detail=f"{label} is {before['status']} and is not started from here: "
                                   f"{log_only}.")
    return await _recreate_and_verify(entry, before["status"])


async def _recreate_and_verify(entry: Dict, previous_status: str) -> Dict:
    label = entry["name"]
    profile = entry["profiles"][0] if entry["profiles"] else None
    database = db_gate.is_database(entry["compose_file"], label)
    if database:
        argv = ["docker", "restart", entry["container"]]
    else:
        blocked = await db_gate.unhealthy_dependencies(
            secrets_api.COMPOSE_DIR, entry["compose_file"], label)
        if blocked:
            raise HTTPException(status_code=409,
                                detail=f"{label} was not recreated, {db_gate.why_held(blocked)}")
        argv = secrets_api._compose(entry["compose_file"], profile) \
            + ["up", "-d", *secrets_api.deps_flag(entry["compose_file"], label),
               "--force-recreate", label]
    # A switch tears down the managed stacks; recreating one of their
    # services at the same time is refused, in both directions.
    with secrets_api.outside_switch(f"restarting {label}"):
        async with _restart_lock:
            rc, out = await secrets_api._run(argv)
    doing, done = ("Restarting", "restarted") if database else ("Recreating", "recreated")
    if rc != 0:
        logger.error("%s %s failed (exit %s): %s", doing, label, rc, secrets_api.log_tail(out))
        raise HTTPException(status_code=502,
                            detail=f"{doing} {label} failed (exit {rc}); see the loadout-manager log")
    try:
        after = runtime.service_status(entry, await runtime.container_states())["status"]
    except runtime.DockerUnavailable:
        after = None
    if after is not None and after != "running":
        raise HTTPException(status_code=502,
                            detail=f"{label} was {done} but is {after}; see its logs "
                                   f"(GET /api/operations/logs?service={label})")
    result = {"status": "restarted", "service": label, "container": entry["container"],
              "previous_status": previous_status, "current_status": after or "unknown"}
    if database:
        result["note"] = ("It holds a database, so it was not recreated: a new image or "
                          "definition is not applied by a restart.")
    return result


@router.post("/operations/system-update")
async def system_update():
    """Not available from the API (501).

    "System update" meant OS packages and a possible kernel reboot of the host,
    which a container cannot and should not do. The part this stack can do is
    updating its container images, and that is POST /api/stack/update; this
    endpoint is deliberately not an alias for it, so a button that says "system
    update" never silently means "pull images".
    """
    raise HTTPException(
        status_code=501,
        detail="System updates are not run from the API. OS packages, the NVIDIA driver and "
               "images are updated on the host with: bash scripts/update-system.sh "
               "[driver|images|model-add]. To update the container images of the running "
               "services use POST /api/stack/update (Settings, Stack update).")


def _check(name: str, status: str, detail: str) -> Dict:
    return {"check": name, "status": status, "detail": detail}


@router.get("/operations/diagnostics")
async def run_diagnostics():
    """Run system diagnostics: each check is measured now, or reported as failing.

    status is "pass", "fail" or "unknown" (the check could not be made). Only
    what can be measured from this container is checked: GPU telemetry (NVML),
    the Docker daemon, and the /data filesystem.
    """
    checks: List[Dict] = []

    telemetry = await asyncio.to_thread(read_gpu_telemetry)
    if telemetry["available"]:
        gpus = telemetry["gpus"]
        total = sum(g["vram_total_gb"] for g in gpus)
        used = sum(g["vram_used_gb"] for g in gpus)
        checks.append(_check("GPU Memory", "pass",
                             f"{len(gpus)} GPU(s) visible, {total:.1f} GB VRAM total, {used:.1f} GB in use"))
    else:
        checks.append(_check("GPU Memory", "fail", f"GPU telemetry unavailable: {telemetry['error']}"))

    try:
        checks.append(_check("Docker Daemon", "pass", f"Version {await runtime.docker_version()}"))
    except runtime.DockerUnavailable as e:
        checks.append(_check("Docker Daemon", "fail", str(e)))

    data_dir = next((p for p in DATA_PROBE_PATHS if os.path.isdir(p)), DATA_PROBE_PATHS[-1])
    try:
        usage = shutil.disk_usage(data_dir)
        pct = usage.used / usage.total * 100 if usage.total else 0
        checks.append(_check("Storage Capacity", "pass" if pct < 90 else "fail",
                             f"{usage.used / 1e12:.2f} TB used / {usage.total / 1e12:.2f} TB total "
                             f"({pct:.0f}%) on {data_dir}"))
    except OSError as e:
        checks.append(_check("Storage Capacity", "unknown", f"cannot read {data_dir}: {e}"))

    statuses = {c["status"] for c in checks}
    overall = "fail" if "fail" in statuses else ("unknown" if "unknown" in statuses else "pass")
    return {"diagnostics": checks, "overall": overall, "timestamp": datetime.utcnow().isoformat()}


def _workstation_host() -> str:
    """The browser-facing address from docker/.env (read per call, so a change
    applies without recreating loadout-manager), else the process environment.
    Empty when neither is set: the runbook then shows a placeholder."""
    try:
        value = read_env(secrets_api.ENV_FILE).get("WORKSTATION_HOST")
    except OSError:
        value = None
    return (value or os.getenv("WORKSTATION_HOST") or "").strip()


def _fmt_ports(service: Dict) -> str:
    return ", ".join(f":{p}" for p in service["ports"]) or "no published port"


def build_runbook() -> List[Dict]:
    """The runbook for this host, generated from profiles.yaml and the compose
    files, so loadout names, services and ports cannot drift from what is deployed."""
    host = _workstation_host() or "<WORKSTATION_HOST>"
    catalog = runtime.compose_catalog()
    by_name = {s["name"]: s for s in catalog}
    lm_port = (by_name.get("loadout-manager") or {}).get("port")
    api = f"http://localhost:{lm_port}" if lm_port else "http://localhost:<loadout-manager port>"
    profiles = runtime.load_profiles()

    loadout_lines = []
    for name, p in profiles.items():
        services = ", ".join(p.get("services") or []) or "no GPU services"
        gpus = sorted({str(g) for ids in (p.get("gpu_assignment") or {}).values() for g in ids})
        gpu_text = f"GPUs {','.join(gpus)}" if gpus else "no GPUs"
        vram = p.get("vram_required_gb")
        vram_text = f", needs {vram} GB free VRAM" if vram else ""
        loadout_lines.append(f"{name}: {p.get('description', '')} ({services}; {gpu_text}{vram_text})")

    by_file: Dict[str, List[str]] = {}
    for s in catalog:
        gate = f" [profile {','.join(s['profiles'])}]" if s["profiles"] else ""
        by_file.setdefault(s["compose_file"], []).append(f"{s['name']} {_fmt_ports(s)}{gate}")
    service_lines = [f"{f}: {'; '.join(items)}" for f, items in by_file.items()]

    first = next(iter(profiles), None)
    startup = [
        f"SSH into the workstation: ssh <user>@{host}",
        "Verify the Docker daemon: docker ps",
        "Check the GPUs are visible: nvidia-smi (profiles.yaml assumes GPUs 0-3)",
        "Run the health check: bash scripts/healthcheck.sh",
        f"Open the Loadout Manager: http://{host}:{lm_port}" if lm_port
        else "Open the Loadout Manager from its published port (see Services and ports)",
        f"Activate a loadout: curl -X POST {api}/activate/<loadout> "
        f"(loadouts are listed below{f', e.g. {first}' if first else ''})",
        "Verify inference: curl http://localhost:<port>/v1/models for each vLLM service "
        "of the active loadout (ports are listed below)",
    ]

    return [
        {"section": "Startup Sequence", "steps": startup},
        {"section": "Loadouts (from loadout-manager/profiles.yaml)",
         "steps": loadout_lines or ["profiles.yaml could not be read"]},
        {"section": "Services and ports (from docker/compose.*.yml)",
         "steps": service_lines or [f"no compose files found in {secrets_api.COMPOSE_DIR}"]},
        {"section": "Common Tasks", "steps": [
            "Download a model: Models page (Hugging Face) or "
            "huggingface-cli download <repo> --local-dir /data/models/vllm/<name>",
            "View GPU status: nvidia-smi (watch -n 1 for continuous)",
            "Check service logs: docker logs -f <container_name>, or the Logs tab here",
            f"Switch loadout: curl -X POST {api}/activate/<loadout>",
            "Update images: Settings, Stack update (GPU and loadout services are not "
            "recreated by it; stop the loadout and activate it again)",
        ]},
        {"section": "Maintenance", "steps": [
            "Backups: scripts/install-backup-timer.sh installs ai-workstation-backup.timer "
            "(nightly; check with: systemctl list-timers ai-workstation-backup.timer). "
            "It runs scripts/backup.sh into /data/backups: volumes, service data, Postgres "
            "dumps and configs, not model weights. 'Run now' is on the Backups page.",
            "Update code and compose changes: bash scripts/update.sh",
            "Update the NVIDIA driver or images, or add a model: bash scripts/update-system.sh "
            "[driver|images|model-add]",
            "Security audit: bash scripts/security-hardening-audit.sh",
        ]},
        {"section": "Troubleshooting", "steps": [
            "Service won't start: docker logs <container> and df -h /data",
            "GPU out of memory: activate a smaller loadout or stop the competing containers",
            "Proxy or network issues: GET /api/network shows the Caddy container state; "
            "docker logs caddy; the Caddyfile is /data/caddy/Caddyfile",
            "Slow inference: watch nvidia-smi for thermal throttling",
        ]},
    ]


@router.get("/operations/runbook")
async def get_runbook():
    """Operations runbook, generated from profiles.yaml and the compose files."""
    return {
        "runbook": build_runbook(),
        "generated_from": ["loadout-manager/profiles.yaml", "docker/compose.*.yml"],
    }


_LOG_TS = re.compile(r"^(\d{4}-\d\d-\d\dT[\d:.]+Z)\s?(.*)$")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_LEVEL_WORD = re.compile(r"\b(CRITICAL|FATAL|ERROR|WARNING|WARN|INFO|DEBUG)\b")
_LEVEL_KV = re.compile(r"\blevel=\"?(critical|fatal|error|warning|warn|info|debug)\b", re.I)
DEFAULT_LOG_SERVICE = "loadout-manager"
MAX_LOG_LINES = 500


def _log_level(message: str) -> str:
    m = _LEVEL_WORD.search(message) or _LEVEL_KV.search(message)
    if not m:
        return "UNKNOWN"
    level = m.group(1).upper()
    return "WARNING" if level == "WARN" else level


def _parse_logs(raw: bytes) -> List[Dict]:
    """`docker logs --timestamps` output as entries, newest first."""
    entries = []
    for line in raw.decode(errors="replace").splitlines():
        line = _ANSI.sub("", line).rstrip()
        if not line:
            continue
        m = _LOG_TS.match(line)
        timestamp, message = (m.group(1), m.group(2)) if m else (None, line)
        message = secrets_api.redact_log(message)       # secret values blanked (#480)
        entries.append({"timestamp": timestamp, "level": _log_level(message), "message": message})
    entries.reverse()
    return entries


@router.get("/operations/logs")
async def get_operation_logs(service: Optional[str] = None, limit: int = 50):
    """Recent log lines of a compose service's container, newest first.

    ``service`` is a compose service or container name (default: loadout-manager
    itself).
    Read from `docker logs`; the level is taken from the line when it carries
    one, else UNKNOWN. ``total`` is the number of lines returned.

    503 ``{"detail": {"message": ...}}`` when Docker cannot be queried or the
    container does not exist (until #289, 200 ``{"available": false}``).
    """
    service = (service or DEFAULT_LOG_SERVICE).strip()
    entry = runtime.find_service(service)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service!r} is not a service in the compose files")
    limit = max(1, min(limit, MAX_LOG_LINES))
    base = {"service": service, "container": entry["container"], "logs": [], "total": 0}
    try:
        raw = await runtime.container_logs(entry["container"], limit)
    except runtime.DockerUnavailable as e:
        logger.warning("Logs of %s: Docker unavailable: %s", entry["container"], e)
        raise unavailable(DOCKER_UNAVAILABLE)
    if raw is None:
        raise unavailable(f"container {entry['container']} does not exist on this host")
    logs = _parse_logs(raw)
    return {**base, "available": True, "logs": logs, "total": len(logs)}


# ── Alerts + alert routing ─────────────────────────────────────────────────────

ALERTMANAGER_CONFIG = os.getenv(
    "ALERTMANAGER_CONFIG",
    # the live file, outside the git tree (#401); configs/alertmanager/init.sh creates it
    "/data/loadout-manager/alertmanager/alertmanager.yml",
)
ALERTMANAGER_URL = os.getenv("ALERTMANAGER_URL", "http://alertmanager:9093")


# NOTE: the active-alerts endpoint (GET /api/alerts) is served by api/alerts.py.
# A duplicate definition previously lived here at "/api/alerts", which — combined
# with the router-level "/api" prefix — resolved to /api/api/alerts (dead) and would
# collide with alerts.py once the prefix is corrected. Removed to keep alerts.py canonical.


# A rejected reload is answered with text that may quote the config: a receiver
# URL with its token, a password, a routing key. So may a YAML error.
_ERROR_CHARS = 300          # of Alertmanager's text, in the log
_SCAN_CHARS = 100_000       # of it, searched
_URL_IN_TEXT = re.compile(r"""[A-Za-z][A-Za-z0-9+.-]*://[^\s"'<>`\\]+""")
_YAML_QUOTED = re.compile(r"(!!\w+ )`[^`]*`")       # Go: the start of the value


def _secrets_in(config: Any) -> Tuple[Dict[str, str], set]:
    """What to take out of text about ``config``: every form of each secret and
    URL in it, with what stands for it, and the forms of the parts of its URLs
    (userinfo, path, query, the path segments that may be a token)."""
    whole: Dict[str, str] = {}
    parts: set = set()
    for _, kind, value in _receiver_values(config):
        if RECEIVER_SECRET_MASK[0] in value:
            continue
        if kind != "url":
            for text in (value, *value.splitlines()):
                whole.update((form, "***") for form in _echo_forms(text.strip()))
            continue
        shown = _mask_url(value)
        if shown != value:
            whole.update((form, shown) for form in _echo_forms(value))
        found = _url_secrets(value)
        try:
            path = urlsplit(value).path
        except ValueError:
            path = ""
        segments = [s for s in path.split("/") if s]
        if segments:
            found += [path.strip("/"), segments[-1]]
            found += [s for s in segments if len(s) >= 6 and any(c.isdigit() for c in s)]
        for part in found:
            if part:
                parts.update(_echo_forms(part))
    return whole, parts


def _scrub_alertmanager(text: str, *configs: Any) -> str:
    """Text from Alertmanager as the log may hold it: without the secrets of
    ``configs``, with every URL masked as GET shows a receiver's, and without
    what secrets.redact knows. Cut last, so no secret is left in half."""
    try:
        text = text[:_SCAN_CHARS]
        whole: Dict[str, str] = {}
        parts: set = set()
        for config in configs:
            found_whole, found_parts = _secrets_in(config)
            whole.update(found_whole)
            parts |= found_parts
        for form in sorted(whole, key=len, reverse=True):       # a whole before its parts
            if len(form) >= 4:
                text = text.replace(form, whole[form])
        text = _URL_IN_TEXT.sub(lambda m: _mask_url(m.group()), text)
        for form in sorted(parts, key=len, reverse=True):
            if len(form) >= 4:
                # not inside a longer word: the path ".../webhook" is not the
                # field "webhook_configs"
                left = r"(?<![\w-])" if re.match(r"\w", form) else ""
                text = re.sub(left + re.escape(form) + r"(?![\w-])", "***", text)
        return secrets_api.redact(_YAML_QUOTED.sub(r"\1`***`", text))[:_ERROR_CHARS]
    except Exception as e:              # show nothing rather than unscrubbed text
        return f"(not shown: scrubbing it failed with {type(e).__name__})"


def _read_failure(e: Exception) -> str:
    """Why the config could not be read, without the message of a parse error,
    which quotes the line it failed on."""
    if isinstance(e, OSError):
        return e.strerror or type(e).__name__
    mark = getattr(e, "problem_mark", None)
    where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
    return type(e).__name__ + where


class AlertRoutingUpdate(BaseModel):
    route: Optional[Dict[str, Any]] = None
    receivers: Optional[list] = None
    inhibit_rules: Optional[list] = None


# GET and PATCH /operations/alert-routing use one shape (#289): GET returns
# {route, receivers, inhibit_rules} with each receiver as a full object, and
# PATCH accepts that same body. Receivers hold credentials, so GET masks them:
#
# * a value under a key that names a secret (token, secret, password, key,
#   credential: api_key, bot_token, app_token, token_id, alert_source_token,
#   auth_password, credentials, client_secret, ...) and every string of
#   http_headers' `values` and `secrets` lists becomes RECEIVER_SECRET_MASK;
# * a URL (`url`, `api_url`, `webhook_url`, `proxy_url`, ...) that carries
#   userinfo, a path, a query or a fragment keeps only scheme://host[:port] and
#   becomes `https://host/••••••` (ntfy topics, Slack/Discord/Teams webhook
#   paths and proxy passwords live there).
# `*_file` keys are paths Alertmanager reads and are not masked.
#
# PATCH puts the stored value back wherever it gets a masked value, but only
# when the entry it sits in can be matched to a stored entry for certain:
# receivers by name; inside a receiver, a list that is unchanged (same length,
# every entry equal once masked) by position, otherwise each entry by being the
# only stored entry that looks the same once masked. Where different stored
# values are shown alike (two URLs on one host), that look proves nothing after
# a change: an entry gets its own back only if it, and every stored entry that
# looks like it, is sent as GET gave it, in its place. A masked value that
# cannot be matched is a 422 that asks for the real value; it is never guessed.
RECEIVER_SECRET_MASK = "••••••"
_SECRET_KEY = re.compile(r"token|secret|passw|credential|key", re.IGNORECASE)
_SECRET_LIST_KEYS = frozenset({"values"})      # http_headers.<name>.values


def _secret_kind(key: Any) -> Optional[str]:
    """'url', 'secret' or None for a key inside a receiver."""
    k = str(key).lower()
    if k.endswith("_file") or k.endswith("_files") or k == "files":
        return None
    if "url" in k:
        return "url"
    if _SECRET_KEY.search(k) or k in _SECRET_LIST_KEYS:
        return "secret"
    return None


def _is_mask(value: Any) -> bool:
    # Any run of the mask character counts, as in api/config.py.
    return isinstance(value, str) and bool(value.strip()) and set(value.strip()) == {RECEIVER_SECRET_MASK[0]}


def _mask_url(value: str) -> str:
    """scheme://host[:port]/•••••• when the URL carries userinfo, a path, a query
    or a fragment; unchanged otherwise. A masked URL masks to itself. Where the
    userinfo is misread, no host is named: what stands for it may be a piece of
    a password, and what follows the last "@" a token of the path."""
    if not value:
        return value
    try:
        parts = urlsplit(value)
    except ValueError:          # malformed ("http://[x"): show nothing of it
        return RECEIVER_SECRET_MASK
    if not parts.netloc:
        return RECEIVER_SECRET_MASK
    if misread_userinfo(value):
        return f"{parts.scheme}://***/{RECEIVER_SECRET_MASK}"
    hostport = parts.netloc.rsplit("@", 1)[-1]
    if "@" in parts.netloc or parts.path not in ("", "/") or parts.query or parts.fragment:
        return f"{parts.scheme}://{hostport}/{RECEIVER_SECRET_MASK}"
    return value


def _mask_value(kind: Optional[str], value: Any) -> Any:
    if kind is None:
        return _mask_secrets(value)
    if isinstance(value, str):
        if kind == "url":
            return _mask_url(value)
        return RECEIVER_SECRET_MASK if value else value
    if isinstance(value, list):
        return [_mask_value(kind, v) for v in value]
    return _mask_secrets(value)


def _mask_secrets(node: Any) -> Any:
    """A copy of ``node`` with every credential masked (see above)."""
    if isinstance(node, dict):
        return {k: _mask_value(_secret_kind(k), v) for k, v in node.items()}
    if isinstance(node, list):
        return [_mask_secrets(v) for v in node]
    return node


def _receiver_values(node: Any, kind: Optional[str] = None, path: tuple = ()):
    """(path, kind, value) of every URL and secret in ``node``."""
    if isinstance(node, str):
        if kind is not None:
            yield path, kind, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _receiver_values(v, _secret_kind(k), path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _receiver_values(v, kind, path + (i,))


def _at(node: Any, path: tuple) -> Any:
    """What is at ``path`` in ``node``; None when there is nothing."""
    for step in path:
        if isinstance(node, dict):
            node = node.get(step)
        elif isinstance(node, list) and isinstance(step, int) and step < len(node):
            node = node[step]
        else:
            return None
    return node


def _typed_misread(node: Any, kind: Optional[str]) -> bool:
    """Is a misread URL typed into ``node``? It shows as "***" like a stored one,
    which makes it none."""
    return any(k == "url" and RECEIVER_SECRET_MASK[0] not in v and misread_userinfo(v)
               for _, k, v in _receiver_values(node, kind))


def _match_list(new: list, old: Any, kind: Optional[str]) -> List[Any]:
    """For each entry of ``new``, the stored entry it is for certain, or None."""
    if not isinstance(old, list):
        return [None] * len(new)
    look = lambda x: _mask_value(kind, x)   # noqa: E731
    dump = lambda x: json.dumps(x, sort_keys=True, default=str)     # noqa: E731
    shown = [dump(look(o)) for o in old]
    look_alikes = len(set(shown)) < len(shown)
    # A real (unmasked) value among look-alike entries means the list changed in
    # a way the masked view cannot show (one entry replaced by a new value on
    # the same host, say): position then proves nothing.
    has_real = any(n != look(n) for n in new)
    if (len(old) == len(new) and all(look(n) == look(o) for n, o in zip(new, old))
            and not (look_alikes and has_real) and not _typed_misread(new, kind)):
        return list(old)
    matches = []
    for i, n in enumerate(new):
        masked = [(p, k, v) for p, k, v in _receiver_values(n, kind) if RECEIVER_SECRET_MASK[0] in v]
        same = [] if _typed_misread(n, kind) else [j for j, s in enumerate(shown) if s == dump(look(n))]
        # The different real values that n's masked ones are shown for.
        sources = {dump([_at(o, p) for p, _, _ in masked]) for o in old
                   if all(_mask_value(k, _at(o, p)) == _mask_value(k, v) for p, k, v in masked)}
        match = None
        if len(sources) <= 1:
            if len(same) == 1:
                match = old[same[0]]
        elif (i < len(old) and dump(n) == shown[i]
                and all(j < len(new) and dump(new[j]) == shown[j] for j in same)):
            match = old[i]
        matches.append(match)
    return matches


def _restore_secrets(new: Any, old: Any, kind: Optional[str], path: str, problems: List[str]) -> Any:
    """``new`` with each masked value replaced by the stored one in ``old``; a
    masked value that cannot be matched for certain is reported in ``problems``."""
    if isinstance(new, str):
        if kind == "url":
            try:
                urlsplit(new)
            except ValueError:
                problems.append(f"{path} is not a valid URL")
                return new
        if kind is None or RECEIVER_SECRET_MASK[0] not in new:
            return new
        if isinstance(old, str) and old and (_is_mask(new) or _mask_url(old) == new):
            return old
        problems.append(f"{path} is masked but cannot be matched to a stored value: its entry was "
                        "edited, or nothing is stored there, or several entries have URLs or "
                        "secrets that look alike once masked and these were moved, added or "
                        "removed. Send the real URL or secret instead of the mask for each entry "
                        "that moved or changed")
        return new
    if isinstance(new, dict):
        return {k: _restore_secrets(v, old.get(k) if isinstance(old, dict) else None,
                                    _secret_kind(k), f"{path}.{k}", problems)
                for k, v in new.items()}
    if isinstance(new, list):
        return [_restore_secrets(v, o, kind, f"{path}[{i}]", problems)
                for i, (v, o) in enumerate(zip(new, _match_list(new, old, kind)))]
    return new


def _restore_receivers(new: Any, stored: Any) -> Tuple[Any, List[str]]:
    """PATCH's receivers with masked secrets put back from the stored receiver of
    the same name."""
    if not isinstance(new, list):
        return new, []
    by_name = {r.get("name"): r for r in (stored or []) if isinstance(r, dict)}
    problems: List[str] = []
    out = []
    for i, r in enumerate(new):
        name = r.get("name") if isinstance(r, dict) else None
        out.append(_restore_secrets(r, by_name.get(name), None, f"receivers[{i}]", problems))
    return out, problems


def _routing_view(config: Dict[str, Any]) -> Dict[str, Any]:
    """The part of the Alertmanager config GET returns and PATCH accepts."""
    return {
        "route": config.get("route") or {},
        "receivers": _mask_secrets(config.get("receivers") or []),
        "inhibit_rules": config.get("inhibit_rules") or [],
    }


@router.get("/operations/alert-routing")
async def get_alert_routing():
    """Read the current AlertManager routing configuration.

    ``{route, receivers, inhibit_rules, config_path}``: the same shape PATCH
    accepts (``config_path`` is informational and ignored by PATCH). Receivers
    are full objects with credentials masked (see RECEIVER_SECRET_MASK); until
    #289 they were a list of names."""
    if not _YAML_AVAILABLE:
        raise HTTPException(status_code=501, detail="PyYAML not installed — run: pip install pyyaml")
    if not os.path.exists(ALERTMANAGER_CONFIG):
        logger.warning("AlertManager config not found at %s", ALERTMANAGER_CONFIG)
        raise HTTPException(status_code=404, detail="AlertManager config not found; see the loadout-manager log")
    try:
        with open(ALERTMANAGER_CONFIG, "r") as f:
            config = yaml.safe_load(f) or {}
        return {**_routing_view(config), "config_path": ALERTMANAGER_CONFIG}
    except Exception as e:
        logger.error("Failed to read the Alertmanager config: %s", _read_failure(e))
        raise HTTPException(status_code=500, detail="Failed to read the Alertmanager config; see the loadout-manager log")


def _validate_alertmanager_config(config: Any) -> List[str]:
    """Basic Alertmanager schema checks; returns the problems found.

    Not a full validation (Alertmanager's own reload is the final judge, and a
    rejected reload is rolled back below). It catches what would otherwise be
    written and only fail later: wrong types, a route with no receiver,
    duplicate receiver names, and routes that point at a receiver that does not
    exist.
    """
    if not isinstance(config, dict):
        return ["config must be a YAML mapping"]
    errors: List[str] = []

    receivers = config.get("receivers")
    names: List[str] = []
    if not isinstance(receivers, list) or not receivers:
        errors.append("receivers must be a non-empty list")
    else:
        for i, r in enumerate(receivers):
            name = r.get("name") if isinstance(r, dict) else None
            if not isinstance(name, str) or not name:
                errors.append(f"receivers[{i}] needs a non-empty string name")
            elif name in names:
                errors.append(f"duplicate receiver name: {name}")
            else:
                names.append(name)

    route = config.get("route")
    if not isinstance(route, dict):
        errors.append("route must be a mapping")
    else:
        if not isinstance(route.get("receiver"), str) or not route.get("receiver"):
            errors.append("route.receiver is required")
        stack = [("route", route)]
        while stack:
            path, node = stack.pop()
            receiver = node.get("receiver")
            if receiver is not None and (not isinstance(receiver, str) or (names and receiver not in names)):
                errors.append(f"{path}.receiver {receiver!r} is not a defined receiver")
            children = node.get("routes")
            if children is None:
                continue
            if not isinstance(children, list):
                errors.append(f"{path}.routes must be a list")
                continue
            for i, child in enumerate(children):
                if isinstance(child, dict):
                    stack.append((f"{path}.routes[{i}]", child))
                else:
                    errors.append(f"{path}.routes[{i}] must be a mapping")

    inhibit = config.get("inhibit_rules")
    if inhibit is not None and (not isinstance(inhibit, list)
                                or not all(isinstance(r, dict) for r in inhibit)):
        errors.append("inhibit_rules must be a list of mappings")
    return errors


def _write_atomic(path: str, text: str) -> None:
    """Replace ``path`` with ``text`` so a reader sees the old file or the new
    one, never a partial write: temp file in the same directory, fsync, rename.
    Mode and owner of the existing file are kept (the temp file is 0600 root,
    which Alertmanager could not read)."""
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".alertmanager-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        st = os.stat(path)
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass  # not root; keep the mode, the owner stays whoever we are
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


_alert_routing_lock = asyncio.Lock()


@router.patch("/operations/alert-routing")
async def update_alert_routing(payload: AlertRoutingUpdate):
    """
    Patch the AlertManager routing config and reload it.
    Only fields present in the payload are updated; others are preserved.
    The body has the shape GET returns; a receiver value equal to the mask GET
    shows in place of a secret keeps the stored value.

    The merged config is validated before anything is written, written
    atomically, and Alertmanager is reloaded. If the reload fails (Alertmanager
    rejects the config or cannot be reached) the previous file is put back and
    the call fails with 502, so the response never says "updated" for a config
    that is not running. Note: rewriting the file drops its comments.
    """
    if not _YAML_AVAILABLE:
        raise HTTPException(status_code=501, detail="PyYAML not installed")
    if payload.route is None and payload.receivers is None and payload.inhibit_rules is None:
        raise HTTPException(status_code=400,
                            detail="Nothing to update: send route, receivers and/or inhibit_rules")
    if not os.path.exists(ALERTMANAGER_CONFIG):
        logger.warning("AlertManager config not found at %s", ALERTMANAGER_CONFIG)
        raise HTTPException(status_code=404, detail="AlertManager config not found; see the loadout-manager log")

    async with _alert_routing_lock:
        try:
            with open(ALERTMANAGER_CONFIG, "r") as f:
                original = f.read()
            config = yaml.safe_load(original) or {}
            stored = yaml.safe_load(original) or {}     # as it was, for the scrub
        except (OSError, yaml.YAMLError) as e:
            logger.error("Failed to read the Alertmanager config: %s", _read_failure(e))
            raise HTTPException(status_code=500, detail="Failed to read the current Alertmanager config; see the loadout-manager log")
        if not isinstance(config, dict):
            raise HTTPException(status_code=500, detail="Current config is not a YAML mapping")

        if payload.route is not None:
            config["route"] = payload.route
        if payload.receivers is not None:
            receivers, problems = _restore_receivers(payload.receivers, config.get("receivers"))
            if problems:
                raise HTTPException(status_code=422, detail={
                    "message": "Invalid Alertmanager config; nothing was written", "errors": problems})
            config["receivers"] = receivers
        if payload.inhibit_rules is not None:
            config["inhibit_rules"] = payload.inhibit_rules

        problems = _validate_alertmanager_config(config)
        if problems:
            raise HTTPException(status_code=422, detail={"message": "Invalid Alertmanager config; nothing was written",
                                                         "errors": problems})
        try:
            new_text = yaml.safe_dump(config, default_flow_style=False, allow_unicode=True, sort_keys=False)
        except yaml.YAMLError as e:
            raise HTTPException(status_code=422, detail=f"Config cannot be serialized as YAML: {e}")

        try:
            _write_atomic(ALERTMANAGER_CONFIG, new_text)
        except OSError as e:
            logger.exception("Failed to write the Alertmanager config")
            raise HTTPException(status_code=500, detail="Failed to write the Alertmanager config; see the loadout-manager log")

        failure = None
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.post(f"{ALERTMANAGER_URL}/-/reload")
            if not 200 <= resp.status_code < 300:
                # Alertmanager's text can name its config path: log it, do not return it (#364).
                logger.error("Alertmanager rejected the reload (HTTP %s): %s", resp.status_code,
                             _scrub_alertmanager(resp.text or "", config, stored))
                failure = (f"Alertmanager rejected the reload (HTTP {resp.status_code}); "
                           "see the loadout-manager log")
        except Exception as e:
            logger.error("Alertmanager reload failed: %s",
                         _scrub_alertmanager(str(e), config, stored) or type(e).__name__)
            failure = "Alertmanager could not be reloaded (unreachable)"

        if failure:
            try:
                _write_atomic(ALERTMANAGER_CONFIG, original)
                restored = "the previous config was restored"
            except OSError as e:
                logger.error("Restoring the Alertmanager config %s failed: %s", ALERTMANAGER_CONFIG, e)
                restored = (f"restoring the previous config ALSO failed ({e.strerror or type(e).__name__}); "
                            "check the Alertmanager config file (its path is in the loadout-manager log)")
            raise HTTPException(status_code=502, detail=f"{failure}; {restored}")

        return {"status": "updated", "reload_status": resp.status_code, "config_path": ALERTMANAGER_CONFIG}


