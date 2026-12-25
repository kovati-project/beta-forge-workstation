#!/usr/bin/env bash
# Shared helper: which containers hold a database. They are never recreated by
# update.sh, start-all.sh or the systemd unit (#233, #406): a new image or
# definition is applied by hand, after a backup.
#
# Usage: source "$REPO_ROOT/scripts/lib/databases.sh"

# Database containers, as <compose file>:<compose service>.
# Keep in step with REPORT_ONLY in loadout-manager/api/stack.py (a test checks it).
# The systemd unit stops these files' stacks with `stop`, not `down` (tests check it).
DB_SERVICES=" compose.storage.yml:postgres compose.storage.yml:qdrant \
 compose.auth.yml:postgres compose.agentic.yml:dify-db "
is_db_service() { [[ "$DB_SERVICES" == *" $1:$2 "* ]]; }   # <compose file> <service>

# The container name of a compose service; it differs from the service name only
# in compose.auth.yml (`postgres` is also the shared database's container name).
container_of() { # <compose file> <service>
    case "$1:$2" in
        compose.auth.yml:postgres) echo authentik-postgres ;;
        compose.auth.yml:redis)    echo authentik-redis ;;
        *)                         echo "$2" ;;
    esac
}
