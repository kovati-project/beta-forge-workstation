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


# #213: services with no login of their own are published on loopback only. Caddy
# (configs/caddy/Caddyfile.security) is the way in from the LAN where one is needed.
LOOPBACK_ONLY = {
    "compose.studio.yml": {"comfyui": "8188", "invokeai": "9090", "rembg": "8190"},
    "compose.training.yml": {"kohya": "7860", "unsloth": ("8501", "8889")},
    "compose.storage.yml": {"qdrant": ("6333", "6334"), "postgres": "5432"},
    # node-exporter is not here since #290: it runs in the host network namespace
    # (no `ports:`), see test_node_exporter_is_a_host_process below.
    "compose.monitoring.yml": {"prometheus": "9091", "dcgm-exporter": "9400",
                               "cadvisor": "8989", "alertmanager": "9093"},
    "compose.voice.yml": {"piper-openai": "5000"},
    "compose.webui.yml": {"searxng": "8080"},
    # #329: Caddy (dify.ai.local, Authentik) and dify-web reach it by container name
    "compose.agentic.yml": {"dify-api": "5001"},
}
# Deliberately on all interfaces: LAN clients use them directly (docs/security/access-model.md).
LAN_PORTS = {"8000", "8001", "8002", "8003", "8004", "8005", "8014", "8015", "9099"}


def _published(compose):
    doc = yaml.safe_load((DOCKER / compose).read_text(encoding="utf-8"))
    return {n: [str(p) for p in s.get("ports") or []] for n, s in doc["services"].items()}


@pytest.mark.parametrize("compose", sorted(LOOPBACK_ONLY))
def test_services_without_a_login_publish_on_loopback_only(compose):
    published = _published(compose)
    for name, ports in LOOPBACK_ONLY[compose].items():
        want = {ports} if isinstance(ports, str) else set(ports)
        got = published[name]
        assert {p.split(":")[1] for p in got} == want, f"{compose}: {name} {got}"
        assert all(p.startswith("127.0.0.1:") for p in got), f"{compose}: {name} publishes {got}"


def test_vllm_and_whisper_ports_stay_on_the_lan():
    inf = _published("compose.inference.yml")      # whisper lives here since #250
    seen = {p.split(":")[0] for ports in inf.values() for p in ports}
    assert "whisper" in inf and "9099:8000" in inf["whisper"]
    assert "whisper" not in _published("compose.voice.yml")
    assert seen == LAN_PORTS


def test_node_exporter_is_a_host_process_on_loopback_and_docker0_only():
    """#290: node-exporter needs the host's network namespace to report the host's
    NICs, so it has no `ports:` and its listen addresses are what keeps it off the
    LAN (UFW is not relied on): loopback and the docker0 gateway, which is where
    host.docker.internal (host-gateway) points for Prometheus. Never all interfaces."""
    doc = yaml.safe_load((DOCKER / "compose.monitoring.yml").read_text(encoding="utf-8"))
    ne = doc["services"]["node-exporter"]
    assert ne.get("network_mode") == "host" and "ports" not in ne
    listen = [a.split("=", 1)[1] for a in ne["command"] if a.startswith("--web.listen-address=")]
    assert listen == ["127.0.0.1:9100", "${NODE_EXPORTER_DOCKER_GATEWAY:-172.17.0.1}:9100"]
    assert "host.docker.internal:host-gateway" in doc["services"]["prometheus"]["extra_hosts"]
