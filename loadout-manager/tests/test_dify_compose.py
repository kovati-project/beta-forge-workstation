"""Dify in compose.agentic.yml (#244): the pieces Dify 1.x needs are there, and an
upgrade without the new keys in docker/.env cannot break the file."""
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = REPO / "docker" / "compose.agentic.yml"
DIFY_KEYS = ("DIFY_INNER_API_KEY", "DIFY_PLUGIN_DAEMON_KEY", "DIFY_SANDBOX_API_KEY")


def _services():
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]


def _env(svc):
    out = {}
    for item in svc.get("environment", []):
        k, _, v = item.partition("=")
        out[k] = v
    return out


def test_no_required_variable_syntax_in_the_agentic_file():
    """compose interpolates the whole file for every command over it (n8n, the MCP
    servers, a loadout switch's `down`), so a `${VAR:?}` for a key that an older
    docker/.env lacks would break all of them."""
    text = "\n".join(l for l in COMPOSE.read_text(encoding="utf-8").splitlines()
                     if not l.lstrip().startswith("#"))
    assert re.findall(r"\$\{[A-Z_]+:\?", text) == []


def test_every_dify_service_is_defined():
    names = set(_services())
    assert {"dify-api", "dify-worker", "dify-beat", "dify-web", "dify-plugin-daemon",
            "dify-sandbox", "dify-plugin-db-init", "dify-init-permissions",
            "dify-db", "dify-redis"} <= names


def test_only_dify_api_migrates_and_the_celery_services_have_a_broker():
    svcs = _services()
    assert _env(svcs["dify-api"])["MIGRATION_ENABLED"] == "true"
    for name, mode in (("dify-worker", "worker"), ("dify-beat", "beat")):
        env = _env(svcs[name])
        assert env["MODE"] == mode and env["MIGRATION_ENABLED"] == "false"
    for name in ("dify-api", "dify-worker", "dify-beat"):
        # Dify has no default broker; without one the worker has no queue
        assert _env(svcs[name])["CELERY_BROKER_URL"] == "redis://dify-redis:6379/1"


def test_the_keys_match_on_both_sides_of_each_connection():
    svcs = _services()
    api, worker = _env(svcs["dify-api"]), _env(svcs["dify-worker"])
    daemon, sandbox = _env(svcs["dify-plugin-daemon"]), _env(svcs["dify-sandbox"])
    for env in (api, worker):
        assert env["PLUGIN_DAEMON_KEY"] == "${DIFY_PLUGIN_DAEMON_KEY}"
        assert env["INNER_API_KEY_FOR_PLUGIN"] == "${DIFY_INNER_API_KEY}"
        assert env["CODE_EXECUTION_API_KEY"] == "${DIFY_SANDBOX_API_KEY}"
        assert env["PLUGIN_DAEMON_URL"] == "http://dify-plugin-daemon:5002"
        assert env["CODE_EXECUTION_ENDPOINT"] == "http://dify-sandbox:8194"
    assert daemon["SERVER_KEY"] == "${DIFY_PLUGIN_DAEMON_KEY}"
    assert daemon["DIFY_INNER_API_KEY"] == "${DIFY_INNER_API_KEY}"
    assert sandbox["API_KEY"] == "${DIFY_SANDBOX_API_KEY}"


def test_dify_web_reaches_the_api_by_container_name():
    env = _env(_services()["dify-web"])
    assert env["SERVER_CONSOLE_API_URL"] == "http://dify-api:5001"
    assert env["MARKETPLACE_API_URL"].startswith("https://")


def test_the_dify_keys_are_in_env_example_and_the_generators():
    example = (REPO / "docker" / ".env.example").read_text(encoding="utf-8")
    script = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    for key in DIFY_KEYS:
        assert re.search(rf"^{key}=$", example, re.MULTILINE), key
        assert f"{key}=$(gen" in script, key
        assert f" {key} " in script, key  # GENERATED_KEYS: kept across a --force re-run
