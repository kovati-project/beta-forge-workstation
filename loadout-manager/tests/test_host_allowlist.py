"""
FR-03: the Host header must name this machine (DNS-rebinding defence), in every
mode; and appliance mode protects the same routes as LOADOUT_REQUIRE_AUTH=true.
"""

import pytest

from test_api_access import LAN_IP, _client, _make_key, access, enforce  # noqa: F401


@pytest.mark.parametrize("host", [
    "testserver", "localhost", "localhost:8800", "127.0.0.1:8800", "192.168.1.50:8800",
    "10.0.0.2", "[::1]:8800", "[fe80::1]", "ai.local", "AI.LOCAL:443", "openhands.ai.local",
    "box.local", "loadout-manager:8800", "workstation", "", "localhost.",
])
def test_own_names_are_accepted(access, host):
    assert access.host_allowed(host)


@pytest.mark.parametrize("host", [
    "evil.example", "evil.example:8800", "rebind.attacker.net", "ai.local.evil.example",
    "localhost.evil.example", "xai.local.com", "192.168.1.50.evil.example",
    "[evil.example]:8800", "ai.localx.com",
])
def test_foreign_names_are_refused(access, host):
    assert not access.host_allowed(host)


UNREADABLE_HOSTS = ["http://[x", "http://", ":8800", ".", "[]"]


@pytest.mark.parametrize("host", UNREADABLE_HOSTS)
def test_a_header_that_names_no_host_is_refused(lm, access, host):
    assert not access.host_allowed(host)
    client = _client(lm, LAN_IP)
    for method, path in (("GET", "/status"), ("POST", "/stop")):
        r = client.request(method, path, headers={"Host": host})
        assert r.status_code == 400, (method, path, r.text)
        assert "LOADOUT_ALLOWED_HOSTS" in r.json()["detail"]["message"]
    assert lm.docker.calls == []


def test_an_empty_host_header_is_accepted(lm, access):
    assert _client(lm, LAN_IP).get("/status", headers={"Host": ""}).status_code == 200


def test_configured_names_are_accepted(access, monkeypatch):
    monkeypatch.setenv("WORKSTATION_HOST", "kovati.example.org")
    monkeypatch.setenv("LOADOUT_ALLOWED_HOSTS",
                       "box.tail1234.ts.net, *.Dmz.Example , .lab.example, *.corp.example")
    monkeypatch.setenv("LOADOUT_ALLOWED_ORIGINS", "http://localhost:5173,https://ui.dev.example:9443")
    for host in ("kovati.example.org:8800", "box.tail1234.ts.net", "a.corp.example",
                 "a.b.corp.example", "ui.dev.example", "a.dmz.example", "a.lab.example"):
        assert access.host_allowed(host), host
    for host in ("corp.example", "evilcorp.example", "other.ts.net", "kovati.example.org.evil.io",
                 "lab.example", "evillab.example"):
        assert not access.host_allowed(host), host


def test_wildcard_in_origins_is_not_a_host_wildcard(access, monkeypatch):
    monkeypatch.setenv("LOADOUT_ALLOWED_HOSTS", "*")
    assert not access.host_allowed("evil.example")


@pytest.mark.parametrize("method,path", [
    ("GET", "/status"), ("GET", "/health"), ("GET", "/api/network"), ("GET", "/api/storage/preview?path=/x"),
    ("GET", "/api/services/vllm/logs"), ("POST", "/stop"), ("GET", "/metrics"),
])
def test_rebinding_host_is_refused_with_enforcement_off(lm, access, method, path):
    r = _client(lm, LAN_IP).request(method, path, headers={"Host": "rebind.attacker.net:8800"})
    assert r.status_code in (400, 403), (method, path, r.status_code)
    if r.status_code == 400:
        assert "LOADOUT_ALLOWED_HOSTS" in r.json()["detail"]["message"]


def test_rebinding_host_is_refused_with_enforcement_on_even_with_a_key(lm, enforce):
    raw = _make_key(enforce)
    r = _client(lm, LAN_IP).get("/api/network",
                                headers={"Host": "rebind.attacker.net", "X-API-Key": raw})
    assert r.status_code == 400


def test_normal_hosts_still_work(lm, access):
    c = _client(lm, LAN_IP)
    for host in ("localhost:8800", "192.168.1.50:8800", "ai.local", "loadout-manager:8800"):
        assert c.get("/status", headers={"Host": host}).status_code == 200, host


def test_ws_refuses_rebinding_host(lm, access):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with _client(lm, LAN_IP).websocket_connect("/ws", headers={"Host": "rebind.attacker.net"}):
            pass


def test_allowed_hosts_setting_in_config_schema():
    from config import CONFIG_SCHEMA_MAP
    assert CONFIG_SCHEMA_MAP["LOADOUT_ALLOWED_HOSTS"]["sensitive"] is False


# ── appliance mode protects what LOADOUT_REQUIRE_AUTH=true protects ──────────

@pytest.mark.parametrize("method,path", [
    ("POST", "/api/setup/generate-secrets"), ("POST", "/api/setup/provision"),
    ("DELETE", "/api/setup/completion-flag"), ("POST", "/api/setup/complete"),
])
def test_appliance_mode_setup_writes_need_credentials(lm, access, monkeypatch, method, path):
    monkeypatch.setenv("KOVATI_OS_MODE", "appliance")
    r = _client(lm, LAN_IP).request(method, path, headers={"X-Requested-With": "t"})
    assert r.status_code == 401, (method, path, r.status_code)


def test_check_request_gates_on_auth_enforced_not_just_the_switch(lm, access, monkeypatch):
    """check_request itself (not the appliance block in main.py) refuses a protected
    request in appliance mode, so the main.py exemptions cannot reopen it."""
    from starlette.requests import Request
    monkeypatch.setenv("KOVATI_OS_MODE", "appliance")
    scope = {"type": "http", "method": "POST", "path": "/api/setup/provision", "headers": [],
             "client": (LAN_IP, 1), "query_string": b"", "scheme": "http", "server": ("t", 80)}
    denied = access.check_request(Request(scope))
    assert denied is not None and denied.status_code == 401
