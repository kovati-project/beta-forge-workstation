#!/usr/bin/env bash
# Shared helper (#579): does an app still wait for its first user, who then owns it, and
# does the Loadout Manager API answer without a key?
#
# Used by healthcheck.sh and predeploy-check.sh. Read-only: GET requests to the apps' own
# public status endpoints, without credentials, and for Authentik SELECT queries on its
# database. No account is created and no answer is printed.
#
# Usage: source "$REPO_ROOT/scripts/lib/first-owner.sh"   # after lib/docker-limit.sh
#        first_owner_rows | while IFS='|' read -r state name note; do ...; done

FIRST_OWNER_DOC="docs/troubleshooting-runbook.md, \"An App Has No Owner, or the API Needs No Key\""

_first_owner_running() {
    [[ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" == true ]]
}

# _first_owner_app NAME CONTAINER URL OPEN CLAIMED [RISK]: one row. OPEN and CLAIMED are
# the texts, without spaces, that the answer holds in that state. OPEN is looked for
# first. RISK: what an unclaimed app means, when not the usual.
_first_owner_app() {
    local name=$1 url=$3 open=$4 claimed=$5 answer code body
    local risk=${6:-whoever opens it first becomes its owner}
    _first_owner_running "$2" || { echo "skipped|$name|not running"; return 0; }
    answer=$(curl -s --max-time 10 -w '\n%{http_code}' "$url" 2>/dev/null) || true   # the callers may run under set -e
    code=${answer##*$'\n'}
    body=$(tr -d '[:space:]' <<<"${answer%$'\n'*}")
    if [[ "$code" != 200 ]]; then
        echo "unknown|$name|cannot tell whether it has an owner (HTTP ${code:-000} from $url)"
    elif [[ "$body" == *"$open"* ]]; then
        echo "open|$name|has no owner account yet: $risk"
    elif [[ "$body" == *"$claimed"* ]]; then
        echo "ok|$name|has an owner account"
    else
        echo "unknown|$name|cannot tell whether it has an owner (unexpected answer from $url)"
    fi
}

# Authentik (phase 13) is asked through its database, reading only; no request goes to
# Authentik itself. The query answers one word, never a password or its hash:
#   ok    akadmin or a member of a superuser group is active and has a password
#   open  akadmin is active, has no password and never signed in, and no other person's
#         account is active
# Anything else is "unknown". Releases keep passwords and group members in different
# tables, so a first query asks which, and which page creates the account. The tables and
# columns were read in the source of 2025.2.4 to 2026.11.1; check them when AUTHENTIK_TAG
# moves (a test fails then).
# statement_timeout ends a query that waits, as on a table lock. A psql that cannot connect,
# or hangs before the query, is ended after 10 s (less with a lower DOCKER_CALL_TIMEOUT).
# Both make the row "unknown"; neither ends the whole check, as a docker call that reaches
# the limit of lib/docker-limit.sh otherwise does (DOCKER_SOFT).
_first_owner_authentik_query() {
    local DOCKER_LIMIT=$(( DOCKER_LIMIT < 10 ? DOCKER_LIMIT : 10 )) DOCKER_SOFT=1
    docker exec -e 'PGOPTIONS=-c statement_timeout=5000' authentik-postgres \
        psql -X -w -U authentik -d authentik -Atqc "$1" 2>/dev/null
}

_first_owner_authentik() {
    local name=Authentik layout="" answer="" users members page
    _first_owner_running authentik || { echo "skipped|$name|not running"; return 0; }
    # 0011_password_devices moved the passwords, 0058_setup added /setup. The callers may
    # run under set -e.
    layout=$(_first_owner_authentik_query "
        SELECT CASE WHEN EXISTS (SELECT 1 FROM django_migrations
                WHERE app = 'authentik_stages_password' AND name = '0011_password_devices')
            THEN 'device' ELSE 'column' END
        || ' ' || CASE WHEN to_regclass('authentik_core_user_ak_groups') IS NOT NULL
            THEN 'authentik_core_user_ak_groups' ELSE 'authentik_core_user_groups' END
        || ' ' || CASE WHEN EXISTS (SELECT 1 FROM django_migrations
                WHERE app = 'authentik_core' AND name = '0058_setup')
            THEN '/setup' ELSE '/if/flow/initial-setup/' END") || layout=""
    if [[ "$layout" =~ ^(column|device)\ (authentik_core_user(_ak)?_groups)\ (/setup|/if/flow/initial-setup/)$ ]]; then
        members=${BASH_REMATCH[2]} page=${BASH_REMATCH[4]}
        if [[ "${BASH_REMATCH[1]}" == column ]]; then
            users="SELECT id, username, type, is_active, last_login, password AS pw
                FROM authentik_core_user"
        else
            users="SELECT u.id, u.username, u.type, u.is_active, u.last_login,
                    coalesce(d.password, '') AS pw
                FROM authentik_core_user u
                LEFT JOIN authentik_stages_password_passworddevice d ON d.user_id = u.id"
        fi
        # A password that starts with "!" or is empty cannot be used (Django).
        answer=$(_first_owner_authentik_query "
            WITH u AS ($users)
            SELECT CASE
                WHEN EXISTS (SELECT 1 FROM u
                    WHERE is_active AND pw <> '' AND pw NOT LIKE '!%'
                    AND (username = 'akadmin' OR id IN (SELECT m.user_id FROM $members m
                        JOIN authentik_core_group g ON g.group_uuid = m.group_id
                        WHERE g.is_superuser)))
                THEN 'ok'
                WHEN EXISTS (SELECT 1 FROM u
                    WHERE username = 'akadmin' AND is_active AND last_login IS NULL
                    AND (pw = '' OR pw LIKE '!%'))
                AND NOT EXISTS (SELECT 1 FROM u
                    WHERE is_active AND username NOT IN ('akadmin', 'AnonymousUser')
                    AND (type IN ('internal', 'external') OR (pw <> '' AND pw NOT LIKE '!%')))
                THEN 'open'
            END") || answer=""
    fi
    case "$answer" in
        open) echo "open|$name|has no owner account yet: create it at http://${WORKSTATION_HOST:-<WORKSTATION_HOST>}:9080$page" ;;
        ok)   echo "ok|$name|has an owner account" ;;
        *)    echo "unknown|$name|cannot tell whether it has an owner (no clear answer from its database)" ;;
    esac
}

# GET /schedule needs a key once LOADOUT_REQUIRE_AUTH is on (loadout-manager/api/access.py;
# /status and /health stay open). Its answer is dropped. A 503 (the schedule file cannot
# be read) comes from the route, so the request got past the check.
_first_owner_api() {
    local name="Loadout Manager API" code
    _first_owner_running loadout-manager || { echo "skipped|$name|not running"; return 0; }
    code=$(curl -s --max-time 10 -o /dev/null -w '%{http_code}' http://localhost:8800/schedule 2>/dev/null) || true
    case "$code" in
        200|503) echo "open|$name|answers without a key: whoever reaches port 8800 controls the workstation" ;;
        401) echo "ok|$name|needs a key or a sign-in" ;;
        *)   echo "unknown|$name|cannot tell whether it needs a key (HTTP ${code:-000} from GET /schedule)" ;;
    esac
}

# Rows "<state>|<name>|<note>"; state is ok, open, unknown or skipped (not running).
first_owner_rows() {
    _first_owner_authentik
    _first_owner_app n8n n8n http://localhost:5678/rest/settings \
        '"showSetupOnFirstLoad":true' '"showSetupOnFirstLoad":false'
    # Open WebUI has no field for "claimed": "onboarding" is there only while it has no
    # user, and "status":true always is. If an update renames "onboarding", an unclaimed
    # app would pass here, so check it when OPEN_WEBUI_TAG moves (a test fails then).
    _first_owner_app "Open WebUI" open-webui http://localhost:3000/api/config \
        '"onboarding":true' '"status":true'
    _first_owner_app Dify dify-api http://localhost:5001/console/api/setup \
        '"step":"not_started"' '"step":"finished"' \
        "whoever opens it first becomes its owner, unless DIFY_INIT_PASSWORD was set when it started"
    _first_owner_api
}
