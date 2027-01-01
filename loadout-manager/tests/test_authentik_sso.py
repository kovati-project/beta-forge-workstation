"""Single sign-on for Grafana, Langfuse and Open WebUI (#1150): what
scripts/lib/authentik_sso.py writes into Authentik, and the handling of the secrets.

The script runs inside Authentik. Here it runs against a small in-memory stand-in for
the models it uses, which proves its decisions, not that Authentik has these fields:
scripts/tests/authentik-sso-live.sh does that against a real 2025.2.4 (CI).
"""
import contextlib
import copy
import re
import sys
import types
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "lib" / "authentik_sso.py"
APPS = {"grafana": "https://ai.local/grafana/login/generic_oauth",
        "langfuse": "https://langfuse.ai.local/api/auth/callback/custom",
        "open-webui": "https://webui.ai.local/oauth/oidc/login/callback"}


class Rows(list):
    def filter(self, **query):
        def match(row, key, value):
            if key.endswith("__in"):
                return getattr(row, key[:-4]) in value
            return getattr(row, key) == value
        return Rows(r for r in self if all(match(r, k, v) for k, v in query.items()))

    def exclude(self, pk):
        return Rows(r for r in self if r.pk != pk)

    def first(self):
        return self[0] if self else None

    def exists(self):
        return bool(self)


class Mappings:
    def __init__(self):
        self.rows = []

    def values_list(self, _field, flat):
        return [m.pk for m in self.rows]

    def add(self, *rows):
        self.rows += rows


class Db:
    def __init__(self):
        self.tables, self.saves, self.number = {}, 0, 0

    def table(self, name):
        return self.tables.setdefault(name, Rows())

    def new_pk(self):
        self.number += 1
        return self.number


@dataclass
class RedirectURI:
    matching_mode: str
    url: str


def authentik(db):
    """The modules the script imports, on ``db``."""
    class Objects:
        def __init__(self, name):
            self.name = name

        def filter(self, **query):
            return db.table(self.name).filter(**query)

    def model(name):
        def init(self, **fields):
            self.pk = db.new_pk()
            self.__dict__.update(fields)
        cls = type(name, (), {"__init__": init, "objects": Objects(name)})
        return cls

    Flow, Key, Scope, Proxy = (model(n) for n in ("Flow", "Key", "Scope", "Proxy"))

    class Provider:
        objects = Objects("Provider")

        def __init__(self, name):
            self.pk = None
            self.name, self.client_id, self.client_secret = name, "generated", "generated"
            self.client_type, self.redirect_uris = "confidential", []
            self.authorization_flow = self.invalidation_flow = self.signing_key = None
            self.include_claims_in_id_token, self.encryption_key = True, None   # the model's defaults
            self.property_mappings = Mappings()

        @property
        def jwt_key(self):
            alg = "ES256" if getattr(self.signing_key, "ec", False) else "RS256"
            return "key", alg if self.signing_key else "HS256"

        def save(self):
            db.saves += 1
            if self.pk is None:
                assert not db.table("Provider").filter(name=self.name), "name is unique"
                self.pk = db.new_pk()
                db.table("Provider").append(self)

    class Application:
        objects = Objects("Application")

        def __init__(self, slug, name, provider=None, **other):
            self.slug, self.name, self.provider = slug, name, provider
            self.__dict__.update(other)
            db.table("Application").append(self)

        @property
        def provider_id(self):
            return self.provider.pk if self.provider else None

        def save(self, update_fields):
            assert update_fields == ["provider"]
            db.saves += 1

    def create(**fields):
        db.saves += 1
        return Application(**fields)
    Application.objects.create = create

    @contextlib.contextmanager
    def atomic():
        before = copy.deepcopy(db.tables)
        try:
            yield
        except BaseException:
            db.tables = before
            raise

    modules = {
        "django.db": {"transaction": types.SimpleNamespace(atomic=atomic)},
        "authentik.core.models": {"Application": Application},
        "authentik.crypto.models": {"CertificateKeyPair": Key},
        "authentik.flows.models": {"Flow": Flow},
        "authentik.providers.oauth2.models": {
            "ClientTypes": types.SimpleNamespace(CONFIDENTIAL="confidential"),
            "OAuth2Provider": Provider, "RedirectURI": RedirectURI,
            "RedirectURIMatchingMode": types.SimpleNamespace(STRICT="strict"),
            "ScopeMapping": Scope},
        "authentik.providers.proxy.models": {"ProxyProvider": Proxy},
    }
    return modules, types.SimpleNamespace(Flow=Flow, Key=Key, Scope=Scope, Proxy=Proxy,
                                          Provider=Provider, Application=Application)


class Authentik:
    def __init__(self, monkeypatch, capsys, ready=True):
        self.db, self.monkeypatch, self.capsys = Db(), monkeypatch, capsys
        modules, self.models = authentik(self.db)
        for name, contents in modules.items():
            parts = name.split(".")
            for i in range(1, len(parts)):
                parent = ".".join(parts[:i])
                monkeypatch.setitem(sys.modules, parent, types.ModuleType(parent))
        for name, contents in modules.items():
            module = types.ModuleType(name)
            module.__dict__.update(contents)
            monkeypatch.setitem(sys.modules, name, module)
        if ready:
            for slug in ("default-provider-authorization-implicit-consent",
                         "default-provider-invalidation-flow"):
                self.db.table("Flow").append(self.models.Flow(slug=slug))
            self.db.table("Key").append(self.models.Key(name="authentik Self-signed Certificate"))
            for scope in ("openid", "email", "profile"):
                self.db.table("Scope").append(
                    self.models.Scope(managed=f"goauthentik.io/providers/oauth2/scope-{scope}"))

    def run(self, apps=tuple(APPS), **secrets):
        self.monkeypatch.setenv("SSO_APPS", " ".join(apps))
        for slug in apps:
            prefix = "SSO_" + slug.upper().replace("-", "_")
            self.monkeypatch.setenv(f"{prefix}_CLIENT_ID", f"id-{slug}")
            self.monkeypatch.setenv(f"{prefix}_CLIENT_SECRET",
                                    secrets.get(slug.replace("-", "_"), f"secret-{slug}"))
            self.monkeypatch.setenv(f"{prefix}_REDIRECT_URI", APPS.get(slug, "x"))
        self.db.saves = 0
        exec(compile(SCRIPT.read_text(encoding="utf-8"), str(SCRIPT), "exec"), {"__name__": "__main__"})
        out = self.capsys.readouterr().out
        assert "secret-" not in out
        return out.splitlines()

    def provider(self, name):
        return self.db.table("Provider").filter(name=name).first()

    def app(self, slug):
        return self.db.table("Application").filter(slug=slug).first()

    def made_by_hand(self, name, **fields):
        provider = self.models.Provider(name=name)
        provider.__dict__.update(fields)
        provider.save()
        return provider


@pytest.fixture
def ak(monkeypatch, capsys):
    return Authentik(monkeypatch, capsys)


def test_a_provider_and_application_for_each_app_and_nothing_the_second_time(ak):
    assert ak.run() == [f"sso: {slug}: provider created, application created" for slug in APPS]
    for slug, name in (("grafana", "Grafana"), ("langfuse", "Langfuse"), ("open-webui", "Open WebUI")):
        provider = ak.app(slug).provider
        assert provider is ak.provider(name)
        assert (provider.client_id, provider.client_secret, provider.client_type) == \
            (f"id-{slug}", f"secret-{slug}", "confidential")
        assert provider.redirect_uris == [RedirectURI("strict", APPS[slug])]
        assert provider.authorization_flow.slug == "default-provider-authorization-implicit-consent"
        assert provider.invalidation_flow and provider.signing_key
        assert len(provider.property_mappings.rows) == 3
    # a new application opens the app itself, not the host's front page
    assert [ak.app(slug).meta_launch_url for slug in APPS] == \
        ["https://ai.local/grafana/", "https://langfuse.ai.local/", "https://webui.ai.local/"]
    assert ak.run() == [f"sso: {slug}: unchanged" for slug in APPS]
    assert ak.db.saves == 0


def test_a_rotated_secret_reaches_the_provider(ak):
    ak.run()
    assert ak.run(["grafana"], grafana="secret-new") == ["sso: grafana: provider updated (client_secret)"]
    assert ak.provider("Grafana").client_secret == "secret-new"
    assert ak.db.saves == 1


def test_an_existing_application_gets_the_provider_and_keeps_the_rest(ak):
    ak.models.Application(slug="grafana", name="Dashboards", meta_launch_url="https://ai.local/grafana/")
    assert ak.run(["grafana"]) == ["sso: grafana: provider created, attached to the application"]
    app = ak.app("grafana")
    assert app.provider is ak.provider("Grafana")
    assert (app.name, app.meta_launch_url) == ("Dashboards", "https://ai.local/grafana/")
    assert len(ak.db.table("Application")) == 1


def test_a_provider_made_by_hand_is_taken_over_and_keeps_its_choices(ak):
    flow, key, extra = ak.models.Flow(slug="explicit"), ak.models.Key(name="mine"), ak.models.Scope(managed="x")
    hand = ak.made_by_hand("OWUI", client_id="id-open-webui", authorization_flow=flow,
                           signing_key=key, sub_mode="user_email")
    hand.property_mappings.add(extra)
    ak.models.Application(slug="open-webui", name="Chat", provider=hand)
    out = ak.run(["open-webui"])
    assert out == ["sso: open-webui: provider updated (client_secret, redirect_uris, invalidation_flow)"]
    assert (hand.authorization_flow, hand.signing_key, hand.sub_mode) == (flow, key, "user_email")
    assert extra in hand.property_mappings.rows and len(hand.property_mappings.rows) == 4
    assert len(ak.db.table("Provider")) == 1


@pytest.mark.parametrize("slug", list(APPS))
def test_what_would_stop_the_sign_in_is_put_right_on_a_taken_over_provider(ak, slug):
    """No claims in the ID token: Grafana finds no groups and demotes the admin. An
    encrypted token: no app can read it."""
    key, cert = ak.models.Key(name="mine"), ak.models.Key(name="cert")
    hand = ak.made_by_hand("Hand", client_id=f"id-{slug}", signing_key=key,
                           include_claims_in_id_token=False, encryption_key=cert)
    ak.models.Application(slug=slug, name="Mine", provider=hand)
    assert "include_claims_in_id_token, encryption_key" in ak.run([slug])[0]
    assert (hand.include_claims_in_id_token, hand.encryption_key, hand.signing_key) == (True, None, key)


@pytest.mark.parametrize("slug", list(APPS))
def test_an_ec_signing_key_is_replaced_for_langfuse_only(ak, slug):
    """next-auth accepts RS256 alone; the others read the algorithm from discovery."""
    ec = ak.models.Key(name="ec", ec=True)
    hand = ak.made_by_hand("Hand", client_id=f"id-{slug}", signing_key=ec)
    ak.models.Application(slug=slug, name="Mine", provider=hand)
    out = ak.run([slug])[0]
    assert ("signing_key" in out) == (slug == "langfuse")
    assert (hand.signing_key.name == "authentik Self-signed Certificate") == (slug == "langfuse")
    assert (hand.signing_key is ec) == (slug != "langfuse")
    assert ak.run([slug]) == [f"sso: {slug}: unchanged"]


@pytest.mark.parametrize("attached", [True, False])
def test_the_forward_auth_provider_is_never_taken(ak, attached):
    """A proxy provider is an OAuth2 provider underneath; a new secret or redirect URI
    on it would end every sign-in through Caddy."""
    proxy = ak.made_by_hand("Grafana", client_id="proxy-id")
    ak.db.table("Proxy").append(ak.models.Proxy(pk=proxy.pk))
    ak.models.Application(slug="grafana", name="Grafana", provider=proxy if attached else None)
    with pytest.raises(SystemExit, match="Nothing was changed"):
        ak.run(["langfuse", "grafana"])
    assert ak.db.table("Provider").first().client_id == "proxy-id"
    assert ak.app("langfuse") is None                  # the app before it is rolled back


def test_a_provider_of_another_application_is_not_taken(ak):
    hand = ak.made_by_hand("Grafana", client_id="something")
    ak.models.Application(slug="other", name="Other", provider=hand)
    with pytest.raises(SystemExit, match="used for something else"):
        ak.run(["grafana"])
    assert hand.client_id == "something"


def test_a_client_id_another_provider_holds_is_refused(ak):
    ak.models.Application(slug="grafana", name="Grafana", provider=ak.made_by_hand("A", client_id="a"))
    ak.made_by_hand("B", client_id="id-grafana")
    with pytest.raises(SystemExit, match="another provider has the client ID"):
        ak.run(["grafana"])


def test_a_new_install_without_its_default_flows_is_refused(monkeypatch, capsys):
    ak = Authentik(monkeypatch, capsys, ready=False)
    with pytest.raises(SystemExit, match="run this again"):
        ak.run()
    assert not ak.db.table("Provider")


@pytest.mark.parametrize("apps", [[], ["n8n"]])
def test_no_app_or_an_unknown_one_is_refused(ak, apps):
    with pytest.raises(SystemExit, match="ERROR"):
        ak.run(apps)


def test_the_secrets_are_not_generated_by_a_full_run_or_rotated_by_the_secrets_page():
    """Authentik holds the other copy: a value replaced on one side breaks the sign-in.
    Not being in GENERATED_KEYS is what makes a re-run of init-secrets.sh keep them."""
    from config import GENERATED_SECRETS, MANAGED_SECRETS
    assert not [k for k in [*MANAGED_SECRETS, *GENERATED_SECRETS] if "_OIDC_" in k]
    init = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    generated = re.findall(r'^GENERATED_KEYS\+?="([^"]*)"', init, re.M)
    assert generated and not [line for line in generated if "_OIDC_" in line]
    assert not re.search(r"^\w+_OIDC_\w+=", init, re.M)       # nor written by the full run


def test_the_client_secrets_are_redacted(main_module, tmp_path, monkeypatch):
    from api import secrets
    env = tmp_path / ".env"
    env.write_text("GRAFANA_OIDC_CLIENT_SECRET=fakeGrafanaSso0123456789\n"
                   "LANGFUSE_OIDC_CLIENT_SECRET=fakeLangfuseSso0123456789\n")
    monkeypatch.setattr(secrets, "ENV_FILE", env)
    out = secrets.redact("refused: fakeGrafanaSso0123456789 fakeLangfuseSso0123456789\n"
                         "GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET=otherFakeValue42\n"
                         "AUTH_CUSTOM_CLIENT_SECRET=anotherFakeValue77\n")
    assert "Sso0123456789" not in out and "FakeValue" not in out
