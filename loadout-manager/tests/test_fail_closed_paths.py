"""Error paths that must refuse rather than allow: who is trusted, what is
public, and what a failed write or delete leaves behind."""

import asyncio
import os

import httpx
import pytest
from fastapi.testclient import TestClient

IDENTITY = {"X-Authentik-Username": "mallory", "X-Authentik-Groups": "authentik Admins"}


def _raise(exc):
    def fn(*_a, **_kw):
        raise exc
    return fn


@pytest.fixture
def access(main_module, monkeypatch):
    from api import access
    for name in ("LOADOUT_REQUIRE_AUTH", "LOADOUT_TRUSTED_PROXIES", "KOVATI_OS_MODE",
                 "LLM_PROXY_API_KEY", "LLM_PROXY_LAN_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(access, "_env_file_values", lambda: {})
    return access


# ── who is trusted ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("peer, trusted", [
    ("testclient", "0.0.0.0/0"),             # the peer has no IP address
    ("10.0.0.9", "not-a-network, ,"),        # nothing valid in the setting
])
def test_identity_headers_are_not_believed(lm, access, monkeypatch, peer, trusted):
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    monkeypatch.setenv("LOADOUT_TRUSTED_PROXIES", trusted)
    client = TestClient(lm.main.app, client=(peer, 40000))
    assert client.get("/api/keys", headers=IDENTITY).status_code == 401
    # the same headers from a trusted peer are accepted
    monkeypatch.setenv("LOADOUT_TRUSTED_PROXIES", "10.0.0.1")
    proxy = TestClient(lm.main.app, client=("10.0.0.1", 40000))
    assert proxy.get("/api/keys", headers=IDENTITY).status_code == 200


def test_an_unresolvable_static_path_stays_protected(access, monkeypatch, tmp_path):
    monkeypatch.setattr(access, "STATIC_DIR", tmp_path)
    assert access.is_protected("GET", "/a\x00b") is True


@pytest.mark.xfail(strict=True, reason=(
    "access._setting() treats an unreadable docker/.env like an absent key, so "
    "LOADOUT_REQUIRE_AUTH=true set only there reads as false and the API opens. "
    "Refusing instead can lock the operator out: owner decision."))
def test_auth_stays_on_when_the_env_file_cannot_be_read(access, monkeypatch):
    monkeypatch.setattr(access, "_env_file_values", _raise(PermissionError("docker/.env")))
    assert access.require_auth_enabled() is True


# ── the LLM endpoint (api/llm_proxy.py) ──────────────────────────────────────

def _llm(main_module, headers):
    client = TestClient(main_module.llm_proxy.app, client=("172.30.0.5", 40000))
    return client.get("/v1/models", headers=headers)


def test_llm_endpoint_refuses_when_the_trust_check_itself_fails(access, main_module, monkeypatch):
    """No key is configured: a Docker-network caller needs none, but with the
    trust check broken the caller counts as coming from the LAN."""
    assert _llm(main_module, {}).status_code != 401
    monkeypatch.setattr(access, "_from_trusted_proxy", _raise(RuntimeError("bad setting")))
    assert _llm(main_module, {"X-Authentik-Username": "mallory"}).status_code == 401


def test_llm_endpoint_stays_closed_to_the_lan_when_env_cannot_be_read(access, main_module, monkeypatch):
    monkeypatch.setattr(access, "_env_file_values", _raise(PermissionError("docker/.env")))
    assert _llm(main_module, {"X-Forwarded-For": "192.0.2.7"}).status_code == 401


# ── sign-in status ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("answer", [
    lambda request: httpx.Response(403, text="internal-authentik-7c1e"),
    _raise(httpx.ConnectError("refused at internal-authentik-7c1e")),
], ids=["http-403", "unreachable"])
def test_auth_status_is_not_running_unless_authentik_answers_200(lm, monkeypatch, answer):
    from api import auth
    real = httpx.AsyncClient
    monkeypatch.setattr(auth.httpx, "AsyncClient",
                        lambda *a, **k: real(transport=httpx.MockTransport(answer)))
    r = lm.client.get("/api/auth/status")
    assert r.status_code == 200 and r.json()["running"] is False
    assert "7c1e" not in r.text


# ── failed writes and deletes ────────────────────────────────────────────────

def test_a_failed_key_store_write_keeps_the_old_store_and_no_temp_file(main_module, monkeypatch, tmp_path):
    from api import keys
    store = tmp_path / "keys" / "api_keys.json"
    monkeypatch.setattr(keys, "KEYS_FILE", str(store))
    keys._save_keys({"old": {}})
    before = store.read_bytes()
    monkeypatch.setattr(keys.os, "replace", _raise(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        keys._save_keys({"new": {}})
    assert store.read_bytes() == before
    assert os.listdir(store.parent) == ["api_keys.json"]


def test_a_backup_cannot_be_deleted_while_one_is_running(api, monkeypatch):
    run = api.backups / "20260101-000000"
    run.mkdir()
    lock = asyncio.Lock()
    asyncio.run(lock.acquire())
    monkeypatch.setattr(api.backup, "_run_lock", lock)
    r = api.client.delete(f"/api/backup/{run.name}")
    assert r.status_code == 409 and r.json()["detail"]["message"] == "A backup is running"
    assert api.exec.calls == []


def test_a_backup_that_cannot_start_releases_the_lock(api, monkeypatch):
    lock = asyncio.Lock()
    monkeypatch.setattr(api.backup, "_run_lock", lock)
    monkeypatch.setattr(api.backup, "launch", _raise(RuntimeError("cannot create a task")))
    client = TestClient(api.client.app, raise_server_exceptions=False)
    r = client.post("/api/backup/run")
    assert r.status_code == 500 and "create a task" not in r.text
    assert not lock.locked()


def test_a_resumed_download_that_still_fails_its_checksum_is_removed(main_module, tmp_path):
    from api import hf_download
    data = b"0123456789"
    (tmp_path / "w.bin.incomplete").write_bytes(data[:4])
    rf = hf_download.RemoteFile("w.bin", len(data), "0" * 64)
    requests = []

    def hub(request):
        requests.append(request.headers.get("range"))
        start = 4 if requests[-1] else 0
        return httpx.Response(206 if start else 200, content=data[start:])

    cancel = type("Never", (), {"is_set": lambda self: False})()
    with hf_download.client(None, transport=httpx.MockTransport(hub)) as http, \
            pytest.raises(hf_download.DownloadError, match="checksum"):
        hf_download.fetch_file(http, "o/m", rf, tmp_path, cancel, lambda n: None)
    assert requests == ["bytes=4-", None]
    assert list(tmp_path.iterdir()) == []


# ── upstream answers the user sees ───────────────────────────────────────────

def _qdrant(monkeypatch, response):
    from api import vectors
    real = httpx.AsyncClient
    monkeypatch.setattr(vectors.httpx, "AsyncClient",
                        lambda *a, **k: real(transport=httpx.MockTransport(lambda request: response)))


def test_vector_search_with_a_non_json_answer_is_502(lm, monkeypatch):
    _qdrant(monkeypatch, httpx.Response(200, text="<html>/qdrant/storage</html>"))
    r = lm.client.post("/api/vectors/search", params={"collection": "docs"}, json=[0.1])
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == "Qdrant returned an invalid response"
