"""
Published ports of services that hold the Docker socket.

A container with docker.sock is root on the host. OpenHands has no login of its own,
so its port must not be reachable from the LAN: it is published on loopback only and
people reach it through Caddy (openhands.ai.local, behind Authentik).
loadout-manager also holds the socket (read-only mount, which does not limit the API)
and is published on all interfaces; it protects itself (LOADOUT_REQUIRE_AUTH, API keys,
docs/security-api-access.md), which is why it is the one documented exception.
"""

import glob
from pathlib import Path

import pytest
import yaml

DOCKER = Path(__file__).resolve().parents[2] / "docker"
SELF_PROTECTED = {"loadout-manager"}       # api/access.py; see the module docstring


def _socket_services():
    for path in sorted(glob.glob(str(DOCKER / "compose.*.yml"))):
        doc = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        for name, svc in (doc.get("services") or {}).items():
            vols = [str(v) if not isinstance(v, dict) else str(v.get("source")) for v in svc.get("volumes") or []]
            if any(v.startswith("/var/run/docker.sock") for v in vols):
                yield Path(path).name, name, svc


def test_the_scan_finds_the_known_socket_holders():
    found = {name for _, name, _ in _socket_services()}
    assert {"openhands", "loadout-manager"} <= found


@pytest.mark.parametrize("compose,name,svc", [t for t in _socket_services() if t[1] not in SELF_PROTECTED],
                         ids=lambda v: v if isinstance(v, str) else "")
def test_socket_holders_without_their_own_auth_publish_on_loopback_only(compose, name, svc):
    for port in svc.get("ports") or []:
        text = str(port)
        assert text.startswith("127.0.0.1:"), f"{compose}: {name} publishes {text} on all interfaces"


def test_openhands_is_still_published_for_the_host_scripts():
    svc = dict((n, s) for _, n, s in _socket_services())["openhands"]
    assert svc["ports"] == ["127.0.0.1:3003:3000"]      # scripts/validate-phase11.sh uses localhost:3003
