"""
#1153: what configs/authentik/access.py makes in Authentik, and what it leaves alone.

Authentik is not run here: its models are a few lists in memory. What they do on a real
instance is checked by .github/workflows/authentik.yml. What Caddy does with the
entitlements is in test_caddy_app_access.py.
"""

import contextlib
import importlib.util
import itertools
import re
import sys
import types
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
BLUEPRINT = REPO / "configs/authentik/blueprints/kovati-tiles.yaml"
SCOPE = "goauthentik.io/providers/oauth2/scope-entitlements"


class Row(types.SimpleNamespace):
    def save(self, update_fields=None):
        self.saves = getattr(self, "saves", 0) + 1

    def delete(self):
        self.table.rows.remove(self)


class Query(list):
    def first(self):
        return self[0] if self else None


class Table:
    """`Model.objects` with the lookups access.py uses."""

    keys = itertools.count(1)

    def __init__(self, authentik, new=lambda: {}):
        self.rows, self.authentik, self.new = [], authentik, new

    def add(self, **fields):
        row = Row(pk=next(self.keys), table=self, **{**self.new(), **fields})
        self.rows.append(row)
        return row

    def create(self, **fields):
        assert self.authentik.in_transaction, "made outside the transaction"
        if "group" in self.new():       # a binding: the policy is kept as its key
            policy = fields.pop("policy", None)
            fields["policy_id"] = policy.pk if policy else None
        return self.add(**fields)

    def filter(self, **wanted):
        def matches(row, key, value):
            field, _, lookup = key.partition("__")
            if lookup == "regex":
                return re.search(value, getattr(row, field)) is not None
            if lookup == "contains":
                return value in getattr(row, field)
            return getattr(row, field) == value

        return Query(r for r in self.rows if all(matches(r, k, v) for k, v in wanted.items()))

    def get_or_create(self, defaults=None, **wanted):
        found = self.filter(**wanted).first()
        if found is not None:
            return found, False
        return self.create(**wanted, **(defaults or {})), True


class Mappings(list):
    def filter(self, pk):
        return types.SimpleNamespace(exists=lambda: any(m.pk == pk for m in self))

    def add(self, mapping):
        self.append(mapping)


class Authentik:
    """An instance as the blueprints leave it: groups and tiles, no sign-in application."""

    def __init__(self, monkeypatch):
        self.in_transaction = False
        self.groups = Table(self)
        self.applications = Table(self, lambda: {"provider": None})
        self.providers = Table(self, lambda: {"skip_path_regex": "", "property_mappings": Mappings()})
        self.scopes = Table(self)
        self.policies = Table(self)
        self.entitlements = Table(self, lambda: {"attributes": {}})
        self.bindings = Table(self, lambda: {"group": None, "policy_id": None, "negate": False, "enabled": True})
        self.scope = self.scopes.add(managed=SCOPE)
        for name in ("authentik Admins", "Administrator", "Developer", "User"):
            self.groups.add(name=name)
        self.access = self._load(monkeypatch)
        self.old_rule = self.policies.add(name=self.access.TILES_POLICY,
                                          expression=self.access.TILES_EXPRESSION + "\n")
        for slug in self.access.DEFAULT_GROUPS:
            app = self.applications.add(slug=slug)
            if slug in ("minio", "prometheus"):
                self.bindings.add(target=app, policy_id=self.old_rule.pk, order=10)

    def _load(self, monkeypatch):
        @contextlib.contextmanager
        def atomic():
            self.in_transaction = True
            try:
                yield
            finally:
                self.in_transaction = False

        def model(table):
            return types.SimpleNamespace(objects=table)

        modules = {
            "django.db": {"transaction": types.SimpleNamespace(atomic=atomic)},
            "authentik.core.models": {"Application": model(self.applications),
                                      "ApplicationEntitlement": model(self.entitlements),
                                      "Group": model(self.groups)},
            "authentik.policies.expression.models": {"ExpressionPolicy": model(self.policies)},
            "authentik.policies.models": {"PolicyBinding": model(self.bindings)},
            "authentik.providers.oauth2.models": {"ScopeMapping": model(self.scopes)},
            "authentik.providers.proxy.models": {"ProxyProvider": model(self.providers)},
        }
        for name, contents in modules.items():
            parts = name.split(".")
            for i in range(1, len(parts)):
                parent = ".".join(parts[:i])
                if parent not in sys.modules:
                    monkeypatch.setitem(sys.modules, parent, types.ModuleType(parent))
            module = types.ModuleType(name)
            module.__dict__.update(contents)
            monkeypatch.setitem(sys.modules, name, module)
        spec = importlib.util.spec_from_file_location("kovati_access", REPO / "configs/authentik/access.py")
        access = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(access)
        return access

    # ── what an admin does ──────────────────────────────────────────────
    def sign_in(self, host="https://ai.local", **fields):
        provider = self.providers.add(name="Caddy", external_host=host, **fields)
        return provider, self.applications.add(slug="ai-workstation", provider=provider.pk)

    def app(self, slug):
        return self.applications.filter(slug=slug).first()

    def entitlement(self, slug):
        return self.entitlements.filter(name=slug).first()

    def bound(self, target):
        """The groups and policies bound to an entitlement or application."""
        names = {p.pk: p.name for p in self.policies.rows}
        return [b.group.name if b.group else names[b.policy_id]
                for b in sorted(self.bindings.filter(target=target), key=lambda b: b.order)]

    def snapshot(self):
        return ([(e.name, self.bound(e), dict(e.attributes)) for e in self.entitlements.rows],
                [(a.slug, self.bound(a)) for a in self.applications.rows],
                [(p.name, p.expression) for p in self.policies.rows])


@pytest.fixture
def ak(monkeypatch):
    return Authentik(monkeypatch)


def run(ak, capsys):
    ak.access.set_up_access()
    return capsys.readouterr().out


def test_nothing_is_made_before_there_is_a_sign_in_application(ak, capsys):
    ak.providers.add(name="other", external_host="https://elsewhere.example")
    before = ak.snapshot()
    out = run(ak, capsys)
    assert ak.snapshot() == before
    assert "no access rules were set: there is no forward auth application for https://ai.local" in out
    assert "Only authentik Admins can open the apps until you make it and run: bash scripts/authentik-tiles.sh" in out


def test_the_first_run_sets_up_every_app(ak, capsys):
    provider, signin = ak.sign_in()
    out = run(ak, capsys)
    assert {e.name for e in ak.entitlements.rows} == set(ak.access.DEFAULT_GROUPS)
    assert all(e.app is signin for e in ak.entitlements.rows)
    assert ak.bound(ak.entitlement("open-webui")) == ["User", "Developer", "Administrator", "authentik Admins"]
    assert ak.bound(ak.entitlement("n8n")) == ["Developer", "Administrator", "authentik Admins"]
    assert ak.bound(ak.entitlement("minio")) == ["Administrator", "authentik Admins"]
    for slug in ak.access.DEFAULT_GROUPS:
        # the old administrators rule of MinIO and Prometheus is gone too
        assert ak.bound(ak.app(slug)) == ["kovati-app-access"], slug
    assert ak.bound(signin) == []
    assert list(provider.property_mappings) == [ak.scope] and provider.saves == 1
    assert "access: up to date" in out and "WARNING" not in out


@pytest.mark.parametrize("host", ["https://ai.local", "https://ai.local/"])
def test_the_sign_in_application_is_the_one_for_ai_local(ak, capsys, host):
    ak.sign_in(host)
    run(ak, capsys)
    assert ak.entitlements.rows


def test_a_second_run_changes_nothing(ak, capsys):
    provider, _ = ak.sign_in()
    run(ak, capsys)
    before = ak.snapshot()
    assert run(ak, capsys) == "access: up to date\n"
    assert ak.snapshot() == before and provider.saves == 1


def test_an_admins_bindings_on_an_entitlement_stay(ak, capsys):
    ak.sign_in()
    run(ak, capsys)
    n8n, grafana = ak.entitlement("n8n"), ak.entitlement("grafana")
    for binding in list(ak.bindings.filter(target=n8n)):
        binding.delete()                                    # nobody but authentik Admins
    ak.bindings.add(target=grafana, group=ak.groups.filter(name="User").first(), order=99)
    before = ak.snapshot()
    run(ak, capsys)
    assert ak.snapshot() == before


def test_a_binding_removed_from_an_application_stays_removed(ak, capsys):
    ak.sign_in()
    run(ak, capsys)
    ak.bindings.filter(target=ak.app("minio")).first().delete()
    run(ak, capsys)
    assert ak.bound(ak.app("minio")) == []


def test_an_application_with_bindings_of_its_own_is_left_and_named(ak, capsys):
    ak.sign_in()
    webui = ak.app("open-webui")
    mine = ak.bindings.add(target=webui, group=ak.groups.filter(name="User").first(), order=0)
    for _ in range(2):                                      # every run says so
        out = run(ak, capsys)
        assert ak.bound(webui) == ["User"]
        assert "access: open-webui: its application has bindings of its own" in out
    mine.delete()
    assert "bindings of its own" not in run(ak, capsys)
    assert ak.bound(webui) == ["kovati-app-access"]


@pytest.mark.parametrize("change", [
    {"expression": 'return ak_is_group_member(request.user, name="Developer")'},
    {"negate": True},
    {"enabled": False},
])
def test_a_changed_administrators_rule_is_an_admins_own(ak, capsys, change):
    ak.sign_in()
    binding = ak.bindings.filter(target=ak.app("minio")).first()
    ak.old_rule.expression = change.pop("expression", ak.old_rule.expression)
    binding.__dict__.update(change)
    out = run(ak, capsys)
    assert ak.bound(ak.app("minio")) == ["kovati-tiles-administrators"]
    assert "access: minio: its application has bindings of its own" in out


def test_a_tile_that_was_made_again_gets_the_rule_again(ak, capsys):
    ak.sign_in()
    run(ak, capsys)
    old = ak.app("grafana")
    old.delete()
    new = ak.applications.add(slug="grafana")
    run(ak, capsys)
    assert ak.bound(new) == ["kovati-app-access"]


def test_a_missing_application_is_no_fault_and_gets_the_rule_later(ak, capsys):
    ak.sign_in()
    ak.app("kohya").delete()
    run(ak, capsys)
    assert ak.entitlement("kohya")
    later = ak.applications.add(slug="kohya")
    run(ak, capsys)
    assert ak.bound(later) == ["kovati-app-access"]


def test_the_scripts_own_policy_gets_the_current_text(ak, capsys):
    ak.sign_in()
    ours = ak.policies.add(name="kovati-app-access", expression="return True")
    other = ak.policies.add(name="mine", expression="return True")
    out = run(ak, capsys)
    assert ours.expression == ak.access.EXPRESSION and ours.saves == 1
    assert other.expression == "return True"
    assert "the policy kovati-app-access now has the script's text" in out
    assert "the policy" not in run(ak, capsys) and ours.saves == 1


def test_a_policy_saved_without_its_last_newline_is_not_written_again(ak, capsys):
    ak.sign_in()
    ours = ak.policies.add(name="kovati-app-access", expression=ak.access.EXPRESSION.strip())
    assert "the policy" not in run(ak, capsys) and not hasattr(ours, "saves")


def test_a_missing_group_stops_before_anything_is_made(ak, capsys):
    ak.sign_in()
    ak.groups.filter(name="User").first().delete()
    before = ak.snapshot()
    with pytest.raises(SystemExit, match="no group User yet"):
        ak.access.set_up_access()
    assert ak.snapshot() == before


def test_without_authentiks_admins_group_the_rules_are_made_without_it(ak, capsys):
    ak.sign_in()
    ak.groups.filter(name="authentik Admins").first().delete()
    run(ak, capsys)
    assert ak.bound(ak.entitlement("minio")) == ["Administrator"]


def test_a_provider_that_already_sends_entitlements_is_not_saved(ak, capsys):
    provider, _ = ak.sign_in()
    provider.property_mappings.add(ak.scope)
    run(ak, capsys)
    assert list(provider.property_mappings) == [ak.scope] and not hasattr(provider, "saves")


def test_what_would_make_caddy_and_authentik_differ_is_said(ak, capsys):
    ak.sign_in(skip_path_regex="^/n8n/webhook/")
    ak.groups.add(name="x|authentik Admins")
    ak.groups.add(name="a|b")
    out = run(ak, capsys)
    assert "Unauthenticated URLs" in out
    assert "the group 'x|authentik Admins' as authentik Admins" in out and "'a|b'" not in out


# ── the policy on the tiles ──────────────────────────────────────────────────

@pytest.mark.parametrize("groups,entitled,slug,passes", [
    ({"authentik Admins"}, set(), "minio", True),
    ({"Developer"}, {"n8n"}, "n8n", True),
    ({"Developer"}, {"n8n"}, "minio", False),
    ({"Administrator"}, set(), "minio", False),       # the entitlement decides, not the name
    (set(), set(), "open-webui", False),
])
def test_the_policy_asks_for_what_caddy_asks_for(ak, monkeypatch, groups, entitled, slug, passes):
    ak.sign_in()
    code = "def policy(request, ak_is_group_member):\n" + "".join(
        f"    {line}\n" for line in ak.access.EXPRESSION.splitlines())
    scope = {}
    exec(code, scope)  # noqa: S102
    signins = ak.applications.filter(slug="ai-workstation")
    monkeypatch.setattr(ak.applications, "filter", lambda **wanted: signins if set(wanted) == {
        "provider__oauth2provider__proxyprovider__external_host__regex"} else Query())

    def app_entitlements(app):
        assert app is signins[0]
        return types.SimpleNamespace(filter=lambda name: types.SimpleNamespace(exists=lambda: name in entitled))

    request = types.SimpleNamespace(user=types.SimpleNamespace(app_entitlements=app_entitlements),
                                    obj=types.SimpleNamespace(slug=slug))
    assert scope["policy"](request, lambda user, name: name in groups) is passes


def test_the_old_rule_is_the_one_the_tiles_blueprint_makes(ak):
    class Loader(yaml.SafeLoader):
        pass

    Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    entries = yaml.load(BLUEPRINT.read_text(encoding="utf-8"), Loader=Loader)["entries"]  # noqa: S506
    policy, = [e for e in entries if e["model"] == "authentik_policies_expression.expressionpolicy"]
    assert policy["identifiers"]["name"] == ak.access.TILES_POLICY
    assert policy["attrs"]["expression"].strip() == ak.access.TILES_EXPRESSION


@pytest.mark.parametrize("url,ours", [
    ("https://ai.local", True), ("https://ai.local/", True), ("https://webui.ai.local", False),
    ("https://ai.local.example", False), ("http://ai.local", False),
])
def test_the_sign_in_host(ak, url, ours):
    assert bool(re.search(ak.access.SIGNIN_HOST, url)) is ours
    assert f'r"{ak.access.SIGNIN_HOST}"' in ak.access.EXPRESSION
