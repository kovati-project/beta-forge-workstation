"""
Dify /v1 forward-auth bypass, against a REAL Caddy (tests/caddy_harness.py runs the
real dify.ai.local site block with stand-in upstreams and sends raw request lines).

The bypass lets a request with an `Authorization: Bearer ...` header on /v1 reach
dify-api without an Authentik session (Dify checks the key itself). Anything that
could make dify-api see a different path than the one matched here (`/v1/../console`,
encoded dots or slashes, backslashes, `//`) must NOT get the bypass; it falls through
to forward auth and, with no session, gets 401. Skipped when no caddy binary is
available (set CADDY_BIN, or have `caddy` on PATH); the `caddy` CI workflow supplies one.
"""

import pytest

from caddy_harness import CaddySite, Upstream, caddy_binary

pytestmark = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

HOST = "dify.ai.local"
BEARER = {"Authorization": "Bearer app-0123456789"}
SESSION = {"Cookie": "session=ok"}


@pytest.fixture(scope="module")
def site():
    api, web, plugin = Upstream("dify-api"), Upstream("dify-web"), Upstream("dify-plugin-daemon")
    with CaddySite([HOST], {"dify-api": api, "dify-web": web, "dify-plugin-daemon": plugin}) as c:
        c.api, c.web, c.plugin = api, web, plugin
        yield c


def _get(site, path, headers=None):
    site.api.seen.clear()
    site.web.seen.clear()
    site.plugin.seen.clear()
    return site.request(HOST, path, headers)


@pytest.mark.parametrize("path", [
    "/v1", "/v1/", "/v1/chat-messages", "/v1/chat-messages/", "/v1/workflows/run",
    "/v1/datasets/0a1b2c3d-4e5f-6789-abcd-ef0123456789/documents", "/v1/files/report.v2.pdf",
    "/v1/chat-messages?user=a&next=../..",
])
def test_keyed_service_api_requests_reach_dify_api_without_a_session(site, path):
    status, body, _ = _get(site, path, BEARER)
    assert status == 200 and body["upstream"] == "dify-api", (path, status, body)
    assert body["path"] == path


@pytest.mark.parametrize("path", [
    "/v1/../console/api/setup", "/v1/..", "/v1/x/../../console/api/setup", "/v1/./../console",
    "/v1//../console/api/setup", "/v1//x", "//v1/x",
    "/v1/%2e%2e/console/api/setup", "/v1/%2E%2E/console/api/setup", "/v1/.%2e/console",
    "/v1/%2e./console", "/v1/..%2fconsole/api/setup", "/v1%2f..%2fconsole", "/v1/%2fconsole",
    "/v1/x%2f..%2f..%2fconsole", "/v1/a/..%5cconsole", "/v1/a\\..\\console", "/v1/%5c..%5cconsole",
    "/v1/%252e%252e/console", "/v1/a;/../console", "/v1/..;/console", "/v1/x%00/../console",
    "/V1/chat-messages", "/v1x/y", "/v10",
])
def test_traversal_and_encoded_variants_do_not_get_the_bypass(site, path):
    status, body, _ = _get(site, path, BEARER)
    assert status == 401, (path, status, body)
    assert site.api.seen == [] and site.web.seen == [] and site.plugin.seen == [], f"{path} reached an upstream without a session"


@pytest.mark.parametrize("path", [
    "/console/api/setup", "/console/api/workspaces", "/api/passport", "/files/x", "/", "/signin",
    "/v1/../console", "/console/api/../../v1/x",
])
def test_everything_outside_v1_needs_a_session_even_with_a_bearer_header(site, path):
    status, _, _ = _get(site, path, BEARER)
    assert status == 401
    assert site.api.seen == [] and site.web.seen == []


@pytest.mark.parametrize("path", ["/v1/chat-messages", "/v1/x", "/v1"])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic YTpi"}, {"Authorization": "Bearer"},
                                     {"Authorization": "Bearer   "}])
def test_v1_without_a_bearer_credential_needs_a_session(site, path, headers):
    status, _, _ = _get(site, path, headers)
    assert status == 401 and site.api.seen == []


def test_a_signed_in_user_reaches_everything_with_or_without_a_bearer_header(site):
    for path, upstream in [("/console/api/setup", "dify-api"), ("/v1/../console/api/x", "dify-api"),
                           ("/v1/chat-messages", "dify-api"), ("/", "dify-web"), ("/signin", "dify-web")]:
        for extra in ({}, BEARER):
            status, body, _ = _get(site, path, {**SESSION, **extra})
            assert status == 200 and body["upstream"] == upstream, (path, extra, status, body)


def test_a_client_cannot_pass_itself_off_as_an_authentik_user_on_the_exempt_route(site):
    forged = {**BEARER, "X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins",
              "X-Authentik-Email": "root@example.com"}
    status, body, _ = _get(site, "/v1/chat-messages", forged)
    assert status == 200
    seen = site.api.seen[0]["headers"]
    assert not any(h.startswith("x-authentik-") for h in seen), seen
    assert seen["authorization"] == BEARER["Authorization"]       # Dify still gets the key


def test_forward_auth_identity_is_set_by_caddy_not_the_client_on_gated_routes(site):
    forged = {**SESSION, "X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins"}
    status, _, _ = _get(site, "/console/api/x", forged)
    assert status == 200
    seen = site.api.seen[0]["headers"]
    assert seen["x-authentik-username"] == "alice" and seen["x-authentik-groups"] == "staff"


# --- /e/ (plugin endpoints), /triggers (webhook triggers), /mcp (Dify MCP server) ---
# Called by external systems with no Authentik session and no Dify Bearer key, so they
# skip forward auth on a plain path alone. Targets as in Dify 1.20.0's nginx config.

@pytest.mark.parametrize("path,upstream", [
    ("/e/3f9a1c2d-hook", "dify-plugin-daemon"), ("/e/abc123/sub/path.v2", "dify-plugin-daemon"),
    ("/e/abc123/?x=1&y=../..", "dify-plugin-daemon"),
    ("/triggers/webhook/0a1b2c3d", "dify-api"), ("/triggers/webhook-debug/0a1b2c3d", "dify-api"),
    ("/triggers/plugin/0a1b2c3d", "dify-api"), ("/triggers", "dify-api"),
    ("/mcp/server/abc123/mcp", "dify-api"), ("/mcp", "dify-api"),
])
def test_external_callback_routes_reach_their_upstream_without_a_session_or_key(site, path, upstream):
    status, body, _ = _get(site, path)
    assert status == 200 and body["upstream"] == upstream, (path, status, body)
    assert body["path"] == path


def test_plugin_endpoint_gets_the_hook_url_header_and_no_client_identity(site):
    forged = {"X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins",
              "X-Authentik-Email": "root@example.com", "Dify-Hook-Url": "http://evil.example/"}
    status, _, _ = _get(site, "/e/abc123/cb?z=1", forged)
    assert status == 200
    seen = site.plugin.seen[0]["headers"]
    assert not any(h.startswith("x-authentik-") for h in seen), seen
    # the harness serves plain http on a high port ({host} has no port); production is https on 443
    assert seen["dify-hook-url"] == f"http://{HOST}/e/abc123/cb?z=1"


@pytest.mark.parametrize("path", ["/triggers/webhook/x", "/mcp/server/x/mcp"])
def test_hook_routes_strip_client_supplied_authentik_headers(site, path):
    status, _, _ = _get(site, path, {"X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins"})
    assert status == 200
    assert not any(h.startswith("x-authentik-") for h in site.api.seen[0]["headers"])


@pytest.mark.parametrize("path", [
    "/e/../console/api/setup", "/e/x/../../console/api/setup", "/e//x", "//e/x", "/e/%2e%2e/console",
    "/e/x%2f..%2fconsole", "/e/a\\..\\console", "/e/a;/../console", "/E/x", "/e", "/e/", "/ex/y", "/e%2fx",
    "/triggers/../console/api/setup", "/triggers/%2e%2e/console", "/triggers//x", "/triggers/x%2f..%2fconsole",
    "/triggersx/y", "/Triggers/x",
    "/mcp/../console/api/setup", "/mcp/%2e%2e/console", "/mcp//x", "/mcpx/y", "/MCP/x",
])
def test_traversal_and_encoded_variants_of_the_callback_routes_need_a_session(site, path):
    status, body, _ = _get(site, path)
    assert status == 401, (path, status, body)
    assert site.api.seen == [] and site.web.seen == [] and site.plugin.seen == []


def test_a_signed_in_user_still_reaches_the_callback_routes_and_odd_paths(site):
    for path, upstream in [("/e/abc/x", "dify-plugin-daemon"), ("/triggers/webhook/x", "dify-api"),
                           ("/mcp/server/x/mcp", "dify-api"), ("/e/../console/api/x", "dify-api")]:
        status, body, _ = _get(site, path, SESSION)
        assert status == 200 and body["upstream"] == upstream, (path, status, body)


# --- signed /files URLs (#404) ------------------------------------------------
# dify-api puts timestamp, nonce and an HMAC `sign` in the file URLs it hands to
# service-API clients. Only the routes whose Dify 1.20.0 handler checks that signature
# may skip forward auth: the request below carries a bogus one, so whatever reaches
# dify-api here is rejected there and nowhere else.

FILE_ID = "0a1b2c3d-4e5f-6789-abcd-ef0123456789"
SIGNED = "timestamp=1735120000&nonce=00ff&sign=Zm9v-_bar%3D"


def _request(site, path, method="GET", headers=None):
    site.api.seen.clear()
    site.web.seen.clear()
    site.plugin.seen.clear()
    return site.request(HOST, path, headers, method=method)


@pytest.mark.parametrize("path", [
    f"/files/{FILE_ID}/file-preview?{SIGNED}",
    f"/files/{FILE_ID}/file-preview?{SIGNED}&as_attachment=true",
    f"/files/{FILE_ID.upper()}/image-preview?{SIGNED}",
    f"/files/tools/{FILE_ID}.png?{SIGNED}",
    f"/files/tools/{FILE_ID}.tar.gz?as_attachment=true&{SIGNED}",
])
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_signed_file_urls_reach_dify_api_without_a_session(site, path, method):
    status, _, _ = _request(site, path, method)
    assert status == 200 and [r["path"] for r in site.api.seen] == [path], (method, path, status)


@pytest.mark.parametrize("path", [
    # no signature check in Dify 1.20.0: a made-up sign= must not open it
    f"/files/workspaces/{FILE_ID}/webapp-logo?{SIGNED}",
    # signed or token-checked, but not a download a service-API client needs
    f"/files/upload/for-plugin?{SIGNED}&tenant_id=t&user_id=u",
    f"/files/appdeploy/upload?{SIGNED}",
    f"/files/appdeploy/{FILE_ID}/content?{SIGNED}&token=x",
    f"/files/x?{SIGNED}", f"/files?{SIGNED}", f"/files/{FILE_ID}?{SIGNED}",
    f"/files/{FILE_ID}/file-preview/x?{SIGNED}", f"/files/{FILE_ID}/preview?{SIGNED}",
    f"/files/not-a-uuid/file-preview?{SIGNED}", f"/files/tools/{FILE_ID}?{SIGNED}",
    f"/files/tools/{FILE_ID}.png/x?{SIGNED}",
    # the path as sent has to be the plain one
    f"/files/{FILE_ID}/file-preview/../../workspaces/{FILE_ID}/webapp-logo?{SIGNED}",
    f"/files/tools/../workspaces/{FILE_ID}/webapp-logo?{SIGNED}",
    f"/files/{FILE_ID}%2ffile-preview?{SIGNED}", f"//files/{FILE_ID}/file-preview?{SIGNED}",
    f"/files//{FILE_ID}/file-preview?{SIGNED}", f"/Files/{FILE_ID}/file-preview?{SIGNED}",
    f"/console/api/files/{FILE_ID}/file-preview?{SIGNED}", f"/console/api/setup?{SIGNED}",
    # no signature parameter
    f"/files/{FILE_ID}/file-preview", f"/files/tools/{FILE_ID}.png?timestamp=1&nonce=2",
    f"/files/{FILE_ID}/image-preview?xsign=abc", f"/files/{FILE_ID}/image-preview?q=sign%3Dabc",
])
def test_a_made_up_signature_opens_nothing_else(site, path):
    status, body, _ = _request(site, path)
    assert status == 401, (path, status, body)
    assert site.api.seen == [] and site.web.seen == [] and site.plugin.seen == []


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_signed_file_urls_are_read_only_without_a_session(site, method):
    status, _, _ = _request(site, f"/files/{FILE_ID}/file-preview?{SIGNED}", method)
    assert status == 401 and site.api.seen == []


def test_signed_file_route_strips_client_supplied_authentik_headers(site):
    status, _, _ = _request(site, f"/files/{FILE_ID}/file-preview?{SIGNED}",
                            headers={"X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins",
                                     "X-Authentik-Email": "root@example.com"})
    assert status == 200
    assert not any(h.startswith("x-authentik-") for h in site.api.seen[0]["headers"])
