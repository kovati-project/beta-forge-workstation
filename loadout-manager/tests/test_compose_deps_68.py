"""#68: which services `up` may run without --no-deps (api/compose_deps.py)."""
from pathlib import Path

import pytest

from api.compose_deps import deps_flag, init_dependencies

DOCKER = Path(__file__).resolve().parents[2] / "docker"


@pytest.mark.parametrize("compose_file,service", [
    ("compose.caddy.yml", "caddy"), ("compose.storage.yml", "minio"),
    ("compose.storage.yml", "qdrant")])
def test_services_that_only_wait_for_an_init_drop_no_deps(compose_file, service):
    assert deps_flag(DOCKER, compose_file, service) == []
    assert init_dependencies(DOCKER, compose_file, service) == [f"{service}-init-permissions"]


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
