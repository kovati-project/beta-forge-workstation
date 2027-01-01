"""Single sign-on in Authentik (#1150): one OAuth2 provider per app, attached to the
application with the app's slug. scripts/setup-sso.sh pipes this into `ak shell` in the
Authentik worker (2025.2.4). Safe to run again: only what differs is written.

An application that exists keeps everything but its provider; one that is made here gets
the app's address as its launch URL. The provider it has, or one made by hand with the same
client ID or name, is taken over: its client ID, secret and redirect URI are set, and what
would stop the sign-in is put right (claims in the ID token, no token encryption, and for
Langfuse an RS256 key). Its other choices stay.

Environment: SSO_APPS (slugs), and per app SSO_<APP>_CLIENT_ID, _CLIENT_SECRET and
_REDIRECT_URI. Prints one "sso:" line per app and never a value.
"""
import os
import sys

from django.db import transaction

from authentik.core.models import Application
from authentik.crypto.models import CertificateKeyPair
from authentik.flows.models import Flow
from authentik.providers.oauth2.models import (ClientTypes, OAuth2Provider, RedirectURI,
                                               RedirectURIMatchingMode, ScopeMapping)
from authentik.providers.proxy.models import ProxyProvider

NAMES = {"grafana": "Grafana", "langfuse": "Langfuse", "open-webui": "Open WebUI"}
# Where each app's callback path starts: what is before it is the app's own address.
CALLBACK = {"grafana": "/login/", "langfuse": "/api/auth/", "open-webui": "/oauth/"}
SCOPES = [f"goauthentik.io/providers/oauth2/scope-{s}" for s in ("openid", "email", "profile")]
NOT_YET = "a new install needs a few minutes before its defaults are there: run this again"


def fail(reason):
    sys.exit(f"sso: ERROR: {reason}. Nothing was changed in Authentik")


def required(model, what, **query):
    found = model.objects.filter(**query).first()
    if found is None:
        fail(f"Authentik has no {what}; {NOT_YET}")
    return found


def defaults():
    """What a new provider needs besides the client, from Authentik's own blueprints."""
    flow = "default-provider-authorization-implicit-consent"
    scopes = list(ScopeMapping.objects.filter(managed__in=SCOPES))
    if len(scopes) != len(SCOPES):
        fail(f"Authentik has no default scope mappings; {NOT_YET}")
    return {
        "authorization_flow": required(Flow, f"flow {flow}", slug=flow),
        "invalidation_flow": required(Flow, "flow default-provider-invalidation-flow",
                                      slug="default-provider-invalidation-flow"),
        "signing_key": required(CertificateKeyPair, "self-signed certificate",
                                name="authentik Self-signed Certificate"),
    }, scopes


def provider_for(slug, application, client_id):
    """The provider to write for this app, or None to make one. Never a proxy provider,
    which is an OAuth2Provider too: Caddy's sign-in check depends on it."""
    if application is not None and application.provider_id:
        found = OAuth2Provider.objects.filter(pk=application.provider_id).first()
        if found is None or ProxyProvider.objects.filter(pk=found.pk).exists():
            fail(f"the application {slug} has a provider of another kind")
    else:
        found = (OAuth2Provider.objects.filter(client_id=client_id).first()
                 or OAuth2Provider.objects.filter(name=NAMES[slug]).first())
        if found is not None and (ProxyProvider.objects.filter(pk=found.pk).exists()
                                  or Application.objects.filter(provider_id=found.pk).exists()):
            fail(f"the provider for {slug} (same client ID or name) is used for something else")
    others = OAuth2Provider.objects.filter(client_id=client_id)
    if found is not None:
        others = others.exclude(pk=found.pk)
    if others.exists():
        fail(f"another provider has the client ID of {slug}")
    return found


def apply(slug, client_id, client_secret, redirect_uri, fill, scopes):
    application = Application.objects.filter(slug=slug).first()
    provider = provider_for(slug, application, client_id)
    done = []
    if provider is None:
        provider = OAuth2Provider(name=NAMES[slug])
        done.append("provider created")
    # Without the claims in the ID token Grafana finds no groups there and makes everyone a
    # Viewer; none of the apps can read an encrypted token.
    wanted = {"client_type": ClientTypes.CONFIDENTIAL, "client_id": client_id,
              "client_secret": client_secret,
              "redirect_uris": [RedirectURI(RedirectURIMatchingMode.STRICT, redirect_uri)],
              "include_claims_in_id_token": True, "encryption_key": None}
    changed = [key for key, value in wanted.items() if getattr(provider, key) != value]
    changed += [key for key in fill if getattr(provider, key) is None]
    # Langfuse (next-auth) refuses every ID token that is not signed with RS256.
    if slug == "langfuse" and "signing_key" not in changed and provider.jwt_key[1] != "RS256":
        changed.append("signing_key")
    for key in changed:
        setattr(provider, key, wanted.get(key, fill.get(key)))
    if changed:
        provider.save()
        if not done:
            done.append("provider updated (" + ", ".join(changed) + ")")
    has = set(provider.property_mappings.values_list("pk", flat=True))
    missing = [scope for scope in scopes if scope.pk not in has]
    if missing:
        provider.property_mappings.add(*missing)
        if not done:
            done.append("scopes added")
    if application is None:
        # Authentik would derive the launch URL from the redirect URI's host, which for
        # Grafana is another app's address.
        Application.objects.create(slug=slug, name=NAMES[slug], provider=provider,
                                   meta_launch_url=redirect_uri.partition(CALLBACK[slug])[0] + "/")
        done.append("application created")
    elif application.provider_id != provider.pk:
        application.provider = provider
        application.save(update_fields=["provider"])
        done.append("attached to the application")
    return ", ".join(done) or "unchanged"


def main():
    apps = os.environ.get("SSO_APPS", "").split()
    if not apps:
        fail("SSO_APPS is empty")
    values = {}
    for slug in apps:
        prefix = "SSO_" + slug.upper().replace("-", "_")
        if slug not in NAMES:
            fail(f"unknown app {slug}")
        values[slug] = [os.environ.get(f"{prefix}_{name}", "")
                        for name in ("CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI")]
        if not all(values[slug]):
            fail(f"no client ID, secret or redirect URI for {slug}")
    fill, scopes = defaults()
    with transaction.atomic():
        report = [f"sso: {slug}: {apply(slug, *values[slug], fill, scopes)}" for slug in apps]
    print("\n".join(report))


main()
