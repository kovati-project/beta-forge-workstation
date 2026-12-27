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
    # #329: Caddy (dify.ai.local, Authentik) and dify-web reach it by container name.
    # #369: dify-web too; Caddy sends everything but the API paths to dify-web:3000.
    "compose.agentic.yml": {"dify-api": "5001", "dify-web": "3010"},
    # #291 (owner decision 2026-12-25): the overseer checks its own bearer token, but the
    # LAN reaches it through Caddy (overseer.ai.local); host scripts use localhost:3004.
    "compose.codegen.yml": {"openhands-overseer": "3004"},
    # #213 (owner decision 2026-12-25): vLLM has no --api-key and whisper no login. LAN
    # clients use https://ai.local/v1 (Caddy -> loadout-manager :8801, a key or Authentik);
    # containers use the container name or loadout-manager:8801; host scripts localhost.
    "compose.inference.yml": {
        "vllm-pair-a": "8000", "vllm-pair-b": "8001", "vllm-4gpu": "8002", "vllm-embed": "8003",
        "vllm-huihui-fp8": "8004", "vllm-huihui-coder-fp8": "8005",
        "vllm-huihui": "8014", "vllm-huihui-coder": "8015", "whisper": "9099",
    },
}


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


def test_every_vllm_and_whisper_port_is_on_loopback():
    """#213: no inference port is left on the LAN, including one added later."""
    inf = _published("compose.inference.yml")      # whisper lives here since #250
    assert "whisper" not in _published("compose.voice.yml")
    published = {n: p for n, p in inf.items() if p}
    assert set(published) == set(LOOPBACK_ONLY["compose.inference.yml"])
    for name, ports in published.items():
        assert all(p.startswith("127.0.0.1:") and p.endswith(":8000") for p in ports), (name, ports)


def test_the_lan_path_to_the_models_is_caddy_not_a_published_proxy_port():
    """LAN clients reach the models at https://ai.local/v1 (Caddy) since #213; port 8801
    itself stays unpublished (#290)."""
    caddyfile = (DOCKER.parent / "configs" / "caddy" / "Caddyfile.security").read_text(encoding="utf-8")
    assert "reverse_proxy loadout-manager-caddy:8801" in caddyfile
    for _, _, _, port in _bindings():
        assert port != "8801"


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


# #369: every published port in every compose file is on loopback unless it is listed
# here. A new service, or a port added to an existing one, fails until it is bound to
# 127.0.0.1 or added below with the reason it must be reachable from the LAN.
# (compose file, service) -> host ports published on all interfaces.
ALL_INTERFACES = {
    # the way in from the LAN: Caddy, and Authentik, which Caddy's forward-auth sends to
    ("compose.caddy.yml", "caddy"): {"80", "443"},
    ("compose.auth.yml", "authentik"): {"9080", "9443"},
    # protects itself (SELF_PROTECTED above)
    ("compose.loadout.yml", "loadout-manager"): {"8800"},
    # still on all interfaces, not yet moved behind Caddy (#213, #68); bind them to
    # loopback and take them out of this list when they are
    ("compose.storage.yml", "minio"): {"9000"},          # the S3 API has no Caddy route
    ("compose.webui.yml", "open-webui"): {"3000"},
}


def _bindings():
    """(compose, service, host ip or None, host port) for every published port."""
    for path in sorted(DOCKER.glob("compose.*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, svc in (doc.get("services") or {}).items():
            for port in svc.get("ports") or []:
                if isinstance(port, dict):          # long form
                    yield path.name, name, port.get("host_ip"), str(port.get("published", ""))
                    continue
                parts = str(port).split("/")[0].rsplit(":", 2)
                if len(parts) == 3:
                    yield path.name, name, parts[0], parts[1]
                elif len(parts) == 2:
                    yield path.name, name, None, parts[0]
                else:                               # container port only: random host port
                    yield path.name, name, None, ""


def test_no_port_is_published_on_all_interfaces_unless_allow_listed():
    exposed = {}
    for compose, name, ip, port in _bindings():
        if ip in ("127.0.0.1", "[::1]", "::1"):
            continue
        assert ip in (None, "", "0.0.0.0"), f"{compose}: {name} binds {ip}:{port}; add a case for it here"
        exposed.setdefault((compose, name), set()).add(port)
    unexpected = {k: v - ALL_INTERFACES.get(k, set()) for k, v in exposed.items()}
    unexpected = {k: v for k, v in unexpected.items() if v}
    assert not unexpected, f"published on all interfaces and not allow-listed: {unexpected}"
    # and the list does not keep entries that are no longer exposed
    stale = {k: v - exposed.get(k, set()) for k, v in ALL_INTERFACES.items()}
    stale = {k: v for k, v in stale.items() if v}
    assert not stale, f"allow-listed but no longer published on all interfaces: {stale}"


def test_caddy_reaches_dify_web_by_container_name():
    """#369: with 3010 on loopback, Caddy must use the Docker network, not the host port."""
    caddyfile = (DOCKER.parent / "configs" / "caddy" / "Caddyfile.security").read_text(encoding="utf-8")
    assert "reverse_proxy dify-web:3000" in caddyfile
    assert ":3010" not in caddyfile


def test_caddy_reaches_the_overseer_by_container_name():
    """#291: with 3004 on loopback, Caddy must use the Docker network, not the host port."""
    caddyfile = (DOCKER.parent / "configs" / "caddy" / "Caddyfile.security").read_text(encoding="utf-8")
    assert "reverse_proxy openhands-overseer:8080" in caddyfile
    assert ":3004" not in caddyfile


# #68: Caddy serves these under https://ai.local/, and they already write that address into
# their pages. From another machine there is no way in but Caddy, so its route must be there.
@pytest.mark.parametrize("compose,name,mapping,upstream", [
    ("compose.monitoring.yml", "grafana", "127.0.0.1:3001:3000", "grafana:3000"),
    ("compose.storage.yml", "minio", "127.0.0.1:9001:9001", "minio:9001"),
    ("compose.training.yml", "label-studio", "127.0.0.1:8081:8080", "label-studio:8080"),
    ("compose.training.yml", "jupyterlab", "127.0.0.1:8888:8888", "jupyterlab:8888"),
])
def test_web_pages_behind_caddy_publish_on_loopback_only(compose, name, mapping, upstream):
    assert mapping in _published(compose)[name]
    caddyfile = (DOCKER.parent / "configs" / "caddy" / "Caddyfile.security").read_text(encoding="utf-8")
    assert f"reverse_proxy {upstream}" in caddyfile


# #474: both have a login, but an unclaimed one (n8n without an owner, open Langfuse sign-up)
# belongs to whoever reaches it first, so the LAN goes through Caddy and Authentik only.
@pytest.mark.parametrize("compose,name,mapping", [
    ("compose.agentic.yml", "n8n", "127.0.0.1:5678:5678"),
    ("compose.storage.yml", "langfuse", "127.0.0.1:3002:3000"),
])
def test_n8n_and_langfuse_publish_on_loopback_only(compose, name, mapping):
    assert _published(compose)[name] == [mapping]


def test_langfuse_sign_up_is_disabled_unless_docker_env_says_otherwise():
    """#474: AUTH_DISABLE_SIGNUP is langfuse:2's own switch; the default must be closed."""
    doc = yaml.safe_load((DOCKER / "compose.storage.yml").read_text(encoding="utf-8"))
    env = [e for e in doc["services"]["langfuse"]["environment"] if e.startswith("AUTH_DISABLE_SIGNUP=")]
    assert env == ["AUTH_DISABLE_SIGNUP=${LANGFUSE_AUTH_DISABLE_SIGNUP:-true}"]
    example = (DOCKER / ".env.example").read_text(encoding="utf-8")
    # documented, commented out: a copied .env.example must not open sign-up
    assert "\n# LANGFUSE_AUTH_DISABLE_SIGNUP=true\n" in example
    assert not [l for l in example.splitlines() if l.startswith("LANGFUSE_AUTH_DISABLE_SIGNUP=")]
