#!/usr/bin/env bash
# Shared helper: do the Postgres app roles accept the passwords in docker/.env (#475)?
# Postgres runs configs/postgres/init.sql (and reads POSTGRES_PASSWORD) only when a
# data directory is first created, so a later change of docker/.env leaves the roles
# as they were and nothing but the consumer's own log says so (Langfuse: P1000).
#
# Used by healthcheck.sh, predeploy-check.sh and
# `init-secrets.sh --sync-db-role-passwords`. A password is only ever passed on
# stdin, never as an argument, and is never printed.
#
# Usage: source "$REPO_ROOT/scripts/lib/db-roles.sh"

# shellcheck source=optional-services.sh
source "$(dirname "${BASH_SOURCE[0]}")/optional-services.sh"  # service_disabled

# <container> <admin role> <app role> <docker/.env key> <service that logs in as it; - = none>
# DIFY_DB_PASSWORD is in two places: the (unused) role in the shared postgres and the
# superuser of dify-db, which is the one Dify connects to.
# Keep in step with db_roles in loadout-manager/config.py (a test checks it).
DB_ROLE_ROWS="postgres admin langfuse LANGFUSE_DB_PASSWORD langfuse
postgres admin n8n N8N_DB_PASSWORD -
postgres admin dify DIFY_DB_PASSWORD -
dify-db dify dify DIFY_DB_PASSWORD dify-api"

# db_role_is_used SERVICE: does a service this host runs log in with the role?
db_role_is_used() { [[ "$1" != - ]] && ! service_disabled "$1"; }

# db_role_env_value FILE KEY: what compose takes from the last `KEY=` line: CR,
# surrounding quotes and a trailing ` # comment` removed. Anything this does not
# interpret ($, escapes) is left in and fails db_role_password_readable.
db_role_env_value() {
    local value quote
    value=$(sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$2[[:space:]]*=//p" "$1" | tail -n 1)
    value=${value%$'\r'}
    value=${value#"${value%%[![:space:]]*}"}
    case "$value" in
        \"*\"*|\'*\'*)
            quote=${value:0:1}
            value=${value:1}
            value=${value%%"$quote"*} ;;
        *)
            value=${value%%[[:space:]]#*}
            value=${value%"${value##*[![:space:]]}"} ;;
    esac
    printf '%s' "$value"
}

# The characters init-secrets.sh accepts for these passwords: safe inside a SQL
# literal and a postgresql:// URL, and the same however compose reads the line.
db_role_password_readable() { [[ "$1" =~ ^[A-Za-z0-9._~-]+$ ]]; }

# Runs inside the database container. It connects to the container's own network
# address: the image's pg_hba.conf trusts the socket and 127.0.0.1, where any
# password "works". PGREQUIREAUTH (libpq 16+) makes psql fail instead of report
# success if the server never asked for the password.
# shellcheck disable=SC2016  # expanded by the shell in the container, not here
_DB_ROLE_PROBE='IFS= read -r PGPASSWORD || exit 3
ip=$(hostname -i | tr " " "\n" | grep -v -e "^127\." -e ":" | head -n 1)
[ -n "$ip" ] || { echo "no network address" >&2; exit 4; }
export PGPASSWORD PGCONNECT_TIMEOUT=5 PGREQUIREAUTH=password,md5,scram-sha-256
exec psql -X -w -h "$ip" -U "$1" -d postgres -Atqc "SELECT 1"'

# db_role_probe CONTAINER ROLE PASSWORD: ok | rejected | no-auth | error
db_role_probe() {
    local out rc=0
    out=$(docker exec -i "$1" sh -c "$_DB_ROLE_PROBE" sh "$2" 2>&1 < <(printf '%s\n' "$3")) || rc=$?
    if (( rc == 0 )); then echo ok
    elif [[ "$out" == *"password authentication failed"* ]]; then echo rejected
    elif [[ "$out" == *"authentication method requirement"* ]]; then echo no-auth
    else echo error
    fi
}

# db_role_state ENV_FILE CONTAINER ROLE KEY:
#   absent | stopped (the container) | no-env | unset | unreadable (docker/.env)
#   | ok | rejected | no-auth | error (the login)
db_role_state() {
    local running password
    running=$(docker inspect -f '{{.State.Running}}' "$2" 2>/dev/null) || { echo absent; return 0; }
    [[ "$running" == true ]] || { echo stopped; return 0; }
    [[ -r "$1" ]] || { echo no-env; return 0; }
    password=$(db_role_env_value "$1" "$4")
    [[ -n "$password" ]] || { echo unset; return 0; }
    db_role_password_readable "$password" || { echo unreadable; return 0; }
    db_role_probe "$2" "$3" "$password"
}

# db_role_reason STATE KEY: one line for a state other than ok
db_role_reason() {
    case "$1" in
        rejected)   echo "$2 does not authenticate (wrong password, or no such role)" ;;
        unset)      echo "$2 is not set in docker/.env" ;;
        unreadable) echo "not tested: $2 has characters other than A-Z a-z 0-9 . _ ~ -" ;;
        no-env)     echo "not tested: docker/.env is not readable" ;;
        no-auth)    echo "not tested: the server asked for no password on its network address" ;;
        *)          echo "not tested: could not connect (see docker logs)" ;;
    esac
}

# db_role_alter_statement CONTAINER ADMIN ROLE: the statement that puts the role's
# current password hash back; prints nothing when there is no such role. The output
# holds a password hash: write it to a 0600 file only.
db_role_alter_statement() {
    docker exec -i "$1" psql -X -q -At -U "$2" -d postgres -v ON_ERROR_STOP=1 -v "role=$3" 2>/dev/null \
        < <(printf '%s\n' "SELECT format('ALTER ROLE %I PASSWORD %L;', rolname, rolpassword) FROM pg_authid WHERE rolname = :'role';")
}

# db_role_set_password CONTAINER ADMIN ROLE PASSWORD
# The SET lines keep the statement, which holds the password, out of the server
# log even if it fails; psql's own output (it echoes a failing line) is dropped.
db_role_set_password() {
    db_role_password_readable "$4" || return 1
    docker exec -i "$1" psql -X -q -U "$2" -d postgres -v ON_ERROR_STOP=1 -v "role=$3" >/dev/null 2>&1 \
        < <(printf '%s\n' \
            "SET log_statement = 'none';" \
            "SET log_min_error_statement = 'panic';" \
            "SET log_min_duration_statement = -1;" \
            "\\set pw '$4'" \
            "ALTER ROLE :\"role\" PASSWORD :'pw';")
}
