"""
Langfuse /api/public forward-auth bypass, against a REAL Caddy (tests/caddy_harness.py
runs the real langfuse.ai.local site block with stand-in upstreams and raw request lines).

SDK traffic (`Authorization: Basic base64(pk:sk)` on /api/public/*) skips Authentik;
Langfuse checks the keys itself. Everything else, and anything that could make Langfuse
see a different path than the one matched here, stays behind forward auth. Skipped when no
caddy binary is available (CADDY_BIN, or `caddy` on PATH); the `caddy` CI workflow has one.
"""

import base64

import pytest

from caddy_harness import CaddySite, Upstream, caddy_binary

pytestmark = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

HOST = "langfuse.ai.local"
BASIC = {"Authorization": "Basic " + base64.b64encode(b"pk-lf-1234:sk-lf-5678").decode()}
SESSION = {"Cookie": "session=ok"}


@pytest.fixture(scope="module")
def site():
    lf = Upstream("langfuse")
    with CaddySite([HOST], {"langfuse": lf}) as c:
        c.lf = lf
        yield c


def _get(site, path, headers=None, method="GET"):
    site.lf.seen.clear()
    return site.request(HOST, path, headers, method)


@pytest.mark.parametrize("path", [
    "/api/public/ingestion", "/api/public/traces?limit=5&name=a%2Eb", "/api/public/v2/prompts/my-prompt",
    "/api/public/v2/prompts/team%2Fgreeting",            # SDKs encode "/" in prompt names like this
    "/api/public/v2/prompts/hello%20world", "/api/public/health", "/api/public", "/api/public/",
    "/api/public/scores/0a1b2c3d-4e5f-6789-abcd-ef0123456789",
])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_keyed_public_api_requests_reach_langfuse_without_a_session(site, path, method):
    status, body, _ = _get(site, path, BASIC, method)
    assert status == 200 and body["upstream"] == "langfuse" and body["path"] == path, (path, status)


@pytest.mark.parametrize("path", [
    "/api/public/../trpc/x", "/api/public/../auth/session", "/api/public/x/../../trpc/x",
    "/api/public/%2e%2e/trpc/x", "/api/public/%2E%2E/trpc/x", "/api/public/.%2e/x", "/api/public/a/%2e./b",
    "/api/public/..%2ftrpc/x", "/api/public/a%2f..%2f..%2fauth/session", "/api/public/a%2f%2e%2e%2fb",
    "/api/public/x%5c..%5cauth", "/api/public/x\\..\\auth", "/api/public/x;/../y", "/api/public/..;/trpc/x",
    "//api/public/x", "/api/public//x", "/api/public/%252e%252e/x", "/api/public/x%00", "/api/public/x%2f..",
    "/API/public/ingestion", "/api/publicx", "/api/public-x/y", "/x/api/public/ingestion",
])
def test_traversal_and_encoded_variants_do_not_get_the_bypass(site, path):
    status, body, _ = _get(site, path, BASIC)
    assert status == 401, (path, status, body)
    assert site.lf.seen == [], f"{path} reached Langfuse without a session"


@pytest.mark.parametrize("path", [
    "/", "/project/abc/traces", "/api/auth/session", "/api/auth/callback/credentials",
    "/api/trpc/traces.all", "/api/admin/api-keys", "/_next/static/x.js",
])
def test_the_ui_and_its_own_apis_stay_gated_even_with_a_basic_header(site, path):
    status, _, _ = _get(site, path, BASIC)
    assert status == 401 and site.lf.seen == []


@pytest.mark.parametrize("headers", [
    {}, {"Authorization": "Bearer pk-lf-1234"}, {"Authorization": "Basic"}, {"Authorization": "Basic "},
    {"Authorization": "basic YTpi"}, {"Authorization": "Basic  YTpi"}, {"Authorization": "Basic not base64!"},
    {"Authorization": "Basicx YTpi"},
])
def test_public_api_without_a_valid_looking_basic_header_needs_a_session(site, headers):
    status, _, _ = _get(site, "/api/public/ingestion", headers)
    assert status == 401 and site.lf.seen == []


def test_a_signed_in_user_reaches_everything(site):
    for path in ("/", "/api/trpc/x", "/api/auth/session", "/api/public/ingestion", "/api/public/../trpc/x"):
        for extra in ({}, BASIC):
            status, body, _ = _get(site, path, {**SESSION, **extra})
            assert status == 200 and body["upstream"] == "langfuse", (path, extra, status)


def test_a_client_cannot_pass_itself_off_as_an_authentik_user_on_the_exempt_route(site):
    forged = {**BASIC, "X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins",
              "X-Authentik-Email": "root@example.com"}
    status, _, _ = _get(site, "/api/public/ingestion", forged)
    assert status == 200
    seen = site.lf.seen[0]["headers"]
    assert not any(h.startswith("x-authentik-") for h in seen), seen
    assert seen["authorization"] == BASIC["Authorization"]
