"""
FR-13 (#50): static checks on configs/caddy/Caddyfile.security and the apps' own
base-path settings. CI's `caddy validate` proves the file parses; this proves the
route table and each app's configuration still agree with each other:

* every `handle /x/*` has a `redir /x /x/` (a bare /x used to 404),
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
HOST_SITES = ("webui.ai.local", "dify.ai.local", "openhands.ai.local", "langfuse.ai.local")


def test_route_table_was_parsed():
    assert {"/loadout", "/grafana", "/prometheus", "/n8n", "/jupyter", "/minio", "/label-studio"} <= set(PATH_ROUTES)
    # these cannot run under a prefix; a proxied /x/* route for them would shadow the redirect
    assert not {"/webui", "/dify", "/openhands", "/langfuse"} & set(PATH_ROUTES)


@pytest.mark.parametrize("prefix", PATH_ROUTES)
def test_bare_prefix_redirects_to_the_slash_form(prefix):
    assert re.search(rf"^\tredir {prefix} {prefix}/ permanent$", CADDYFILE, re.M), prefix


@pytest.mark.parametrize("prefix,target", SUBDOMAIN_REDIRECTS.items())
def test_apps_with_their_own_hostname_keep_old_links_working(prefix, target):
    assert re.search(rf"^\tredir {prefix} {re.escape(target)}/$", CADDYFILE, re.M), prefix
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
    # webhooks are called by outside systems, which cannot pass Authentik: they stay on the
    # direct port instead of moving behind forward auth
    assert not env["WEBHOOK_URL"].startswith("https://ai.local")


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
    for h in ("X-Authentik-Username", "X-Authentik-Groups", "X-Authentik-Email"):
        assert f"request_header -{h}" in BYPASS
    # every other handler in the site (the console/api split and the web app) is gated, and no
    # site-level forward auth sits above the handles (it would run before them and gate the
    # exempt route too)
    assert "import authentik_forward_auth" in _block(DIFY, "\thandle @dify_api")
    assert "import authentik_forward_auth" in _block(DIFY, "\thandle")
    assert not re.search(r"^\timport authentik_forward_auth", DIFY, re.M)
    assert DIFY.index("handle @dify_service_api") < DIFY.index("handle @dify_api")
    assert DIFY.count("reverse_proxy dify-api:5001") == 2 and "dify-web:3000" in DIFY
