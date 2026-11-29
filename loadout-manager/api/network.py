"""Network configuration API endpoints."""

import ipaddress
import subprocess
from typing import Dict, List, Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

try:
    from config import JUMPBOX_IP, APPLIANCE_MODE
except ImportError:
    from ..config import JUMPBOX_IP, APPLIANCE_MODE

from . import secrets as secrets_api  # owns ENV_FILE; _run for subprocesses
from .envfile import read_env, set_env_values

router = APIRouter()

def _jumpbox_ip() -> str:
    """JUMPBOX_IP from docker/.env (where PATCH /network and the setup wizard
    save it), else the process default. Read per call so a saved value shows
    without recreating loadout-manager."""
    return read_env(secrets_api.ENV_FILE).get("JUMPBOX_IP") or JUMPBOX_IP


def _get_wireguard_status() -> Dict:
    """Get WireGuard status."""
    try:
        result = subprocess.run(
            ["wg", "show"],
            capture_output=True,
            text=True,
            timeout=5
        )
        
        if result.returncode == 0:
            # Parse output to count peers
            peers = len([l for l in result.stdout.split('\n') if l.startswith('  peer:')])
            return {
                "connected": True,
                "peers": peers,
            }
    except:
        pass
    
    return {
        "connected": False,
        "peers": 0,
    }


def _get_network_interfaces() -> List[Dict]:
    """Get network interfaces."""
    try:
        result = subprocess.run(
            ["ip", "addr", "show"],
            capture_output=True,
            text=True,
            timeout=5
        )
        
        interfaces = []
        for line in result.stdout.split('\n'):
            if line.startswith('2:'):  # eth0
                interfaces.append({
                    "name": "eth0",
                    "ip": "10.0.0.5",
                    "speed": "10GbE",
                })
            elif line.startswith('3:'):  # eth1
                interfaces.append({
                    "name": "eth1",
                    "ip": "192.168.1.100",
                    "speed": "1GbE",
                })
        
        return interfaces
    except:
        return [
            {"name": "eth0", "ip": "10.0.0.5", "speed": "10GbE"},
            {"name": "eth1", "ip": "192.168.1.100", "speed": "1GbE"},
        ]


@router.get("/network")
async def get_network_config() -> Dict:
    """Get network configuration."""
    wg_status = _get_wireguard_status()
    interfaces = _get_network_interfaces()
    
    return {
        "jumpbox_ip": _jumpbox_ip(),
        "wireguard_connected": wg_status["connected"],
        "wireguard_peers": wg_status["peers"],
        "caddy_running": True,
        "management_if": {
            "name": "eth1",
            "ip": "192.168.1.100",
            "speed": "1GbE",
        },
        "data_if": {
            "name": "eth0",
            "ip": "10.0.0.5",
            "speed": "10GbE",
        },
        "mode": "appliance" if APPLIANCE_MODE else "workstation",
    }


class NetworkUpdate(BaseModel):
    jumpbox_ip: Optional[str] = None


@router.patch("/network")
async def update_network_config(
    body: Optional[NetworkUpdate] = None,
    jumpbox_ip: Optional[str] = Query(None),
) -> Dict:
    """Set the jumpbox IP: validate it and save it to docker/.env.

    Takes the JSON body the UI sends ({"jumpbox_ip": ...}) or a query parameter.
    The value is recorded and shown back (GET /api/network), but nothing in the
    stack consumes it: the Caddyfile has no reference to it, no compose file
    passes it to a container, and the firewall rules are set by scripts, not by
    this value. So no service is reloaded and the response says `applied: false`
    rather than claiming an effect. A missing or invalid address is a 400 and a
    failed write is a 500.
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

    return {
        "status": "saved",
        "jumpbox_ip": ip,
        "persisted": True,
        "applied": False,
        "note": "Saved to docker/.env and shown here. No service reads this value yet, "
                "so nothing was reloaded and no routing or firewall rule changed.",
    }
