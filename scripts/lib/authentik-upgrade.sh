#!/usr/bin/env bash
# Shared helper: the Authentik upgrade marker (#290).
#
# scripts/upgrade-authentik.sh writes AUTHENTIK_UPGRADE_IN_PROGRESS=<release> to
# docker/.env before it recreates authentik and authentik-worker on that release,
# and removes it only once that release has migrated the database and is healthy.
# While it is set, docker/.env's AUTHENTIK_TAG is the last release that came up,
# but the database may already be partly migrated to the next one: recreating
# Authentik from docker/.env would run an older Authentik against it. update.sh,
# start-all.sh, deploy-phase13.sh and the loadout-manager (api/authentik_upgrade.py,
# same key: Update stack, rollback, service start, restart, secret rotation) refuse
# to (re)create or start authentik and authentik-worker while it is set.
#
# Usage: source "$REPO_ROOT/scripts/lib/authentik-upgrade.sh"
#        v=$(authentik_upgrade_marker "$REPO_ROOT/docker/.env")   # empty: not set
#        authentik_upgrade_help "$v"                              # the instructions, on stdout

AUTHENTIK_UPGRADE_KEY=AUTHENTIK_UPGRADE_IN_PROGRESS

authentik_upgrade_marker() {   # <env file>: the release named by the marker, or nothing
    local line
    [ -f "$1" ] || return 0
    line=$(grep -E "^${AUTHENTIK_UPGRADE_KEY}=" "$1" | tail -n1) || true
    line="${line#*=}"
    line="${line%$'\r'}"
    line="${line#\"}"; line="${line%\"}"
    printf '%s' "$line"
}

authentik_upgrade_help() {     # <release>
    cat <<EOF
The Authentik upgrade to $1 did not finish ($AUTHENTIK_UPGRADE_KEY=$1 in docker/.env).
authentik and authentik-worker are not (re)created: the database may be partly
migrated to $1, and an older Authentik must not run against it.
  - If $1 is still migrating: wait until 'docker inspect -f {{.State.Health.Status}} authentik'
    says healthy, then run: bash scripts/upgrade-authentik.sh   (it continues from there)
  - If $1 failed: restore the database dump upgrade-authentik.sh printed (CHANGELOG,
    Authentik upgrade note, rollback), then run: bash scripts/upgrade-authentik.sh --clear-marker
EOF
}
