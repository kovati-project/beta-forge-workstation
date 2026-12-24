"""Dify in compose.agentic.yml (#244): the pieces Dify 1.x needs are there, and an
upgrade without the new keys in docker/.env cannot break the file."""
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = REPO / "docker" / "compose.agentic.yml"
DIFY_KEYS = ("DIFY_INNER_API_KEY", "DIFY_PLUGIN_DAEMON_KEY", "DIFY_SANDBOX_API_KEY",
             "DIFY_REDIS_PASSWORD", "DIFY_INIT_PASSWORD")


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
        env = _env(svcs[name])
        assert env["CELERY_BROKER_URL"] == "redis://:${DIFY_REDIS_PASSWORD:-}@dify-redis:6379/1"
        assert env["REDIS_PASSWORD"] == "${DIFY_REDIS_PASSWORD:-}"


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


# ── fail closed without `${VAR:?}` ─────────────────────────────────────────

import subprocess  # noqa: E402


def _script(svc, key):
    """The shell snippet a service runs as `bash -c <snippet>`."""
    argv = svc[key]
    assert argv[:2] == ["/bin/bash", "-c"], argv
    return argv[2].replace("$$", "$")


def _run(snippet, env, replace):
    for old, new in replace.items():
        assert old in snippet, old
        snippet = snippet.replace(old, new)
    return subprocess.run(["bash", "-c", snippet], env={"PATH": "/usr/bin:/bin", **env},
                          capture_output=True, text=True)


def test_plugin_daemon_refuses_to_start_without_its_keys():
    snippet = _script(_services()["dify-plugin-daemon"], "command")
    stand_in = {"/app/commandline migrate && exec /app/main": "echo started"}
    for env in ({}, {"SERVER_KEY": ""}, {"SERVER_KEY": "k"},
                {"SERVER_KEY": "k", "DIFY_INNER_API_KEY": ""},
                {"SERVER_KEY": "", "DIFY_INNER_API_KEY": "i"}):
        r = _run(snippet, env, stand_in)
        assert r.returncode == 1 and "started" not in r.stdout, env
        assert "refusing to start" in r.stderr
    r = _run(snippet, {"SERVER_KEY": "k", "DIFY_INNER_API_KEY": "i"}, stand_in)
    assert r.returncode == 0 and r.stdout.strip() == "started"


def test_plugin_daemon_keeps_the_images_entrypoint_and_start_command():
    svc = _services()["dify-plugin-daemon"]
    assert "entrypoint" not in svc  # the image's tini stays PID 1
    assert "/app/commandline migrate && exec /app/main" in _script(svc, "command")


def test_sandbox_refuses_to_start_without_a_key_and_keeps_the_images_entrypoint():
    snippet = _script(_services()["dify-sandbox"], "entrypoint")
    stand_in = {"exec /entrypoint.sh": "echo started"}
    for env in ({}, {"API_KEY": ""}):
        r = _run(snippet, env, stand_in)
        assert r.returncode == 1 and "started" not in r.stdout, env
        assert "refusing to start" in r.stderr
    r = _run(snippet, {"API_KEY": "k"}, stand_in)
    assert r.returncode == 0 and r.stdout.strip() == "started"


def test_sandbox_is_only_on_the_internal_network_with_its_clients():
    doc = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    svcs = doc["services"]
    assert doc["networks"]["dify-internal"] == {"internal": True}
    assert list(svcs["dify-sandbox"]["networks"]) == ["dify-internal"]
    for name in ("dify-api", "dify-worker"):
        assert set(svcs[name]["networks"]) == {"default", "dify-internal", "dify-backend"}
    on_internal = {n for n, s in svcs.items() if "dify-internal" in (s.get("networks") or [])}
    assert on_internal == {"dify-api", "dify-worker", "dify-sandbox"}


def test_knowledge_bases_use_the_platform_qdrant():
    svcs = _services()
    for name in ("dify-api", "dify-worker"):
        env = _env(svcs[name])
        assert env["VECTOR_STORE"] == "qdrant" and env["QDRANT_URL"] == "http://qdrant:6333"


def test_dify_api_is_not_marked_unhealthy_while_migrating():
    hc = _services()["dify-api"]["healthcheck"]
    assert int(hc["start_period"].rstrip("s")) >= 300 and hc["retries"] >= 10


# ── dify-redis: password, fail closed, healthchecks (#290) ──────────────────

def test_every_dify_redis_client_sends_the_password():
    svcs = _services()
    assert _env(svcs["dify-redis"])["REDISCLI_AUTH"] == "${DIFY_REDIS_PASSWORD:-}"
    for name in ("dify-api", "dify-worker", "dify-beat", "dify-plugin-daemon"):
        env = _env(svcs[name])
        assert env["REDIS_HOST"] == "dify-redis", name
        assert env["REDIS_PASSWORD"] == "${DIFY_REDIS_PASSWORD:-}", name


def test_dify_redis_refuses_to_start_without_a_password():
    svc = _services()["dify-redis"]
    argv = svc["entrypoint"]
    assert argv[:2] == ["/bin/sh", "-c"], argv
    snippet = argv[2].replace("$$", "$")
    image_entrypoint = 'exec docker-entrypoint.sh redis-server --requirepass "$REDISCLI_AUTH"'
    assert image_entrypoint in snippet
    snippet = snippet.replace(image_entrypoint, 'echo "started $REDISCLI_AUTH"')
    for env in ({}, {"REDISCLI_AUTH": ""}):
        r = subprocess.run(["sh", "-c", snippet], env={"PATH": "/usr/bin:/bin", **env},
                           capture_output=True, text=True)
        assert r.returncode == 1 and "started" not in r.stdout, env
        assert "refusing to start" in r.stderr
    r = subprocess.run(["sh", "-c", snippet], env={"PATH": "/usr/bin:/bin", "REDISCLI_AUTH": "pw"},
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "started pw"


def test_dify_waits_for_healthy_db_and_redis():
    svcs = _services()
    for name in ("dify-db", "dify-redis"):
        assert svcs[name].get("healthcheck"), name
    for name in ("dify-api", "dify-worker"):
        deps = svcs[name]["depends_on"]
        assert deps["dify-db"]["condition"] == "service_healthy", name
        assert deps["dify-redis"]["condition"] == "service_healthy", name
    assert svcs["dify-plugin-daemon"]["depends_on"]["dify-redis"]["condition"] == "service_healthy"
    assert svcs["dify-plugin-db-init"]["depends_on"]["dify-db"]["condition"] == "service_healthy"


# ── first-admin setup and exposure (#329) ───────────────────────────────────

import shutil  # noqa: E402

import pytest  # noqa: E402


def test_dify_api_asks_for_the_init_password_before_the_first_admin():
    svcs = _services()
    assert _env(svcs["dify-api"])["INIT_PASSWORD"] == "${DIFY_INIT_PASSWORD:-}"
    # setup is served by dify-api only; the others must not carry the secret
    for name in ("dify-worker", "dify-beat", "dify-web", "dify-plugin-daemon"):
        assert "INIT_PASSWORD" not in _env(svcs[name]), name


def test_dify_api_is_published_on_loopback_only():
    assert _services()["dify-api"]["ports"] == ["127.0.0.1:5001:5001"]


def test_init_password_generators_stay_within_difys_30_characters():
    script = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    assert re.search(r"^DIFY_INIT_PASSWORD=\$\(gen30\)$", script, re.M)
    assert re.search(r"^gen30\(\)\s*\{ gen32 \| cut -c1-30; \}$", script, re.M)
    assert "HEX_KEY_BYTES=15 ensure_hex_keys DIFY_INIT_PASSWORD" in script
    from config import GENERATED_SECRETS, MANAGED_SECRETS, OPTIONAL_SECRETS, SECRET_HEX_BYTES
    assert "DIFY_INIT_PASSWORD" in GENERATED_SECRETS and "DIFY_INIT_PASSWORD" in OPTIONAL_SECRETS
    assert MANAGED_SECRETS["DIFY_INIT_PASSWORD"]["rotate"]      # never rotated (token_urlsafe(32) is 43)
    assert 2 * SECRET_HEX_BYTES["DIFY_INIT_PASSWORD"] <= 30


@pytest.fixture
def tree(tmp_path):
    if not shutil.which("openssl") or not shutil.which("bash"):
        pytest.skip("needs bash and openssl")
    (tmp_path / "scripts" / "lib").mkdir(parents=True)
    (tmp_path / "docker").mkdir()
    shutil.copy(REPO / "scripts" / "init-secrets.sh", tmp_path / "scripts")
    shutil.copy(REPO / "scripts" / "lib" / "workstation-host.sh", tmp_path / "scripts" / "lib")
    return tmp_path


def test_ensure_dify_keys_adds_a_30_hex_init_password_and_keeps_existing(tree):
    env = tree / "docker" / ".env"
    env.write_text("A=1\nDIFY_REDIS_PASSWORD=keep\n")
    r = subprocess.run(["bash", str(tree / "scripts" / "init-secrets.sh"), "--ensure-dify-keys"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    values = dict(l.split("=", 1) for l in env.read_text().splitlines())
    assert values["A"] == "1" and values["DIFY_REDIS_PASSWORD"] == "keep"
    assert re.fullmatch(r"[0-9a-f]{30}", values["DIFY_INIT_PASSWORD"])
    assert re.fullmatch(r"[0-9a-f]{64}", values["DIFY_INNER_API_KEY"])
    assert values["DIFY_INIT_PASSWORD"] not in r.stdout + r.stderr       # never printed
    before = env.read_text()
    r = subprocess.run(["bash", str(tree / "scripts" / "init-secrets.sh"), "--ensure-dify-keys"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and env.read_text() == before               # never rotated
