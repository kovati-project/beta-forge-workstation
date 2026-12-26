"""
Failures that the other api/ modules used to swallow (see test_hidden_failures.py
for stack, services, gpu and setup) are now logged, and where they change the
answer, reported to the caller.

Nothing from ``api`` is imported at module level.
"""

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

SECRET = "hunter2-9f3a"


def _raise(exc):
    def fn(*_a, **_kw):
        raise exc
    return fn


def _warnings(caplog, logger, containing=""):
    return [r.getMessage() for r in caplog.records
            if r.name == logger and r.levelno >= logging.WARNING and containing in r.getMessage()]


def _later(monkeypatch):
    """The re-log interval has passed."""
    from api import log_limit
    monkeypatch.setattr(log_limit, "RELOG_SECONDS", 0)


# ── keys.py: a key file that is there and cannot be used ─────────────────────

@pytest.fixture
def keys(lm, monkeypatch, tmp_path):
    from api import keys as keys_mod
    path = tmp_path / "keys" / "api_keys.json"
    path.parent.mkdir()
    monkeypatch.setattr(keys_mod, "KEYS_FILE", str(path))
    keys_mod.path = path
    return keys_mod


def _damage(path, how):
    if how == "a directory":
        path.mkdir()
    else:
        path.write_bytes({"not JSON": b"{not json", "not an object": b"[]",
                          "not UTF-8": b'{"a": "\xff"}'}[how])


@pytest.mark.parametrize("how", ["not JSON", "not an object", "not UTF-8", "a directory"])
@pytest.mark.parametrize("method, url", [
    ("get", "/api/keys"),
    ("post", "/api/keys/generate?name=new"),
    ("post", "/api/keys/a/touch"),
    ("delete", "/api/keys/a"),
])
def test_unreadable_key_file_is_503_and_kept(lm, keys, caplog, how, method, url):
    _damage(keys.path, how)
    before = None if keys.path.is_dir() else keys.path.read_bytes()
    with caplog.at_level(logging.WARNING, logger="api.keys"):
        r = getattr(lm.client, method)(url)
    assert r.status_code == 503, r.text
    assert r.json()["detail"]["message"] == \
        "The API key file cannot be read, so it is left as it is; see the loadout-manager log"
    assert str(keys.path) not in r.text
    assert _warnings(caplog, "api.keys", "cannot be read")
    assert keys.path.is_dir() if before is None else keys.path.read_bytes() == before


def test_one_failed_read_does_not_replace_the_keys(lm, keys, monkeypatch):
    old = keys.create_key("old")["key"]
    keys._store_cache.clear()
    real, calls = keys._read_store_file, []

    def once(path):
        calls.append(path)
        if len(calls) == 1:
            raise OSError(24, "Too many open files")
        return real(path)
    monkeypatch.setattr(keys, "_read_store_file", once)
    assert lm.client.post("/api/keys/generate?name=new").status_code == 503
    assert keys.verify_api_key(old) == "old"


def test_rejected_key_on_an_unreadable_file_is_logged_once(lm, keys, monkeypatch, caplog):
    keys.path.write_text("{not json")
    with caplog.at_level(logging.WARNING, logger="api.keys"):
        assert keys.verify_api_key("nk_x") is None
        assert keys.verify_api_key("nk_x") is None
        (line,) = _warnings(caplog, "api.keys")
        assert "no API key is accepted" in line
        _later(monkeypatch)
        assert keys.verify_api_key("nk_x") is None
    assert len(_warnings(caplog, "api.keys")) == 2


@pytest.mark.parametrize("content", [None, ""])
def test_missing_or_empty_key_file_is_a_fresh_install(lm, keys, caplog, content):
    if content is not None:
        keys.path.write_text(content)
    with caplog.at_level(logging.WARNING, logger="api.keys"):
        assert lm.client.get("/api/keys").json() == {"keys": [], "count": 0}
        assert lm.client.delete("/api/keys/a").status_code == 404
        assert keys.verify_api_key("nk_x") is None
        assert lm.client.post("/api/keys/generate?name=a").status_code == 200
    assert _warnings(caplog, "api.keys") == []


# ── docker/.env that cannot be read ──────────────────────────────────────────

def _access(env, monkeypatch):
    from api import access
    monkeypatch.setattr(access, "ENV_FILE", env)
    return access._setting("LOADOUT_TEST_SETTING", "fallback"), "fallback"


def _admin(env, monkeypatch):
    from api import admin
    monkeypatch.setenv("ENV_FILE", str(env))
    monkeypatch.setattr(admin, "AUTHENTIK_TOKEN", "from-start")
    return admin._token(), "from-start"


def _llm_proxy(env, monkeypatch):
    from api import access, llm_proxy
    monkeypatch.setattr(access, "ENV_FILE", env)
    return llm_proxy._setting("LOADOUT_TEST_SETTING"), ""


def _mcp(env, monkeypatch):
    from api import mcp
    monkeypatch.setattr(mcp, "ENV_FILE", env)
    name = next(iter(mcp.MCP_SERVERS))
    monkeypatch.setenv(mcp.MCP_SERVERS[name]["token_env"], "from-start")
    return mcp._auth_token(name)[1], "from-start"


def _models(env, monkeypatch):
    from api import models
    monkeypatch.setattr(models, "ENV_FILE", env)
    return models._hf_token(), None


def _traces(env, monkeypatch):
    from api import secrets, traces
    monkeypatch.setattr(secrets, "ENV_FILE", env)
    monkeypatch.setattr(traces, "LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setattr(traces, "LANGFUSE_SECRET_KEY", "")
    return traces._langfuse_auth(), None


def _operations(env, monkeypatch):
    from api import operations, secrets
    monkeypatch.setattr(secrets, "ENV_FILE", env)
    monkeypatch.setenv("WORKSTATION_HOST", "from-start")
    return operations._workstation_host(), "from-start"


@pytest.mark.parametrize("read", [_access, _admin, _llm_proxy, _mcp, _models, _traces,
                                  _operations])
def test_unreadable_env_file_is_logged_once(lm, monkeypatch, tmp_path, caplog, read):
    for var in ("LOADOUT_TEST_SETTING", "HF_TOKEN", "HUGGINGFACE_TOKEN", "MCP_AUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    env = tmp_path / "a-directory.env"
    env.mkdir()
    with caplog.at_level(logging.WARNING, logger="api.log_limit"):
        for _ in range(2):
            got, expected = read(env, monkeypatch)
            assert got == expected                  # the fallback is as it was
    (line,) = _warnings(caplog, "api.log_limit")
    assert line.startswith("Cannot read docker/.env (IsADirectoryError)")


# ── models.py ────────────────────────────────────────────────────────────────

@pytest.fixture
def roots(api, monkeypatch, tmp_path):
    from api import models
    root, vllm = tmp_path / "models", tmp_path / "models" / "vllm"
    vllm.mkdir(parents=True)
    monkeypatch.setattr(models, "MODELS_ROOT", root)
    monkeypatch.setattr(models, "CHECKPOINTS_ROOT", tmp_path / "checkpoints")
    monkeypatch.setattr(models, "VLLM_MODEL_DIR", vllm)
    return SimpleNamespace(models=models, root=root, vllm=vllm, client=api.client)


def _model(path):
    path.mkdir(parents=True)
    (path / "config.json").write_text("{}")
    return path


@pytest.mark.parametrize("error, logged", [(PermissionError(13, "denied"), True),
                                           (FileNotFoundError(2, "gone"), False)])
def test_model_scan_names_a_directory_it_cannot_read(roots, monkeypatch, caplog, error, logged):
    _model(roots.root / "good")
    (roots.root / "locked").mkdir()
    real = Path.iterdir

    def iterdir(self):
        if self.name == "locked":
            raise error
        return real(self)
    monkeypatch.setattr(Path, "iterdir", iterdir)
    with caplog.at_level(logging.WARNING, logger="api.models"):
        r = roots.client.get("/api/models/local")
    assert [m["name"] for m in r.json()["models"]] == ["good"]      # the rest is still listed
    lines = _warnings(caplog, "api.models", "locked")
    assert len(lines) == (1 if logged else 0)


def test_model_size_that_is_incomplete_is_logged(roots, monkeypatch, caplog):
    d = _model(roots.root / "good")
    (d / "bad.bin").write_bytes(b"x")
    real = Path.is_file

    def is_file(self):
        if self.name == "bad.bin":
            raise OSError(5, "I/O error")
        return real(self)
    monkeypatch.setattr(Path, "is_file", is_file)
    with caplog.at_level(logging.WARNING, logger="api.models"):
        assert roots.models._dir_size_gb(d) == 0.0
    assert _warnings(caplog, "api.models", "size of")


def test_slot_that_cannot_be_resolved_is_logged(roots, caplog):
    (roots.vllm / "current").symlink_to(roots.vllm / "current")      # a loop
    real = Path.resolve
    try:
        real(roots.vllm / "current")
    except (OSError, RuntimeError):
        pass
    else:
        pytest.skip("this Python resolves a symlink loop without an error")
    with caplog.at_level(logging.WARNING, logger="api.models"):
        r = roots.client.get("/api/models/vllm/local")
    assert r.status_code == 200 and r.json()["slots"]["pair-a"] is None
    assert _warnings(caplog, "api.models", "Cannot resolve the vLLM pair-a slot")


# ── metrics.py ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("error, logged", [(OSError(5, "I/O error"), True),
                                           (FileNotFoundError(2, "no /data"), False)])
def test_root_figures_for_an_unreadable_data_disk_are_logged(
        lm, monkeypatch, caplog, error, logged):
    from api import metrics
    root = SimpleNamespace(total=2 * 1024 ** 3, used=1024 ** 3, free=1024 ** 3, percent=50.0)

    def disk_usage(path):
        if path == "/data":
            raise error
        return root
    monkeypatch.setattr(metrics.psutil, "disk_usage", disk_usage)
    with caplog.at_level(logging.WARNING, logger="api.metrics"):
        for _ in range(2):
            assert lm.client.get("/api/metrics/system").status_code == 200
    assert len(_warnings(caplog, "api.metrics", "usage of /data")) == (1 if logged else 0)


# ── alerts.py ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("outcome, reason", [(503, "HTTP 503"), (OSError(SECRET), "OSError")])
def test_alerts_from_history_are_logged(lm, monkeypatch, caplog, outcome, reason):
    from api import alerts

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            if isinstance(outcome, Exception):
                raise outcome
            return SimpleNamespace(status_code=outcome)

    monkeypatch.setattr(alerts, "httpx", SimpleNamespace(AsyncClient=Client))
    with caplog.at_level(logging.WARNING, logger="api.alerts"):
        assert asyncio.run(alerts._fetch_alertmanager()) is None
        assert asyncio.run(alerts._fetch_alertmanager()) is None
    (line,) = _warnings(caplog, "api.alerts", "Alertmanager gave no alerts")
    assert reason in line and SECRET not in line


# ── vectors.py ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("body", [ValueError("not JSON"), ["a", "list"]])
def test_delete_without_qdrants_answer_is_not_success(lm, monkeypatch, caplog, body):
    from api import vectors

    def read():
        if isinstance(body, Exception):
            raise body
        return body

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def delete(self, url):
            return SimpleNamespace(status_code=200, json=read)

    monkeypatch.setattr(vectors.httpx, "AsyncClient", Client)
    with caplog.at_level(logging.ERROR, logger="api.vectors"):
        r = lm.client.delete("/api/vectors/collections/docs")
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["message"].startswith("Qdrant returned an invalid response")
    assert _warnings(caplog, "api.vectors", "docs")


# ── compose files ────────────────────────────────────────────────────────────

def test_unreadable_compose_file_is_logged_without_its_text(lm, tmp_path, caplog):
    from api import db_gate
    (tmp_path / "bad.yml").write_text(f"services: {{a: {{PASSWORD: {SECRET}\n")
    with caplog.at_level(logging.WARNING, logger="api.db_gate"):
        assert db_gate.dependencies(tmp_path, "missing.yml", "a") == []
        assert _warnings(caplog, "api.db_gate") == []
        assert db_gate.dependencies(tmp_path, "bad.yml", "a") == []
        assert db_gate.dependencies(tmp_path, "bad.yml", "a") == []
    (line,) = _warnings(caplog, "api.db_gate")
    assert "bad.yml" in line and "not checked" in line
    assert SECRET not in caplog.text


def test_service_probe_logs_a_compose_file_it_cannot_read(lm, monkeypatch, tmp_path, caplog):
    from api import secrets, service_probe
    monkeypatch.setattr(secrets, "COMPOSE_DIR", tmp_path)
    profile = {"compose_files": ["compose.gone.yml"]}
    with caplog.at_level(logging.WARNING, logger="api.service_probe"):
        assert service_probe._expected_names(profile) == {}
        assert service_probe._expected_names(profile) == {}
    (line,) = _warnings(caplog, "api.service_probe")
    assert "compose.gone.yml" in line and "not checked" in line


# ── invalid settings ─────────────────────────────────────────────────────────

def test_invalid_activity_setting_is_logged(lm, monkeypatch, caplog):
    from api import activity
    monkeypatch.setenv("ACTIVITY_LOG_MAX_ENTRIES", SECRET)
    with caplog.at_level(logging.WARNING, logger="api.activity"):
        assert activity._int_env("ACTIVITY_LOG_MAX_ENTRIES", 500, 10) == 500
    (line,) = _warnings(caplog, "api.activity")
    assert "ACTIVITY_LOG_MAX_ENTRIES" in line and SECRET not in line


def test_invalid_whisper_leak_threshold_is_logged_once(lm, monkeypatch, caplog):
    from api import whisper_watch
    monkeypatch.setenv("LOADOUT_WHISPER_LEAK_GB", "3GB")
    with caplog.at_level(logging.WARNING, logger="api.whisper_watch"):
        assert whisper_watch._leak_threshold() == whisper_watch.DEFAULT_LEAK_GB
        assert whisper_watch._leak_threshold() == whisper_watch.DEFAULT_LEAK_GB
    (line,) = _warnings(caplog, "api.whisper_watch")
    assert "LOADOUT_WHISPER_LEAK_GB" in line


# ── models.py: the parts of the scan, one by one (review of #657) ────────────

def test_model_size_says_nothing_of_a_file_that_vanishes(roots, monkeypatch, caplog):
    d = _model(roots.root / "good")
    (d / "gone.bin").write_bytes(b"x")
    real = Path.is_symlink

    def is_symlink(self):
        if self.name == "gone.bin":
            self.unlink()           # after is_file(), before stat()
            return False
        return real(self)
    monkeypatch.setattr(Path, "is_symlink", is_symlink)
    with caplog.at_level(logging.WARNING, logger="api.models"):
        assert roots.models._dir_size_gb(d) == 0.0
    assert not (d / "gone.bin").exists()
    assert _warnings(caplog, "api.models") == []


def _cannot_list(monkeypatch, directory):
    real = Path.iterdir

    def iterdir(self):
        if self == directory:
            raise PermissionError(13, "denied")
        return real(self)
    monkeypatch.setattr(Path, "iterdir", iterdir)


def test_model_format_logs_a_directory_it_cannot_read(roots, monkeypatch, caplog):
    d = _model(roots.root / "locked")
    _cannot_list(monkeypatch, d)
    with caplog.at_level(logging.WARNING, logger="api.models"):
        assert roots.models._model_format(d) is None
    assert len(_warnings(caplog, "api.models", "locked")) == 1


def test_model_scan_logs_a_root_it_cannot_list(roots, monkeypatch, caplog):
    # a root is never asked for its format, so only the scan itself can say this
    _cannot_list(monkeypatch, roots.root)
    with caplog.at_level(logging.WARNING, logger="api.models"):
        assert roots.models.discover_local_models([roots.root]) == []
    assert len(_warnings(caplog, "api.models", str(roots.root))) == 1
