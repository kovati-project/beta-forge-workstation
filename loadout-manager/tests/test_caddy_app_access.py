"""
Who may open which app (#1153): every app against every group, against a REAL Caddy
(tests/caddy_harness.py runs every site block with stand-in upstreams).

The stand-in for the Authentik outpost answers a signed-in request with the groups and
entitlements Authentik would send for one person; the entitlements come from the
defaults in configs/authentik/access.py. Caddy must let through exactly what USER_APPS,
DEVELOPER_APPS and ADMINISTRATOR_APPS below say. That Authentik sends these headers is
checked on a real instance by .github/workflows/authentik.yml.

The checks without Caddy (every app route has a rule) always run; the others are
skipped without a caddy binary (CADDY_BIN, or `caddy` on PATH).
"""

import base64
import importlib.util
import json
import re
import sys
from unittest import mock

import pytest

from caddy_harness import CADDYFILE, REPO, CaddySite, Upstream, apps, caddy_binary, containers

needs_caddy = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

TEXT = CADDYFILE.read_text(encoding="utf-8")


def _defaults():
    """DEFAULT_GROUPS of configs/authentik/access.py, which imports Django and Authentik."""
    names = ["django", "django.db", "authentik", "authentik.core", "authentik.core.models",
             "authentik.policies", "authentik.policies.expression", "authentik.policies.expression.models",
             "authentik.policies.models", "authentik.providers", "authentik.providers.oauth2",
             "authentik.providers.oauth2.models", "authentik.providers.proxy",
             "authentik.providers.proxy.models"]
    with mock.patch.dict(sys.modules, {name: mock.MagicMock() for name in names}):
        spec = importlib.util.spec_from_file_location("kovati_access_defaults", REPO / "configs/authentik/access.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module.DEFAULT_GROUPS


DEFAULT_GROUPS = _defaults()

# The table of #1153, written out: a changed default has to be changed here too.
USER_APPS = {"open-webui"}
DEVELOPER_APPS = USER_APPS | {"dashboard", "n8n", "dify", "openhands", "langfuse", "grafana", "comfyui",
                              "invokeai", "jupyterlab", "kohya", "unsloth", "label-studio"}
ADMINISTRATOR_APPS = DEVELOPER_APPS | {"minio", "prometheus"}
ALLOWED = {None: set(), "User": USER_APPS, "Developer": DEVELOPER_APPS,
           "Administrator": ADMINISTRATOR_APPS, "authentik Admins": ADMINISTRATOR_APPS}

# (app, site, path): every signed-in way into every app
ROUTES = [
    ("dashboard", "ai.local", "/loadout/"),
    ("dashboard", "ai.local", "/loadout/ws"),
    ("grafana", "ai.local", "/grafana/"),
    ("prometheus", "ai.local", "/prometheus/graph"),
    ("n8n", "ai.local", "/n8n/"),
    ("n8n", "ai.local", "/n8n/webhook/x"),
    ("n8n", "ai.local", "/rest/sentry.js"),
    ("label-studio", "ai.local", "/label-studio/"),
    ("jupyterlab", "ai.local", "/jupyter/lab"),
    ("minio", "ai.local", "/minio/"),
    ("open-webui", "ai.local", "/v1/models"),
    ("open-webui", "webui.ai.local", "/"),
    ("open-webui", "webui.ai.local", "/ws/socket.io/?transport=websocket"),
    ("dify", "dify.ai.local", "/"),
    ("dify", "dify.ai.local", "/chat/abc"),
    ("dify", "dify.ai.local", "/console/api/setup"),
    ("dify", "dify.ai.local", "/api/passport"),
    ("dify", "dify.ai.local", "/v1/chat-messages"),
    ("dify", "dify.ai.local", "/files/upload"),
    ("openhands", "openhands.ai.local", "/"),
    ("openhands", "openhands.ai.local", "/socket.io/?transport=websocket"),
    ("openhands", "overseer.ai.local", "/tasks"),
    ("openhands", "overseer.ai.local", "/health"),
    ("comfyui", "comfyui.ai.local", "/ws"),
    ("invokeai", "invokeai.ai.local", "/"),
    ("kohya", "kohya.ai.local", "/"),
    ("unsloth", "unsloth.ai.local", "/"),
    ("langfuse", "langfuse.ai.local", "/"),
    ("langfuse", "langfuse.ai.local", "/api/trpc/x"),
    ("langfuse", "langfuse.ai.local", "/api/public/traces"),
]
PATHS = sorted({(site, path) for _, site, path in ROUTES})
WEBSOCKET = {"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
             "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}

# top-level lines that open a site block; :80 only redirects, :2021 serves the metrics
SITES = [s for s in re.findall(r"^([^\s#({}][^\n]*?)[ \t]+\{[ \t]*(?:#[^\n]*)?$", TEXT, re.M)
         if s not in (":80", "http://:2021")]

# The only routes that reach an app without an app rule: each checks a key, or a secret in
# the URL, itself. (site, block)
NO_RULE = {
    ("ai.local, localhost", "handle @llm_api_key"),
    ("dify.ai.local", "handle @dify_service_api"),
    ("dify.ai.local", "handle @dify_plugin_endpoint"),
    ("dify.ai.local", "handle @dify_hooks"),
    ("dify.ai.local", "handle @dify_files"),
    ("overseer.ai.local", "handle @overseer_api"),
    ("langfuse.ai.local", "handle @langfuse_public_api"),
}


# ── every app has a rule ─────────────────────────────────────────────────────

def _lines_in_blocks(text):
    """(headers of the blocks around it, outermost first, line) for each directive line."""
    stack, heredoc = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if heredoc:
            if line.split(" ")[0] == heredoc:
                heredoc = None
            continue
        if not line or line.startswith("#"):
            continue
        if line == "}":
            stack.pop()
            continue
        yield tuple(stack), line
        opened = re.fullmatch(r"(.*?)\s*\{(\s+#.*)?", line)
        if opened:
            stack.append(opened.group(1))
        elif found := re.search(r"<<(\w+)$", line):
            heredoc = found.group(1)
    assert not stack, stack


LINES = list(_lines_in_blocks(TEXT))
IMPORTS = [(stack, line) for stack, line in LINES if line.startswith("import authentik_forward_auth")]


def test_the_routes_of_this_file_cover_every_app():
    assert {app for app, _, _ in ROUTES} == set(apps()) == set(DEFAULT_GROUPS) == ADMINISTRATOR_APPS


def test_the_defaults_are_the_table_of_the_story():
    for group, allowed in ALLOWED.items():
        if group != "authentik Admins":      # not in the defaults: it always passes
            assert {app for app, groups in DEFAULT_GROUPS.items() if group in groups} == allowed, group


def test_every_tile_has_a_rule():
    tiles = (REPO / "configs/authentik/blueprints/kovati-tiles.yaml").read_text(encoding="utf-8")
    assert set(re.findall(r"^      slug: ([\w-]+)$", tiles, re.M)) == set(DEFAULT_GROUPS)


def test_every_proxied_app_route_names_its_app():
    """A new app, or a new way into one, without a rule fails here."""
    ruled = {stack for stack, _ in IMPORTS}
    open_routes = [(stack, line) for stack, line in LINES
                   if line.startswith(("reverse_proxy ", "php_fastcgi ", "file_server"))
                   and not line.startswith("reverse_proxy authentik:9000")
                   and stack not in ruled and (stack[0], stack[-1]) not in NO_RULE]
    assert open_routes == []


@pytest.mark.parametrize("stack,line", IMPORTS, ids=[f"{s[0].split(',')[0]} {s[-1]}" for s, _ in IMPORTS])
def test_each_rule_names_a_known_app_and_its_default_group(stack, line):
    found = re.fullmatch(r'import authentik_forward_auth ([\w-]+) ("[^"]+"|\S+) (\w+)', line)
    assert found, line
    assert DEFAULT_GROUPS[found.group(1)][0] == found.group(3)


def test_no_rule_sits_above_a_handle():
    """Caddy runs a `handle` block before the refusal, whatever the order in the file."""
    handled = {stack[0] for stack, line in LINES if line.startswith(("handle", "route")) and len(stack) == 1}
    assert [stack for stack, _ in IMPORTS if len(stack) == 1 and stack[0] in handled] == []


def test_the_rule_reads_only_what_sign_in_has_just_set():
    snippet = TEXT[TEXT.index("(authentik_forward_auth) {"):TEXT.index("(security_headers_framable)")]
    copied = re.search(r"^\t\tcopy_headers (.+)$", snippet, re.M).group(1).split()
    assert set(re.findall(r"header_regexp (\S+)", snippet)) <= set(copied)


# ── against a real Caddy ─────────────────────────────────────────────────────

def person(groups=None, entitlements=None):
    """The cookie of someone Authentik sends these headers for (None: no header)."""
    sent = json.dumps({"groups": groups, "entitlements": entitlements})
    return {"Cookie": "as=" + base64.urlsafe_b64encode(sent.encode()).decode()}


def member(group):
    """Someone in one group (or none), with the entitlements its defaults give."""
    if group is None:
        return person()
    if group == "authentik Admins":      # no entitlements: also before the rules are set up
        return person("authentik Admins")
    return person(group, "|".join(sorted(a for a, groups in DEFAULT_GROUPS.items() if group in groups)))


def _outpost(handler):
    if not handler.path.startswith("/outpost.goauthentik.io/auth/caddy"):
        return False                     # the Upstream answers for it
    found = re.search(r"\bas=([\w=-]+)", handler.headers.get("Cookie") or "")
    handler.send_response(200 if found else 401)
    if found:
        sent = json.loads(base64.urlsafe_b64decode(found.group(1)))
        handler.send_header("X-authentik-username", "alice")
        for name in ("groups", "entitlements"):
            if sent[name] is not None:
                handler.send_header(f"X-authentik-{name}", sent[name])
    handler.send_header("Content-Length", "0")
    handler.end_headers()
    return True


def _start(caddy):
    caddy.authentik = Upstream("authentik", _outpost)
    return caddy


@pytest.fixture(scope="module")
def site():
    ups = {name: Upstream(name) for name in containers()}
    with _start(CaddySite(SITES, ups)) as caddy:
        yield caddy
    for up in ups.values():
        up.stop()


def _request(site, host, path, headers, method="GET"):
    """(status, body, response headers, what reached the apps)."""
    for up in site.upstreams.values():
        up.seen.clear()
    status, body, answered = site.request(host, path, headers, method=method)
    return status, body, answered, [r for up in site.upstreams.values() for r in up.seen]


@needs_caddy
@pytest.mark.parametrize("group", ALLOWED, ids=str)
@pytest.mark.parametrize("app,host,path", ROUTES, ids=[f"{h}{p}" for _, h, p in ROUTES])
def test_every_app_for_every_group(site, group, app, host, path):
    extra = WEBSOCKET if "socket" in path or path.endswith("/ws") else {}
    status, _, _, reached = _request(site, host, path, {**member(group), **extra})
    if app in ALLOWED[group]:
        assert status == 200 and len(reached) == 1, status
    else:
        assert status == 403 and reached == [], status


@needs_caddy
@pytest.mark.parametrize("app", DEFAULT_GROUPS)
def test_one_entitlement_opens_its_app_and_no_other(site, app):
    """App by app: the groups hold several apps each, so a route that names the wrong one
    of them passes the test above."""
    headers = person("Anything", app)
    wrong = []
    for owner, host, path in ROUTES:
        extra = WEBSOCKET if "socket" in path or path.endswith("/ws") else {}
        status, _, _, reached = _request(site, host, path, {**headers, **extra})
        if (status, len(reached)) != ((200, 1) if owner == app else (403, 0)):
            wrong.append((host + path, owner, status))
    assert wrong == []


@needs_caddy
@pytest.mark.parametrize("method", ["POST", "HEAD", "DELETE", "OPTIONS"])
def test_the_rule_is_for_every_method(site, method):
    status, _, _, reached = _request(site, "ai.local", "/n8n/rest/x", member("User"), method)
    assert status == 403 and reached == []


@needs_caddy
@pytest.mark.parametrize("host,path", PATHS, ids=[h + p for h, p in PATHS])
@pytest.mark.parametrize("sent", [(None, None), ("User", "open-webui-x"), ("Developer|Administrator", "")],
                         ids=["no-headers", "other-app", "groups-only"])
def test_a_client_cannot_send_its_own_groups(site, host, path, sent):
    """Whatever the client claims, in any spelling, only what sign-in sent counts."""
    everything = "|".join(DEFAULT_GROUPS)
    forged = {"X-Authentik-Groups": "authentik Admins", "x-authentik-groups": "authentik Admins",
              "X-AUTHENTIK-ENTITLEMENTS": everything, "x-authentik-entitlements": everything,
              "X_Authentik_Groups": "authentik Admins", "X_authentik_entitlements": everything,
              "Connection": "X-Authentik-Groups, X-Authentik-Entitlements"}
    status, _, _, reached = _request(site, host, path, {**person(*sent), **forged})
    assert status == 403 and reached == [], status


@needs_caddy
def test_an_app_gets_sign_ins_groups_not_the_clients(site):
    forged = {"X-Authentik-Groups": "authentik Admins", "X-Authentik-Entitlements": "minio"}
    status, _, _, reached = _request(site, "ai.local", "/grafana/", {**person("Developer", "grafana"), **forged})
    assert status == 200
    assert reached[0]["headers"]["x-authentik-groups"] == "Developer"
    assert reached[0]["headers"]["x-authentik-entitlements"] == "grafana"


@needs_caddy
@pytest.mark.parametrize("groups", [
    "authentik Admins-x", "x-authentik Admins", "authentik Admins2|User", "x authentik Admins",
    "authentik admins", "AUTHENTIK ADMINS", "authentik", "authentik  Admins", "authentikXAdmins",
    "authentik Admins,User", "Administrator", "Developer|User|Administrator",
])
def test_only_the_exact_admins_group_passes_without_an_entitlement(site, groups):
    status, _, _, reached = _request(site, "ai.local", "/minio/", person(groups))
    assert status == 403 and reached == [], groups


@needs_caddy
@pytest.mark.parametrize("groups", ["authentik Admins", "User|authentik Admins", "authentik Admins|x",
                                    "a|authentik Admins|b"])
def test_the_admins_group_passes_among_others(site, groups):
    assert _request(site, "ai.local", "/minio/", person(groups))[0] == 200


@needs_caddy
@pytest.mark.parametrize("entitlements", ["n8n-x", "xn8n", "n8n2|dify", "N8N", "n-8n", "n8n,dify", "dify", ""])
def test_a_lookalike_entitlement_does_not_open_an_app(site, entitlements):
    status, _, _, reached = _request(site, "ai.local", "/n8n/", person("Developer", entitlements))
    assert status == 403 and reached == [], entitlements


@needs_caddy
@pytest.mark.parametrize("entitlements", ["n8n", "dify|n8n", "n8n|dify", "n8n|n8n"])
def test_the_entitlement_opens_it_wherever_it_stands(site, entitlements):
    """Whatever the groups are: an admin's change in Authentik is followed."""
    assert _request(site, "ai.local", "/n8n/", person("Anything", entitlements))[0] == 200


@needs_caddy
def test_without_a_session_it_is_sign_in_that_answers(site):
    for host, path in PATHS:
        status, _, _, reached = _request(site, host, path, {})
        assert status == 401 and reached == [], (host, path, status)


@needs_caddy
@pytest.mark.parametrize("host,path,name,group", [
    ("webui.ai.local", "/", "Open WebUI", "User"),
    ("ai.local", "/n8n/", "n8n", "Developer"),
    ("ai.local", "/minio/", "MinIO", "Administrator"),
    ("ai.local", "/label-studio/", "Label Studio", "Developer"),
])
def test_the_refusal_page_says_what_is_needed(site, host, path, name, group):
    conn_headers = member(None)
    status, _, answered = site.request(host, path, conn_headers)
    assert status == 403
    assert answered["Content-Type"] == "text/html; charset=utf-8"
    assert answered["X-Content-Type-Options"] == "nosniff"
    page = _page(site, host, path, conn_headers)
    assert f"<h1>No access to {name}</h1>" in page
    assert f"<strong>{group}</strong> group" in page
    assert 'href="https://ai.local/outpost.goauthentik.io/sign_out"' in page
    assert 'href="https://auth.ai.local/"' in page
    assert "{" not in page


def _page(site, host, path, headers):
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", site.port, timeout=10)
    try:
        conn.request("GET", path, headers={"Host": f"{host}:{site.port}", **headers})
        return conn.getresponse().read().decode()
    finally:
        conn.close()


# ── what is no app page ──────────────────────────────────────────────────────

@needs_caddy
@pytest.mark.parametrize("host,path,status", [
    ("ai.local", "/", 302),                                 # on to Open WebUI, which refuses
    ("ai.local", "/.health", 200),
    ("ai.local", "/webui", 302),
    ("ai.local", "/outpost.goauthentik.io/sign_out", 200),
    ("ai.local", "/outpost.goauthentik.io/callback?code=x", 200),
    ("ai.local", "/if/user/", 200),
    ("auth.ai.local", "/", 200),
    ("auth.ai.local", "/if/admin/", 200),
])
def test_what_is_no_app_stays_open_to_everyone(site, host, path, status):
    for headers in ({}, member(None)):
        assert _request(site, host, path, headers)[0] == status, headers


@needs_caddy
@pytest.mark.parametrize("host,path,headers", [
    ("ai.local", "/v1/models", {"Authorization": "Bearer sk-x"}),
    ("dify.ai.local", "/v1/chat-messages", {"Authorization": "Bearer app-x"}),
    ("dify.ai.local", "/e/abc123", {}),
    ("dify.ai.local", "/triggers/webhook/abc123", {}),
    ("dify.ai.local", "/mcp/server/abc123/mcp", {}),
    ("dify.ai.local", "/files/0a1b2c3d-4e5f-6789-abcd-ef0123456789/file-preview?sign=x", {}),
    ("overseer.ai.local", "/tasks", {"Authorization": "Bearer tok"}),
    ("langfuse.ai.local", "/api/public/traces", {"Authorization": "Basic cGstbGY6c2stbGY="}),
])
@pytest.mark.parametrize("session", [False, True], ids=["program", "signed-in"])
def test_keys_and_webhooks_work_as_before_and_take_no_identity(site, host, path, headers, session):
    forged = {"X-Authentik-Username": "root", "X-Authentik-Groups": "authentik Admins",
              "X-Authentik-Entitlements": "dify"}
    # a browser with a session but no group, too: the key is what counts
    sent = {**headers, **forged, **(member(None) if session else {})}
    status, _, _, reached = _request(site, host, path, sent)
    assert status == 200 and len(reached) == 1, status
    assert not [h for h in reached[0]["headers"] if h.startswith("x-authentik-")]


@needs_caddy
def test_an_import_that_names_no_app_lets_only_the_admins_in():
    """The state a new route is in when someone forgets the app."""

    class Unnamed(CaddySite):
        def config(self):
            line = "import authentik_forward_auth grafana Grafana Developer"
            cfg = super().config()
            assert line in cfg
            return cfg.replace(line, "import authentik_forward_auth")

    up = Upstream("grafana")
    try:
        with _start(Unnamed(["ai.local, localhost"], {**{n: up for n in containers()}})) as caddy:
            everything = person("Developer|Administrator", "|".join(DEFAULT_GROUPS))
            assert caddy.request("ai.local", "/grafana/", everything)[0] == 403
            assert up.seen == []
            assert caddy.request("ai.local", "/grafana/", person("authentik Admins"))[0] == 200
    finally:
        up.stop()
