"""Network configuration API endpoints."""

import asyncio
import ipaddress
import os
import socket
from typing import Dict, Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

try:
    from config import APPLIANCE_MODE
except ImportError:
    from ..config import APPLIANCE_MODE

from . import runtime
from . import secrets as secrets_api  # owns ENV_FILE; _run for subprocesses
from .envfile import read_env, set_env_values

router = APIRouter()

# The Caddyfile as mounted in the caddy container (docker/compose.caddy.yml).
CADDYFILE = "/etc/caddy/Caddyfile"


def _jumpbox_ip() -> Optional[str]:
    """JUMPBOX_IP from docker/.env (where PATCH /network and the setup wizard
    save it), else the JUMPBOX_IP environment variable. None when neither is
    set: there is no default address to report. Read per call so a saved value
    shows without recreating loadout-manager."""
    try:
        saved = read_env(secrets_api.ENV_FILE).get("JUMPBOX_IP")
    except OSError:
        saved = None
    return saved or os.getenv("JUMPBOX_IP") or None


async def _get_wireguard_status() -> Dict:
    """WireGuard state from `wg show`: ``connected`` is True when a peer has
    completed a handshake. Unknown (None) when `wg` cannot be run here, which is
    the case inside the loadout-manager container."""
    rc, out = await secrets_api._run(["wg", "show"])
    if rc == 127:
        return {"connected": None, "peers": None,
                "reason": "wg is not available in this container"}
    if rc != 0:
        return {"connected": None, "peers": None, "reason": f"wg show failed: {out[-200:]}"}
    lines = [l.strip() for l in out.splitlines()]
    return {
        "connected": any(l.startswith("latest handshake:") for l in lines),
        "peers": len([l for l in lines if l.startswith("peer:")]),
        "reason": None,
    }


# Virtual interfaces that say nothing about the host's network.
_VIRTUAL_PREFIXES = ("lo", "docker", "br-", "veth")


def _get_network_interfaces() -> Dict:
    """The network interfaces visible to this process, from psutil.

    Inside the loadout-manager container these are the container's own
    interfaces, not the host's NICs (``scope`` says which)."""
    scope = "container" if os.path.exists("/.dockerenv") else "host"
    try:
        import psutil
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
    except Exception as e:
        return {"available": False, "reason": f"cannot read interfaces: {e or type(e).__name__}",
                "scope": scope, "items": []}
    items = []
    for name in sorted(addrs):
        if name.startswith(_VIRTUAL_PREFIXES):
            continue
        ips = [a.address for a in addrs[name] if a.family == socket.AF_INET]
        st = stats.get(name)
        items.append({
            "name": name,
            "ip": ips[0] if ips else None,
            "ips": ips,
            "is_up": st.isup if st else None,
            "speed_mbps": (st.speed or None) if st else None,   # psutil reports 0 for unknown
        })
    return {"available": True, "scope": scope, "items": items}


async def _caddy_state() -> Dict:
    try:
        states = await runtime.container_states()
    except runtime.DockerUnavailable as e:
        return {"running": None, "status": "unknown", "reason": str(e)}
    st = states.get("caddy")
    if st is None:
        return {"running": False, "status": runtime.NOT_DEPLOYED, "reason": None}
    return {"running": st["status"] == "running", "status": st["status"], "reason": None}


@router.get("/network")
async def get_network_config() -> Dict:
    """Network configuration as it is now: JUMPBOX_IP (docker/.env), the Caddy
    container state from Docker, WireGuard from `wg`, and the interfaces psutil
    sees. Anything that cannot be determined is null with a reason, not a guess."""
    wg = await _get_wireguard_status()
    caddy = await _caddy_state()
    jumpbox_ip = _jumpbox_ip()
    return {
        "jumpbox_ip": jumpbox_ip,
        "jumpbox_ip_configured": jumpbox_ip is not None,
        "wireguard_connected": wg["connected"],
        "wireguard_peers": wg["peers"],
        "wireguard_reason": wg["reason"],
        "caddy_running": caddy["running"],
        "caddy_status": caddy["status"],
        "caddy_reason": caddy["reason"],
        "interfaces": await asyncio.to_thread(_get_network_interfaces),
        "mode": "appliance" if APPLIANCE_MODE else "workstation",
    }


class NetworkUpdate(BaseModel):
    jumpbox_ip: Optional[str] = None


@router.patch("/network")
async def update_network_config(
    body: Optional[NetworkUpdate] = None,
    jumpbox_ip: Optional[str] = Query(None),
) -> Dict:
    """Set the jumpbox IP: validate it, save it to docker/.env, reload Caddy.

    Takes the JSON body the UI sends ({"jumpbox_ip": ...}) or a query parameter.
    Nothing is reported as done that was not: a missing or invalid address is a
    400, a failed write is a 500, and a failed Caddy reload is a 502 (the value
    is saved by then, and the message says so).
    """
    raw = body.jumpbox_ip if body and body.jumpbox_ip is not None else jumpbox_ip
    if raw is None or not raw.strip():
        raise HTTPException(status_code=400, detail="jumpbox_ip is required")
    try:
        ip = str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        raise HTTPException(status_code=400, detail="jumpbox_ip is not an IP address")

    try:
        set_env_values(secrets_api.ENV_FILE, {"JUMPBOX_IP": ip})
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to save JUMPBOX_IP to docker/.env: {e}")

    # Reload only a Caddy that is running; a stopped or never-deployed Caddy has
    # nothing to reload and reads its config when it starts.
    if await secrets_api._db_container_state("caddy") != "running":
        reload_result = "skipped: caddy is not running"
    else:
        rc, out = await secrets_api._run(
            ["docker", "exec", "caddy", "caddy", "reload", "--config", CADDYFILE])
        if rc != 0:
            raise HTTPException(
                status_code=502,
                detail=f"JUMPBOX_IP was saved to docker/.env, but the Caddy reload failed "
                       f"(exit {rc}): {out[-300:]}")
        reload_result = "reloaded"

    return {"status": "updated", "jumpbox_ip": ip, "persisted": True, "caddy_reload": reload_result}
