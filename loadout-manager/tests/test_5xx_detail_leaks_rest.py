"""
The rest of the 5xx responses carry fixed text, never the raw exception or
command output (issue #310, follows #303 / test_5xx_detail_leaks.py).

Exceptions and docker output name internal URLs, hosts and paths
(``http://authentik-server:9000/...``); they go to the log instead. Every test
raises an error that contains SECRET, then checks the response does not, the
fixed text is there, and the log has the real error.

Fixtures come from other test modules (fakes for Authentik, Alertmanager,
Docker and Hugging Face); this module imports nothing from ``api`` at module level.
"""

import logging
import os
import types

import httpx
import pytest

from test_admin_api import ak as ak_admin  # noqa: F401  (fixture: FakeAuthentik in api.admin)
from test_models_api import models_api, hub  # noqa: F401
from test_mutating_endpoints import am, cfg  # noqa: F401
from test_service_gates_and_storage_delete import FakeContainer, svc  # noqa: F401
from test_stack_rollback import (  # noqa: F401
    stack, _record, _labels, _rollback, _is, _post_update, _fake_images, REF, OLD)
from test_no_fabricated_data import ak as ak_auth  # noqa: F401

SECRET = "internal-host-9f3a:9000"


def _boom(*args, **kwargs):
    raise RuntimeError(f"cannot reach http://{SECRET}/api/v3/x")


async def _aboom(*args, **kwargs):
    _boom()


def _connect_error(*args, **kwargs):
    raise httpx.ConnectError(f"refused at http://{SECRET}")


async def _aconnect_error(*args, **kwargs):
    _connect_error()


def _check(r, code, detail_has, caplog, logged=SECRET):
    assert r.status_code == code, r.text
    assert detail_has in r.json()["detail"], r.text
    assert SECRET not in r.text
    if logged:
        assert logged in caplog.text


# ── admin.py: Authentik ──────────────────────────────────────────────────────

@pytest.mark.parametrize("method, path, detail", [
    ("get", "/api/admin/groups", "Group listing failed"),
    ("get", "/api/admin/users", "User listing failed"),
    ("get", "/api/admin/users/5", "Could not read the user"),
    ("post", "/api/admin/users", "Could not create the user"),
    ("patch", "/api/admin/users/5", "Could not update the user"),
    ("delete", "/api/admin/users/5", "Could not delete the user"),
])
def test_admin_500s_are_fixed_and_logged(ak_admin, monkeypatch, caplog, method, path, detail):
    def client(*a, **k):
        raise RuntimeError(f"cannot reach http://{SECRET}/api/v3/x")
    monkeypatch.setattr(ak_admin.admin, "httpx", types.SimpleNamespace(AsyncClient=client))
    body = {"username": "u", "email": "u@x", "password": "pw-pw-pw-pw"} if method == "post" else \
           ({"name": "n"} if method == "patch" else None)
    with caplog.at_level(logging.ERROR, logger="api.admin"):
        r = getattr(ak_admin.client, method)(path, **({"json": body} if body is not None else {}))
    _check(r, 500, detail, caplog)


def test_admin_health_unreachable_message_is_fixed(ak_admin, monkeypatch, caplog):
    monkeypatch.setattr(ak_admin.admin, "httpx", types.SimpleNamespace(
        AsyncClient=lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError(f"refused at {SECRET}"))))
    with caplog.at_level(logging.ERROR, logger="api.admin"):
        r = ak_admin.client.get("/api/admin/status")
    assert r.status_code == 503
    d = r.json()["detail"]
    assert d["authentik"] == "unreachable" and d["message"] == "Authentik is unreachable"
    assert SECRET not in d["message"]
    assert SECRET in caplog.text


# ── auth.py: Authentik ───────────────────────────────────────────────────────

@pytest.mark.parametrize("method, path", [
    ("post", "/api/auth/users/5/promote"),
    ("post", "/api/auth/users/5/demote"),
    ("delete", "/api/auth/users/5"),
])
def test_auth_unreachable_502_is_fixed_and_logged(ak_auth, monkeypatch, caplog, method, path):
    monkeypatch.setattr(ak_auth.admin, "_get_user", _aconnect_error)
    monkeypatch.setattr(ak_auth.admin, "_fetch_paged", _aconnect_error)
    monkeypatch.setattr(httpx, "AsyncClient", _connect_error)
    with caplog.at_level(logging.ERROR, logger="api.auth"):
        r = getattr(ak_auth.client, method)(path)
    _check(r, 502, "Authentik is unreachable", caplog)


def test_auth_users_unavailable_reason_is_fixed(ak_auth, monkeypatch, caplog):
    monkeypatch.setattr(ak_auth.admin, "_fetch_paged", _aconnect_error)
    with caplog.at_level(logging.ERROR, logger="api.auth"):
        r = ak_auth.client.get("/api/auth/users")
    body = r.json()
    assert body["available"] is False and body["reason"] == "Authentik is unreachable"
    assert SECRET not in r.text and SECRET in caplog.text


# ── config.py ────────────────────────────────────────────────────────────────

def test_config_env_write_failure_is_fixed(cfg, monkeypatch, caplog):
    from api import config

    def fail(*a, **k):
        raise OSError(f"cannot write /srv/{SECRET}/.env")
    monkeypatch.setattr(config, "set_env_values", fail)
    with caplog.at_level(logging.ERROR, logger="api.config"):
        r = cfg.client.patch("/api/config/HUGGINGFACE_TOKEN", json={"value": "x"})
    _check(r, 500, "Failed to update docker/.env", caplog)


# ── network.py ───────────────────────────────────────────────────────────────

def test_network_jumpbox_save_failure_is_fixed(api, monkeypatch, caplog):
    from api import network
    monkeypatch.setattr(network, "set_env_values",
                        lambda *a, **k: (_ for _ in ()).throw(OSError(f"no write: {SECRET}")))
    with caplog.at_level(logging.ERROR, logger="api.network"):
        r = api.client.patch("/api/network", json={"jumpbox_ip": "10.1.2.3"})
    _check(r, 500, "Failed to save JUMPBOX_IP", caplog)


# ── setup.py ─────────────────────────────────────────────────────────────────

def test_setup_probe_failure_is_fixed(api, monkeypatch, caplog):
    import sys
    stub = types.SimpleNamespace(nvmlInit=_boom)
    monkeypatch.setitem(sys.modules, "pynvml", stub)
    with caplog.at_level(logging.ERROR, logger="api.setup"):
        r = api.client.post("/api/setup/probe")
    _check(r, 500, "Hardware probe failed", caplog)


def test_setup_generate_secrets_failure_is_fixed(api, monkeypatch, caplog):
    blocker = api.tmp / "afile"
    blocker.write_text("x")
    monkeypatch.setattr(api.setup, "ENV_FILE", blocker / SECRET / ".env")
    with caplog.at_level(logging.ERROR, logger="api.setup"):
        r = api.client.post("/api/setup/generate-secrets")
    _check(r, 500, "Secret generation failed", caplog)


def test_setup_network_failure_is_fixed(api, monkeypatch, caplog):
    monkeypatch.setattr(api.setup, "_wireguard_keypair", lambda: ("priv", "pub"))
    monkeypatch.setattr(api.setup, "set_env_values",
                        lambda *a, **k: (_ for _ in ()).throw(OSError(f"no write: {SECRET}")))
    with caplog.at_level(logging.ERROR, logger="api.setup"):
        r = api.client.post("/api/setup/network", json={"enable_caddy": True})
    _check(r, 500, "Network setup failed", caplog)


def test_setup_wg_failures_are_fixed(api, monkeypatch, caplog):
    def run(*a, **k):
        raise OSError(f"no wg at /opt/{SECRET}")
    monkeypatch.setattr(api.setup.subprocess, "run", run)
    with caplog.at_level(logging.ERROR, logger="api.setup"):
        with pytest.raises(Exception) as ei:
            api.setup._run_wg(["genkey"])
    assert ei.value.status_code == 500 and ei.value.detail == "wg genkey failed; is WireGuard installed?"
    assert SECRET in caplog.text

    def run_bad(cmd, **k):
        return types.SimpleNamespace(returncode=1, stdout="", stderr=f"bad {SECRET}")
    monkeypatch.setattr(api.setup.subprocess, "run", run_bad)
    with pytest.raises(Exception) as ei:
        api.setup._run_wg(["genkey"])
    assert ei.value.detail == "wg genkey failed (exit 1)"


def test_setup_complete_and_flag_delete_failures_are_fixed(api, monkeypatch, caplog):
    blocker = api.tmp / "afile"
    blocker.write_text("x")
    monkeypatch.setattr(api.setup, "SETUP_COMPLETE_FLAG", blocker / SECRET / "flag")
    with caplog.at_level(logging.ERROR, logger="api.setup"):
        r = api.client.post("/api/setup/complete")
    _check(r, 500, "Could not mark setup complete", caplog)
    caplog.clear()
    monkeypatch.setattr(api.setup, "_reset_flag", lambda: blocker / SECRET / "reset")
    with caplog.at_level(logging.ERROR, logger="api.setup"):
        r = api.client.delete("/api/setup/completion-flag")
    _check(r, 500, "Could not reset the setup flag", caplog)


# ── stack.py ─────────────────────────────────────────────────────────────────

def test_stack_images_failure_is_fixed(stack, monkeypatch, caplog):
    client = types.SimpleNamespace(containers=types.SimpleNamespace(list=_boom))
    monkeypatch.setattr(stack.stack, "docker_client", client)
    with caplog.at_level(logging.ERROR, logger="api.stack"):
        r = stack.client.get("/api/stack/images")
    _check(r, 500, "Could not list images", caplog)


def test_stack_rollback_unreadable_record_is_fixed(stack, monkeypatch, caplog):
    _labels(stack)
    monkeypatch.setattr(stack.stack, "_load_previous",
                        lambda: (_ for _ in ()).throw(OSError(f"cannot read /x/{SECRET}")))
    with caplog.at_level(logging.ERROR, logger="api.stack"):
        r = _rollback(stack)
    _check(r, 500, "Cannot read the recorded previous images", caplog)


def test_stack_rollback_docker_output_stays_in_the_log(stack, caplog):
    _record(stack)
    _labels(stack)
    stack.exec.on(_is("tag"), rc=1, lines=[f"Error: http://{SECRET} refused"])
    with caplog.at_level(logging.ERROR, logger="api.stack"):
        r = _rollback(stack)
    _check(r, 502, "failed (exit 1)", caplog)
    assert REF in r.json()["detail"]          # the image reference is kept: the user needs it


# ── operations.py ────────────────────────────────────────────────────────────

def test_restart_docker_unavailable_is_fixed(api, monkeypatch, caplog):
    from api import operations, runtime
    monkeypatch.setattr(operations.runtime, "container_states",
                        lambda: (_ for _ in ()).throw(runtime.DockerUnavailable(f"socket {SECRET}")))
    with caplog.at_level(logging.ERROR, logger="api.operations"):
        r = api.client.post("/api/operations/restart-service", json={"service": "grafana"})
    _check(r, 503, "Docker not available", caplog)


def test_alert_routing_read_failure_is_fixed(am, monkeypatch, caplog):
    am.operations.ALERTMANAGER_CONFIG = str(am.dir / SECRET / "missing-parent" / "x.yml")
    am.path.unlink()
    os.makedirs(am.dir / SECRET / "missing-parent")
    p = am.dir / SECRET / "missing-parent" / "x.yml"
    p.write_text("a: [unclosed")
    with caplog.at_level(logging.ERROR, logger="api.operations"):
        r = am.client.get("/api/operations/alert-routing")
    assert r.status_code == 500 and "Failed to read" in r.json()["detail"]
    assert SECRET not in r.text


def test_alert_routing_patch_read_failure_is_fixed(am, monkeypatch, caplog):
    p = am.dir / SECRET
    p.write_text("a: [unclosed")
    monkeypatch.setattr(am.operations, "ALERTMANAGER_CONFIG", str(p))
    with caplog.at_level(logging.ERROR, logger="api.operations"):
        r = am.client.patch("/api/operations/alert-routing",
                            json={"route": {"receiver": "critical-all"}})
    assert r.status_code == 500 and "Failed to read the current" in r.json()["detail"]
    assert SECRET not in r.text


def test_alert_routing_reload_failure_does_not_name_the_host(am, caplog):
    am.fake.error = httpx.ConnectError(f"refused at http://{SECRET}")
    with caplog.at_level(logging.ERROR, logger="api.operations"):
        r = am.client.patch("/api/operations/alert-routing",
                            json={"route": {"receiver": "critical-all"}})
    _check(r, 502, "Alertmanager could not be reloaded", caplog)
    assert "previous config was restored" in r.json()["detail"]


# ── secrets.py ───────────────────────────────────────────────────────────────

def test_secret_rotation_env_write_error_is_the_os_reason_only(api, monkeypatch, caplog):
    import asyncio
    from api import secrets

    async def ok(*a, **k):
        return 0, ""
    monkeypatch.setattr(secrets, "_run", ok)
    monkeypatch.setattr(secrets, "_db_container_state", lambda c: _async("running"))
    monkeypatch.setattr(secrets, "set_env_values",
                        lambda *a, **k: (_ for _ in ()).throw(OSError(30, "Read-only file system", f"/x/{SECRET}")))
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        with pytest.raises(secrets.RotationError) as ei:
            asyncio.run(secrets._rotate_value("LANGFUSE_DB_PASSWORD", {"LANGFUSE_DB_PASSWORD": "old"}))
    assert "Read-only file system" in str(ei.value) and SECRET not in str(ei.value)


def _async(value):
    async def f():
        return value
    return f()


def test_secret_recreate_output_stays_in_the_log(api, monkeypatch, caplog):
    import asyncio
    from api import secrets

    async def run(argv, **k):
        return (0, "abc") if "ps" in argv else (1, f"pull from http://{SECRET} denied")
    monkeypatch.setattr(secrets, "_run", run)
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        res = asyncio.run(secrets._recreate_if_running("compose.storage.yml", "minio"))
    assert res["status"] == "error" and res["detail"] == "docker compose up failed (exit 1); see the loadout-manager log"
    assert SECRET not in str(res) and SECRET in caplog.text


# ── services.py ──────────────────────────────────────────────────────────────

def test_service_start_exception_is_fixed(svc, caplog):
    c = FakeContainer("postgres", "exited")
    c.fail_start = RuntimeError(f"cannot reach http://{SECRET}")
    svc.install(c)
    with caplog.at_level(logging.ERROR, logger="api.services"):
        r = svc.api.client.post("/api/services/postgres/start")
    _check(r, 500, "Could not start postgres", caplog)


def test_service_stop_exception_is_fixed(svc, caplog):
    c = FakeContainer("postgres", "running")
    c.stop = _boom
    svc.install(c)
    with caplog.at_level(logging.ERROR, logger="api.services"):
        r = svc.api.client.post("/api/services/postgres/stop")
    _check(r, 500, "Could not stop postgres", caplog)


def test_service_logs_exception_is_fixed(svc, caplog):
    c = FakeContainer("postgres", "running")
    c.logs = _boom
    svc.install(c)
    with caplog.at_level(logging.ERROR, logger="api.services"):
        r = svc.api.client.get("/api/services/postgres/logs")
    _check(r, 500, "Could not read the logs of postgres", caplog)


def test_service_start_exited_immediately_still_returns_the_container_log(svc):
    c = FakeContainer("postgres", "exited")

    def start():
        c.status = "exited"
    c.start = start
    svc.install(c)
    r = svc.api.client.post("/api/services/postgres/start")
    assert r.status_code == 500 and "logs of postgres" in r.json()["detail"]


def test_service_compose_fallback_output_stays_in_the_log(svc, monkeypatch, caplog):
    svc.install()          # no container: compose creates it

    async def compose(*a, **k):
        return 1, f"pull access denied for registry http://{SECRET}"
    monkeypatch.setattr(svc.mod, "_compose", compose)
    with caplog.at_level(logging.ERROR, logger="api.services"):
        r = svc.api.client.post("/api/services/postgres/start")
    _check(r, 500, "docker compose up failed for postgres (exit 1)", caplog)


def test_service_profiles_yaml_error_is_fixed(svc, monkeypatch, caplog):
    c = FakeContainer("vllm-huihui-coder", "exited")
    svc.install(c)
    lm = svc.mod._loadout_main()
    monkeypatch.setattr(lm, "load_profiles", lambda: (_ for _ in ()).throw(OSError(f"no file {SECRET}")))
    with caplog.at_level(logging.ERROR, logger="api.services"):
        r = svc.api.client.post("/api/services/vllm-huihui-coder/start")
    _check(r, 503, "Cannot read profiles.yaml", caplog)


# ── models.py ────────────────────────────────────────────────────────────────

def test_hf_search_unreachable_is_fixed_and_logged(models_api, hub, caplog):
    state, _ = hub

    def boom(request):
        raise httpx.ConnectError(f"refused at http://{SECRET}", request=request)
    state["handler"] = boom
    with caplog.at_level(logging.ERROR, logger="api.models"):
        r = models_api.client.get("/api/models/hf/search", params={"q": "qwen"})
    _check(r, 502, "Hugging Face Hub unreachable", caplog)


@pytest.mark.parametrize("status, hint", [(401, True), (403, True), (500, False)])
def test_hf_search_status_is_kept_and_token_hint_comes_from_the_status(models_api, hub, status, hint):
    state, _ = hub
    state["handler"] = lambda req: httpx.Response(status, text=f"body names http://{SECRET}")
    r = models_api.client.get("/api/models/hf/search", params={"q": "qwen"})
    assert r.status_code == 502
    d = r.json()["detail"]
    assert f"HTTP {status}" in d and ("check HF_TOKEN" in d) is hint
    assert SECRET not in r.text


def test_vllm_endpoint_errors_name_only_the_exception_type(models_api, monkeypatch, caplog):
    from main import state
    monkeypatch.setitem(state, "running_services", ["vllm-pair-a"])

    async def fetch(name):
        raise httpx.ConnectError(f"refused at http://{SECRET}")
    monkeypatch.setattr(models_api.models, "_fetch_vllm_models", fetch)
    with caplog.at_level(logging.ERROR, logger="api.models"):
        r = models_api.client.get("/api/models/vllm/models")
    _check(r, 503, "vllm-pair-a: ConnectError", caplog)


def test_model_symlink_failures_are_fixed(models_api, monkeypatch, caplog):
    from test_models_api import _layout
    _layout(models_api.root)
    src = models_api.root / "checkpoints" / "unsloth" / "merged"

    def sym(self, *a, **k):
        raise OSError(f"cannot link at /srv/{SECRET}")
    monkeypatch.setattr(type(src), "symlink_to", sym)
    with caplog.at_level(logging.ERROR, logger="api.models"):
        r = models_api.client.post("/api/models/local/register",
                                   json={"path": str(src), "name": "my-finetune"})
    _check(r, 500, "Symlink failed", caplog)
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="api.models"):
        r = models_api.client.post("/api/models/vllm/activate",
                                   json={"slot": "pair-a", "model": "qwen"})
    _check(r, 500, "Symlink update failed", caplog)
