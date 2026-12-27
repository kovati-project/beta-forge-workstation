"""
#291: overseer.ai.local against a REAL Caddy (tests/caddy_harness.py runs the real
overseer.ai.local site block with stand-in upstreams and sends raw request lines).

The overseer's host port is loopback only (owner decision 2026-12-25); Caddy is the way
in from the LAN. Its callers are scripts with no Authentik session, so a request with an
`Authorization: Bearer ...` header on a plain path skips forward auth and the overseer
checks the token itself. Everything else (no Bearer header, or a path with dot segments,
%-escapes, backslashes, `;` or `//`) goes through forward auth and, with no session, gets
401 without reaching the overseer. Skipped when no caddy binary is available (set
CADDY_BIN, or have `caddy` on PATH); the `caddy` CI workflow supplies one.
"""

import pytest

from caddy_harness import CaddySite, Upstream, caddy_binary

pytestmark = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

HOST = "overseer.ai.local"
BEARER = {"Authorization": "Bearer 0123456789abcdef0123456789abcdef"}
SESSION = {"Cookie": "session=ok"}


@pytest.fixture(scope="module")
def site():
    overseer = Upstream("openhands-overseer")
    with CaddySite([HOST], {"openhands-overseer": overseer}) as c:
        c.overseer = overseer
        yield c


def _send(site, path, headers=None, method="GET"):
    site.overseer.seen.clear()
    return site.request(HOST, path, headers, method)


@pytest.mark.parametrize("method,path", [
    ("GET", "/tasks"), ("GET", "/tasks?limit=20"), ("POST", "/tasks"), ("GET", "/tasks/0a1b2c3d4e5f"),
    ("GET", "/tasks/0a1b2c3d4e5f/digest?wait=300"), ("POST", "/tasks/0a1b2c3d4e5f/decision"),
    ("POST", "/tasks/0a1b2c3d4e5f/message"), ("POST", "/tasks/0a1b2c3d4e5f/stop"), ("GET", "/tasks/"),
])
def test_bearer_requests_reach_the_overseer_without_a_session(site, method, path):
    status, body, _ = _send(site, path, BEARER, method)
    assert status == 200 and body["upstream"] == "openhands-overseer", (path, status, body)
    assert body["path"] == path
    # the token reaches the overseer, which checks it
    assert site.overseer.seen[0]["headers"]["authorization"] == BEARER["Authorization"]


@pytest.mark.parametrize("path", ["/tasks", "/tasks/0a1b2c3d4e5f", "/health", "/docs", "/openapi.json", "/"])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic YTpi"}, {"Authorization": "Bearer"},
                                     {"Authorization": "Bearer   "}, {"Authorization": "Bearerx abc"}])
def test_without_a_bearer_credential_a_session_is_needed(site, path, headers):
    status, _, _ = _send(site, path, headers)
    assert status == 401, (path, headers, status)
    assert site.overseer.seen == []


@pytest.mark.parametrize("path", [
    "/tasks/../docs", "/tasks/..", "/tasks/./x", "/tasks//x", "//tasks", "/tasks/%2e%2e/docs",
    "/tasks/%2E%2E", "/tasks/..%2fdocs", "/tasks%2f..%2fdocs", "/tasks/a\\..\\docs", "/tasks/%5c..",
    "/tasks/a;/../docs", "/tasks/x%00", "/tasks/%252e%252e", "/",
    "/health", "/docs", "/openapi.json", "/tasksx",   # plain, but not the task API
])
def test_paths_that_are_not_plain_do_not_get_the_bypass(site, path):
    status, body, _ = _send(site, path, BEARER)
    assert status == 401, (path, status, body)
    assert site.overseer.seen == [], f"{path} reached the overseer without a session"


def test_a_signed_in_user_reaches_the_overseer_with_or_without_a_bearer_header(site):
    for path in ("/health", "/tasks", "/tasks/../health"):
        for extra in ({}, BEARER):
            status, body, _ = _send(site, path, {**SESSION, **extra})
            assert status == 200 and body["upstream"] == "openhands-overseer", (path, extra, status, body)


def test_a_client_cannot_pass_itself_off_as_an_authentik_user_on_the_bearer_route(site):
    forged = {**BEARER, "X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins",
              "X-Authentik-Email": "root@example.com"}
    status, _, _ = _send(site, "/tasks", forged)
    assert status == 200
    seen = site.overseer.seen[0]["headers"]
    assert not any(h.startswith("x-authentik-") for h in seen), seen


def test_forward_auth_identity_is_set_by_caddy_not_the_client_on_the_gated_route(site):
    forged = {**SESSION, "X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins"}
    status, _, _ = _send(site, "/health", forged)
    assert status == 200
    seen = site.overseer.seen[0]["headers"]
    assert seen["x-authentik-username"] == "alice" and seen["x-authentik-groups"] == "staff"
