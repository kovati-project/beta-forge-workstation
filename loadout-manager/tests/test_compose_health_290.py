"""#290: compose healthchecks and start order, monitoring settings, image pins.

Static checks on the compose files and monitoring configs; nothing is started.
"""
import json
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"


def _services(name):
    return yaml.safe_load((DOCKER / name).read_text(encoding="utf-8"))["services"]


def _env(svc):
    return dict(e.split("=", 1) for e in svc.get("environment", []))


VLLM = ("vllm-pair-a", "vllm-pair-b", "vllm-4gpu", "vllm-embed", "vllm-huihui",
        "vllm-huihui-coder", "vllm-huihui-coder-fp8", "vllm-huihui-fp8")


def test_every_vllm_service_has_a_health_probe_with_a_long_start_period():
    svcs = _services("compose.inference.yml")
    vllm = {n for n, s in svcs.items() if s["image"].startswith("vllm/vllm-openai:")}
    assert vllm == set(VLLM)
    for name in VLLM:
        hc = svcs[name]["healthcheck"]
        assert "http://127.0.0.1:8000/health" in " ".join(hc["test"]), name
        assert hc["test"][1] == "python3", name  # the CUDA base image has no curl
        assert int(hc["start_period"].rstrip("s")) >= 600, name


@pytest.mark.parametrize("compose,service", [
    ("compose.storage.yml", "postgres"),
    ("compose.storage.yml", "qdrant"),
    ("compose.agentic.yml", "n8n"),
    ("compose.agentic.yml", "dify-db"),
    ("compose.agentic.yml", "dify-redis"),
    ("compose.loadout.yml", "loadout-manager"),
    ("compose.studio.yml", "comfyui"),
    ("compose.studio.yml", "rembg"),
])
def test_service_has_a_healthcheck(compose, service):
    assert _services(compose)[service].get("healthcheck", {}).get("test"), service


@pytest.mark.parametrize("compose,service,deps", [
    ("compose.auth.yml", "authentik", ("postgres", "redis")),
    ("compose.auth.yml", "authentik-worker", ("postgres", "redis")),
    ("compose.storage.yml", "langfuse", ("postgres",)),
    ("compose.monitoring.yml", "grafana", ("prometheus",)),
])
def test_dependents_wait_for_healthy(compose, service, deps):
    svcs = _services(compose)
    depends = svcs[service]["depends_on"]
    for dep in deps:
        assert depends[dep]["condition"] == "service_healthy", (service, dep)
        assert svcs[dep].get("healthcheck"), dep


def test_authentik_redis_healthcheck_authenticates():
    redis = _services("compose.auth.yml")["redis"]
    # a bare `redis-cli ping` gets NOAUTH from a password-protected server
    assert _env(redis)["REDISCLI_AUTH"] == "${AUTHENTIK_REDIS_PASSWORD}"
    assert "PONG" in " ".join(redis["healthcheck"]["test"])


def test_prometheus_has_no_lifecycle_api():
    assert "--web.enable-lifecycle" not in _services("compose.monitoring.yml")["prometheus"]["command"]


def test_grafana_installs_no_angular_plugins():
    assert "GF_INSTALL_PLUGINS" not in _env(_services("compose.monitoring.yml")["grafana"])


def test_node_exporter_sees_the_host():
    svcs = _services("compose.monitoring.yml")
    ne = svcs["node-exporter"]
    assert ne["network_mode"] == "host" and ne["pid"] == "host"
    assert "ports" not in ne  # meaningless (and rejected) with host networking
    assert "host.docker.internal:host-gateway" in svcs["prometheus"]["extra_hosts"]
    prom = yaml.safe_load((REPO / "configs" / "prometheus" / "prometheus.yml").read_text(encoding="utf-8"))
    job = next(j for j in prom["scrape_configs"] if j["job_name"] == "node-metrics")
    sc = job["static_configs"][0]
    assert sc["targets"] == ["host.docker.internal:9100"]
    assert sc["labels"]["instance"] == "node-exporter:9100"  # series keep their identity


def test_dcgm_counters_enable_the_alerted_fields():
    csv = (REPO / "configs" / "dcgm" / "counters.csv").read_text(encoding="utf-8")
    enabled = {l.split(",")[0].strip() for l in csv.splitlines() if l.strip() and not l.startswith("#")}
    alerts = (REPO / "configs" / "prometheus" / "alerts.yml").read_text(encoding="utf-8")
    used = set(re.findall(r"\bDCGM_FI_[A-Z_]+", "\n".join(
        l for l in alerts.splitlines() if not l.lstrip().startswith("#"))))
    assert used <= enabled, used - enabled


def test_dcgm_dashboard_has_no_legacy_graph_panels():
    dash = json.loads((REPO / "configs" / "grafana" / "provisioning" / "dashboards" / "json"
                       / "nvidia-dcgm.json").read_text(encoding="utf-8"))
    assert [p["title"] for p in dash["panels"] if p["type"] == "graph"] == []


def test_label_studio_has_no_default_password():
    ls = _services("compose.training.yml")["label-studio"]
    assert _env(ls)["LABEL_STUDIO_PASSWORD"] == "${LABEL_STUDIO_PASSWORD:-}"
    assert "refusing to start" in ls["command"][2]
    assert ls["command"][2].rstrip().endswith("exec label-studio")


# A major-only tag (caddy:2-alpine, redis:7-alpine, langfuse:2) or a Python
# minor-only one (python:3.12-slim). postgres:16.16 is a full version: PostgreSQL
# numbers releases major.minor.
FLOATING = re.compile(r":\d+(-[a-z]+)?$|^python:\d+\.\d+(-[a-z]+)?$")


def test_no_major_or_minor_only_tags():
    """caddy:2-alpine, postgres:16-alpine, redis:7-alpine, python:3.12-slim and
    langfuse:2 followed every new release (#290)."""
    floating = []
    for f in sorted(DOCKER.glob("compose.*.yml")):
        for name, svc in yaml.safe_load(f.read_text(encoding="utf-8"))["services"].items():
            image = re.sub(r"\$\{[A-Z_]+:-([^}]*)\}", r"\1", svc.get("image", ""))
            if "build" in svc or "@sha256:" in image:
                continue
            if FLOATING.search(image):
                floating.append(f"{f.name}:{name}={image}")
    assert floating == []
