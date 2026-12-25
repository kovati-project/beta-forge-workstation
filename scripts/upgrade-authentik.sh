#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Upgrade Authentik one release family at a time (#290).
#
# Authentik's database migrations are one-way, and upstream only supports
# upgrading through every release family in turn (2025.2 -> 2025.4 -> ... ->
# 2026.11), each at its latest patch. From 2026.8 on, Authentik refuses to start
# on a database that skipped a family. This script:
#
#   1. reads the version the database was last migrated to (authentik_version_history);
#   2. checks what the later releases need before their migrations run: no
#      duplicate group names (2025.12), a UTF8 database (2025.8), no leftover
#      tenant schemas (2026.11);
#   3. dumps the Authentik database (pg_dump -Fc) to BACKUP_ROOT, and stops if
#      that fails or the dump is empty;
#   4. for each family after the current one: recreates authentik and
#      authentik-worker on that tag (--no-deps), waits until the database records
#      that version and the server is healthy, and only then writes
#      AUTHENTIK_TAG=<that version> to docker/.env. On a failure it stops, leaves
#      docker/.env on the last release that came up, and prints the restore steps.
#
# This script is the only thing that changes AUTHENTIK_TAG. update.sh, start-all.sh
# and Update stack use whatever docker/.env says, and docker/compose.auth.yml
# defaults to 2025.2.4 (the version deployed before this script existed) when the
# line is missing, so none of them can move Authentik across a release family.
# A rerun starts from the version the database records, which is the persisted
# tag unless a step finished after a timeout (then that tag is persisted first).
#
# Before each step it also writes AUTHENTIK_UPGRADE_IN_PROGRESS=<release> to
# docker/.env, and removes it only once that release is healthy. While it is set,
# update.sh, start-all.sh and Update stack refuse to (re)create authentik and
# authentik-worker (scripts/lib/authentik-upgrade.sh): the database may already be
# partly migrated past AUTHENTIK_TAG. A rerun clears it once the server is healthy
# on the version the database records; after a restore, --clear-marker does.
#
# There is no downgrade. Rolling back means restoring the dump from step 3 and
# setting AUTHENTIK_TAG back (printed on any failure).
#
# Usage: bash scripts/upgrade-authentik.sh [--dry-run] [--to VERSION]
#        bash scripts/upgrade-authentik.sh --clear-marker
#   --dry-run      print the current version, the checks and the steps; change nothing
#   --to VERSION   stop at this release in the chain (default: the last one)
#   --clear-marker only remove AUTHENTIK_UPGRADE_IN_PROGRESS from docker/.env, after
#                  the database dump was restored and AUTHENTIK_TAG set back
# Environment:
#   BACKUP_ROOT    where the dump goes (default /data/backups)
#   HOP_TIMEOUT    seconds to wait for each release to migrate and turn healthy (default 1800)
# Exit: 0 done (or nothing to do), 1 a check or a step failed, 2 usage

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$REPO_ROOT/docker/.env"
AUTH_COMPOSE="$REPO_ROOT/docker/compose.auth.yml"
BACKUP_ROOT="${BACKUP_ROOT:-/data/backups}"
HOP_TIMEOUT="${HOP_TIMEOUT:-1800}"
PG_CONTAINER=authentik-postgres
# shellcheck source=lib/authentik-upgrade.sh
source "$REPO_ROOT/scripts/lib/authentik-upgrade.sh"   # AUTHENTIK_UPGRADE_KEY

# The latest patch of every release family from the one the host ran (2025.2)
# to the target. The first entry is docker/compose.auth.yml's default for a
# docker/.env without AUTHENTIK_TAG (tests check both ends).
CHAIN=(2025.2.4 2025.4.4 2025.6.4 2025.8.6 2025.10.4 2025.12.6 2026.2.7 2026.5.10 2026.8.7 2026.11.1)

log()  { echo "[upgrade-authentik] $*"; }
err()  { echo "[upgrade-authentik] ERROR: $*" >&2; }

DRY_RUN=0
CLEAR_MARKER=0
TARGET="${CHAIN[${#CHAIN[@]}-1]}"
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1 ;;
        --clear-marker) CLEAR_MARKER=1 ;;
        --to)      [ $# -ge 2 ] || { echo "usage: bash $0 [--dry-run] [--to VERSION]" >&2; exit 2; }
                   TARGET=$2; shift ;;
        -h|--help) sed -n '3,50p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)         echo "usage: bash $0 [--dry-run] [--to VERSION]" >&2; exit 2 ;;
    esac
    shift
done
grep -qxF "$TARGET" < <(printf '%s\n' "${CHAIN[@]}") \
    || { err "--to $TARGET is not in the chain: ${CHAIN[*]}"; exit 2; }

psql_q() {   # psql_q <sql>: one value per line, no headers
    docker exec "$PG_CONTAINER" psql -U authentik -d authentik -tAq -c "$1"
}
family() { local IFS=.; set -- $1; echo "$1.$2"; }   # 2025.12.6 -> 2025.12
version_lt() { [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -n1)" = "$1" ]; }

# set_env <key> <value>: one key in docker/.env, rewritten through the same inode
# like init-secrets.sh does (loadout-manager bind-mounts this one file; the
# file's mode is kept too); every other line is kept as is.
set_env() {
    local content
    content="$(cat "$ENV_FILE"; printf x)"; content="${content%x}"
    if grep -qE "^$1=" "$ENV_FILE"; then
        content="$(printf '%s' "$content" | sed -E "s|^$1=.*\$|$1=$2|"; printf x)"
        content="${content%x}"
    else
        [[ -z "$content" || "$content" == *$'\n' ]] || content+=$'\n'
        content+="$1=$2"$'\n'
    fi
    printf '%s' "$content" > "$ENV_FILE"
}
# del_env <key>: remove the key's lines, same inode and mode
del_env() {
    local content
    grep -qE "^$1=" "$ENV_FILE" || return 0
    content="$(grep -vE "^$1=" "$ENV_FILE"; printf x)"; content="${content%x}"
    printf '%s' "$content" > "$ENV_FILE"
}
set_tag() { set_env AUTHENTIK_TAG "$1"; }

restore_help() {   # restore_help <dump> <version the dump was taken on>
    cat >&2 <<EOF

To roll back, restore the dump taken before the upgrade (there is no downgrade):
  docker compose -f docker/compose.auth.yml stop authentik authentik-worker
  docker exec $PG_CONTAINER psql -U authentik -d postgres -c 'DROP DATABASE authentik' -c 'CREATE DATABASE authentik OWNER authentik'
  docker exec -i $PG_CONTAINER pg_restore -U authentik -d authentik --no-owner < $1
  set AUTHENTIK_TAG=$2 in docker/.env
  bash scripts/upgrade-authentik.sh --clear-marker
  docker compose -f docker/compose.auth.yml up -d --no-deps authentik authentik-worker
EOF
}

# ── preconditions ────────────────────────────────────────────────────────────
[ -f "$ENV_FILE" ] || { err "$ENV_FILE not found"; exit 1; }
MARKER=$(authentik_upgrade_marker "$ENV_FILE")
if (( CLEAR_MARKER )); then
    if [ -z "$MARKER" ]; then log "no $AUTHENTIK_UPGRADE_KEY in docker/.env; nothing to clear"; exit 0; fi
    del_env "$AUTHENTIK_UPGRADE_KEY"
    log "removed $AUTHENTIK_UPGRADE_KEY=$MARKER from docker/.env. update.sh, start-all.sh and Update stack"
    log "now recreate Authentik on AUTHENTIK_TAG=$(grep -E '^AUTHENTIK_TAG=' "$ENV_FILE" | tail -n1 | cut -d= -f2-): only right after the database dump was restored."
    exit 0
fi
[ -f "$AUTH_COMPOSE" ] || { err "$AUTH_COMPOSE not found"; exit 1; }
[ "$(docker inspect -f '{{.State.Running}}' "$PG_CONTAINER" 2>/dev/null)" = "true" ] \
    || { err "$PG_CONTAINER is not running; start it first: docker compose -f docker/compose.auth.yml up -d postgres"; exit 1; }

CURRENT=$(psql_q "SELECT version FROM authentik_version_history ORDER BY timestamp DESC LIMIT 1" 2>/dev/null | head -n1 | tr -d '[:space:]')
[ -n "$CURRENT" ] || { err "cannot read the Authentik version from the database (authentik_version_history)"; exit 1; }
log "database is at Authentik $CURRENT; docker/.env has AUTHENTIK_TAG=$(grep -E '^AUTHENTIK_TAG=' "$ENV_FILE" | tail -n1 | cut -d= -f2-)"

# Start only from a server that is up on the version the database records. The
# database records a version before that version's migrations run, so after a
# failed step it already names the release that failed; continuing from there
# would skip that release's migrations.
RUNNING_IMAGE=$(docker inspect -f '{{.Config.Image}}' authentik 2>/dev/null)
RUNNING_HEALTH=$(docker inspect -f '{{.State.Health.Status}}' authentik 2>/dev/null)
if [ "${RUNNING_IMAGE##*:}" != "$CURRENT" ] || [ "$RUNNING_HEALTH" != "healthy" ]; then
    err "the authentik container is not up and healthy on $CURRENT (image: ${RUNNING_IMAGE:-none}, health: ${RUNNING_HEALTH:-none})."
    err "If a step is still migrating, wait until it is healthy and run this again. If a step failed, restore the backup taken before it (see CHANGELOG) instead."
    exit 1
fi

# Healthy on the version the database records: a step that was in progress either
# finished (late) or never started a new container, so the marker can go.
if [ -n "$MARKER" ] && (( ! DRY_RUN )); then
    del_env "$AUTHENTIK_UPGRADE_KEY"
    log "cleared $AUTHENTIK_UPGRADE_KEY=$MARKER: Authentik is healthy on $CURRENT"
fi

# The server is healthy on CURRENT, so CURRENT is a finished step: make docker/.env
# say so (a missing line, or a step that finished after this script timed out).
ENV_TAG=$(grep -E '^AUTHENTIK_TAG=' "$ENV_FILE" | tail -n1 | cut -d= -f2-)
if [ "$ENV_TAG" != "$CURRENT" ] && (( ! DRY_RUN )); then
    set_tag "$CURRENT"
    log "docker/.env had AUTHENTIK_TAG=${ENV_TAG:-<unset>}; set to $CURRENT, the version that is running"
fi

if version_lt "$(family "$CURRENT").0" "$(family "${CHAIN[0]}").0"; then
    err "Authentik $CURRENT is older than this script's chain (${CHAIN[0]} onward); upgrade it to ${CHAIN[0]} by hand first"
    exit 1
fi
if version_lt "$TARGET" "$CURRENT" ; then
    err "the database is at $CURRENT, newer than the target $TARGET; there is no downgrade"
    exit 1
fi

# Each family after the current one, at its latest patch; the current family's
# latest patch first when the database is on an older one (upstream's order).
HOPS=()
for v in "${CHAIN[@]}"; do
    version_lt "$CURRENT" "$v" || continue
    version_lt "$TARGET" "$v" && break
    HOPS+=("$v")
done
if [ ${#HOPS[@]} -eq 0 ]; then
    log "already at $CURRENT; nothing to do"
    exit 0
fi
log "steps: ${HOPS[*]}"

# ── checks the later migrations need ─────────────────────────────────────────
fail=0
dups=$(psql_q "SELECT name FROM authentik_core_group GROUP BY name HAVING count(*) > 1 ORDER BY name")
if [ -n "$dups" ]; then
    err "duplicate group names (2025.12 makes names unique and its migration fails on these); rename them first:"
    printf '  %s\n' $dups >&2
    fail=1
fi
enc=$(psql_q "SHOW server_encoding" | tr -d '[:space:]')
if [ "$enc" != "UTF8" ]; then
    err "the database encoding is '$enc'; Authentik 2025.8+ needs UTF8 (dump, re-create with ENCODING 'UTF8', restore)"
    fail=1
fi
tenants=$(psql_q "SELECT nspname FROM pg_catalog.pg_namespace WHERE nspname LIKE 't\\_%'")
if [ -n "$tenants" ]; then
    err "tenant schemas exist ($(echo $tenants)); 2026.11 removed multi-tenancy and refuses to migrate them"
    fail=1
fi
[ "$fail" = 0 ] || exit 1
log "checks passed: unique group names, UTF8 database, no tenant schemas"

STAMP=$(date +%Y%m%d-%H%M%S)
DUMP="$BACKUP_ROOT/authentik-upgrade-$STAMP/authentik-$CURRENT.dump"
if (( DRY_RUN )); then
    log "dry run: would dump the database to $DUMP, then set AUTHENTIK_TAG and recreate authentik + authentik-worker for: ${HOPS[*]}"
    exit 0
fi

# ── backup ───────────────────────────────────────────────────────────────────
mkdir -p "$(dirname "$DUMP")" && chmod 700 "$(dirname "$DUMP")" \
    || { err "cannot create $(dirname "$DUMP")"; exit 1; }
log "dumping the Authentik database to $DUMP"
if ! (umask 077; docker exec "$PG_CONTAINER" pg_dump -U authentik -Fc authentik > "$DUMP") || [ ! -s "$DUMP" ]; then
    err "pg_dump failed or wrote nothing; nothing was upgraded"
    exit 1
fi
log "backup written ($(wc -c < "$DUMP") bytes). Keep it until the upgraded Authentik has been checked."
OLD_TAG=$CURRENT
OLD_STEP=$CURRENT

# ── one family at a time ─────────────────────────────────────────────────────
for v in "${HOPS[@]}"; do
    log "── $v: recreating authentik + authentik-worker"
    # The shell variable wins over docker/.env for this one command; docker/.env
    # keeps the last release that came up until this one has.
    set_env "$AUTHENTIK_UPGRADE_KEY" "$v"
    if ! AUTHENTIK_TAG="$v" docker compose -f "$AUTH_COMPOSE" up -d --no-deps authentik authentik-worker; then
        err "docker compose up failed for $v"
        restore_help "$DUMP" "$OLD_TAG"
        exit 1
    fi
    waited=0
    until [ "$(psql_q "SELECT version FROM authentik_version_history ORDER BY timestamp DESC LIMIT 1" 2>/dev/null | head -n1 | tr -d '[:space:]')" = "$v" ] \
          && [ "$(docker inspect -f '{{.State.Health.Status}}' authentik 2>/dev/null)" = "healthy" ]; do
        if (( waited >= HOP_TIMEOUT )); then
            err "$v did not finish migrating and turn healthy within ${HOP_TIMEOUT}s. Last server log lines:"
            docker logs --tail 40 authentik >&2 2>&1 || true
            err "docker/.env still has AUTHENTIK_TAG=$OLD_STEP (the last release that came up). If the logs show $v still migrating, wait until authentik is healthy, then run this script again to continue. If $v failed, restore the backup:"
            restore_help "$DUMP" "$OLD_TAG"
            exit 1
        fi
        sleep 10
        waited=$(( waited + 10 ))
    done
    set_tag "$v"
    del_env "$AUTHENTIK_UPGRADE_KEY"
    OLD_STEP=$v
    log "$v is migrated and healthy; docker/.env now has AUTHENTIK_TAG=$v"
done

log "done: Authentik $TARGET. Next (see CHANGELOG, upgrade notes):"
log "  - System > Settings: Base URL is https://auth.ai.local (or your AUTHENTIK_BASE_URL)"
log "  - sign in through https://ai.local and open a forward-auth app; Loadout Manager > Admin lists users"
log "  - Directory > Roles > authentik Read-only: members can now open the Admin interface"
log "  - optional: docker exec $PG_CONTAINER psql -U authentik -d authentik -c 'ANALYZE;'"
