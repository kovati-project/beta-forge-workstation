"""#68: which services `up` may run without --no-deps (api/compose_deps.py)."""
from pathlib import Path

import importlib.util

import pytest

DOCKER = Path(__file__).resolve().parents[2] / "docker"

# Loaded from its file, not as api.compose_deps: importing the api package here, before
# conftest's main_module fixture has stubbed pynvml and docker, breaks later tests.
_spec = importlib.util.spec_from_file_location(
    "compose_deps_under_test", Path(__file__).resolve().parents[1] / "api" / "compose_deps.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
deps_flag, init_dependencies = _mod.deps_flag, _mod.init_dependencies


@pytest.mark.parametrize("compose_file,service", [
    ("compose.caddy.yml", "caddy"), ("compose.storage.yml", "minio"),
    ("compose.storage.yml", "qdrant")])
def test_services_that_only_wait_for_an_init_drop_no_deps(compose_file, service):
    assert deps_flag(DOCKER, compose_file, service) == []
    assert init_dependencies(DOCKER, compose_file, service) == [f"{service}-init-permissions"]


@pytest.mark.parametrize("service", ["mcp-browser", "mcp-fetch"])
def test_the_mcp_servers_bring_their_relay_and_egress_proxy_up(service):
    assert deps_flag(DOCKER, "compose.agentic.yml", service) == []


def test_the_relay_next_to_another_dependency_keeps_no_deps(tmp_path):
    (tmp_path / "c.yml").write_text(
        "services:\n  a:\n    depends_on:\n      mcp-relay: {condition: service_started}\n"
        "      db: {condition: service_healthy}\n")
    assert deps_flag(tmp_path, "c.yml", "a") == ["--no-deps"]


@pytest.mark.parametrize("compose_file,service", [
    ("compose.storage.yml", "langfuse"),          # waits for a healthy postgres
    ("compose.agentic.yml", "dify-api"),          # an init AND dify-db / dify-redis
    ("compose.agentic.yml", "dify-plugin-daemon"),
    ("compose.monitoring.yml", "grafana"),
    ("compose.storage.yml", "postgres"),          # no dependencies at all
    ("compose.storage.yml", "no-such-service"),
    ("compose.missing.yml", "caddy")])            # unreadable file: the old behaviour
def test_everything_else_keeps_no_deps(compose_file, service):
    assert deps_flag(DOCKER, compose_file, service) == ["--no-deps"]


def test_short_form_depends_on_keeps_no_deps(tmp_path):
    (tmp_path / "c.yml").write_text("services:\n  a:\n    depends_on: [b]\n  b: {}\n")
    assert deps_flag(tmp_path, "c.yml", "a") == ["--no-deps"]
