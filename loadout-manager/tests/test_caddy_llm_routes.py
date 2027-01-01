"""
The LLM API on https://ai.local/v1 (#213), against a REAL Caddy (tests/caddy_harness.py
runs the real `ai.local, localhost` site block with stand-in upstreams).

The vLLM host ports are loopback only, so LAN clients (Continue, Copilot, the qwen MCP
bridge) reach the models through this route, which goes to loadout-manager's stable LLM
address (:8801, api/llm_proxy.py). A request with `Authorization: Bearer ...` skips
forward auth: desktop clients send only an API key, and the proxy checks it
(LLM_PROXY_LAN_API_KEY; through Caddy it refuses everything while none is set). Anything else
needs an Authentik session. The exemption must not carry an X-Authentik-* header a client
made up, and must not apply to a path the proxy could read differently from Caddy.
Skipped without a caddy binary (CADDY_BIN, or `caddy` on PATH).
"""

import pytest

from caddy_harness import CaddySite, Upstream, caddy_binary

pytestmark = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

HOST = "ai.local"
BEARER = {"Authorization": "Bearer sk-kovati-0123456789"}
SESSION = {"Cookie": "session=ok"}
OTHER = ("grafana", "prometheus", "n8n", "label-studio", "jupyterlab", "minio")


@pytest.fixture(scope="module")
def site():
    lm = Upstream("loadout-manager")
    others = {n: Upstream(n) for n in OTHER}
    with CaddySite(["ai.local, localhost"], {"loadout-manager-caddy": lm, **others}) as c:
        c.lm, c.others = lm, others
        yield c
    for up in [lm, *others.values()]:
        up.stop()


def _req(site, path, headers=None, method="GET"):
    site.lm.seen.clear()
    return site.request(HOST, path, headers, method=method)


@pytest.mark.parametrize("path", [
    "/v1/models", "/v1/chat/completions", "/v1/completions", "/v1/embeddings",
    "/v1/models/kovati-chat", "/v1/models/nomic-embed-text?x=1",
])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_keyed_request_reaches_the_llm_proxy_without_a_session(site, path, method):
    status, body, _ = _req(site, path, BEARER, method)
    assert status == 200 and body["upstream"] == "loadout-manager", (path, status, body)
    assert body["path"] == path                                  # path kept: the proxy serves /v1
    assert site.lm.seen[-1]["headers"]["authorization"] == BEARER["Authorization"]


def test_a_keyed_request_cannot_claim_an_authentik_user(site):
    forged = {**BEARER, "X-Authentik-Username": "admin", "X-Authentik-Groups": "admins",
              "X-Authentik-Email": "a@b", "X-Authentik-Entitlements": "open-webui"}
    status, _, _ = _req(site, "/v1/models", forged)
    assert status == 200
    sent = site.lm.seen[-1]["headers"]
    assert not {h for h in sent if h.startswith("x-authentik-")}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic YTpi"}, {"Authorization": "Bearer"},
                                     {"Authorization": "Bearer   "}, {"X-API-Key": "sk-x"}])
def test_without_a_bearer_key_the_route_needs_a_session(site, headers):
    status, _, _ = _req(site, "/v1/chat/completions", headers, "POST")
    assert status == 401 and site.lm.seen == []


def test_a_session_reaches_the_proxy_with_the_identity_from_authentik(site):
    status, body, _ = _req(site, "/v1/models", {**SESSION, "X-Authentik-Username": "mallory"})
    assert status == 200 and body["upstream"] == "loadout-manager"
    assert site.lm.seen[-1]["headers"]["x-authentik-username"] == "alice"


@pytest.mark.parametrize("path", [
    "/v1/../loadout/api/status", "/v1/..", "/v1/x/../../grafana/", "/v1//x", "//v1/x",
    "/v1/%2e%2e/loadout/", "/v1/..%2floadout", "/v1%2f..%2floadout", "/v1/a\\..\\x",
    "/v1/..;/x", "/V1/models", "/v1x/models", "/v10",
])
def test_traversal_and_encoded_variants_do_not_get_the_key_exemption(site, path):
    status, body, _ = _req(site, path, BEARER)
    assert status in (301, 302, 308, 401, 404), (path, status, body)   # path cleaning may redirect
    assert site.lm.seen == [], f"{path} reached the proxy without a session"


def test_the_bare_prefix_redirects(site):
    status, _, headers = _req(site, "/v1", BEARER)
    assert status in (301, 308) and headers["Location"] == "/v1/"


def test_the_key_exemption_does_not_open_other_apps(site):
    for path in ("/loadout/", "/grafana/", "/n8n/", "/prometheus/"):
        status, _, _ = _req(site, path, BEARER)
        assert status == 401, path


def test_both_routes_mark_the_request_as_coming_through_caddy(site):
    """The proxy treats X-Kovati-Via as a LAN request (key or trusted identity required),
    even if LOADOUT_TRUSTED_PROXIES misses Caddy's address (#470 review)."""
    status, _, _ = _req(site, "/v1/models", BEARER)
    assert status == 200 and site.lm.seen[-1]["headers"]["x-kovati-via"] == "caddy"
    assert "x-forwarded-for" in site.lm.seen[-1]["headers"]
    status, _, _ = _req(site, "/v1/models", {**SESSION, "X-Kovati-Via": "spoofed"})
    assert status == 200 and site.lm.seen[-1]["headers"]["x-kovati-via"] == "caddy"
