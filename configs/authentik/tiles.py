"""Run by scripts/authentik-tiles.sh with `ak shell` in the authentik-worker (#1149).

Applies the tiles blueprint, then hides the tiles of the apps in KOVATI_DISABLED
(compose service names, space separated) and shows again those it hid before.
A tile is hidden by its launch URL, which Authentik's page leaves out when it is a
blank:// one; the application, its provider and its bindings stay. The old URL is
kept behind HIDDEN, written without "://": with "http://" anywhere in it the page
would show the tile.
"""

import time

from django.core.cache import cache

from authentik.blueprints.models import BlueprintInstance
from authentik.blueprints.v1.importer import Importer
from authentik.core.api.applications import user_app_cache_key
from authentik.core.models import Application

BLUEPRINT = "custom/kovati-tiles.yaml"
HIDDEN = "blank://blank#hidden-by-authentik-tiles="
# compose services whose tile has another slug
SLUGS = {"loadout-manager": "dashboard", "dify-web": "dify", "dify-api": "dify"}


def apply_blueprint():
    # The worker may be applying the same file, as on a first start: then one of
    # the two fails and is tried again.
    for attempt in range(3):
        importer = Importer.from_string(BlueprintInstance(path=BLUEPRINT).retrieve())
        valid, logs = importer.validate()
        if valid and importer.apply():
            return
        if attempt < 2:
            time.sleep(10)
    for log in logs:
        print(f"tiles: {log.event}")
    raise SystemExit(f"tiles: Authentik did not apply {BLUEPRINT} (see docker logs authentik-worker)")


def hide_disabled(disabled):
    off = {SLUGS.get(service, service) for service in disabled}
    for app in Application.objects.all():
        url = app.meta_launch_url
        if app.slug in off and not url.startswith("blank://"):
            app.meta_launch_url = HIDDEN + url.replace("://", "|")
            print(f"tiles: {app.slug} is in DISABLED_SERVICES: tile hidden")
        elif app.slug not in off and url.startswith(HIDDEN):
            app.meta_launch_url = url[len(HIDDEN):].replace("|", "://")
            print(f"tiles: {app.slug}: tile shown again")
        else:
            continue
        app.save(update_fields=["meta_launch_url"])
    # Authentik keeps each user's list for a day and does not drop it for this change
    cache.delete_many(cache.keys(user_app_cache_key("*")))


def main(disabled):
    apply_blueprint()
    hide_disabled(disabled)
    print("tiles: up to date")
