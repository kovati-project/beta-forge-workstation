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


def _get(site, path, headers=None, method="GET"):
    site.api.seen.clear()
    site.web.seen.clear()
    site.plugin.seen.clear()
    return site.request(HOST, path, headers, method=method)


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


# --- /files: URLs that Dify signed (timestamp, nonce, sign= in the query; #404) ---

SIGNED = "timestamp=1766620800&nonce=0a1b2c3d&sign=Zm9vYmFyLWJhei1xdXV4"
FILE_ID = "0a1b2c3d-4e5f-6789-abcd-ef0123456789"


@pytest.mark.parametrize("path", [
    f"/files/{FILE_ID}/file-preview?{SIGNED}",
    f"/files/{FILE_ID.upper()}/image-preview?{SIGNED}",
    f"/files/tools/{FILE_ID}.png?{SIGNED}", f"/files/tools/{FILE_ID}.tar.gz?{SIGNED}&as_attachment=true",
])
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_signed_file_urls_reach_dify_api_without_a_session(site, path, method):
    status, _, _ = _get(site, path, method=method)
    assert status == 200 and [r["path"] for r in site.api.seen] == [path], (method, path, status)


# The exempt routes are downloads. Every other method needs a session.
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_signed_file_urls_are_read_only_without_a_session(site, method):
    status, _, _ = _get(site, f"/files/{FILE_ID}/file-preview?{SIGNED}", method=method)
    assert status == 401 and site.api.seen == [], (method, status)


# dify-api checks this signature too, but the plugin daemon is the only caller and gets
# the URL on INTERNAL_FILES_URL (dify-api:5001, compose.agentic.yml), never through Caddy.
def test_plugin_upload_is_not_exempt(site):
    path = f"/files/upload/for-plugin?{SIGNED}&tenant_id=t&user_id=u"
    for method in ("POST", "GET"):
        status, _, _ = _get(site, path, method=method)
        assert status == 401 and site.api.seen == [], (method, status)


@pytest.mark.parametrize("path", [
    "/files/x", "/files/x/file-preview", "/files/x/file-preview?timestamp=1&nonce=n",
    "/files/x/file-preview?sign=", "/files/x/file-preview?sign=&timestamp=1",
    "/files/x/file-preview?nosign=abc", "/files/x/file-preview?xsign=abc", "/files/x?sign",
    "/files", "/files/", "/files?sign=abc", "/files/?sign=abc", "/filesx/y?sign=abc", "/Files/x?sign=abc",
    "/files/../console/api/setup?sign=abc", "/files/x/../../console/api/setup?sign=abc",
    "/files/%2e%2e/console?sign=abc", "/files//x?sign=abc", "//files/x?sign=abc",
    "/files/x%2f..%2fconsole?sign=abc", "/files/a\\..\\console?sign=abc", "/files/a;/../console?sign=abc",
])
def test_unsigned_or_odd_file_urls_need_a_session(site, path):
    status, body, _ = _get(site, path)
    assert status == 401, (path, status, body)
    assert site.api.seen == [] and site.web.seen == [] and site.plugin.seen == []


# Only a route whose Dify 1.20.0 handler checks the signature may skip forward auth:
# whatever a made-up sign= reaches here has to be rejected by dify-api itself.
@pytest.mark.parametrize("path", [
    f"/files/workspaces/{FILE_ID}/webapp-logo?{SIGNED}",  # checks nothing
    f"/files/appdeploy/upload?{SIGNED}", f"/files/appdeploy/{FILE_ID}/content?{SIGNED}",
    f"/files/docs?{SIGNED}", f"/files/swagger.json?{SIGNED}",
    f"/files/x?{SIGNED}", f"/files/{FILE_ID}?{SIGNED}", f"/files/{FILE_ID}/preview?{SIGNED}",
    f"/files/{FILE_ID}/file-preview/x?{SIGNED}", f"/files/not-a-uuid/file-preview?{SIGNED}",
    f"/files/tools/{FILE_ID}?{SIGNED}", f"/files/tools/{FILE_ID}.png/x?{SIGNED}",
    f"/files/tools/../workspaces/{FILE_ID}/webapp-logo?{SIGNED}",
])
def test_a_made_up_signature_opens_no_other_files_route(site, path):
    status, body, _ = _get(site, path)
    assert status == 401, (path, status, body)
    assert site.api.seen == []


def test_signed_file_route_strips_client_supplied_authentik_headers(site):
    status, _, _ = _get(site, f"/files/{FILE_ID}/file-preview?{SIGNED}",
                        {"X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins"})
    assert status == 200
    assert not any(h.startswith("x-authentik-") for h in site.api.seen[0]["headers"])


def test_a_signed_in_user_still_reaches_unsigned_files(site):
    status, body, _ = _get(site, "/files/x/file-preview", SESSION)
    assert status == 200 and body["upstream"] == "dify-api", (status, body)


def test_a_signed_in_user_still_reaches_the_callback_routes_and_odd_paths(site):
    for path, upstream in [("/e/abc/x", "dify-plugin-daemon"), ("/triggers/webhook/x", "dify-api"),
                           ("/mcp/server/x/mcp", "dify-api"), ("/e/../console/api/x", "dify-api")]:
        status, body, _ = _get(site, path, SESSION)
        assert status == 200 and body["upstream"] == upstream, (path, status, body)
