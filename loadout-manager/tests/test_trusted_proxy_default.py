"""
#161: the default trusted-proxy set is Caddy's one pinned address, not Docker's
whole private pool.

The pool (172.16.0.0/12) contains the ai-loadout bridge gateway, which is the
source address Docker's userland proxy presents for connections to the published
port (localhost:8800). With the pool trusted, any local process could send
X-Authentik-Username / X-Authentik-Groups and be treated as a signed-in admin.

The compose files and api/access.py must agree on the address; the drift tests
below read the compose files, so changing one without the other fails CI.
"""

import ipaddress
import re
from pathlib import Path

import pytest
import yaml

from test_api_access import CADDY_IP, LAN_IP, _client, access, enforce  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
ALICE = {"X-Authentik-Username": "alice"}
ADMIN = {**ALICE, "X-Authentik-Groups": "authentik Admins"}


def _default(text, var):
    """The `:-default` of ${VAR:-default} in a compose file."""
    m = re.search(r"\$\{" + var + r":-([^}]+)\}", text)
    assert m, f"${{{var}:-...}} not found"
    return m.group(1)


# ── default set ──────────────────────────────────────────────────────────────

def test_default_is_exactly_caddy(access):
    nets = access.trusted_proxies()
    assert [str(n) for n in nets] == [f"{CADDY_IP}/32"]


def test_default_does_not_trust_the_docker_pool_or_the_bridge_gateway(access):
    gateway = str(next(ipaddress.ip_network("172.29.250.0/24").hosts()))   # .1
    assert gateway == "172.29.250.1"
    for ip in (gateway, "172.17.0.1", "172.18.0.1", "172.29.250.2", "172.29.250.253",
               "172.29.250.255", "127.0.0.1", "10.10.10.2", LAN_IP):
        assert not access._from_trusted_proxy(_FakeConn(ip)), ip
    assert access._from_trusted_proxy(_FakeConn(CADDY_IP))


class _FakeConn:
    def __init__(self, host):
        self.client = type("C", (), {"host": host})()


@pytest.mark.parametrize("source", ["172.29.250.1", "172.17.0.1", "172.18.0.1", "127.0.0.1"])
def test_local_process_cannot_forge_identity(lm, enforce, source):
    """The userland-proxy path: the app sees the gateway/loopback as the peer."""
    c = _client(lm, source)
    assert c.post("/stop", headers=ALICE).status_code == 401
    assert c.get("/api/secrets", headers=ADMIN).status_code == 401
    assert c.get("/api/keys", headers=ADMIN).status_code == 401


def test_caddy_can_still_vouch(lm, enforce):
    c = _client(lm, CADDY_IP)
    assert c.post("/stop", headers=ALICE).status_code == 200
    assert c.get("/api/secrets", headers=ALICE).status_code == 403          # not admin
    assert c.get("/api/secrets", headers=ADMIN).status_code != 403          # admin group


# ── overrides ────────────────────────────────────────────────────────────────

def test_caddy_ip_setting_moves_the_default(access, monkeypatch):
    monkeypatch.setenv("CADDY_LOADOUT_IP", "10.77.0.9")
    assert [str(n) for n in access.trusted_proxies()] == ["10.77.0.9/32"]


def test_caddy_ip_read_from_env_file(access):
    access.ENV_FILE.write_text("CADDY_LOADOUT_IP=10.77.0.8\n")
    assert [str(n) for n in access.trusted_proxies()] == ["10.77.0.8/32"]


def test_invalid_caddy_ip_falls_back_to_the_default(access, monkeypatch):
    monkeypatch.setenv("CADDY_LOADOUT_IP", "not-an-ip")
    assert [str(n) for n in access.trusted_proxies()] == [f"{CADDY_IP}/32"]


def test_explicit_trusted_proxies_win_over_caddy_ip(access, monkeypatch):
    monkeypatch.setenv("CADDY_LOADOUT_IP", "10.77.0.9")
    monkeypatch.setenv("LOADOUT_TRUSTED_PROXIES", "10.1.0.0/16")
    assert [str(n) for n in access.trusted_proxies()] == ["10.1.0.0/16"]


def test_garbage_trusted_proxies_trust_nobody(lm, enforce, monkeypatch):
    # An invalid list must fail closed, not fall back to something wider.
    monkeypatch.setenv("LOADOUT_TRUSTED_PROXIES", "not-a-cidr")
    assert enforce.trusted_proxies() == []
    assert _client(lm, CADDY_IP).post("/stop", headers=ALICE).status_code == 401


# ── compose files and code agree ─────────────────────────────────────────────

def test_compose_caddy_pins_the_address_the_code_trusts(access):
    text = (REPO / "docker" / "compose.caddy.yml").read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    attached = doc["services"]["caddy"]["networks"]
    assert isinstance(attached, dict) and "ipv4_address" in attached["ai-loadout"]
    assert _default(text, "CADDY_LOADOUT_IP") == access.DEFAULT_CADDY_IP


def test_compose_loadout_subnet_contains_caddy_but_not_as_gateway_or_first_host(access):
    text = (REPO / "docker" / "compose.loadout.yml").read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    assert doc["networks"]["ai-loadout"]["ipam"]["config"][0]["subnet"].startswith("${LOADOUT_NET_SUBNET:-")
    subnet = ipaddress.ip_network(_default(text, "LOADOUT_NET_SUBNET"))
    caddy = ipaddress.ip_address(access.DEFAULT_CADDY_IP)
    hosts = list(subnet.hosts())
    assert caddy in subnet
    assert caddy != hosts[0], "Caddy must not take the bridge gateway address"
    # Docker hands out automatic addresses from the bottom of the subnet; Caddy's
    # fixed one must be far from them or its start can fail with "Address already in use".
    assert hosts.index(caddy) > len(hosts) // 2


def test_every_service_on_ai_loadout_other_than_caddy_is_unpinned():
    """Only Caddy may hold a fixed address there; loadout-manager's is automatic."""
    doc = yaml.safe_load((REPO / "docker" / "compose.loadout.yml").read_text(encoding="utf-8"))
    nets = doc["services"]["loadout-manager"]["networks"]
    assert set(nets) == {"ai-loadout", "ai-workstation"}
    assert not any(isinstance(v, dict) and "ipv4_address" in v for v in nets.values())


def test_caddy_reaches_loadout_manager_only_over_ai_loadout():
    """loadout-manager is on two networks; Caddy must use a name that exists on
    ai-loadout alone, or it may arrive from an address the API does not trust
    and every signed-in user gets 401."""
    doc = yaml.safe_load((REPO / "docker" / "compose.loadout.yml").read_text(encoding="utf-8"))
    nets = doc["services"]["loadout-manager"]["networks"]
    alias = nets["ai-loadout"]["aliases"][0]
    assert alias != "loadout-manager" and not (nets["ai-workstation"] or {}).get("aliases")
    caddyfile = (REPO / "configs" / "caddy" / "Caddyfile.security").read_text(encoding="utf-8")
    assert f"reverse_proxy {alias}:8800" in caddyfile
    assert not re.search(r"reverse_proxy\s+loadout-manager:", caddyfile)


def test_env_example_documents_the_trio():
    example = (REPO / "docker" / ".env.example").read_text(encoding="utf-8")
    for var in ("LOADOUT_NET_SUBNET", "CADDY_LOADOUT_IP", "LOADOUT_TRUSTED_PROXIES",
                "ALERTMANAGER_WEBHOOK_TOKEN"):
        assert re.search(rf"^#?\s*{var}=", example, re.MULTILINE), var
    assert not re.search(r"^#?\s*LOADOUT_TRUSTED_PROXIES=172\.16\.0\.0/12", example, re.MULTILINE)
