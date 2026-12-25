"""
#429, follow-ups to #408 / PR #419.

1. read_env unquotes values as compose does, so access._setting, traces._clean
   and the Admin token no longer strip quotes a second time (that ate a quote
   that is part of the value).
2. WORKSTATION_HOST is not passed into loadout-manager: access and the
   assistant read it from docker/.env, so a change on the Settings page
   applies without recreating the container.
3. The /v1 proxy reads LLM_PROXY_API_KEY from docker/.env on each request, the
   value compose gives OpenHands, so the two always agree.
4. Real `docker compose config`: Langfuse's NEXTAUTH_URL is docker/.env's
   LANGFUSE_URL even with the manager's environment in the process. Skipped
   where the docker compose CLI is missing.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"


def _manager_environment() -> dict:
    doc = yaml.safe_load((DOCKER / "compose.loadout.yml").read_text(encoding="utf-8"))
    return dict(e.split("=", 1) for e in doc["services"]["loadout-manager"]["environment"])


@pytest.fixture
def env_file(api, monkeypatch):
    """docker/.env for access (and through it the assistant and the proxy)."""
    from api import access
    monkeypatch.setattr(access, "ENV_FILE", api.env_file)
    for var in ("WORKSTATION_HOST", "LLM_PROXY_API_KEY", "LOADOUT_ADMIN_GROUP"):
        monkeypatch.delenv(var, raising=False)
    return api.env_file


def _write(path: Path, text: str) -> None:
    # FileCache keys on mtime and size; force a visible change between writes.
    path.write_text(text)
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


# ── 1. quotes are stripped once ─────────────────────────────────────────────

def test_access_setting_keeps_a_quote_that_is_part_of_the_value(env_file):
    from api import access
    _write(env_file, "LOADOUT_ADMIN_GROUP='\"admins\"'\n")
    assert access._setting("LOADOUT_ADMIN_GROUP", "x") == '"admins"'
    _write(env_file, 'LOADOUT_ADMIN_GROUP="admins"\n')
    assert access._setting("LOADOUT_ADMIN_GROUP", "x") == "admins"


def test_traces_keys_keep_a_quote_that_is_part_of_the_value(api, monkeypatch):
    from api import traces
    monkeypatch.setattr(traces.secrets_api, "ENV_FILE", api.env_file)
    api.env_file.write_text("LANGFUSE_PUBLIC_KEY='pk\"'\nLANGFUSE_SECRET_KEY=\"sk\"\n")
    assert traces._langfuse_auth() == ('pk"', "sk")


def test_admin_token_keeps_a_quote_that_is_part_of_the_value(api, monkeypatch):
    from api import admin
    monkeypatch.setenv("ENV_FILE", str(api.env_file))
    api.env_file.write_text("AUTHENTIK_TOKEN='\"tok\"'\n")
    assert admin._token() == '"tok"'
    api.env_file.write_text('AUTHENTIK_TOKEN="tok"\n')
    assert admin._token() == "tok"


def test_no_second_quote_strip_is_left():
    for rel in ("api/access.py", "api/traces.py", "api/admin.py"):
        text = (REPO / "loadout-manager" / rel).read_text(encoding="utf-8")
        assert ".strip('\"').strip(\"'\")" not in text, rel


# ── database wait settings (#517 follow-up) ─────────────────────────────────

def test_the_database_wait_settings_reach_the_manager(main_module):
    from api import db_gate
    env = _manager_environment()
    example = (DOCKER / ".env.example").read_text(encoding="utf-8")
    for name, default in (("DB_WAIT_TIMEOUT", db_gate.DEFAULT_WAIT_TIMEOUT),
                          ("DB_STABLE_INTERVAL", db_gate.DEFAULT_STABLE_INTERVAL)):
        assert env[name] == f"${{{name}:-{default}}}"
        assert f"\n# {name}={default}\n" in example


# ── 2. WORKSTATION_HOST from docker/.env ────────────────────────────────────

def test_workstation_host_is_not_passed_into_the_manager():
    assert "WORKSTATION_HOST" not in _manager_environment()


def test_access_follows_a_workstation_host_change_without_a_restart(env_file):
    from api import access
    _write(env_file, "WORKSTATION_HOST=old.lan\n")
    assert access.host_allowed("old.lan")
    _write(env_file, "WORKSTATION_HOST=new.lan\n")
    assert access.host_allowed("new.lan")
    assert not access.host_allowed("old.lan")


def test_assistant_same_box_check_reads_docker_env(env_file):
    from api import assistant
    catalog = {"vllm-pair-a": {"container_name": "vllm-pair-a", "host_ports": [8000]}}
    cfg = {"provider": "openai", "runs_on": "auto", "base_url": "http://box.lan:8000/v1"}
    _write(env_file, "WORKSTATION_HOST=other.lan\n")
    assert assistant.resolve_self(cfg, catalog)["service"] is None
    _write(env_file, "WORKSTATION_HOST=box.lan\n")
    assert assistant.resolve_self(cfg, catalog)["service"] == "vllm-pair-a"


# ── 3. the proxy key ────────────────────────────────────────────────────────

def test_proxy_key_is_not_passed_into_the_manager():
    env = _manager_environment()
    assert "LLM_PROXY_API_KEY" not in env and "LOADOUT_LLM_PROXY_API_KEY" not in env
    assert "LLM_PROXY_LAN_API_KEY" not in env       # #213, read the same way


def test_proxy_key_follows_docker_env_on_each_request(env_file, main_module, monkeypatch):
    llm_proxy = main_module.llm_proxy
    _write(env_file, "LLM_PROXY_API_KEY=first\n")
    assert llm_proxy._api_key() == "first"
    _write(env_file, 'LLM_PROXY_API_KEY="second"\n')
    assert llm_proxy._api_key() == "second"
    # present in the file but empty: no key, even if the environment has a stale one
    monkeypatch.setenv("LLM_PROXY_API_KEY", "stale")
    _write(env_file, "LLM_PROXY_API_KEY=\n")
    assert llm_proxy._api_key() == ""
    # absent from the file: the environment is the fallback
    _write(env_file, "OTHER=1\n")
    assert llm_proxy._api_key() == "stale"


def test_lan_key_follows_docker_env_on_each_request(env_file, main_module, monkeypatch):
    """#213: the key for LAN clients (through Caddy) is read like LLM_PROXY_API_KEY."""
    llm_proxy = main_module.llm_proxy
    monkeypatch.setattr(llm_proxy, "_via_caddy", lambda request: True)
    _write(env_file, "LLM_PROXY_LAN_API_KEY=lan1\n")
    assert llm_proxy._keys(None) == ["lan1"]
    _write(env_file, "LLM_PROXY_LAN_API_KEY=lan2\nLLM_PROXY_API_KEY=inner\n")
    assert llm_proxy._keys(None) == ["lan2", "inner"]
    _write(env_file, "LLM_PROXY_LAN_API_KEY=\n")
    assert llm_proxy._keys(None) == []


def test_openhands_gets_the_key_the_proxy_checks():
    """compose interpolates OpenHands' key from docker/.env's LLM_PROXY_API_KEY,
    the name the proxy reads."""
    from api import llm_proxy  # noqa: F401  (import check only)
    doc = yaml.safe_load((DOCKER / "compose.codegen.yml").read_text(encoding="utf-8"))
    env = doc["services"]["openhands"]["environment"]
    env = dict(e.split("=", 1) for e in env) if isinstance(env, list) else env
    assert env["LLM_API_KEY"].startswith("${LLM_PROXY_API_KEY")


# ── 4. real `docker compose config` ─────────────────────────────────────────

def _docker_compose() -> list:
    exe = shutil.which("docker.exe") or shutil.which("docker")
    if not exe:
        return []
    try:
        ok = subprocess.run([exe, "compose", "version"], capture_output=True, timeout=30,
                            stdin=subprocess.DEVNULL).returncode == 0
    except Exception:
        ok = False
    return [exe, "compose"] if ok else []


@pytest.fixture
def real_popen(monkeypatch):
    """conftest refuses the docker CLI for the whole session (#361). `compose
    config` only renders files (no daemon, no pulls), so this test may run it."""
    import conftest
    monkeypatch.setattr(subprocess, "Popen", conftest._NoDockerPopen.__mro__[1])


def _nextauth_url(cmd, env_file: Path, proc_env: dict) -> str:
    out = subprocess.run(
        cmd + ["--ansi", "never", "--env-file", str(env_file), "-f",
               str(DOCKER / "compose.storage.yml"), "config", "--format", "json", "langfuse"],
        capture_output=True, text=True, env=proc_env, timeout=120, stdin=subprocess.DEVNULL)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout)["services"]["langfuse"]["environment"]["NEXTAUTH_URL"]


def test_compose_config_takes_nextauth_url_from_docker_env(real_popen, tmp_path):
    cmd = _docker_compose()
    if not cmd:
        pytest.skip("docker compose CLI not available")
    env_file = tmp_path / ".env"
    env_file.write_text("LANGFUSE_URL=https://langfuse.from-dotenv.test\n")
    base = {k: v for k, v in os.environ.items() if k != "LANGFUSE_URL"}
    # the manager's literal settings, as its compose calls inherit them
    manager = {k: v for k, v in _manager_environment().items() if "$" not in v}
    assert _nextauth_url(cmd, env_file, {**base, **manager}) == "https://langfuse.from-dotenv.test"

    # The check can fail: a LANGFUSE_URL in the process (the pre-#408 manager)
    # outranks --env-file ...
    stale = {**base, **manager, "LANGFUSE_URL": "http://langfuse:3000"}
    assert _nextauth_url(cmd, env_file, stale) == "http://langfuse:3000"
    # ... and envfile.compose_environment removes it (#419).
    from api import envfile
    old = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(stale)
        cleaned = envfile.compose_environment(env_file)
    finally:
        os.environ.clear()
        os.environ.update(old)
    assert cleaned is not None and "LANGFUSE_URL" not in cleaned
    assert _nextauth_url(cmd, env_file, cleaned) == "https://langfuse.from-dotenv.test"
