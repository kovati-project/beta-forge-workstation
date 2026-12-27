"""
Every deployed app is in config.SERVICE_MAP (status, logs, Tools page).

Dify, OpenHands, Label Studio, JupyterLab, Unsloth, SearXNG, the exporters and
a few more had no entry, so the UI could show neither their status nor their
logs. Adding them must not widen anything else: some are log-only
(config.LOG_ONLY_SERVICES), the GPU gate still applies, and the stack update
still applies exactly what it did before.
"""

import re
from pathlib import Path

import pytest
import yaml

from test_service_gates_and_storage_delete import (FakeContainer, start, stop,  # noqa: F401
                                                   svc)
from test_stack_rollback import _post_update, _rollback, stack  # noqa: F401

DOCKER = Path(__file__).resolve().parents[2] / "docker"

# Containers that run once to prepare a volume or database and exit: not apps.
ONE_SHOT = {
    "alertmanager-init-permissions", "caddy-init-permissions", "dify-init-permissions",
    "dify-plugin-db-init", "minio-init-permissions", "qdrant-init-permissions",
}

LOG_ONLY = [
    "dify-web", "dify-api", "dify-worker", "dify-beat", "dify-plugin-daemon",
    "dify-sandbox", "dify-ssrf-proxy", "dify-db", "dify-redis",
    "mcp-relay", "mcp-egress",
    "dcgm-exporter", "node-exporter", "cadvisor", "alertmanager",
    "authentik-worker", "authentik-postgres", "loadout-manager", "openhands-overseer",
]
# No GPU, no database: started and stopped like n8n or rembg.
CONTROLLABLE = ["openhands", "label-studio", "searxng", "piper-openai"]
# GPU apps: the existing GPU gate decides (only inside the active loadout).
GPU_APPS = ["jupyterlab", "unsloth"]
ADDED = LOG_ONLY + CONTROLLABLE + GPU_APPS


def _compose_containers():
    """{container_name: (compose file, compose service)} over docker/compose.*.yml."""
    found = {}
    for f in DOCKER.glob("compose.*.yml"):
        for key, spec in (yaml.safe_load(f.read_text()).get("services") or {}).items():
            found[(spec or {}).get("container_name")] = (f.name, key)
    return found


@pytest.fixture
def env(svc):
    """The secrets the new services' start needs."""
    path = svc.mod._ENV_FILE
    path.write_text(path.read_text() + "LABEL_STUDIO_PASSWORD=pw\nJUPYTER_TOKEN=tok\n")
    return path


def test_every_compose_app_is_in_the_service_map(lm):
    """A new compose service must be added to SERVICE_MAP (or to ONE_SHOT here)."""
    import config
    missing = set(_compose_containers()) - set(config.SERVICE_MAP.values()) - ONE_SHOT
    assert not missing, f"no SERVICE_MAP entry for: {sorted(missing)}"


@pytest.mark.parametrize("name", ADDED)
def test_logs_of_an_added_service(lm, svc, name):
    svc.install(FakeContainer(name))
    r = svc.api.client.get(f"/api/services/{name}/logs")
    assert r.status_code == 200, r.text
    assert r.json() == {"logs": [f"logs of {name}"]}


def test_list_reports_which_services_are_log_only(lm, svc):
    svc.install(FakeContainer("dify-db"), FakeContainer("openhands", "exited"),
                FakeContainer("openhands-overseer", "exited"))    # opt-in: listed once set up
    body = svc.api.client.get("/api/services").json()

    assert set(ADDED) <= set(body)
    assert {n for n, s in body.items() if s["log_only_reason"]} == set(LOG_ONLY)
    assert body["dify-db"]["status"] == "running"
    assert body["openhands"] == {
        "status": "stopped", "status_detail": None, "port": 3003, "image": "img/openhands:1",
        "uptime_seconds": 0, "compose_file": "compose.codegen.yml", "gpus": [],
        "log_only_reason": None, "disabled_reason": None, "container": "openhands", "gpu": False,
        "database": False, "managed_by_loadout": None}
    assert body["jupyterlab"]["gpus"] == [0] and body["unsloth"]["gpus"] == [0, 3]
    one = svc.api.client.get("/api/services/dify-db").json()
    assert one["log_only_reason"] == body["dify-db"]["log_only_reason"]


@pytest.mark.parametrize("line, listed", [
    ("", False),                                       # off by default: as if not there
    ("OVERSEER_API_TOKEN=\n", False),
    ("OVERSEER_API_TOKEN=''\n", False),
    ("# OVERSEER_API_TOKEN=fake\n", False),
    ("OVERSEER_API_TOKEN=fake-token\n", True),         # set up, container gone: shown as down
], ids=["no-key", "empty", "quoted-empty", "commented", "set"])
def test_the_overseer_is_listed_only_once_set_up(lm, svc, line, listed):
    env_file = svc.mod._ENV_FILE
    env_file.write_text(env_file.read_text() + line)
    svc.install(FakeContainer("openhands"))
    body = svc.api.client.get("/api/services").json()
    assert ("openhands-overseer" in body) is listed
    assert "openhands" in body and "n8n" in body       # nothing else is left out


@pytest.mark.parametrize("status", ["running", "exited"])
def test_an_overseer_with_a_container_is_listed_without_its_token(lm, svc, status):
    svc.install(FakeContainer("openhands-overseer", status))
    assert "openhands-overseer" in svc.api.client.get("/api/services").json()


@pytest.mark.parametrize("name", LOG_ONLY)
def test_log_only_service_is_neither_started_nor_stopped(lm, svc, name):
    running, stopped = FakeContainer(name), FakeContainer(name, "exited")
    svc.install(running)
    r = stop(svc.api, name)
    assert r.status_code == 409, r.text
    assert "cannot be started or stopped here" in r.json()["detail"]["message"]
    svc.install(stopped)
    assert start(svc.api, name).status_code == 409
    assert (running.stopped, stopped.started) == (0, 0)


def test_log_only_service_without_a_container_is_not_created(lm, svc, monkeypatch):
    """`up -d --no-deps dify-api` would skip its database and init containers."""
    async def fake_compose(*args, **kwargs):
        raise AssertionError("compose must not run")
    monkeypatch.setattr(svc.mod, "_compose", fake_compose)
    svc.install()
    assert start(svc.api, "dify-api").status_code == 409


@pytest.mark.parametrize("name", CONTROLLABLE)
def test_added_app_can_be_started_and_stopped(lm, svc, env, name):
    c = FakeContainer(name, "exited")
    svc.install(c)
    assert start(svc.api, name).status_code == 200
    assert stop(svc.api, name).status_code == 200
    assert (c.started, c.stopped) == (1, 1)


@pytest.mark.parametrize("name,compose_file", [
    ("openhands", "compose.codegen.yml"), ("label-studio", "compose.training.yml"),
    ("searxng", "compose.webui.yml"), ("piper-openai", "compose.voice.yml")])
def test_missing_container_is_created_from_its_compose_file(lm, svc, env, monkeypatch,
                                                            name, compose_file):
    svc.install()
    seen = []

    async def fake_compose(f, *args, profile=None):
        seen.append((f, args, profile))
        return 0, ""
    monkeypatch.setattr(svc.mod, "_compose", fake_compose)
    assert start(svc.api, name).status_code == 200
    assert seen == [(compose_file, ("up", "-d", "--no-deps", name), None)]


@pytest.mark.parametrize("name,key", [("label-studio", "LABEL_STUDIO_PASSWORD"),
                                      ("jupyterlab", "JUPYTER_TOKEN")])
def test_start_without_its_secret_is_424(lm, svc, monkeypatch, name, key):
    lm.make_active("inference-4gpu")
    monkeypatch.setattr(svc.mod, "_gpu_gate", lambda *a: None)   # secrets gate only
    c = FakeContainer(name, "exited")
    svc.install(c)
    r = start(svc.api, name)
    assert r.status_code == 424 and key in r.json()["detail"]["message"]
    assert c.started == 0


@pytest.mark.parametrize("name", GPU_APPS)
def test_added_gpu_app_is_refused_outside_its_loadout(lm, svc, env, name):
    lm.make_active("inference-4gpu")
    c = FakeContainer(name, "exited")
    svc.install(c)
    r = start(svc.api, name)
    assert r.status_code == 409, r.text
    assert "only managed through loadouts" in r.json()["detail"]["message"]
    assert c.started == 0


def test_stack_update_leaves_the_added_services_alone(lm, stack):
    """Listing a service for its logs must not make Update stack pull or recreate it."""
    stack.exec.on(lambda a: "ps" in a, lines=["c0ffee"])
    _post_update(stack)
    compose = [c for c in stack.exec.calls if "-f" in c]
    files = {c[c.index("-f") + 1].rsplit("/", 1)[-1] for c in compose}
    assert not files & {"compose.codegen.yml", "compose.loadout.yml"}
    containers = _compose_containers()
    touched = {(c[c.index("-f") + 1].rsplit("/", 1)[-1], c[-1])
               for c in compose if "up" in c or "ps" in c}
    # authentik-worker is applied in lock step with authentik, as before
    added = {containers[n] for n in ADDED if n != "authentik-worker"}
    assert not touched & added, sorted(touched & added)


@pytest.mark.parametrize("name", ["openhands", "dify-api", "searxng", "label-studio"])
def test_added_services_still_have_no_stack_rollback(lm, stack, name):
    r = _rollback(stack, name)
    assert r.status_code == 404
    assert "not updated by" in r.json()["detail"]["message"]


# What POST /api/stack/update pulls, applies and can roll back. A new SERVICE_MAP
# entry must not join it unnoticed: add it here only when the update should
# recreate it, else to config.NOT_STACK_UPDATED.
UPDATE_STACK_SET = {
    "compose.agentic.yml": {"n8n", "mcp-filesystem", "mcp-browser", "mcp-code-exec", "mcp-fetch"},
    "compose.auth.yml": {"redis", "authentik"},
    "compose.caddy.yml": {"caddy"},
    "compose.inference.yml": {"vllm-pair-a", "vllm-pair-b", "vllm-4gpu", "vllm-embed", "vllm-huihui",
                              "vllm-huihui-coder", "vllm-huihui-fp8", "vllm-huihui-coder-fp8",
                              "whisper-stt"},
    "compose.monitoring.yml": {"prometheus", "grafana"},
    "compose.storage.yml": {"qdrant", "minio", "postgres", "langfuse"},
    "compose.studio.yml": {"comfyui", "invokeai", "rembg"},
    "compose.training.yml": {"axolotl", "kohya"},
    "compose.voice.yml": {"piper-tts"},
    "compose.webui.yml": {"open-webui"},
}


def test_update_stack_set_is_exactly_this(lm):
    from api.stack import UPDATE_FILES
    assert UPDATE_FILES == {name: f for f, names in UPDATE_STACK_SET.items() for name in names}


def test_added_services_have_a_dashboard_category():
    src = (DOCKER.parent / "ui/src/components/ServiceHealthGrid.jsx").read_text(encoding="utf-8")
    block = src.split("const SERVICE_CATEGORIES = {", 1)[1].split("\n};", 1)[0]
    categorized = set(re.findall(r"'([^']+)':\s*'", block))
    assert set(ADDED) - categorized == set()
