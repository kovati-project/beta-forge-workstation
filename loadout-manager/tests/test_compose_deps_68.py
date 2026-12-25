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
    ("compose.storage.yml", "qdrant"),
    # GPU services (#68): a start from the UI runs their init too
    ("compose.inference.yml", "vllm-4gpu"), ("compose.inference.yml", "vllm-embed"),
    ("compose.inference.yml", "vllm-pair-a"), ("compose.inference.yml", "vllm-huihui-fp8"),
    ("compose.studio.yml", "invokeai")])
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
    ("compose.inference.yml", "whisper"),         # root, no init
    ("compose.studio.yml", "comfyui"),
    ("compose.missing.yml", "caddy")])            # unreadable file: the old behaviour
def test_everything_else_keeps_no_deps(compose_file, service):
    assert deps_flag(DOCKER, compose_file, service) == ["--no-deps"]


def test_short_form_depends_on_keeps_no_deps(tmp_path):
    (tmp_path / "c.yml").write_text("services:\n  a:\n    depends_on: [b]\n  b: {}\n")
    assert deps_flag(tmp_path, "c.yml", "a") == ["--no-deps"]
