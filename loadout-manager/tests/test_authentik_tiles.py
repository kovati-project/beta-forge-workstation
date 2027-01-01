"""
#1149: the tiles on Authentik's "My applications" page
(configs/authentik/blueprints/kovati-tiles.yaml) against the Caddy routes, and what
configs/authentik/tiles.py does to them for DISABLED_SERVICES.

Authentik is not run here: .github/workflows/authentik.yml does that.
"""

import importlib.util
import re
import sys
import types
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
BLUEPRINT = REPO / "configs/authentik/blueprints/kovati-tiles.yaml"
CADDYFILE = (REPO / "configs/caddy/Caddyfile.security").read_text(encoding="utf-8")

# Caddy routes that get no tile
LEFT_OUT = {
    "/v1": "the model API, not a page",
    "overseer.ai.local": "the OpenHands overseer's task API; it has no web page",
    "auth.ai.local": "Authentik itself",
}
ADMIN_ONLY = {"prometheus", "minio"}
LOADOUT_ONLY = {"comfyui", "invokeai", "jupyterlab", "kohya", "unsloth"}


class Loader(yaml.SafeLoader):
    """Authentik's tags, kept as ("!Find", [...])."""


def _tag(loader, suffix, node):
    if isinstance(node, yaml.SequenceNode):
        return ("!" + suffix, loader.construct_sequence(node, deep=True))
    return ("!" + suffix, loader.construct_scalar(node))


Loader.add_multi_constructor("!", _tag)

ENTRIES = yaml.load(BLUEPRINT.read_text(encoding="utf-8"), Loader=Loader)["entries"]  # noqa: S506
TILES = {e["identifiers"]["slug"]: e["attrs"] for e in ENTRIES
         if e["model"] == "authentik_core.application" and e.get("state") == "created"}


def _tiles_module(monkeypatch):
    """configs/authentik/tiles.py with stand-ins for Django and Authentik."""
    names = {
        "django.core.cache": {"cache": types.SimpleNamespace(keys=lambda p: [p], delete_many=lambda k: None)},
        "authentik.blueprints.models": {"BlueprintInstance": None},
        "authentik.blueprints.v1.importer": {"Importer": None},
        "authentik.core.api.applications": {"user_app_cache_key": str},
        "authentik.core.models": {"Application": None},
    }
    for name, contents in names.items():
        parts = name.split(".")
        for i in range(1, len(parts)):
            parent = ".".join(parts[:i])
            if parent not in sys.modules:
                monkeypatch.setitem(sys.modules, parent, types.ModuleType(parent))
        module = types.ModuleType(name)
        module.__dict__.update(contents)
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("kovati_tiles", REPO / "configs/authentik/tiles.py")
    tiles = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tiles)
    return tiles


# ── the tiles and the Caddy routes ───────────────────────────────────────────

def _routes():
    """"/x" of each forward-auth path route on ai.local, and each app's hostname."""
    paths = set(re.findall(r"^\thandle (/[a-z0-9-]+)/\* \{\n\t\timport authentik_forward_auth ", CADDYFILE, re.M))
    hosts = set(re.findall(r"^([a-z0-9-]+\.ai\.local) \{$", CADDYFILE, re.M))
    return paths | hosts


def _route_of(url):
    parts = urlsplit(url)
    assert parts.scheme == "https", url
    if parts.netloc == "ai.local":
        return "/" + parts.path.split("/")[1]
    assert parts.path == "/", url
    return parts.netloc


def test_routes_were_parsed():
    assert {"/loadout", "/grafana", "/minio", "/v1", "webui.ai.local", "comfyui.ai.local"} <= _routes()


@pytest.mark.parametrize("slug", sorted(TILES))
def test_each_tile_opens_a_route(slug):
    url = TILES[slug]["meta_launch_url"]
    assert _route_of(url) in _routes(), url
    # a path route's address ends in "/": without it Caddy answers with a redirect
    assert url.endswith("/"), url


def test_each_route_has_a_tile_or_a_reason_for_none():
    tiled = [_route_of(t["meta_launch_url"]) for t in TILES.values()]
    assert len(tiled) == len(set(tiled)), "two tiles for one app"
    assert _routes() - set(tiled) == set(LEFT_OUT)


# ── what a tile holds ────────────────────────────────────────────────────────

def test_the_apps_of_the_story_have_a_tile():
    assert set(TILES) == {"dashboard", "open-webui", "n8n", "dify", "openhands", "langfuse", "grafana",
                          "label-studio"} | ADMIN_ONLY | LOADOUT_ONLY
    assert TILES["dashboard"]["meta_launch_url"] == "https://ai.local/loadout/"


@pytest.mark.parametrize("slug", sorted(TILES))
def test_a_tile_is_complete_and_needs_no_internet(slug):
    tile = TILES[slug]
    assert tile["name"] and tile["meta_description"]
    # the page shows the first 10 words
    assert len(tile["meta_description"].split()) <= 10
    # a Font Awesome icon from Authentik's own files; `meta_icon` would be ignored
    assert re.fullmatch(r"fa://fa-[a-z-]+", tile["icon"])
    group = ("System administration" if slug in ADMIN_ONLY else
             "Apps that only run with some loadouts" if slug in LOADOUT_ONLY else "Apps")
    assert tile["group"] == group


def test_no_entry_touches_a_provider():
    # single sign-on attaches providers to some of these applications (#1150)
    for entry in ENTRIES:
        assert "provider" not in (entry.get("attrs") or {}), entry


def test_only_new_tiles_are_made_and_only_two_things_are_changed():
    """Anything else would overwrite what an admin changed."""
    changes = [(e["identifiers"], e["attrs"]) for e in ENTRIES
               if e["model"] == "authentik_core.application" and e.get("state") != "created"]
    for identifiers, attrs in changes[:-1]:
        assert identifiers["slug"] in ADMIN_ONLY and attrs == {"meta_publisher": ""}
    assert changes[-1][1] == {"meta_launch_url": "blank://blank"}
    assert len(changes) == len(ADMIN_ONLY) + 1


@pytest.mark.parametrize("slug", sorted(ADMIN_ONLY))
def test_administration_tiles_are_bound_to_the_administrators_policy(slug):
    marker = TILES[slug]["meta_publisher"]
    assert marker
    only_when_new = [("!Find", ["authentik_core.application", ["slug", slug], ["meta_publisher", marker]])]
    bound = [e for e in ENTRIES if e["model"] == "authentik_policies.policybinding"
             and e["identifiers"]["target"] == ("!KeyOf", slug)]
    assert [(e["identifiers"]["policy"], e["conditions"]) for e in bound] == [
        (("!KeyOf", "administrators"), only_when_new)]
    cleared = [e for e in ENTRIES if e.get("conditions") == only_when_new and e.get("identifiers") == {"slug": slug}]
    assert ENTRIES.index(cleared[0]) > ENTRIES.index(bound[0])


def test_administrators_are_superusers_and_the_administrator_group():
    policy, = [e for e in ENTRIES if e["model"] == "authentik_policies_expression.expressionpolicy"]
    # created: an admin's own expression stays
    assert (policy["id"], policy["state"]) == ("administrators", "created")
    code = "def policy(request, ak_is_group_member):\n    " + policy["attrs"]["expression"]
    scope = {}
    exec(code, scope)  # noqa: S102
    for superuser, groups, shown in ((True, (), True), (False, ("Administrator",), True),
                                     (False, ("Developer", "User"), False), (False, (), False)):
        request = types.SimpleNamespace(user=types.SimpleNamespace(is_superuser=superuser))
        assert scope["policy"](request, lambda user, name: name in groups) is shown


def test_no_group_is_made_here():
    # Group names are not unique in Authentik: two blueprints applied at once can make two
    assert not [e for e in ENTRIES if e["model"] == "authentik_core.group"]


def test_the_sign_in_tile_is_hidden_only_while_it_opens_ai_local():
    find = ENTRIES[-1]["identifiers"]["pk"]
    assert ENTRIES[-1]["conditions"] == [find]
    terms = dict(find[1][1:])
    assert terms["provider__oauth2provider__proxyprovider__mode"] == "forward_domain"
    url = terms["meta_launch_url__regex"]
    assert all(re.search(url, u) for u in ("", "https://ai.local", "https://ai.local/"))
    for own in ("https://ai.local/loadout/", "https://webui.ai.local/", "blank://blank"):
        assert not re.search(url, own), own


# ── DISABLED_SERVICES (tiles.py) ─────────────────────────────────────────────

def test_each_tile_goes_by_a_compose_service(monkeypatch):
    services = set()
    for compose in (REPO / "docker").glob("compose.*.yml"):
        services |= set(yaml.safe_load(compose.read_text(encoding="utf-8"))["services"])
    slugs = _tiles_module(monkeypatch).SLUGS
    assert set(slugs) <= services
    assert set(slugs.values()) <= set(TILES)
    assert set(TILES) - set(slugs.values()) <= services


class App:
    def __init__(self, slug, url):
        self.slug, self.meta_launch_url, self.saved = slug, url, 0

    def save(self, update_fields):
        assert update_fields == ["meta_launch_url"]
        self.saved += 1


def _hide(monkeypatch, apps, disabled):
    tiles = _tiles_module(monkeypatch)
    tiles.Application = types.SimpleNamespace(objects=types.SimpleNamespace(all=lambda: apps))
    tiles.hide_disabled(disabled)


@pytest.mark.parametrize("url", ["https://langfuse.ai.local/", "http://host:3000/a?next=https://b/", "/relative", ""])
def test_a_disabled_tile_is_hidden_and_comes_back_as_it_was(monkeypatch, url):
    app = App("langfuse", url)
    _hide(monkeypatch, [app], ["langfuse"])
    hidden = app.meta_launch_url
    # what Authentik 2025.2.4's page leaves out: a "://" that is not http(s)
    assert hidden.startswith("blank://") and not re.search("https?://", hidden)
    _hide(monkeypatch, [app], ["langfuse"])
    assert (app.meta_launch_url, app.saved) == (hidden, 1)
    _hide(monkeypatch, [app], [])
    assert (app.meta_launch_url, app.saved) == (url, 2)


def test_other_applications_and_ones_an_admin_hid_are_left_alone(monkeypatch):
    apps = [App("grafana", "https://ai.local/grafana/"), App("openhands", "blank://blank"),
            App("ai-workstation", "blank://blank")]
    _hide(monkeypatch, apps, ["openhands", "mcp-fetch"])
    _hide(monkeypatch, apps, [])
    assert [(a.meta_launch_url, a.saved) for a in apps] == [
        ("https://ai.local/grafana/", 0), ("blank://blank", 0), ("blank://blank", 0)]


@pytest.mark.parametrize("service,slug", [("dify-web", "dify"), ("loadout-manager", "dashboard")])
def test_a_service_with_another_name_than_its_tile(monkeypatch, service, slug):
    app = App(slug, "https://ai.local/x/")
    _hide(monkeypatch, [app], [service])
    assert app.meta_launch_url.startswith("blank://")


def _importer(monkeypatch, results):
    tiles = _tiles_module(monkeypatch)
    calls = []

    class Importer:
        from_string = classmethod(lambda cls, text: cls())

        def validate(self):
            return True, [types.SimpleNamespace(event="why")]

        def apply(self):
            calls.append(1)
            return results.pop(0)

    tiles.Importer = Importer
    tiles.BlueprintInstance = lambda path: types.SimpleNamespace(retrieve=lambda: "")
    monkeypatch.setattr(tiles.time, "sleep", lambda s: None)
    return tiles, calls


def test_a_blueprint_that_collides_with_the_worker_is_applied_again(monkeypatch):
    tiles, calls = _importer(monkeypatch, [False, True])
    tiles.apply_blueprint()
    assert len(calls) == 2


def test_a_blueprint_that_is_never_applied_fails(monkeypatch):
    tiles, calls = _importer(monkeypatch, [False, False, False])
    with pytest.raises(SystemExit, match="did not apply"):
        tiles.apply_blueprint()
    assert len(calls) == 3
