"""
#290: n8n, Dify and OpenHands reach the LLM through loadout-manager's stable address
(http://loadout-manager:8801/v1, model kovati-chat; api/llm_proxy.py), not through one
vLLM container. The port must stay off the LAN: `expose:` only, never `ports:`.
"""

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"
BASE_URL = "http://loadout-manager:8801/v1"
ALIAS = "kovati-chat"


def _service(compose, name):
    return yaml.safe_load((DOCKER / compose).read_text(encoding="utf-8"))["services"][name]


def _env(svc):
    env = svc.get("environment") or {}
    if isinstance(env, dict):
        return {k: str(v) for k, v in env.items()}
    return dict(e.split("=", 1) for e in env)


def _networks(svc):
    nets = svc.get("networks") or ["default"]
    return set(nets) if isinstance(nets, list) else set(nets)


def test_the_port_is_exposed_on_the_docker_networks_but_never_published():
    lm = _service("compose.loadout.yml", "loadout-manager")
    assert [str(p) for p in lm["expose"]] == ["8801"]
    assert all("8801" not in str(p) for p in lm.get("ports") or [])
    assert "ai-workstation" in lm["networks"]


def test_no_compose_file_publishes_8801():
    for path in DOCKER.glob("compose.*.yml"):
        for name, svc in (yaml.safe_load(path.read_text(encoding="utf-8"))["services"] or {}).items():
            for p in svc.get("ports") or []:
                assert "8801" not in str(p), f"{path.name}: {name} publishes {p}"


def test_the_proxy_settings_are_passed_to_loadout_manager():
    env = _env(_service("compose.loadout.yml", "loadout-manager"))
    assert env["LLM_PROXY_API_KEY"] == "${LLM_PROXY_API_KEY:-}"            # no key unless set
    assert env["LLM_PROXY_LAN_API_KEY"] == "${LLM_PROXY_LAN_API_KEY:-}"    # LAN via Caddy (#213)
    assert env["LLM_PROXY_MAX_BODY_BYTES"] == "${LLM_PROXY_MAX_BODY_BYTES:-16777216}"
    assert env["LLM_PROXY_READ_TIMEOUT"] == "${LLM_PROXY_READ_TIMEOUT:-600}"
    assert "LLM_PROXY_PORT" not in env      # the tools' URL names 8801; keep it fixed


def test_openhands_uses_the_stable_address_and_alias():
    svc = _service("compose.codegen.yml", "openhands")
    env = _env(svc)
    assert env["LLM_BASE_URL"] == f"${{OPENHANDS_LLM_BASE_URL:-{BASE_URL}}}"
    assert env["LLM_MODEL"] == f"${{OPENHANDS_LLM_MODEL:-openai/{ALIAS}}}"
    assert env["LLM_API_KEY"] == "${LLM_PROXY_API_KEY:-local-llm}"
    # on ai-workstation, where loadout-manager answers to its container name
    doc = yaml.safe_load((DOCKER / "compose.codegen.yml").read_text(encoding="utf-8"))
    assert doc["networks"]["default"]["name"] == "ai-workstation"


def test_openhands_llm_settings_can_be_set_in_docker_env():
    """#383: a host's choice lives in docker/.env, which every compose caller reads; the
    defaults are what the file hardcoded before. Empty native tool calling is skipped
    by OpenHands, the same as not setting it."""
    env = _env(_service("compose.codegen.yml", "openhands"))
    assert env["LLM_MAX_INPUT_TOKENS"] == "${OPENHANDS_LLM_MAX_INPUT_TOKENS:-229376}"
    assert env["LLM_MAX_OUTPUT_TOKENS"] == "${OPENHANDS_LLM_MAX_OUTPUT_TOKENS:-32768}"
    assert env["LLM_NATIVE_TOOL_CALLING"] == "${OPENHANDS_LLM_NATIVE_TOOL_CALLING:-}"
    example = (DOCKER / ".env.example").read_text(encoding="utf-8")
    for key in ("MODEL", "BASE_URL", "MAX_INPUT_TOKENS", "MAX_OUTPUT_TOKENS", "NATIVE_TOOL_CALLING"):
        assert re.search(rf"^# OPENHANDS_LLM_{key}=", example, re.M), key


def test_n8n_has_the_stable_address():
    svc = _service("compose.agentic.yml", "n8n")
    env = _env(svc)
    assert env["KOVATI_LLM_BASE_URL"] == BASE_URL
    assert env["KOVATI_LLM_MODEL"] == ALIAS
    doc = yaml.safe_load((DOCKER / "compose.agentic.yml").read_text(encoding="utf-8"))
    assert doc["networks"]["default"]["name"] == "ai-workstation"
    assert "default" in _networks(svc)


def test_dify_plugin_daemon_is_on_the_network_that_reaches_loadout_manager():
    """Dify's model provider plugins make the LLM calls from the plugin daemon."""
    assert "default" in _networks(_service("compose.agentic.yml", "dify-plugin-daemon"))


def test_no_tool_is_pinned_to_one_vllm_container_any_more():
    for compose, name in (("compose.codegen.yml", "openhands"), ("compose.agentic.yml", "n8n"),
                          ("compose.agentic.yml", "dify-api"), ("compose.agentic.yml", "dify-worker"),
                          ("compose.agentic.yml", "dify-plugin-daemon")):
        for k, v in _env(_service(compose, name)).items():
            assert not re.search(r"http://vllm-[a-z0-9-]+:8000", v), f"{name}: {k}={v}"


def test_env_example_documents_the_settings():
    example = (DOCKER / ".env.example").read_text(encoding="utf-8")
    for var in ("LLM_PROXY_API_KEY", "LLM_PROXY_LAN_API_KEY", "LLM_PROXY_MAX_BODY_BYTES",
                "LLM_PROXY_READ_TIMEOUT"):
        assert re.search(rf"^# {var}=", example, re.M), var
    assert BASE_URL in example and ALIAS in example


def test_the_docs_point_the_tools_at_the_stable_address():
    runbook = (REPO / "docs" / "runbooks" / "stable-llm-endpoint.md").read_text(encoding="utf-8")
    for needle in (BASE_URL, ALIAS, "OpenAI-API-compatible", "deploy-phase11.sh"):
        assert needle in runbook
    for f in ("scripts/setup-phase08.sh", "scripts/deploy-phase08.sh", "docs/troubleshooting-runbook.md"):
        text = (REPO / f).read_text(encoding="utf-8")
        assert BASE_URL in text, f
        assert "vllm-4gpu:8000/v1 (model" not in text and "Base URL: http://vllm-4gpu" not in text, f
