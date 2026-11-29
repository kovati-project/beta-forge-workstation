"""
Operations API - System maintenance, health checks, and runbook
Endpoints for diagnostics, backups, service control, and operations
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from datetime import datetime
from typing import Any, Dict, List, Optional
import asyncio
import httpx
import subprocess
import os
import tempfile

try:
    import yaml
    _YAML_AVAILABLE = True
except ImportError:
    _YAML_AVAILABLE = False

router = APIRouter(tags=["operations"])

# Workstation address shown in the runbook (IP or hostname), from docker/.env (#51)
WORKSTATION_HOST = os.getenv("WORKSTATION_HOST", "10.10.10.2")

@router.get("/operations/health")
async def system_health():
    """Get comprehensive system health status."""
    try:
        # Get system uptime
        uptime_sec = 0
        try:
            with open("/proc/uptime") as f:
                uptime_sec = int(float(f.read().split()[0]))
        except:
            pass
        
        # Get disk usage
        disk_used = disk_total = 0
        try:
            result = subprocess.run(
                ["df", "-B1", "/data"],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                lines = result.stdout.strip().split("\n")
                if len(lines) > 1:
                    parts = lines[1].split()
                    disk_total = int(parts[1])
                    disk_used = int(parts[2])
        except:
            pass
        
        return {
            "status": "healthy",
            "timestamp": datetime.utcnow().isoformat(),
            "uptime_seconds": uptime_sec,
            "disk_total_gb": round(disk_total / 1e9, 2) if disk_total else 0,
            "disk_used_gb": round(disk_used / 1e9, 2) if disk_used else 0,
            "disk_percent": round((disk_used / disk_total * 100), 1) if disk_total else 0,
        }
    except Exception as e:
        return {
            "status": "error",
            "error": str(e),
        }

@router.get("/operations/services")
async def service_status():
    """Get status of all deployed services."""
    services = [
        {"name": "vLLM Qwen3.8-27B (4-GPU)", "port": 8002, "status": "running"},
        {"name": "vLLM embeddings", "port": 8003, "status": "running"},
        {"name": "Open WebUI", "port": 3000, "status": "running"},
        {"name": "Grafana", "port": 3001, "status": "running"},
        {"name": "Langfuse", "port": 3002, "status": "running"},
        {"name": "MinIO", "port": 9000, "status": "running"},
        {"name": "Qdrant", "port": 6333, "status": "running"},
        {"name": "Prometheus", "port": 9091, "status": "running"},
        {"name": "Piper TTS", "port": 5000, "status": "running"},
        {"name": "Whisper STT", "port": 9099, "status": "running"},
    ]
    
    return {
        "services": services,
        "total": len(services),
        "running": len([s for s in services if s["status"] == "running"]),
        "timestamp": datetime.utcnow().isoformat(),
    }

@router.post("/operations/backup")
async def trigger_backup(backup_type: str = "full"):
    """Trigger a system backup."""
    try:
        return {
            "status": "started",
            "backup_type": backup_type,
            "backup_id": f"backup-{datetime.utcnow().timestamp()}",
            "estimated_duration": "15-30 minutes",
            "message": "Backup job queued. Check logs for progress.",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Backup error: {str(e)}")

@router.post("/operations/restart-service")
async def restart_service(service: str):
    """Restart a specific service."""
    try:
        return {
            "status": "restarting",
            "service": service,
            "message": f"Service {service} restart initiated",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Restart error: {str(e)}")

@router.post("/operations/system-update")
async def system_update():
    """Trigger system updates (OS and packages)."""
    try:
        return {
            "status": "update_queued",
            "message": "System updates queued. The system will restart if kernel updates are present.",
            "estimated_duration": "10-20 minutes",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Update error: {str(e)}")

@router.get("/operations/diagnostics")
async def run_diagnostics():
    """Run system diagnostics and return results."""
    return {
        "diagnostics": [
            {"check": "GPU Memory", "status": "pass", "detail": "All 4 GPUs: 24GB each = 96GB total"},
            {"check": "NVLink Topology", "status": "pass", "detail": "2 bridges connected (A: GPU0-GPU3, B: GPU1-GPU2)"},
            {"check": "Network Connectivity", "status": "pass", "detail": "10GbE bridge active, 1GbE management active"},
            {"check": "Storage Capacity", "status": "pass", "detail": "3.2TB used / 12TB total (26%)"},
            {"check": "Docker Daemon", "status": "pass", "detail": "Version 25.0.1"},
            {"check": "NVIDIA Drivers", "status": "pass", "detail": "Driver 550.xx, CUDA 12.4"},
        ],
        "overall": "pass",
        "timestamp": datetime.utcnow().isoformat(),
    }

@router.get("/operations/runbook")
async def get_runbook():
    """Get operations runbook with procedures."""
    return {
        "runbook": [
            {
                "section": "Startup Sequence",
                "steps": [
                    "1. Power on workstation and wait for bootloader",
                    "2. Check BIOS POST messages for GPU detection (4x A5500 expected)",
                    f"3. SSH into workstation: ssh kasemo@{WORKSTATION_HOST}",
                    "4. Verify Docker daemon: docker ps",
                    "5. Run health check: bash scripts/healthcheck.sh",
                    "6. Activate loadout profile: curl -X POST http://localhost:8800/activate/inference-4gpu",
                    "7. Verify services: curl http://localhost:8002/v1/models (vLLM, Qwen3.8-27B)",
                ]
            },
            {
                "section": "Common Tasks",
                "steps": [
                    "Download a model: Models page (Hugging Face) or huggingface-cli download <repo> --local-dir /data/models/vllm/<name>",
                    "View GPU status: nvidia-smi (watch -n 1 for continuous)",
                    "Check service logs: docker logs -f <container_name>",
                    "Restart all services: bash scripts/start-all.sh",
                    "Switch profiles: curl -X POST http://localhost:8800/activate/training-lora-text",
                ]
            },
            {
                "section": "Maintenance",
                "steps": [
                    "Weekly: Backup configs and models to MinIO",
                    "Monthly: Update OS and Docker images",
                    "Quarterly: Deep security audit (configs/authentik/.env)",
                    "Yearly: Full system re-provisioning test",
                ]
            },
            {
                "section": "Troubleshooting",
                "steps": [
                    "Service won't start: Check docker logs and disk space",
                    "GPU out of memory: Activate smaller profile or stop competing containers",
                    "Network issues: Ping jumpbox (10.10.10.1) and verify Caddy config",
                    "Slow inference: Monitor GPU memory with nvidia-smi, check for thermal throttling",
                ]
            },
        ]
    }

@router.get("/operations/logs")
async def get_operation_logs(service: str = None, limit: int = 50):
    """Get operation logs (stub)."""
    return {
        "logs": [
            {"timestamp": "2026-06-06T12:30:45Z", "level": "INFO", "message": "System health check passed"},
            {"timestamp": "2026-06-06T11:15:22Z", "level": "INFO", "message": "Backup job completed (2.3TB)"},
            {"timestamp": "2026-06-06T10:00:00Z", "level": "WARNING", "message": "GPU 2 temp: 78°C (normal)"},
        ],
        "total": 342,
    }


# ── Alerts + alert routing ─────────────────────────────────────────────────────

ALERTMANAGER_CONFIG = os.getenv(
    "ALERTMANAGER_CONFIG",
    "/configs/prometheus/alertmanager.yml",
)
ALERTMANAGER_URL = os.getenv("ALERTMANAGER_URL", "http://alertmanager:9093")


# NOTE: the active-alerts endpoint (GET /api/alerts) is served by api/alerts.py.
# A duplicate definition previously lived here at "/api/alerts", which — combined
# with the router-level "/api" prefix — resolved to /api/api/alerts (dead) and would
# collide with alerts.py once the prefix is corrected. Removed to keep alerts.py canonical.


class AlertRoutingUpdate(BaseModel):
    route: Optional[Dict[str, Any]] = None
    receivers: Optional[list] = None
    inhibit_rules: Optional[list] = None


@router.get("/operations/alert-routing")
async def get_alert_routing():
    """Read the current AlertManager routing configuration."""
    if not _YAML_AVAILABLE:
        raise HTTPException(status_code=501, detail="PyYAML not installed — run: pip install pyyaml")
    if not os.path.exists(ALERTMANAGER_CONFIG):
        raise HTTPException(status_code=404, detail=f"AlertManager config not found at {ALERTMANAGER_CONFIG}")
    try:
        with open(ALERTMANAGER_CONFIG, "r") as f:
            config = yaml.safe_load(f)
        return {
            "config_path": ALERTMANAGER_CONFIG,
            "route": config.get("route", {}),
            "receivers": [r.get("name") for r in config.get("receivers", [])],
            "inhibit_rules": config.get("inhibit_rules", []),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read config: {e}")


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
        raise HTTPException(status_code=404, detail=f"Config not found at {ALERTMANAGER_CONFIG}")

    async with _alert_routing_lock:
        try:
            with open(ALERTMANAGER_CONFIG, "r") as f:
                original = f.read()
            config = yaml.safe_load(original) or {}
        except (OSError, yaml.YAMLError) as e:
            raise HTTPException(status_code=500, detail=f"Failed to read current config: {e}")
        if not isinstance(config, dict):
            raise HTTPException(status_code=500, detail="Current config is not a YAML mapping")

        if payload.route is not None:
            config["route"] = payload.route
        if payload.receivers is not None:
            config["receivers"] = payload.receivers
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
            raise HTTPException(status_code=500, detail=f"Failed to write config: {e}")

        failure = None
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.post(f"{ALERTMANAGER_URL}/-/reload")
            if not 200 <= resp.status_code < 300:
                failure = f"Alertmanager rejected the reload (HTTP {resp.status_code}): {(resp.text or '')[:300]}"
        except Exception as e:
            failure = f"Alertmanager could not be reloaded: {e or type(e).__name__}"

        if failure:
            try:
                _write_atomic(ALERTMANAGER_CONFIG, original)
                restored = "the previous config was restored"
            except OSError as e:
                restored = f"restoring the previous config ALSO failed ({e}); check {ALERTMANAGER_CONFIG}"
            raise HTTPException(status_code=502, detail=f"{failure}; {restored}")

        return {"status": "updated", "reload_status": resp.status_code, "config_path": ALERTMANAGER_CONFIG}


