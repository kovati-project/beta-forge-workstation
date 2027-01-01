"""Run by scripts/authentik-tiles.sh with `ak shell` in the authentik-worker, after tiles.py.

Who may open which app (#1153). The rule for an app is an entitlement, named like its
tile, on the application that signs Caddy in: Authentik sends a person's entitlements
with every request Caddy checks (configs/caddy/Caddyfile.security). The app's own
application (its tile, and the one Grafana, Langfuse and Open WebUI sign in to) is
bound to one policy that asks for the same entitlement.

Only what is missing is made. An entitlement that is there keeps its bindings, whatever
they are, and a binding an admin removed from an application stays removed. The one thing
kept current is the text of the policy kovati-app-access, which is this script's.
"""

from django.db import transaction

from authentik.core.models import Application, ApplicationEntitlement, Group
from authentik.policies.expression.models import ExpressionPolicy
from authentik.policies.models import PolicyBinding
from authentik.providers.oauth2.models import ScopeMapping
from authentik.providers.proxy.models import ProxyProvider

# app -> the groups that may open it at first. The first is the one Caddy's page names.
_DEVELOPERS = ("Developer", "Administrator")
DEFAULT_GROUPS = {
    "open-webui": ("User", "Developer", "Administrator"),
    "dashboard": _DEVELOPERS,
    "n8n": _DEVELOPERS,
    "dify": _DEVELOPERS,
    "openhands": _DEVELOPERS,
    "langfuse": _DEVELOPERS,
    "grafana": _DEVELOPERS,
    "label-studio": _DEVELOPERS,
    "comfyui": _DEVELOPERS,
    "invokeai": _DEVELOPERS,
    "jupyterlab": _DEVELOPERS,
    "kohya": _DEVELOPERS,
    "unsloth": _DEVELOPERS,
    "prometheus": ("Administrator",),
    "minio": ("Administrator",),
}
# Authentik's own group: bound to every rule, and Caddy lets it in without one.
ADMINS = "authentik Admins"

SIGNIN_HOST = r"^https://ai\.local/?$"
ENTITLEMENTS_SCOPE = "goauthentik.io/providers/oauth2/scope-entitlements"
POLICY = "kovati-app-access"
EXPRESSION = f"""\
from authentik.core.models import Application

if ak_is_group_member(request.user, name="{ADMINS}"):
    return True
signins = Application.objects.filter(
    provider__oauth2provider__proxyprovider__external_host__regex=r"{SIGNIN_HOST}")
return any(request.user.app_entitlements(app).filter(name=request.obj.slug).exists() for app in signins)
"""
# the policy kovati-tiles.yaml bound to MinIO's and Prometheus's tiles (test_authentik_access.py)
TILES_POLICY = "kovati-tiles-administrators"
TILES_EXPRESSION = 'return request.user.is_superuser or ak_is_group_member(request.user, name="Administrator")'
# on an entitlement: the application that has been given the policy
BOUND = "kovati_bound"


def signin_applications():
    """(provider, application) of the sign-in for https://ai.local."""
    return [(provider, application)
            for provider in ProxyProvider.objects.filter(external_host__regex=SIGNIN_HOST)
            for application in Application.objects.filter(provider=provider.pk)]


def send_entitlements(provider):
    """A provider made before Authentik had entitlements does not send them."""
    scope = ScopeMapping.objects.filter(managed=ENTITLEMENTS_SCOPE).first()
    if scope is None:
        raise SystemExit("access: Authentik has no entitlements scope yet: run this again in a few minutes")
    if not provider.property_mappings.filter(pk=scope.pk).exists():
        provider.property_mappings.add(scope)
        provider.save()  # the outpost is told
        print(f"access: the sign-in provider {provider.name} now sends entitlements")


def is_old_tiles_rule(binding):
    if binding.policy_id is None or binding.negate or not binding.enabled:
        return False
    policy = ExpressionPolicy.objects.filter(pk=binding.policy_id, name=TILES_POLICY).first()
    return policy is not None and policy.expression.strip() == TILES_EXPRESSION


def bind(entitlement, policy):
    """Give the app's own application the rule, once."""
    application = Application.objects.filter(slug=entitlement.name).first()
    if application is None or entitlement.attributes.get(BOUND) == str(application.pk):
        return
    bindings = list(PolicyBinding.objects.filter(target=application))
    others = [b for b in bindings if b.policy_id != policy.pk]
    if others:
        if len(bindings) != 1 or not is_old_tiles_rule(bindings[0]):
            # said on every run: two rules that differ must not go unnoticed
            print(f"access: {application.slug}: its application has bindings of its own, left as they are. "
                  "They decide its tile and Authentik sign-in; its address follows the entitlement")
            return
        bindings[0].delete()
        bindings = []
    if not bindings:
        PolicyBinding.objects.create(target=application, policy=policy, order=10)
    entitlement.attributes = {**entitlement.attributes, BOUND: str(application.pk)}
    entitlement.save(update_fields=["attributes"])


def warn(providers):
    for provider in providers:
        if (provider.skip_path_regex or "").strip():
            print(f"access: WARNING: the sign-in provider {provider.name} has Unauthenticated URLs. "
                  "Caddy refuses those requests: they carry no groups")
    for group in Group.objects.filter(name__contains="|"):
        if ADMINS in group.name.split("|"):
            print(f"access: WARNING: Caddy reads the group '{group.name}' as {ADMINS}: rename it")


def set_up_access():
    signins = signin_applications()
    if not signins:
        # no failure: on a new installation the application is made by hand after the first deploy
        print("access: no access rules were set: there is no forward auth application for https://ai.local "
              "yet. Only authentik Admins can open the apps until you make it and run: "
              "bash scripts/authentik-tiles.sh")
        return
    groups = {}
    for name in sorted({name for names in DEFAULT_GROUPS.values() for name in names}):
        groups[name] = Group.objects.filter(name=name).first()
        if groups[name] is None:
            raise SystemExit(f"access: Authentik has no group {name} yet: run this again in a few minutes")
    admins = Group.objects.filter(name=ADMINS).first()
    for provider, _ in signins:
        send_entitlements(provider)
    # all or nothing: an entitlement left without its bindings would never get them
    with transaction.atomic():
        policy, _ = ExpressionPolicy.objects.get_or_create(name=POLICY, defaults={"expression": EXPRESSION})
        # this script's own policy: a fix to its text has to reach where it already is
        if policy.expression.strip() != EXPRESSION.strip():
            policy.expression = EXPRESSION
            policy.save(update_fields=["expression"])
            print(f"access: the policy {POLICY} now has the script's text")
        for _, signin in signins:
            for slug, names in DEFAULT_GROUPS.items():
                entitlement, new = ApplicationEntitlement.objects.get_or_create(app=signin, name=slug)
                if new:
                    members = [groups[name] for name in names] + ([admins] if admins else [])
                    for order, group in enumerate(members):
                        PolicyBinding.objects.create(target=entitlement, group=group, order=10 * order)
                    print(f"access: {slug}: open to {', '.join(names)}")
                bind(entitlement, policy)
    warn(provider for provider, _ in signins)
    print("access: up to date")
