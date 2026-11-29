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
SUBDOMAIN_REDIRECTS = {"/webui": "https://webui.ai.local", "/dify": "https://dify.ai.local"}


def test_route_table_was_parsed():
    assert {"/loadout", "/grafana", "/prometheus", "/n8n", "/jupyter", "/minio"} <= set(PATH_ROUTES)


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
    for host in ("webui.ai.local", "dify.ai.local"):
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
    for host in ("webui.ai.local", "dify.ai.local"):
        assert "tls internal" in _block(CADDYFILE, host)
