"""
Scrapes of Qdrant, Caddy and MinIO: each target is on a network Prometheus
shares, no secret is in a tracked file, Caddy's admin API stays on loopback, and
the MinIO job exists only when its token is set.
"""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
PROM_DIR = REPO / "configs" / "prometheus"
CADDYFILE = (REPO / "configs" / "caddy" / "Caddyfile.security").read_text(encoding="utf-8")


def _yaml(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _service(compose, name):
    return _yaml(REPO / "docker" / compose)["services"][name]


def _jobs(path):
    return {j["job_name"]: j for j in _yaml(path)["scrape_configs"]}


def _networks(compose, name):
    doc = _yaml(REPO / "docker" / compose)
    keys = doc["services"][name].get("networks") or ["default"]
    return {(doc["networks"][k] or {}).get("name", k) for k in keys}


@pytest.mark.parametrize("compose,service", [
    ("compose.storage.yml", "qdrant"),
    ("compose.storage.yml", "minio"),
    ("compose.caddy.yml", "caddy"),
])
def test_prometheus_shares_a_network_with_the_target(compose, service):
    assert _networks("compose.monitoring.yml", "prometheus") & _networks(compose, service)


def test_qdrant_job():
    job = _jobs(PROM_DIR / "prometheus.yml")["qdrant"]
    assert job["static_configs"][0]["targets"] == ["qdrant:6333"]
    # no key is configured; if one is added, the scrape needs it too
    assert not [e for e in _service("compose.storage.yml", "qdrant")["environment"] if "API_KEY" in e]


def test_alertmanager_job():
    job = _jobs(PROM_DIR / "prometheus.yml")["alertmanager"]
    assert job["static_configs"][0]["targets"] == ["alertmanager:9093"]
    command = _service("compose.monitoring.yml", "alertmanager")["command"][0]
    assert "--web.listen-address=:9093" in command
    assert _networks("compose.monitoring.yml", "prometheus") & _networks("compose.monitoring.yml", "alertmanager")


def test_caddy_metrics_listener_is_not_the_admin_api_and_not_published():
    job = _jobs(PROM_DIR / "prometheus.yml")["caddy"]
    # DNS discovery: no target (so no ServiceDown) on a host without Caddy
    assert "static_configs" not in job
    port = job["dns_sd_configs"][0]["port"]
    assert port != 2019
    assert not [p for p in _service("compose.caddy.yml", "caddy")["ports"] if str(port) in str(p)]
    site = re.search(rf"^http://:{port} \{{\n(.*?)^\}}", CADDYFILE, re.M | re.S).group(1)
    assert "handle /metrics {\n\t\tmetrics\n\t}" in site and "respond 404" in site
    assert "reverse_proxy" not in site
    code = "\n".join(l for l in CADDYFILE.splitlines() if not l.lstrip().startswith("#"))
    assert not re.search(r"^\s*admin\b", code, re.M) and ":2019" not in code


def test_minio_job_takes_its_token_from_a_file():
    assert "minio" not in _jobs(PROM_DIR / "prometheus.yml")
    job = _jobs(PROM_DIR / "optional" / "minio.yml")["minio"]
    assert job["authorization"] == {"credentials_file": "/tmp/minio-token"}
    assert job["metrics_path"] == "/minio/v2/metrics/cluster"
    # :9000 is published to the LAN, so the metrics must not be public
    env = _service("compose.storage.yml", "minio")["environment"]
    assert not [e for e in env if e.startswith("MINIO_PROMETHEUS_AUTH_TYPE")]


@pytest.mark.parametrize("token", ["", "fake.jwt-token_1"])
def test_entrypoint_adds_the_minio_job_only_with_a_token(tmp_path, token):
    prom = _service("compose.monitoring.yml", "prometheus")
    assert prom["environment"] == ["MINIO_PROMETHEUS_TOKEN=${MINIO_PROMETHEUS_TOKEN:-}"]
    assert _yaml(PROM_DIR / "prometheus.yml")["scrape_config_files"] == ["/tmp/scrape/*.yml"]
    argv = prom["entrypoint"]
    assert argv[:2] == ["/bin/sh", "-c"] and argv[3] == "prometheus"
    snippet = argv[2].replace("$$", "$").replace("/tmp/", f"{tmp_path}/") \
        .replace("exec /bin/prometheus", "echo")
    out = subprocess.run(["sh", "-c", snippet, "prometheus", "--flag=a b"], check=True,
                         capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "MINIO_PROMETHEUS_TOKEN": token})
    assert out.stdout.strip() == "--flag=a b"  # `command` still reaches prometheus
    link = tmp_path / "scrape" / "minio.yml"
    if token:
        assert (tmp_path / "minio-token").read_text() == token
        assert (tmp_path / "minio-token").stat().st_mode & 0o077 == 0
        assert str(link.readlink()) == "/etc/prometheus/optional/minio.yml"
    else:
        assert not (tmp_path / "minio-token").exists() and not link.is_symlink()
