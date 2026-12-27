"""#290: compose healthchecks and start order, monitoring settings, image pins.

Static checks on the compose files and monitoring configs; nothing is started.
"""
import http.server
import json
import re
import socket
import subprocess
import sys
import threading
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


def test_langfuse_healthcheck_can_pass_in_its_image():
    # #31: the image has no curl, the server does not listen on loopback and
    # /api/health is a 404, so the old probe left a working Langfuse unhealthy.
    kind, probe = _services("compose.storage.yml")["langfuse"]["healthcheck"]["test"]
    assert kind == "CMD-SHELL"  # a shell has to expand $HOSTNAME
    assert probe.startswith("wget ")
    assert "http://$$HOSTNAME:3000/api/public/health?failIfDatabaseUnavailable=true" in probe


def test_authentik_redis_healthcheck_authenticates():
    redis = _services("compose.auth.yml")["redis"]
    # a bare `redis-cli ping` gets NOAUTH from a password-protected server
    assert _env(redis)["REDISCLI_AUTH"] == "${AUTHENTIK_REDIS_PASSWORD}"
    assert "PONG" in " ".join(redis["healthcheck"]["test"])


UI_PROBES = [  # compose file, service, port and path probed, least start_period in s
    ("compose.webui.yml", "open-webui", 8080, "/health", 300),
    ("compose.webui.yml", "searxng", 8080, "/healthz", 60),
    ("compose.training.yml", "kohya", 7860, "/", 300),
    ("compose.training.yml", "label-studio", 8080, "/health", 300),
    ("compose.training.yml", "jupyterlab", 8888, "/jupyter/api", 120),
]


@pytest.mark.parametrize("compose,service,port,path,start", UI_PROBES)
def test_web_and_training_ui_probes(compose, service, port, path, start):
    hc = _services(compose)[service]["healthcheck"]
    assert f"http://127.0.0.1:{port}{path}" in " ".join(hc["test"])
    assert hc["test"][1] == ("curl" if service == "open-webui" else "python3")
    assert int(hc["start_period"].rstrip("s")) >= start


@pytest.mark.parametrize("compose,service", [(c, s) for c, s, *_ in UI_PROBES if s != "open-webui"])
def test_python_probes_pass_on_200_and_fail_otherwise(compose, service):
    """The one-liners themselves, run against a local server on a free port."""
    hc = _services(compose)[service]["healthcheck"]
    code = hc["test"][3]
    port, path = next((p, q) for _, s, p, q, _ in UI_PROBES if s == service)

    class Handler(http.server.BaseHTTPRequestHandler):
        status = 200

        def do_GET(self):
            self.send_response(self.status if self.path == path else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    code = code.replace(f":{port}/", f":{server.server_port}/")

    def probe():
        return subprocess.run([sys.executable, "-c", code], env={}, capture_output=True,
                              timeout=30).returncode

    try:
        assert probe() == 0
        Handler.status = 503
        assert probe() != 0
    finally:
        server.shutdown()
        server.server_close()
    assert probe() != 0  # nothing listening


def test_unsloth_probe_is_a_tcp_connect_to_studio():
    hc = _services("compose.training.yml")["unsloth"]["healthcheck"]
    code = hc["test"][3]
    assert hc["test"][1] == "python3" and "('127.0.0.1', 8000)" in code
    assert int(hc["start_period"].rstrip("s")) >= 600
    with socket.create_server(("127.0.0.1", 0)) as server:
        code = code.replace("8000)", f"{server.getsockname()[1]})")
        assert subprocess.run([sys.executable, "-c", code], env={}, timeout=30).returncode == 0
    assert subprocess.run([sys.executable, "-c", code], env={}, capture_output=True,
                          timeout=30).returncode != 0


def test_the_batch_training_job_has_no_healthcheck():
    # it listens on nothing; a probe could only mislead
    assert "healthcheck" not in _services("compose.training.yml")["axolotl"]


def test_prometheus_has_no_lifecycle_api():
    assert "--web.enable-lifecycle" not in _services("compose.monitoring.yml")["prometheus"]["command"]


def test_a_slow_prometheus_start_does_not_count_as_unhealthy():
    """Grafana depends on a healthy Prometheus, so an early "unhealthy" stops its start."""
    services = _services("compose.monitoring.yml")
    assert services["grafana"]["depends_on"]["prometheus"]["condition"] == "service_healthy"
    assert int(services["prometheus"]["healthcheck"]["start_period"].rstrip("s")) >= 60


def test_grafana_cannot_write_to_the_provisioning_files_in_the_checkout():
    volumes = _services("compose.monitoring.yml")["grafana"]["volumes"]
    assert [v for v in volumes if ":/etc/grafana/provisioning" in v] == [
        "../configs/grafana/provisioning:/etc/grafana/provisioning:ro"]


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


def test_label_studios_refusal_does_not_send_to_the_full_secrets_run():
    """It replaces every secret of an existing docker/.env."""
    command = _services("compose.training.yml")["label-studio"]["command"][2]
    assert "run: bash scripts/init-secrets.sh" not in command
    assert "Set it there" in command and "replace every secret" in command


def test_grafana_refuses_a_first_start_without_an_admin_password(tmp_path):
    """#404: Grafana ignores an empty GF_SECURITY_ADMIN_PASSWORD and creates admin/admin
    on its LAN port. No `${VAR:?}` (it would break `compose config` without a .env).
    The password is read only then, so an existing database still starts, with a warning."""
    gf =_services("compose.monitoring.yml")["grafana"]
    assert _env(gf)["GF_SECURITY_ADMIN_PASSWORD"] == "${GF_ADMIN_PASSWORD:-}"
    argv = gf["entrypoint"]
    assert argv[:2] == ["/bin/sh", "-c"], argv
    snippet = argv[2].replace("$$", "$")
    assert snippet.rstrip().endswith("exec /run.sh")   # the image's own entrypoint
    snippet = snippet.replace("exec /run.sh", "echo started").replace("/var/lib/grafana", str(tmp_path))

    def start(env):
        return subprocess.run(["sh", "-c", snippet], env={"PATH": "/usr/bin:/bin", **env},
                              capture_output=True, text=True)

    empty = ({}, {"GF_SECURITY_ADMIN_PASSWORD": ""})
    for env in empty:
        r = start(env)
        assert r.returncode == 1 and "started" not in r.stdout, env
        assert "refusing to create" in r.stderr
    r = start({"GF_SECURITY_ADMIN_PASSWORD": "pw"})
    assert r.returncode == 0 and r.stdout.strip() == "started" and r.stderr == ""
    (tmp_path / "grafana.db").write_text("")
    for env in empty:
        r = start(env)
        assert r.returncode == 0 and r.stdout.strip() == "started", env
        assert "WARNING" in r.stderr and "reset-admin-password" in r.stderr


def test_grafana_admin_password_is_generated():
    script = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    assert "GF_ADMIN_PASSWORD=$(gen" in script and " GF_ADMIN_PASSWORD " in script


# A major-only tag (caddy:2-alpine, redis:7-alpine, langfuse:2) or a Python
# minor-only one (python:3.12-slim). postgres:16.16 is a full version: PostgreSQL
# numbers releases major.minor.
FLOATING = re.compile(r":\d+(-[a-z]+)?$|^python:\d+\.\d+(-[a-z]+)?$")
# A tag with no digit at all: a distribution codename (debian:bookworm-slim,
# ubuntu:noble) or a bare variant (alpine) moves to every new snapshot (#376).
# The registry port of host:5000/x is not a tag: only the last path part counts.
CODENAME = re.compile(r":[^:/@\d]+$")


def test_no_major_or_minor_only_tags():
    """caddy:2-alpine, postgres:16-alpine, redis:7-alpine, python:3.12-slim and
    langfuse:2 followed every new release (#290)."""
    floating = []
    for f in sorted(DOCKER.glob("compose.*.yml")):
        for name, svc in yaml.safe_load(f.read_text(encoding="utf-8"))["services"].items():
            image = re.sub(r"\$\{[A-Z_]+:-([^}]*)\}", r"\1", svc.get("image", ""))
            if "build" in svc or "@sha256:" in image:
                continue
            if FLOATING.search(image) or CODENAME.search(image):
                floating.append(f"{f.name}:{name}={image}")
    assert floating == []


def _dockerfile_bases(path):
    """Base images of a Dockerfile: ARG defaults substituted, stages and scratch skipped."""
    args, stages, bases = {}, set(), []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if len(words) >= 2 and words[0].upper() == "ARG" and "=" in words[1]:
            k, v = words[1].split("=", 1)
            args[k] = v.strip("\"'")
        elif words and words[0].upper() == "FROM":
            rest = [w for w in words[1:] if not w.startswith("--")]
            image = re.sub(r"\$\{(\w+)(?::-([^}]*))?\}",
                           lambda m: args.get(m.group(1), m.group(2) or ""), rest[0])
            if image != "scratch" and image not in stages:
                bases.append(image)
            if len(rest) >= 3 and rest[1].upper() == "AS":
                stages.add(rest[2])
    return bases


def test_dockerfile_base_images_are_not_major_or_minor_only():
    """The images built from docker/ (the MCP servers, MinIO) start FROM exact
    tags too: python:3.12-slim in mcp-fetch followed every Python patch (#290)."""
    found = {}
    for f in sorted(DOCKER.rglob("Dockerfile*")):
        for image in _dockerfile_bases(f):
            found[image] = f.relative_to(REPO).as_posix()
    assert found.get("python:3.12.16-slim") == "docker/mcp/fetch/Dockerfile"
    assert found.get("debian:bookworm-20261218-slim") == "docker/mcp/code-exec/Dockerfile"
    floating = [f"{where}={image}" for image, where in found.items()
                if "@sha256:" not in image and (FLOATING.search(image) or CODENAME.search(image))]
    assert floating == []


def test_floating_rule_catches_dockerfile_shapes():
    for image in ("python:3.12-slim", "node:24-alpine", "redis:7"):
        assert FLOATING.search(image), image
    for image in ("python:3.12.16-slim", "node:24.24.0-alpine", "golang:1.24.8-bookworm"):
        assert not FLOATING.search(image), image


def test_codename_rule_catches_codename_only_tags():
    for image in ("debian:bookworm-slim", "ubuntu:noble", "debian:trixie", "node:alpine"):
        assert CODENAME.search(image), image
    for image in ("debian:bookworm-20261218-slim", "golang:1.24.8-bookworm", "ubuntu:24.04",
                  "node:24.24.0-alpine3.25", "localhost:5000/team/app", "kovati/mcp-code-exec:5"):
        assert not CODENAME.search(image), image
