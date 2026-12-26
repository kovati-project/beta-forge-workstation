#!/usr/bin/env bash
# Shared helper (#579): does an app still wait for its first user, who then owns it, and
# does the Loadout Manager API answer without a key?
#
# Used by healthcheck.sh and predeploy-check.sh. Read-only: only GET requests to the
# apps' own public status endpoints, without credentials. No account is created and no
# answer is printed.
#
# Usage: source "$REPO_ROOT/scripts/lib/first-owner.sh"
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
