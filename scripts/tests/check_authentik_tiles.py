#!/usr/bin/env python3
"""The tiles blueprint and scripts/authentik-tiles.sh on a running Authentik (#1149),
and who may open which app (configs/authentik/access.py, #1153): the entitlements it
makes, what Authentik would send Caddy for each group (the provider's preview), and
whether Authentik lets each group into each app (tile and single sign-on).

Run by .github/workflows/authentik.yml after scripts/tests/start-authentik.sh, on a
fresh instance only: it changes and deletes applications. Needs `docker exec
authentik-worker ak` and the API.

  AUTHENTIK_URL           default http://127.0.0.1:9080
  AUTHENTIK_BLUEPRINT_DIR the directory the worker watches as custom/
                          (default configs/authentik/blueprints)

A "view" is what the page shows a user: the API's list, less the tiles the page
itself leaves out (web/src/user/LibraryPage/LibraryPageImpl.utils.ts in 2025.2.4).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
URL = os.environ.get("AUTHENTIK_URL", "http://127.0.0.1:9080").rstrip("/")
BLUEPRINTS = Path(os.environ.get("AUTHENTIK_BLUEPRINT_DIR", REPO / "configs/authentik/blueprints"))
TILES = BLUEPRINTS / "kovati-tiles.yaml"
ADMIN_ONLY = {"prometheus", "minio"}
ALL = {"dashboard", "open-webui", "n8n", "dify", "openhands", "langfuse", "grafana", "label-studio",
       "comfyui", "invokeai", "jupyterlab", "kohya", "unsloth"} | ADMIN_ONLY
# the group of each user made here; akadmin is in authentik Admins
GROUPS = {"plain": None, "user": "User", "developer": "Developer", "member": "Administrator"}
TOKENS = {who: f"tiles-check-{who}-token" for who in ("akadmin", *GROUPS)}
# the apps of each, with the default rules
APPS = {"akadmin": ALL, "member": ALL, "developer": ALL - ADMIN_ONLY, "user": {"open-webui"}, "plain": set()}
# before there are rules: the tiles are only hidden from others for administration
NO_RULES = {who: ALL if who in ("akadmin", "member") else ALL - ADMIN_ONLY for who in TOKENS}


def say(text):
    print(f"--- {text}", flush=True)


def check(what, got, wanted):
    if got != wanted:
        raise SystemExit(f"FAIL {what}\n  got:    {got}\n  wanted: {wanted}")
    print(f"  ok {what}", flush=True)


def wait(what, probe, seconds=600):
    end = time.monotonic() + seconds
    last = None
    while time.monotonic() < end:
        try:
            if value := probe():
                return value
        except (OSError, ValueError, KeyError, IndexError) as e:
            last = e
        time.sleep(3)
    raise SystemExit(f"FAIL timed out after {seconds}s waiting for {what} ({last})")


def api(path, method="GET", body=None, who="akadmin"):
    request = urllib.request.Request(
        f"{URL}/api/v3/{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {TOKENS[who]}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read()
    return json.loads(raw) if raw else None


def shell(code):
    run = subprocess.run(["docker", "exec", "authentik-worker", "ak", "shell", "-c", code],
                         capture_output=True, text=True, timeout=300)
    if run.returncode:
        raise SystemExit(f"FAIL ak shell\n{(run.stdout + run.stderr)[-3000:]}")


def tiles_script(disabled=""):
    run = subprocess.run(["bash", str(REPO / "scripts/authentik-tiles.sh")], capture_output=True, text=True,
                         timeout=400, env={**os.environ, "DISABLED_SERVICES": disabled})
    print(run.stdout + run.stderr, end="", flush=True)
    check("authentik-tiles.sh exit status", run.returncode, 0)


def applied():
    """The tiles blueprint's instance, once the worker has applied it."""
    found = api("managed/blueprints/?path=custom/kovati-tiles.yaml")["results"]
    return found[0] if found and found[0]["status"] == "successful" else None


def worker_applies():
    """Change the file, as `git pull` in update.sh does, and wait for the worker."""
    before = applied()["last_applied"]
    TILES.write_text(TILES.read_text() + f"# applied again {time.time()}\n")

    def again():
        now = applied()
        return now and now["last_applied"] != before

    wait("the worker to apply the changed blueprint", again)


def apps():
    found = api("core/applications/?superuser_full_list=true&page_size=100")["results"]
    keys = ("name", "group", "provider", "meta_launch_url", "meta_icon", "meta_description",
            "meta_publisher", "policy_engine_mode")
    return {a["slug"]: {k: a[k] for k in keys} for a in found}


def bound_to(target):
    # one target at a time: a page holds no more than 100
    return api(f"policies/bindings/?target={target}&page_size=100")["results"]


def bindings(slug=None):
    """(target, policy or group, order, enabled, pk) of the bindings on applications, or on one."""
    every = api("core/applications/?superuser_full_list=true&page_size=100")["results"]
    return sorted((b["target"], (b["policy_obj"] or b["group_obj"] or {}).get("name"), b["order"], b["enabled"],
                   b["pk"])
                  for a in every if slug is None or a["slug"] == slug for b in bound_to(a["pk"]))


def bound_names(slug):
    return [row[1] for row in sorted(bindings(slug), key=lambda row: row[2])]


def entitlements():
    """name -> (pk, the names bound to it) for the sign-in application's entitlements."""
    app = api("core/applications/ai-workstation/")["pk"]
    found = api(f"core/application_entitlements/?app={app}&page_size=100")["results"]
    return {e["name"]: (e["pbm_uuid"], sorted((b["group_obj"] or {}).get("name") for b in bound_to(e["pbm_uuid"])))
            for e in found}


def user_pk(who):
    return api(f"core/users/?username={who}")["results"][0]["pk"]


def group_pk(name):
    return api(f"core/groups/?name={name}")["results"][0]["pk"]


def sends(provider, who):
    """The claims the outpost would get for someone: Caddy's two headers are made of them."""
    return api(f"providers/oauth2/{provider}/preview_user/?for_user={user_pk(who)}")["preview"]


def may_open(slug, who):
    """Authentik's own answer for the app's application: its tile and single sign-on."""
    return api(f"core/applications/{slug}/check_access/?for_user={user_pk(who)}")["passing"]


def view(who):
    found = api("core/applications/?only_with_launch_url=true&page_size=100", who=who)["results"]
    return {a["slug"] for a in found
            if a["launch_url"] and (re.search("https?://", a["launch_url"]) or "://" not in a["launch_url"])}


def check_views(label, sees=APPS):
    for who, shown in sees.items():
        check(f"{label}: tiles of {who}", view(who), shown)


def check_rules(provider):
    """Every group against every app: what Caddy is sent, and what Authentik itself allows."""
    for who, group in {"akadmin": "authentik Admins", **GROUPS}.items():
        claims = sends(provider, who)
        check(f"entitlements sent for {who}", set(claims.get("entitlements") or []), APPS[who])
        check(f"groups sent for {who}", group is None or group in claims.get("groups", []), True)
        check(f"apps Authentik lets {who} into", {slug for slug in ALL if may_open(slug, who)}, APPS[who])


def make_users():
    shell(f"""
from authentik.core.models import Group, Token, User
for who, key in {TOKENS!r}.items():
    user = User.objects.get_or_create(username=who, defaults={{"name": who}})[0]
    if {GROUPS!r}.get(who):
        user.ak_groups.add(Group.objects.get(name={GROUPS!r}[who]))
    Token.objects.update_or_create(identifier="tiles-check-" + who, defaults={{
        "user": user, "intent": "api", "key": key, "expiring": False}})
""")


def apps_pk(slug):
    return api(f"core/applications/{slug}/")["pk"]


def flow(slug):
    return api(f"flows/instances/{slug}/")["pk"]


def make_application(slug, name, provider_path, provider, **fields):
    pk = api(provider_path, "POST", {
        "name": f"{name} provider",
        "authorization_flow": wait("the default flows", lambda: flow("default-provider-authorization-implicit-consent")),
        "invalidation_flow": wait("the default flows", lambda: flow("default-provider-invalidation-flow")),
        **provider})["pk"]
    api("core/applications/", "POST", {"slug": slug, "name": name, "provider": pk, **fields})
    return pk


def embedded_outpost():
    return api("outposts/instances/?managed__iexact=goauthentik.io%2Foutposts%2Fembedded")["results"][0]


def main():
    say("first installation: the worker applies the blueprint, no admin has signed in")
    # The token does not exist yet, so the API cannot be asked.
    wait("the worker to apply the blueprints", lambda: subprocess.run(
        ["docker", "exec", "authentik-worker", "ak", "shell", "-c",
         "from authentik.blueprints.models import BlueprintInstance as B; import sys; "
         "sys.exit(0 if B.objects.filter(path__in=['custom/kovati-tiles.yaml', 'custom/kovati-rbac-groups.yaml', "
         "'system/bootstrap.yaml', 'system/providers-oauth2.yaml', 'system/providers-proxy.yaml'], "
         "status='successful').count() == 5 else 1)"],
        capture_output=True, timeout=300).returncode == 0)
    make_users()
    made = apps()
    check("the applications", set(made), ALL)
    check("no tile has a provider", {a["provider"] for a in made.values()}, {None})
    check("the Dashboard", (made["dashboard"]["name"], made["dashboard"]["meta_launch_url"],
                            made["dashboard"]["meta_icon"]),
          ("Dashboard", "https://ai.local/loadout/", "fa://fa-tachometer-alt"))
    check("the marker is cleared", {a["meta_publisher"] for a in made.values()}, {""})
    for slug in sorted(ADMIN_ONLY):
        check(f"bindings of {slug}", [row[1:4] for row in bindings(slug)],
              [("kovati-tiles-administrators", 10, True)])
    check_views("new", NO_RULES)
    tiles_script()
    check("no sign-in application yet: no rules", bound_names("grafana"), [])

    say("the sign-in application, made by hand as phase 13 describes")
    sign_in = make_application(
        "ai-workstation", "AI Workstation", "providers/proxy/",
        {"mode": "forward_domain", "external_host": "https://ai.local", "cookie_domain": "ai.local"},
        meta_launch_url="https://ai.local/")
    outpost = embedded_outpost()
    api(f"outposts/instances/{outpost['pk']}/", "PATCH", {"providers": [sign_in]})
    check("its tile is there before", "ai-workstation" in view("plain"), True)

    say("existing installation: an update changes the file, the worker applies it")
    worker_applies()
    one = apps()["ai-workstation"]
    check("the sign-in tile is hidden", (one["meta_launch_url"], one["name"]), ("blank://blank", "AI Workstation"))
    check("the sign-in application keeps its provider", one["provider"], sign_in)
    # as an admin who followed the SSO runbook before there were rules
    own = api("policies/bindings/", "POST", {"target": apps_pk("dify"), "group": group_pk("User"), "order": 0})["pk"]
    tiles_script()

    say("who may open which app")
    rules = entitlements()
    check("an entitlement per app", set(rules), ALL)
    check("its default groups", {name: rules[name][1] for name in ("open-webui", "n8n", "minio")},
          {"open-webui": ["Administrator", "Developer", "User", "authentik Admins"],
           "n8n": ["Administrator", "Developer", "authentik Admins"],
           "minio": ["Administrator", "authentik Admins"]})
    check("the applications ask the one policy", {slug: bound_names(slug) for slug in ALL - {"dify"}},
          {slug: ["kovati-app-access"] for slug in ALL - {"dify"}})
    check("an application with bindings of its own keeps them", bound_names("dify"), ["User"])
    api(f"policies/bindings/{own}/", "DELETE")
    tiles_script()
    check("without them it gets the rule", bound_names("dify"), ["kovati-app-access"])
    check_rules(sign_in)
    check_views("after the update")

    say("a second run changes nothing")
    before = apps(), bindings(), entitlements()
    tiles_script()
    worker_applies()
    check("applications", apps(), before[0])
    check("bindings", bindings(), before[1])
    check("entitlements", entitlements(), before[2])

    say("an admin's changes to who may open an app are followed, and stay")
    n8n, grafana = entitlements()["n8n"][0], entitlements()["grafana"][0]
    developer = [b["pk"] for b in bound_to(n8n) if b["group_obj"]["name"] == "Developer"][0]
    api(f"policies/bindings/{developer}/", "DELETE")
    api("policies/bindings/", "POST", {"target": grafana, "group": group_pk("User"), "order": 50})
    before = entitlements()
    tiles_script()
    worker_applies()
    check("entitlements", entitlements(), before)
    check("n8n is no longer a Developer's", (may_open("n8n", "developer"),
          "n8n" in sends(sign_in, "developer")["entitlements"]), (False, False))
    check("Grafana is a User's too", (may_open("grafana", "user"),
          "grafana" in sends(sign_in, "user")["entitlements"]), (True, True))

    say("an admin's changes stay")
    api("core/applications/grafana/", "PATCH", {"name": "Graphs", "group": "Mine",
                                                "meta_launch_url": "https://ai.local/grafana/d/gpu"})
    api(f"policies/bindings/{bindings('minio')[0][4]}/", "DELETE")
    api("core/applications/ai-workstation/", "PATCH", {"meta_launch_url": "https://ai.local/loadout/"})
    before = apps(), bindings()
    tiles_script()
    worker_applies()
    check("applications", apps(), before[0])
    check("bindings", bindings(), before[1])
    check("a removed binding stays removed: a plain user sees MinIO", "minio" in view("plain"), True)
    api("core/applications/ai-workstation/", "PATCH", {"meta_launch_url": "blank://blank"})

    say("DISABLED_SERVICES")
    before = apps()
    off = {"langfuse", "openhands", "grafana", "dify"}
    for who in TOKENS:
        view(who)  # Authentik now holds each list: it must not be what is shown next
    tiles_script("langfuse,openhands grafana dify-web")
    gone = {who: view(who) for who in TOKENS}
    for who, shown in gone.items():
        check(f"disabled tiles are not shown to {who}", shown & off, set())
    check("the other tiles are", gone["akadmin"], ALL - off)
    check("no application is removed", set(apps()), set(before))
    worker_applies()
    check("an update does not bring them back", view("akadmin"), ALL - off)
    tiles_script()
    check("taken out of the list: as before, the admin's address too", apps(), before)
    check("shown again", view("akadmin"), ALL)

    say("applications of the same slug made by hand, and a deleted tile")
    for slug in ("open-webui", "minio", "n8n"):
        api(f"core/applications/{slug}/", "DELETE")
    oauth = {"client_type": "confidential",
             "redirect_uris": [{"matching_mode": "strict", "url": "https://webui.ai.local/oauth/oidc/login/callback"}]}
    mine = make_application("open-webui", "My WebUI", "providers/oauth2/", oauth)
    console = make_application("minio", "My MinIO", "providers/oauth2/", oauth)
    before = apps()
    tiles_script()
    after = apps()
    for slug, pk in (("open-webui", mine), ("minio", console)):
        check(f"{slug} made by hand is left as it was", after[slug], before[slug])
        check(f"{slug} keeps its provider", after[slug]["provider"], pk)
        check(f"{slug} gets the rule", bound_names(slug), ["kovati-app-access"])
    check("the deleted tile is back", after["n8n"]["meta_launch_url"], "https://ai.local/n8n/")
    tiles_script("open-webui")
    check("hiding keeps the provider", apps()["open-webui"]["provider"], mine)
    tiles_script()
    check("showing it again: the same launch URL", apps()["open-webui"], before["open-webui"])

    say("sign-in")
    check("the sign-in application keeps its provider", apps()["ai-workstation"]["provider"], sign_in)
    check("the embedded outpost still serves it", embedded_outpost()["providers"], [sign_in])
    print("All checks passed.")


if __name__ == "__main__":
    sys.exit(main())
