"""
FR-13 (#50): static checks on configs/caddy/Caddyfile.security and the apps' own
base-path settings. CI's `caddy validate` proves the file parses; this proves the
route table and each app's configuration still agree with each other:

* every `handle /x/*` has a `redir /x /x/{?query}` (a bare /x used to 404),
* no `header_up -Upgrade` (it strips the WebSocket handshake),
* an app served under a prefix is configured for that prefix, and Caddy strips (or
  keeps) the prefix the way that app expects. Getting this wrong is silent until a
  browser loads the page: the HTML arrives and its assets 404.

The behaviour itself was checked in a browser against the real apps (see the PR).
"""

import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CADDYFILE = (REPO / "configs" / "caddy" / "Caddyfile.security").read_text(encoding="utf-8")
DOCKER = REPO / "docker"


def _compose_env(path, service):
    doc = yaml.safe_load((DOCKER / path).read_text(encoding="utf-8"))
    svc = doc["services"][service]
    env = svc.get("environment") or []
    if isinstance(env, dict):
        return {k: str(v) for k, v in env.items()}
    return dict(e.split("=", 1) for e in env)


def _block(text, header):
    """Text of the `{ ... }` block that starts at the line `header {`."""
    start = text.index(header + " {")
    depth, i = 0, text.index("{", start)
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        if depth == 0:
            return text[i + 1:j]
    raise AssertionError(f"unbalanced block after {header!r}")


# Every `handle /x/* { ... }` that proxies an app behind forward auth (not /if/*,
# the unauthenticated Authentik setup route).
PATH_ROUTES = [p for p in re.findall(r"^\thandle (/[a-z0-9-]+)/\* \{", CADDYFILE, re.M)
               if "import authentik_forward_auth" in _block(CADDYFILE, f"\thandle {p}/*")]
SUBDOMAIN_REDIRECTS = {
    "/webui": "https://webui.ai.local",
    "/dify": "https://dify.ai.local",
    "/openhands": "https://openhands.ai.local",
    "/langfuse": "https://langfuse.ai.local",
}
HOST_SITES = ("webui.ai.local", "dify.ai.local", "openhands.ai.local", "langfuse.ai.local",
              "comfyui.ai.local", "invokeai.ai.local", "kohya.ai.local", "unsloth.ai.local",
              "overseer.ai.local")


def test_route_table_was_parsed():
    assert {"/loadout", "/grafana", "/prometheus", "/n8n", "/jupyter", "/minio", "/label-studio"} <= set(PATH_ROUTES)
    # these cannot run under a prefix; a proxied /x/* route for them would shadow the redirect
    assert not {"/webui", "/dify", "/openhands", "/langfuse"} & set(PATH_ROUTES)


@pytest.mark.parametrize("prefix", PATH_ROUTES)
def test_bare_prefix_redirects_to_the_slash_form(prefix):
    assert re.search(rf"^\tredir {prefix} {prefix}/\{{\?query\}} permanent$", CADDYFILE, re.M), prefix


@pytest.mark.parametrize("prefix,target", SUBDOMAIN_REDIRECTS.items())
def test_apps_with_their_own_hostname_keep_old_links_working(prefix, target):
    assert re.search(rf"^\tredir {prefix} {re.escape(target)}/\{{\?query\}}$", CADDYFILE, re.M), prefix
    assert re.search(rf"^\thandle_path {prefix}/\* \{{\n\t\tredir {re.escape(target)}\{{uri\}}\n", CADDYFILE, re.M)
    assert f"\thandle {prefix}/*" not in CADDYFILE, "a proxied path route would shadow the redirect"


def test_root_goes_to_open_webui_host_not_the_dead_path():
    assert "redir https://webui.ai.local/\n" in _block(CADDYFILE, "\thandle /")
    assert "redir https://ai.local/webui" not in CADDYFILE


def test_websocket_upgrades_are_not_stripped():
    # `header_up -Upgrade` is what broke n8n push, Jupyter kernels and /ws.
    assert not re.search(r"^[^#\n]*header_up\s+-(Upgrade|Connection)", CADDYFILE, re.M)


def test_every_proxied_route_still_requires_forward_auth():
    sites = ["\thandle /" + p.strip("/") + "/*" for p in PATH_ROUTES]
    for header in sites:
        assert "import authentik_forward_auth" in _block(CADDYFILE, header), header
    for host in HOST_SITES:
        assert "import authentik_forward_auth" in _block(CADDYFILE, host), host


# ── each app agrees with how Caddy forwards to it ────────────────────────────

def _route(prefix):
    return _block(CADDYFILE, f"\thandle {prefix}/*")


def test_grafana_serves_from_the_sub_path_and_caddy_keeps_the_prefix():
    env = _compose_env("compose.monitoring.yml", "grafana")
    assert env["GF_SERVER_ROOT_URL"] == "https://ai.local/grafana/"
    assert env["GF_SERVER_SERVE_FROM_SUB_PATH"] == "true"
    assert "strip_prefix" not in _route("/grafana")


def test_prometheus_external_url_with_root_route_prefix_and_caddy_strips():
    doc = yaml.safe_load((DOCKER / "compose.monitoring.yml").read_text(encoding="utf-8"))
    cmd = doc["services"]["prometheus"]["command"]
    assert "--web.external-url=https://ai.local/prometheus/" in cmd
    assert "--web.route-prefix=/" in cmd          # keeps /-/healthy, /metrics and the API at /
    assert "uri strip_prefix /prometheus" in _route("/prometheus")


def test_n8n_path_and_caddy_strips():
    env = _compose_env("compose.agentic.yml", "n8n")
    assert env["N8N_PATH"] == "/n8n/"
    assert env["N8N_EDITOR_BASE_URL"] == "https://ai.local/n8n/"
    assert "uri strip_prefix /n8n" in _route("/n8n")
    # #474: the port is loopback only, so the advertised webhook URL is the Caddy one. It is
    # behind forward auth like the rest of /n8n/: nothing opens a webhook path without it
    assert env["WEBHOOK_URL"] == "https://ai.local/n8n/"
    assert "import authentik_forward_auth" in _route("/n8n")
    assert not re.search(r"(?m)^\s*(handle|handle_path|@\w+ path)\s+/(n8n/)?(webhook|form)", CADDYFILE)


def test_jupyter_base_url_and_caddy_keeps_the_prefix():
    env = _compose_env("compose.training.yml", "jupyterlab")
    assert env["NOTEBOOK_ARGS"] == "--ServerApp.base_url=/jupyter"
    assert "strip_prefix" not in _route("/jupyter")


def test_minio_console_redirect_url_and_caddy_strips():
    env = _compose_env("compose.storage.yml", "minio")
    assert env["MINIO_BROWSER_REDIRECT_URL"] == "https://ai.local/minio/"
    assert "uri strip_prefix /minio" in _route("/minio")


def test_loadout_ui_is_built_relative_and_caddy_strips():
    assert "uri strip_prefix /loadout" in _route("/loadout")
    vite = (REPO / "ui" / "vite.config.js").read_text(encoding="utf-8")
    assert re.search(r"^\s*base:\s*'\./',", vite, re.M)


def test_dify_web_gets_public_urls_and_caddy_splits_api_from_web():
    env = _compose_env("compose.agentic.yml", "dify-web")
    assert env["CONSOLE_API_URL"] == env["APP_API_URL"] == "https://dify.ai.local"
    # the old names are overwritten by the image's entrypoint, so they must not come back
    assert "NEXT_PUBLIC_API_PREFIX" not in env and "NEXT_PUBLIC_APP_API_PREFIX" not in env
    site = _block(CADDYFILE, "dify.ai.local")
    api = re.search(r"@dify_api path ([^\n]+)", site).group(1).split()
    for p in ("/console/api/*", "/api/*", "/v1/*", "/files/*"):
        assert p in api
    assert "reverse_proxy dify-api:5001" in site and "reverse_proxy dify-web:3000" in site


def test_open_webui_has_its_own_host():
    site = _block(CADDYFILE, "webui.ai.local")
    assert "reverse_proxy open-webui:8080" in site


def test_new_hostnames_have_internal_certificates():
    for host in HOST_SITES:
        assert "tls internal" in _block(CADDYFILE, host)


def test_openhands_has_its_own_host():
    site = _block(CADDYFILE, "openhands.ai.local")
    assert "reverse_proxy openhands:3000" in site


@pytest.mark.parametrize("host,upstream", [
    ("comfyui.ai.local", "comfyui:8188"), ("invokeai.ai.local", "invokeai:9090"),
    ("kohya.ai.local", "kohya:7860"), ("unsloth.ai.local", "unsloth:8000"),
])
def test_gpu_uis_with_loopback_ports_have_a_forward_auth_host(host, upstream):
    """#213: their host ports are loopback only, so this site is the way in from the LAN."""
    site = _block(CADDYFILE, host)
    assert f"reverse_proxy {upstream}" in site
    assert "import authentik_forward_auth" in site


def test_langfuse_has_its_own_host_and_nextauth_url_matches():
    site = _block(CADDYFILE, "langfuse.ai.local")
    assert "reverse_proxy langfuse:3000" in site
    # NextAuth builds its callback URLs from NEXTAUTH_URL: it must be the host Caddy serves
    doc = yaml.safe_load((DOCKER / "compose.storage.yml").read_text(encoding="utf-8"))
    env = [e for e in doc["services"]["langfuse"]["environment"] if e.startswith("NEXTAUTH_URL=")]
    assert env == ["NEXTAUTH_URL=${LANGFUSE_URL:-https://langfuse.ai.local}"]


def test_label_studio_host_csrf_origin_and_caddy_strips():
    env = _compose_env("compose.training.yml", "label-studio")
    assert env["LABEL_STUDIO_HOST"] == "https://ai.local/label-studio"
    # without it Django rejects the login POST from https://ai.local (it sees http behind the proxy)
    assert env["LABEL_STUDIO_CSRF_TRUSTED_ORIGINS"] == "https://ai.local"
    route = _route("/label-studio")
    assert "uri strip_prefix /label-studio" in route      # keeping the prefix 404s
    assert "reverse_proxy label-studio:8080" in route


def test_label_studio_paths_that_ignore_the_prefix_are_sent_back_under_it():
    m = re.search(r"^\t@label_studio_root path ([^\n]+)$", CADDYFILE, re.M)
    assert m, "the redirect matcher for Label Studio's unprefixed paths is gone"
    assert set(m.group(1).split()) == {"/user/login", "/user/login/", "/static/fonts/*"}
    assert re.search(r"^\tredir @label_studio_root /label-studio\{uri\}$", CADDYFILE, re.M)


# ── Dify /v1: API-key traffic skips forward auth, nothing else does ───────────

DIFY = _block(CADDYFILE, "dify.ai.local")
BYPASS = _block(DIFY, "\thandle @dify_service_api")


def _bypass_matcher():
    body = _block(DIFY, "\t@dify_service_api")
    path = re.search(r"^\t\tpath_regexp (\S+)$", body, re.M).group(1)
    hdr = re.search(r"^\t\theader_regexp Authorization (\S+)$", body, re.M)
    assert hdr, "the bypass must look at the Authorization header"
    # the raw (pre-cleaning) request URI must also pass a strict allowlist: no dot segments,
    # percent-encoding, backslash, `//` or `;` can reach the exempt route
    expr = re.search(r"^\t\texpression `\{http\.request\.orig_uri\}\.matches\(r\"([^\"]+)\"\)`$", body, re.M)
    assert expr, "the bypass must also match the raw request URI (orig_uri), not only the cleaned path"
    assert set(re.findall(r"^\t\t(\w+)", body, re.M)) == {"path_regexp", "header_regexp", "expression"}  # all ANDed
    return re.compile(path), re.compile(hdr.group(1)), re.compile(expr.group(1))


def _exempt(path, authorization):
    path_re, auth_re, raw_re = _bypass_matcher()
    return (bool(path_re.search(path.split("?")[0])) and authorization is not None
            and bool(auth_re.search(authorization)) and bool(raw_re.search(path)))


@pytest.mark.parametrize("path", ["/v1", "/v1/", "/v1/chat-messages", "/v1/datasets/abc/documents"])
@pytest.mark.parametrize("auth", ["Bearer app-abc", "bearer app-abc", "BEARER  app-abc", "Bearer\tapp-abc"])
def test_dify_keyed_v1_requests_skip_forward_auth(path, auth):
    assert _exempt(path, auth)


@pytest.mark.parametrize("path", [
    "/v1/../console/api/setup", "/v1/%2e%2e/console", "/v1/%2E%2E/console", "/v1/..%2fconsole",
    "/v1%2f..%2fconsole", "/v1/./../console", "/v1//../console", "/v1/.%2e/console",
    "/v1/a/..%5cconsole", "/v1/a\\..\\console", "/v1/%252e%252e/x", "/v1/a;/../console",
    "//v1/x", "/v1//x", "/V1/x", "/v1/%2fconsole", "/v1/x/..", "/v1/..",
])
def test_dify_bypass_rejects_traversal_and_encoded_variants(path):
    # (the real-Caddy behaviour is checked in test_caddy_dify_routes.py)
    assert not _exempt(path, "Bearer app-abc"), path


@pytest.mark.parametrize("path", ["/v1/x/", "/v1/x?next=../..", "/v1/datasets/0a1b2c3d-4e5f-6789-abcd-ef0123456789/documents",
                                  "/v1/files/report.v2.pdf", "/v1/workflows/run?x=%2e%2e"])
def test_dify_bypass_still_covers_real_service_api_paths(path):
    assert _exempt(path, "Bearer app-abc")


@pytest.mark.parametrize("path,auth", [
    ("/v1/chat-messages", None),                     # a browser, or a client with no key
    ("/v1/chat-messages", "Basic YTpi"),
    ("/v1/chat-messages", "Bearer"),
    ("/v1/chat-messages", "Bearer   "),
    ("/v1/chat-messages", "Bearerx abc"),
    ("/console/api/setup", "Bearer eyJ.jwt"),        # the console also uses Bearer: stays protected
    ("/console/api/v1/x", "Bearer abc"),
    ("/api/passport", "Bearer abc"),
    ("/files/abc", "Bearer abc"),
    ("/", "Bearer abc"),
    ("/v10", "Bearer abc"),
    ("/v1x/y", "Bearer abc"),
    ("/x/v1/y", "Bearer abc"),
    ("/signin", "Bearer abc"),
])
def test_dify_everything_else_still_needs_forward_auth(path, auth):
    assert not _exempt(path, auth)


def test_dify_bypass_is_the_only_unauthenticated_route_and_comes_first():
    assert "authentik_forward_auth" not in BYPASS
    assert "reverse_proxy dify-api:5001" in BYPASS
    # a client must not be able to pass itself off as an Authentik user on this route
    for h in ("X-Authentik-Username", "X-Authentik-Groups", "X-Authentik-Email", "X-Authentik-Entitlements"):
        assert f"request_header -{h}" in BYPASS
    # every other handler in the site (the console/api split and the web app) is gated, and no
    # site-level forward auth sits above the handles (it would run before them and gate the
    # exempt route too)
    assert "import authentik_forward_auth" in _block(DIFY, "\thandle @dify_api")
    assert "import authentik_forward_auth" in _block(DIFY, "\thandle")
    assert not re.search(r"^\timport authentik_forward_auth", DIFY, re.M)
    assert DIFY.index("handle @dify_service_api") < DIFY.index("handle @dify_api")
    # service API bypass, /triggers+/mcp bypass, signed /files bypass (#404), gated api; /e/ goes
    # to the plugin daemon; web app last
    assert DIFY.count("reverse_proxy dify-api:5001") == 4 and "dify-web:3000" in DIFY
    assert DIFY.index("handle @dify_files") < DIFY.index("handle @dify_api")
    files = _block(DIFY, "\thandle @dify_files")
    assert "authentik_forward_auth" not in files and "reverse_proxy dify-api:5001" in files
    for h in ("X-Authentik-Username", "X-Authentik-Groups", "X-Authentik-Email", "X-Authentik-Entitlements"):
        assert f"request_header -{h}" in files
    assert "reverse_proxy dify-plugin-daemon:5002" in DIFY


# ── OpenHands overseer: bearer-token API, Bearer requests skip forward auth ────

OVERSEER = _block(CADDYFILE, "overseer.ai.local")


def test_overseer_bypass_is_bearer_only_and_everything_else_is_gated():
    """#291: the overseer's port is loopback only; Caddy is the way in. Its callers are
    scripts with no Authentik session, so a request with a Bearer header (the overseer
    checks the token itself) skips forward auth; nothing else does. Real-Caddy behaviour:
    test_caddy_overseer_routes.py."""
    matcher = _block(OVERSEER, "\t@overseer_api")
    assert set(re.findall(r"^\t\t(\w+)", matcher, re.M)) == {"header_regexp", "expression"}   # ANDed
    assert re.search(r"^\t\theader_regexp Authorization \(\?i\)\^Bearer", matcher, re.M)
    assert "{http.request.orig_uri}.matches(" in matcher
    bypass = _block(OVERSEER, "\thandle @overseer_api")
    assert "authentik_forward_auth" not in bypass
    assert "reverse_proxy openhands-overseer:8080" in bypass
    for h in ("X-Authentik-Username", "X-Authentik-Groups", "X-Authentik-Email", "X-Authentik-Entitlements"):
        assert f"request_header -{h}" in bypass
    assert "import authentik_forward_auth" in _block(OVERSEER, "\thandle")
    assert not re.search(r"^\timport authentik_forward_auth", OVERSEER, re.M)
    assert OVERSEER.index("handle @overseer_api") < OVERSEER.index("\thandle {")
    assert OVERSEER.count("reverse_proxy openhands-overseer:8080") == 2


def test_overseer_client_defaults_to_the_caddy_site():
    client = (REPO / "scripts" / "overseer.py").read_text(encoding="utf-8")
    assert '"https://overseer.ai.local"' in client
    assert "overseer.ai.local" in SITE_ADDRESSES


# ── n8n: the one root-absolute URL in its page, /rest/sentry.js ───────────────

def test_n8n_sentry_script_is_proxied_as_is_behind_forward_auth():
    # n8n writes <script src="/rest/sentry.js"> without N8N_PATH; n8n serves it at its own root.
    body = _block(CADDYFILE, "\thandle /rest/sentry.js")
    assert "import authentik_forward_auth" in body
    assert "reverse_proxy n8n:5678" in body
    assert "strip_prefix" not in body and "rewrite" not in body
    # exact file only: a wider /rest/* would put n8n's whole REST API on ai.local with no prefix
    assert not re.search(r"^\thandle /rest(/\*)?\s*\{", CADDYFILE, re.M)
    assert "\thandle /rest/sentry.js {" in CADDYFILE
    # no frontend DSN is configured, so the script it serves is inert (see the Caddyfile comment)
    assert "N8N_FRONTEND_SENTRY_DSN" not in _compose_env("compose.agentic.yml", "n8n")


# ── Langfuse /api/public: keyed (Basic) traffic skips forward auth, nothing else does ──

LANGFUSE = _block(CADDYFILE, "langfuse.ai.local")
LANGFUSE_BYPASS = _block(LANGFUSE, "\thandle @langfuse_public_api")


def _go_re(pattern):
    # Go's `$` only matches at the very end; Python's also matches before a trailing newline
    return re.compile(pattern.replace("$", r"\Z"))


def _langfuse_matcher():
    body = _block(LANGFUSE, "\t@langfuse_public_api")
    path = re.search(r"^\t\tpath_regexp (\S+)$", body, re.M).group(1)
    hdr = re.search(r'^\t\theader_regexp Authorization "([^"]+)"$', body, re.M)
    assert hdr, "the bypass must look at the Authorization header (quoted: it contains a space)"
    # all ANDed. The expression is the raw-URI (orig_uri) guard against path confusion; it is
    # exercised against a real Caddy in test_caddy_langfuse_routes.py, not re-implemented here.
    assert set(re.findall(r"^\t\t(\w+)", body, re.M)) == {"path_regexp", "header_regexp", "expression"}
    assert "{http.request.orig_uri}" in body
    return _go_re(path), _go_re(hdr.group(1))


def _langfuse_exempt(path, authorization):
    path_re, auth_re = _langfuse_matcher()
    return bool(path_re.search(path)) and authorization is not None and bool(auth_re.search(authorization))


def _basic(user="pk-lf-1234", password="sk-lf-5678"):
    import base64
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


@pytest.mark.parametrize("path", [
    "/api/public/ingestion", "/api/public/traces", "/api/public/v2/prompts/x", "/api/public/health",
    "/api/public", "/api/public/",
])
@pytest.mark.parametrize("auth", [
    _basic(), _basic("a", "b"), _basic("pk-lf-é", "sk"), "Basic YTpi", "Basic YTpiYw==", "Basic YTpiYwA=",
])
def test_langfuse_keyed_public_api_requests_skip_forward_auth(path, auth):
    assert _langfuse_exempt(path, auth)


@pytest.mark.parametrize("path,auth", [
    ("/api/public/ingestion", None),                       # no credentials: a browser, or a client with no keys
    ("/api/public/ingestion", ""),
    ("/api/public/ingestion", "Bearer pk-lf-1234"),        # public-key-only scope: not part of this exemption
    ("/api/public/ingestion", "Basic"),
    ("/api/public/ingestion", "Basic "),
    ("/api/public/ingestion", "Basic  YTpi"),              # Langfuse splits on one space
    ("/api/public/ingestion", "basic YTpi"),               # and compares the scheme case-sensitively
    ("/api/public/ingestion", "BASIC YTpi"),
    ("/api/public/ingestion", "Basic\tYTpi"),
    ("/api/public/ingestion", "Basicx YTpi"),
    ("/api/public/ingestion", "Basic YTpi extra"),
    ("/api/public/ingestion", "Basic YTpi\n"),
    ("/api/public/ingestion", "Basic not base64!"),
    ("/api/public/ingestion", "Basic =YTpi"),
    ("/api/public/ingestion", " Basic YTpi"),
    ("/api/public/ingestion", "Digest YTpi"),
    ("/", "Basic YTpi"),                                   # the web UI stays gated whatever it sends
    ("/project/abc/traces", "Basic YTpi"),
    ("/api/auth/session", "Basic YTpi"),                   # NextAuth: the UI's own login endpoints
    ("/api/auth/callback/credentials", "Basic YTpi"),
    ("/api/trpc/traces.all", "Basic YTpi"),                # the UI's data calls (session cookie, not keys)
    ("/api/admin/api-keys", "Basic YTpi"),
    ("/api/publicx", "Basic YTpi"),
    ("/api/public-x/y", "Basic YTpi"),
    ("/api/publics/ingestion", "Basic YTpi"),
    ("/x/api/public/ingestion", "Basic YTpi"),
    ("/api/v2/api/public/x", "Basic YTpi"),
    ("/API/PUBLIC/ingestion", "Basic YTpi"),               # Next.js routes are case-sensitive; stay gated
    ("/api/public\n/x", "Basic YTpi"),
])
def test_langfuse_everything_else_still_needs_forward_auth(path, auth):
    assert not _langfuse_exempt(path, auth)


def test_langfuse_bypass_is_the_only_unauthenticated_route_and_comes_first():
    assert "authentik_forward_auth" not in LANGFUSE_BYPASS
    assert "reverse_proxy langfuse:3000" in LANGFUSE_BYPASS
    # a client must not be able to pass itself off as an Authentik user on this route
    for h in ("X-Authentik-Username", "X-Authentik-Groups", "X-Authentik-Email", "X-Authentik-Entitlements"):
        assert f"request_header -{h}" in LANGFUSE_BYPASS
    # everything else in the site goes through forward auth, and no site-level forward auth sits
    # above the handles (it runs before them and would gate the exempt route too)
    assert "import authentik_forward_auth" in _block(LANGFUSE, "\thandle")
    assert not re.search(r"^\timport authentik_forward_auth", LANGFUSE, re.M)
    assert LANGFUSE.index("handle @langfuse_public_api") < LANGFUSE.index("\thandle {")
    assert LANGFUSE.count("reverse_proxy langfuse:3000") == 2
    assert len(re.findall(r"^\thandle\b", LANGFUSE, re.M)) == 2    # nothing else was added


def test_langfuse_basic_header_shape_is_the_one_langfuse_parses():
    # Langfuse (v2) accepts `Authorization: Basic <base64(pk:sk)>` for the full-scope keys
    # (authHeader.startsWith("Basic "), split(" ")[1], atob). A header an SDK builds from
    # Langfuse-shaped keys, short or long, must pass.
    for pk, sk in (("pk-lf-00000000-0000-0000-0000-000000000000", "sk-lf-ffffffff-ffff-ffff-ffff-ffffffffffff"),
                   ("p", "s" * 200)):
        assert _langfuse_exempt("/api/public/ingestion", _basic(pk, sk))


# ── Label Studio image and analytics ─────────────────────────────────────────

def test_label_studio_image_is_pinned_and_phone_home_is_off():
    doc = yaml.safe_load((DOCKER / "compose.training.yml").read_text(encoding="utf-8"))
    image = doc["services"]["label-studio"]["image"]
    assert re.fullmatch(r"heartexlabs/label-studio:\$\{LABEL_STUDIO_TAG:-\d+\.\d+\.\d+\}", image), image
    # the unprefixed login redirect and font paths are version-specific: do not float
    assert ":latest" not in image
    env = _compose_env("compose.training.yml", "label-studio")
    assert env["COLLECT_ANALYTICS"] == "false"
    # the vendor's error reporters (browser and server) have their own switches; empty = off
    assert env["SENTRY_DSN"] == "" and env["FRONTEND_SENTRY_DSN"] == ""


# ── dashboard links point at what Caddy serves ───────────────────────────────

REGISTRY = (REPO / "ui" / "src" / "utils" / "serviceRegistry.js").read_text(encoding="utf-8")
REGISTRY_URLS = dict(re.findall(r"^\s*'([a-z0-9-]+)':\s*'([^']+)'", REGISTRY.split("export const SERVICE_URLS")[1], re.M))
SITE_ADDRESSES = set(re.findall(r"^([a-z0-9.]+\.local)(?:, [a-z.]+)? \{", CADDYFILE, re.M)) | {"ai.local"}


def test_registry_was_parsed():
    assert REGISTRY_URLS["kohya"] == "https://kohya.ai.local/"
    assert {"grafana", "n8n", "dify-web", "open-webui", "authentik"} <= set(REGISTRY_URLS)
    assert {"ai.local", "webui.ai.local", "dify.ai.local", "auth.ai.local"} <= SITE_ADDRESSES


def test_dashboard_links_to_caddy_apps_use_a_host_and_path_caddy_serves():
    for name, url in REGISTRY_URLS.items():
        m = re.fullmatch(r"https://([a-z0-9.]+\.local)(/.*)", url)
        if not m:
            continue
        host, path = m.groups()
        assert host in SITE_ADDRESSES, f"{name}: {host} is not a Caddy site"
        if host == "ai.local":
            # a path link must hit a proxied /x/* route
            prefix = path.rstrip("/")
            assert prefix in PATH_ROUTES, f"{name}: {path} is not a proxied route"
            assert path == prefix + "/", name
        else:
            assert path == "/", name


@pytest.mark.parametrize("name", [
    "grafana", "prometheus", "n8n", "jupyterlab", "minio", "minio-console", "label-studio",
    "open-webui", "dify-web", "openhands", "langfuse", "authentik",
    "comfyui", "invokeai", "kohya", "unsloth",
])
def test_dashboard_links_for_apps_behind_caddy_are_not_direct_ports(name):
    assert REGISTRY_URLS[name].startswith("https://") and "{host}" not in REGISTRY_URLS[name], name
