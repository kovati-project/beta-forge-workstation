"""
config.SECRETS_REQUIRED and config.BATCH_SERVICES against docker/compose.*.yml,
so that neither list drifts from what the containers do.
"""

import re
from pathlib import Path

import yaml

from test_service_gates_and_storage_delete import FakeContainer, start, svc  # noqa: F401

DOCKER = Path(__file__).resolve().parents[2] / "docker"

# `$$NAME` is the container's own shell, not compose: matched first so it is skipped.
_BARE = re.compile(r"\$\$|\$\{([A-Za-z_]\w*)(?:\}|:?\?)|\$([A-Za-z_]\w*)")
# `[ -z "$$NAME" ]` in a command or entrypoint: the container refuses to start.
_GUARD = re.compile(r'-z "\$\$([A-Za-z_]\w*)"')
_EMPTY_DEFAULT = re.compile(r"^([A-Za-z_]\w*)=\$\{([A-Za-z_]\w*):-\}$")

# Referenced by the service, but it starts without them.
NOT_REQUIRED = {
    # Open WebUI makes its own key when this is empty, and needs no MCP token to start.
    "open-webui": {"WEBUI_SECRET_KEY", "MCP_AUTH_TOKEN"},
    # Each takes its own MCP_<SERVER>_TOKEN, else the shared one: either will do,
    # which a list of required keys cannot say.
    **{f"mcp-{n}": {"MCP_AUTH_TOKEN"} for n in ("filesystem", "browser", "code-exec", "fetch")},
}
# Required although its own compose service does not reference it.
ALSO_REQUIRED = {"caddy": {"AUTHENTIK_SECRET_KEY"}}   # forward-auth is Authentik


def _strings(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def _needed_by(spec: dict) -> set:
    """Variables without which a compose service is given nothing or refuses to start."""
    text = list(_strings(spec))
    needed = {a or b for s in text for a, b in _BARE.findall(s) if a or b}
    guarded = {name for s in text for name in _GUARD.findall(s)}
    for item in spec.get("environment") or []:
        m = _EMPTY_DEFAULT.match(item)
        if m and m.group(1) in guarded:
            needed.add(m.group(2))
    return needed


def _spec(config, name: str) -> dict:
    doc = yaml.safe_load((DOCKER / config.COMPOSE_FILES[name]).read_text(encoding="utf-8"))
    return doc["services"][config.COMPOSE_SERVICE_NAME.get(name, config.SERVICE_MAP[name])]


def _startable(config):
    return [n for n in config.SERVICE_MAP if n not in config.LOG_ONLY_SERVICES]


def test_the_reader_tells_a_required_variable_from_an_optional_one():
    spec = {"environment": ["A=${A}", "B=${B:-}", "C=${C:-x}", "D=${D:?set it}", "G=${E:-}"],
            "command": ["sh", "-c", 'if [ -z "$$G" ]; then exit 1; fi; echo $$HOME ${F:-${H}}']}
    assert _needed_by(spec) == {"A", "D", "E", "H"}


def test_secrets_required_matches_compose(lm):
    import config
    expected = {}
    for name in _startable(config):
        needed = _needed_by(_spec(config, name))
        stale = NOT_REQUIRED.get(name, set()) - needed
        assert not stale, f"{name} no longer references {stale}: drop it from NOT_REQUIRED"
        needed = (needed - NOT_REQUIRED.get(name, set())) | ALSO_REQUIRED.get(name, set())
        if needed:
            expected[name] = needed
    assert {n: set(keys) for n, keys in config.SECRETS_REQUIRED.items()} == expected


def test_every_required_secret_is_in_the_env_example(lm):
    import config
    example = (DOCKER / ".env.example").read_text(encoding="utf-8")
    listed = set(re.findall(r"^([A-Z0-9_]+)=", example, re.MULTILINE))
    assert {k for keys in config.SECRETS_REQUIRED.values() for k in keys} <= listed


def test_batch_services_are_the_ones_that_run_to_completion(lm):
    """`restart: no` alone is not enough: unsloth has it and serves Studio, which
    its healthcheck shows."""
    import config
    batch = set()
    for name in _startable(config):
        spec = _spec(config, name)
        # YAML 1.1 reads an unquoted `no` as False
        if spec.get("restart", "no") in ("no", False) and "healthcheck" not in spec:
            batch.add(name)
    assert batch == config.BATCH_SERVICES


def _refused_start(svc, name: str, env: str) -> str:
    """The message of a start that is refused for a secret missing from ``env``."""
    import config
    svc.mod._ENV_FILE.write_text(env)
    c = FakeContainer(config.SERVICE_MAP[name], "exited")
    svc.install(c)
    r = start(svc.api, name)
    assert r.status_code == 424, r.text
    assert c.started == 0
    return r.json()["detail"]["message"]


def test_a_missing_langfuse_salt_names_the_mode_that_only_adds_it(lm, svc):
    message = _refused_start(
        svc, "langfuse", "LANGFUSE_DB_PASSWORD=fake-pw\nLANGFUSE_NEXTAUTH_SECRET=fake-s\n")
    assert "Missing in docker/.env: LANGFUSE_SALT." in message
    assert message.endswith("bash scripts/init-secrets.sh --ensure-langfuse-salt")
    assert message.count("init-secrets.sh") == 1
    assert "fake-" not in message


def test_a_missing_redis_password_is_added_by_hand(lm, svc):
    message = _refused_start(svc, "redis", "")
    assert "Missing in docker/.env: AUTHENTIK_REDIS_PASSWORD." in message
    assert "by hand" in message and "docker/.env.example" in message
    assert "init-secrets" not in message


def test_the_other_missing_secrets_are_added_by_hand(lm, svc):
    message = _refused_start(svc, "langfuse", "LANGFUSE_DB_PASSWORD=fake-pw\n")
    assert "Add LANGFUSE_NEXTAUTH_SECRET to docker/.env by hand" in message
    assert message.endswith("bash scripts/init-secrets.sh --ensure-langfuse-salt")
    message = _refused_start(svc, "minio", "")
    assert message.endswith(
        "Add MINIO_ROOT_PASSWORD to docker/.env by hand (see docker/.env.example)")


def test_an_unsloth_that_exits_on_start_is_reported(lm, svc, monkeypatch):
    lm.make_active("training-unsloth")
    monkeypatch.setattr(svc.mod, "_gpu_gate", lambda *a: None)

    class Dies(FakeContainer):
        def start(self):
            super().start()
            self.status = "exited"

    svc.install(Dies("unsloth", "exited"))
    r = start(svc.api, "unsloth")
    assert r.status_code == 500, r.text
