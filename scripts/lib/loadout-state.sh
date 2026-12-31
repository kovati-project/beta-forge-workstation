#!/usr/bin/env bash
# Shared helpers: ask the loadout-manager which GPU loadout is active, and
# re-activate it. Scripts that start containers use this so they never put a
# GPU service on top of the loadout that is serving (#123).
#
# Source of truth, in order:
#   1. GET $LOADOUT_API/status          (the running manager; includes the
#                                         profile it restored from state.json)
#   2. $LOADOUT_STATE_FILE               (state.json, default
#                                         /data/loadout-manager/state.json) when
#                                         the manager is not reachable
#
# Env knobs:
#   LOADOUT_API         default http://localhost:8800
#   LOADOUT_STATE_FILE  default /data/loadout-manager/state.json
#   LOADOUT_API_KEY     optional; sent as a Bearer token on POSTs (needed when
#                       LOADOUT_REQUIRE_AUTH or appliance mode is on) and on
#                       GET /status (needed in appliance mode, KOVATI_OS_MODE).
#                       loadout_load_api_key reads it from docker/.env when it is
#                       not in the environment.
#                       It is handed to curl on stdin, never on its command
#                       line, where `ps` would show it to every local user.
#
# Usage: source "$REPO_ROOT/scripts/lib/loadout-state.sh"
#
# The JSON is parsed with sed and awk on purpose: no jq or python3 dependency.
# Both /status (FastAPI) and state.json (json.dump) are flat enough for it.

# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"   # env_file_value

LOADOUT_API="${LOADOUT_API:-http://localhost:8800}"
LOADOUT_STATE_FILE="${LOADOUT_STATE_FILE:-/data/loadout-manager/state.json}"

# Set by loadout_read_state.
LOADOUT_ACTIVE_PROFILE=""    # "" when none is set
LOADOUT_RUNNING_SERVICES=""  # space-separated, from the same source
LOADOUT_SWITCHING="false"    # "true" while the manager is mid-switch
LOADOUT_BUSY=""              # other work of the manager that a restart would cut off
LOADOUT_RESTART_STOPS=""     # what a restart stops but is not waited for
LOADOUT_SOURCE=""            # "api", "state-file" or "" (neither readable)
LOADOUT_LAST_SWITCHED=""     # time of the last successful activation, "" if none
LOADOUT_LAST_STOPPED=""      # time of the last operator Stop, "" if none
LOADOUT_API_EXIT=0           # curl's exit status of the last GET /status
# Of a switch or Stop that a restart of the manager cut off (switch_interrupted):
LOADOUT_INTERRUPTED=""       # "1" when there is one
LOADOUT_INTERRUPTED_FROM=""  # the loadout it came from, "" if none
LOADOUT_INTERRUPTED_TO=""    # the one it was to start, "" for a Stop
LOADOUT_BOOT_RESTORE=""      # still on record when the restart came, "" if none
LOADOUT_BOOT_SERVICES=""     # and the services it listed then
LOADOUT_BOOT_UNLESS_RUNNING="" # GPU services of which none may run to restore it
LOADOUT_INTERRUPTED_LOADOUT="" # the loadout recorded after it, "" if none
LOADOUT_NOT_RUNNING=""       # its services that did not run, space separated

# Set by loadout_wait_idle: what it last saw running and waited for.
LOADOUT_IDLE_WHAT=""

# loadout_read_metrics: GET /metrics, which needs no API key, into LOADOUT_METRICS.
# Returns 0, 1 when the manager did not answer, 2 while a switch is in progress.
loadout_read_metrics() {
    LOADOUT_METRICS=$(curl -sf --max-time 5 "$LOADOUT_API/metrics") \
        && grep -q '^loadout_switching ' <<< "$LOADOUT_METRICS" || return 1
    ! grep -Eq '^loadout_switching 1(\.0)?$' <<< "$LOADOUT_METRICS" || return 2
}

# loadout_expects <service>: should the active loadout be running it?
loadout_expects() {
    grep -Eq "^loadout_service_expected\{.*service=\"$1\"" <<< "$LOADOUT_METRICS"
}

# loadout_check_vllm_health <service>: one `check` of the caller, passed only while the
# service's container runs and is healthy (the vllm-* services all have a compose
# healthcheck). Needs lib/wait-helpers.sh. With DOCKER_ANSWERS=0 (the validators set
# it, lib/validate-docker.sh) the state is not known, which is no "missing".
loadout_check_vllm_health() {
    local state
    if [[ "${DOCKER_ANSWERS:-1}" == 0 ]]; then
        check "$1 container healthy: not checked, cannot query docker" false
        return
    fi
    if container_running "$1"; then
        state=$(wait_for_healthy 0 "$1") || true    # 0: one look, no waiting
    elif container_exists "$1"; then
        state="stopped"
    else
        state="missing"
    fi
    check "$1 container healthy (state: $state)" "[[ '$state' == healthy ]]"
}

# loadout_check_other_vllm <service the caller checks itself>...:
# loadout_check_vllm_health for every other vllm-* service the active loadout should
# be running.
loadout_check_other_vllm() {
    local services service
    services=$(sed -n 's/^loadout_service_expected{.*service="\(vllm-[^"]*\)".*/\1/p' <<< "$LOADOUT_METRICS")
    [[ -n "$services" ]] || echo -e "${YELLOW:-}—${NC:-} the active loadout '$LOADOUT_PROFILE' has no vllm service"
    for service in $services; do
        [[ " $* " != *" $service "* ]] || continue
        loadout_check_vllm_health "$service"
    done
}

# loadout_read_scope: loadout_read_metrics for a validator with services of its
# own to fall back on: 1 also when no loadout says what should run, with the
# reason in LOADOUT_WHY. With 0, LOADOUT_PROFILE names the loadout.
loadout_read_scope() {
    local rc=0
    LOADOUT_PROFILE=""
    LOADOUT_WHY="the Loadout Manager did not answer"
    command -v curl > /dev/null || { LOADOUT_WHY="curl is not installed"; return 1; }
    loadout_read_metrics || rc=$?
    (( rc == 0 )) || return "$rc"
    LOADOUT_PROFILE=$(sed -n 's/^loadout_active_profile_info{profile="\([^"]*\)"}.*/\1/p' <<< "$LOADOUT_METRICS")
    LOADOUT_WHY="no loadout is active"
    [[ -n "$LOADOUT_PROFILE" ]] || return 1
    # idle runs nothing; any other loadout without a service is one the manager no longer knows
    LOADOUT_WHY="the Loadout Manager lists no service for loadout '$LOADOUT_PROFILE'"
    [[ "$LOADOUT_PROFILE" == idle ]] || grep -q '^loadout_service_expected{' <<< "$LOADOUT_METRICS"
}

# _json_string <key>  (JSON on stdin) -> the string value as one line of terminal
# output, or nothing for null. Escapes are decoded; a newline, tab or any other
# control character, escaped or not, comes out as a space. A \u escape beyond
# ASCII stays as written: the manager sends such text as itself.
_json_string() {
    tr -d '\n' | sed -nE 's/.*"'"$1"'": *"([^"\\]*(\\.[^"\\]*)*)".*/\1/p' \
        | LC_ALL=C awk '{
            rest = $0; out = ""
            while ((i = index(rest, "\\")) > 0) {
                out = out substr(rest, 1, i - 1)
                c = substr(rest, i + 1, 1)
                used = 2
                if (c == "u") {
                    code = 0
                    for (k = i + 2; k < i + 6; k++)
                        code = code * 16 + index("0123456789abcdef", tolower(substr(rest, k, 1))) - 1
                    used = 6
                    if (code < 32 || (code >= 127 && code < 160)) out = out " "
                    else if (code < 127) out = out sprintf("%c", code)
                    else out = out substr(rest, i, used)
                }
                else if (index("bfnrt", c)) out = out " "
                else out = out c            # \" \\ \/
                rest = substr(rest, i + used)
            }
            out = out rest
            gsub(/[\001-\037\177]|\302[\200-\237]/, " ", out)     # raw ones, C1 too
            printf "%s", out
        }'
}

# _json_number <key>  (JSON on stdin) -> the number as written, or nothing for null.
_json_number() {
    tr -d '\n' | sed -n 's/.*"'"$1"'": *\([0-9][0-9.eE+-]*\).*/\1/p'
}

# _json_list <key>  (JSON on stdin) -> the string elements, space separated.
_json_list() {
    tr -d '\n' | sed -n 's/.*"'"$1"'": *\[\([^]]*\)\].*/\1/p' | tr ',' ' ' | tr -d '"' \
        | sed 's/^ *//;s/ *$//;s/  */ /g'
}

# _json_object <key>  (JSON on stdin) -> what is between the braces of an object
# that holds no other object, or nothing for null.
_json_object() {
    tr -d '\n' | sed -n 's/.*"'"$1"'": *{\([^{}]*\)}.*/\1/p'
}

# loadout_read_state: fill the LOADOUT_* variables. Returns 0 when either the
# API or the state file could be read, 1 when neither could.
loadout_read_state() {
    LOADOUT_ACTIVE_PROFILE=""
    LOADOUT_RUNNING_SERVICES=""
    LOADOUT_SWITCHING="false"
    LOADOUT_BUSY=""
    LOADOUT_RESTART_STOPS=""
    LOADOUT_SOURCE=""
    LOADOUT_LAST_SWITCHED=""
    LOADOUT_LAST_STOPPED=""
    LOADOUT_INTERRUPTED=""
    LOADOUT_INTERRUPTED_FROM=""
    LOADOUT_INTERRUPTED_TO=""
    LOADOUT_INTERRUPTED_LOADOUT=""
    LOADOUT_NOT_RUNNING=""
    LOADOUT_BOOT_RESTORE=""
    LOADOUT_BOOT_SERVICES=""
    LOADOUT_BOOT_UNLESS_RUNNING=""
    local body interrupted rc=0
    body=$(_loadout_curl 5 -sf "$LOADOUT_API/status" 2>/dev/null) || rc=$?
    LOADOUT_API_EXIT=$rc
    if (( rc == 0 )) && [[ -n "$body" ]]; then
        LOADOUT_SOURCE="api"
    elif [[ -r "$LOADOUT_STATE_FILE" ]]; then
        body=$(cat "$LOADOUT_STATE_FILE")
        LOADOUT_SOURCE="state-file"
    else
        return 1
    fi
    LOADOUT_ACTIVE_PROFILE=$(printf '%s' "$body" | _json_string active_profile)
    LOADOUT_RUNNING_SERVICES=$(printf '%s' "$body" | _json_list running_services)
    LOADOUT_LAST_SWITCHED=$(printf '%s' "$body" | _json_number last_switched)
    LOADOUT_LAST_STOPPED=$(printf '%s' "$body" | _json_number last_stopped)
    LOADOUT_BUSY=$(printf '%s' "$body" | _json_string busy)
    LOADOUT_RESTART_STOPS=$(printf '%s' "$body" | _json_string restart_stops)
    interrupted=$(printf '%s' "$body" | _json_object switch_interrupted)
    LOADOUT_INTERRUPTED_LOADOUT=$(printf '%s' "$interrupted" | _json_string loadout)
    LOADOUT_NOT_RUNNING=$(printf '%s' "$interrupted" | _json_list not_running)
    [[ -z "$interrupted" ]] || LOADOUT_INTERRUPTED=1
    LOADOUT_INTERRUPTED_FROM=$(printf '%s' "$interrupted" | _json_string from)
    LOADOUT_INTERRUPTED_TO=$(printf '%s' "$interrupted" | _json_string to)
    LOADOUT_BOOT_RESTORE=$(printf '%s' "$interrupted" | _json_string boot_restore)
    LOADOUT_BOOT_SERVICES=$(printf '%s' "$interrupted" | _json_list boot_services)
    LOADOUT_BOOT_UNLESS_RUNNING=$(printf '%s' "$interrupted" | _json_list boot_unless_running)
    if printf '%s' "$body" | tr -d ' \n' | grep -q '"switching":true'; then
        LOADOUT_SWITCHING="true"
    fi
    return 0
}

# loadout_idle_wait: set LOADOUT_IDLE_WAIT, the limit for loadout_wait_idle, from
# DEPLOY_UI_SWITCH_WAIT (seconds, default 600, also used when the value is not a whole
# number). Call it before a build: in (( )) "10m" is an error that counts as "not yet",
# so the limit would never apply, and "0600" would be read as octal.
loadout_idle_wait() {
    LOADOUT_IDLE_WAIT="${DEPLOY_UI_SWITCH_WAIT:-600}"
    if [[ ! "$LOADOUT_IDLE_WAIT" =~ ^[0123456789]{1,6}$ ]]; then
        echo "  WARNING: DEPLOY_UI_SWITCH_WAIT is not a number of seconds; using 600" >&2
        LOADOUT_IDLE_WAIT=600
    fi
    LOADOUT_IDLE_WAIT=$((10#$LOADOUT_IDLE_WAIT))
}

# loadout_wait_idle [<what comes next>]: before the manager is restarted, wait for a running loadout switch
# to end (#405), and for its other work that a restart cuts off: `busy` of GET /status
# (an image update, a secret rotation, ...; a manager that does not report it is only
# asked about switches). A restart during a switch kills its background `down`/`up`,
# leaves the GPU stacks half switched and the manager reporting the old profile.
# GET /status needs no API key, except in appliance mode: the key is loaded for that,
# and without a usable one nothing can be seen, which is warned about and does not hold
# the restart up. Once a switch or other work has been seen, only the manager saying it
# is neither switching nor busy ends the wait: a slow or failed read says nothing, and
# state.json records neither. With none seen, a manager that cannot be reached is not
# doing anything; one that takes the call and does not answer in time (curl 28) is
# asked three times. The limit is LOADOUT_IDLE_WAIT seconds for everything together,
# slept or elapsed, whichever comes first. LOADOUT_IDLE_WHAT names what was waited
# for. What a restart stops without being waited for (`restart_stops`) is said when
# the wait ends. With an argument the caller restarts nothing: it names what it
# waits to do, and `restart_stops` is not said. Returns
#   0  nothing to wait for is running
#   1  a switch or other work is not known to have ended: do not restart it
loadout_wait_idle() {
    local waited=0 began=$SECONDS seen=0 slow=0 said=""
    local before=${1:-restarting loadout-manager}
    LOADOUT_IDLE_WHAT=""
    loadout_load_api_key
    while :; do
        loadout_read_state || true
        if [[ "$LOADOUT_SWITCHING" == "true" ]]; then
            seen=1
            LOADOUT_IDLE_WHAT="a loadout switch"
        elif [[ "$LOADOUT_SOURCE" == "api" ]]; then
            if [[ -z "$LOADOUT_BUSY" ]]; then
                [[ -z "$LOADOUT_RESTART_STOPS" || -n "${1:-}" ]] \
                    || echo "  NOTE: $LOADOUT_RESTART_STOPS is running, and a restart of loadout-manager stops it: if it has stopped, start it again afterwards (what was downloaded is kept)."
                return 0
            fi
            seen=1
            LOADOUT_IDLE_WHAT=$LOADOUT_BUSY
        elif (( ! seen )); then
            (( LOADOUT_API_EXIT != 22 )) || _loadout_warn_if_refused
            (( LOADOUT_API_EXIT == 28 && ++slow < 3 )) || return 0
            continue
        fi
        if (( waited >= LOADOUT_IDLE_WAIT || SECONDS - began >= LOADOUT_IDLE_WAIT )); then
            [[ "$LOADOUT_SOURCE" == "api" ]] \
                || echo "  The Loadout Manager stopped answering during $LOADOUT_IDLE_WHAT, which is therefore not known to have ended." >&2
            # an image download can hang for up to an hour; what else is running must not be cut off
            [[ "$LOADOUT_SOURCE" != "api" || ! "$LOADOUT_IDLE_WHAT" =~ ^an\ image\ (update|pull\ of\ the\ setup\ wizard)$ ]] \
                || echo "  If a download hangs (nothing new in the UI for an hour): 'docker restart loadout-manager' ends it unfinished, then run this again. Not while an update is applying services: one could stay stopped." >&2
            return 1
        fi
        if (( waited % 30 == 0 )) || [[ "$LOADOUT_IDLE_WHAT" != "$said" ]]; then
            said=$LOADOUT_IDLE_WHAT
            echo "  ${said^} is in progress; waiting for it to finish before $before (${waited}/${LOADOUT_IDLE_WAIT}s)..."
        fi
        sleep 5
        waited=$((waited + 5))
    done
}

# container_running <name>: is a container with exactly this name running?
# The list is captured first: `docker ps | grep -q` under pipefail reports
# failure when grep exits on the first match and docker then dies of SIGPIPE,
# which made a running container look stopped (and, in start-all.sh, a running
# kohya look removable). -F: container names are not regexes.
container_running() {
    local names
    names=$(docker ps --format '{{.Names}}') || return 1
    grep -Fxq -- "$1" <<< "$names"
}

# output_has <pattern> <command...>: does the command succeed AND print a line
# matching the (basic) regex? Same capture-then-grep as container_running, for
# long-output commands (`docker compose config`, `docker inspect`, `docker exec
# ... env`): `cmd | grep -q pat` under pipefail fails when grep exits on the first
# match and cmd then dies of SIGPIPE / EPIPE (curl: exit 23) before it finishes.
output_has() {
    local pattern=$1 out
    shift
    out=$("$@") || return 1
    grep -q -- "$pattern" <<< "$out"
}

# container_exists <name>: does a container (running or not) have this name?
# --type: a bare `docker inspect` also matches an image or volume of that name.
container_exists() {
    docker inspect --type container "$1" &>/dev/null
}

# compose_config_drifted <container> <compose-file> <service>: 0 only when the
# running container's compose config hash is known, the file's current hash for
# the service is known, and they differ (the file or the environment changed
# since the container was created). Unknown on either side returns 1.
compose_config_drifted() {
    local running want
    running=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.config-hash"}}' "$1" 2>/dev/null) || return 1
    want=$(docker compose -f "$2" config --hash "$3" 2>/dev/null | awk -v s="$3" '$1 == s { print $2; exit }') || return 1
    [[ -n "$running" && -n "$want" && "$running" != "$want" ]]
}

# _loadout_curl <max-time> <curl argument>...: curl's exit status. LOADOUT_API_KEY,
# when set, goes as "Authorization: Bearer" in a curl config read from stdin (-K -):
# printf is a builtin, so the key is never in any process's argv (`ps`). Inside
# the quoted config value, backslash and double quote are escaped. Not through a proxy:
# the manager is on this machine.
_loadout_curl() {
    local max_time="$1" key
    shift
    if [[ -z "${LOADOUT_API_KEY:-}" ]]; then
        curl --max-time "$max_time" --noproxy '*' "$@"
        return
    fi
    key=${LOADOUT_API_KEY//\\/\\\\}
    key=${key//\"/\\\"}
    printf 'header = "Authorization: Bearer %s"\n' "$key" \
        | curl --max-time "$max_time" --noproxy '*' -K - "$@"
}

# _loadout_warn_if_refused: after a GET /status that curl -f failed (exit 22), say
# so when it was for want of a key the manager takes (401, 403), or because it
# cannot check access at the moment (503).
_loadout_warn_if_refused() {
    local code why="no LOADOUT_API_KEY in the environment or docker/.env"
    code=$(_loadout_curl 5 -s -o /dev/null -w '%{http_code}' "$LOADOUT_API/status" 2>/dev/null) || return 0
    [[ "$code" == 401 || "$code" == 403 || "$code" == 503 ]] || return 0
    [[ -z "${LOADOUT_API_KEY:-}" ]] || why="it does not accept LOADOUT_API_KEY"
    [[ "$code" != 503 ]] || why="it cannot check access right now, see its log"
    echo "  WARNING: the Loadout Manager refuses GET /status (HTTP $code; $why): a running loadout switch or other work of the manager cannot be seen, so it is not waited for." >&2
}

# _loadout_post <max-time> <body-file> <url>: POST to the manager, answer body
# to <body-file>, HTTP code on stdout; curl's exit status. The key goes along as
# in _loadout_curl.
_loadout_post() {
    local max_time="$1" body_file="$2" url="$3"
    _loadout_curl "$max_time" -sS -o "$body_file" -w '%{http_code}' -X POST "$url"
}

# loadout_activate <profile>: POST /activate/<profile>. The manager answers 409
# with the reason when it refuses (incompatible profile, not enough VRAM, switch
# in progress); that body is printed to stderr, never swallowed. Returns 0 only
# on a 2xx answer.
loadout_activate() {
    local profile="$1" code body_file
    body_file=$(mktemp)
    code=$(_loadout_post 30 "$body_file" "$LOADOUT_API/activate/$profile") || code="000"
    if [[ "$code" == 2* ]]; then
        rm -f "$body_file"
        return 0
    fi
    echo "  POST /activate/$profile failed (HTTP $code): $(cat "$body_file" 2>/dev/null)" >&2
    rm -f "$body_file"
    return 1
}

# loadout_start_service <name>: POST /api/services/<name>/start (a SERVICE_MAP
# name, e.g. whisper-stt). The manager creates the container when there is none,
# and refuses (409) a GPU service that is not in the active loadout. The answer
# body of a refusal is printed to stderr. Returns 0 only on a 2xx answer.
loadout_start_service() {
    local name="$1" code body_file
    body_file=$(mktemp)
    code=$(_loadout_post 120 "$body_file" "$LOADOUT_API/api/services/$name/start") || code="000"
    if [[ "$code" == 2* ]]; then
        rm -f "$body_file"
        return 0
    fi
    echo "  POST /api/services/$name/start failed (HTTP $code): $(cat "$body_file" 2>/dev/null)" >&2
    rm -f "$body_file"
    return 1
}

# loadout_load_api_key: when LOADOUT_API_KEY is not already in the environment,
# read it from $REPO_ROOT/docker/.env (never printed, never exported). No-op when
# neither has it. Safe under `set -euo pipefail` (a .env without the key is not
# an error). Every script that POSTs to the manager calls this first: start-all.sh,
# update.sh, update-system.sh (#394).
loadout_load_api_key() {
    [[ -n "${LOADOUT_API_KEY:-}" ]] && return 0
    local v
    v=$(env_file_value "${REPO_ROOT:-.}/docker/.env" LOADOUT_API_KEY)
    [[ -n "$v" ]] && LOADOUT_API_KEY="$v"
    return 0
}

# _loadout_wait_stopped: after POST /stop was accepted, wait (up to
# LOADOUT_STOP_WAIT seconds, default 420: three stack teardowns; also used when
# the value is not a whole number) until GET
# /status no longer reports `switching`, then read the outcome from last_error
# (null = everything stopped). Returns 0 stopped, 1 otherwise (reason on stderr).
_loadout_wait_stopped() {
    local wait="${LOADOUT_STOP_WAIT:-420}" waited=0 body err
    # as in loadout_wait_switched; under set -u a word would end the caller half-way
    if [[ ! "$wait" =~ ^[0123456789]{1,6}$ ]]; then
        echo "  WARNING: LOADOUT_STOP_WAIT is not a number of seconds; using 420" >&2
        wait=420
    fi
    wait=$((10#$wait))
    while :; do
        body=$(_loadout_curl 5 -sf "$LOADOUT_API/status" 2>/dev/null) || body=""
        if [[ -n "$body" ]] && ! printf '%s' "$body" | tr -d ' \n' | grep -q '"switching":true'; then
            err=$(printf '%s' "$body" | _json_string last_error)
            if [[ -n "$err" ]]; then
                echo "  POST /stop was accepted but the stop failed: $err" >&2
                return 1
            fi
            return 0
        fi
        if (( waited >= wait )); then
            echo "  POST /stop was accepted but GET /status did not report it finished within ${wait}s" >&2
            return 1
        fi
        sleep 2
        waited=$((waited + 2))
    done
}

# loadout_wait_switched <profile>: after POST /activate was accepted, wait (up to
# LOADOUT_SWITCH_WAIT seconds of elapsed time, default 120, also used when the value
# is not a whole number of up to six digits) for the background switch. Returns
#   0  <profile> is active
#   1  the switch ended without it (last_error on stderr)
#   2  not known: still switching, or /status did not answer
loadout_wait_switched() {
    local profile="$1" deadline body err wait="${LOADOUT_SWITCH_WAIT:-120}"
    # checked here for the environment and docker/.env alike: "2m" or "09" in
    # $(( )) is an error, and the caller must not take that for success
    if [[ ! "$wait" =~ ^[0123456789]{1,6}$ ]]; then
        echo "  WARNING: LOADOUT_SWITCH_WAIT='$wait' is not a number of seconds; using 120" >&2
        wait=120
    fi
    deadline=$((SECONDS + 10#$wait))
    while :; do
        body=$(_loadout_curl 5 -sf "$LOADOUT_API/status" 2>/dev/null) || body=""
        if [[ -n "$body" ]] && ! printf '%s' "$body" | tr -d ' \n' | grep -q '"switching":true'; then
            err=$(printf '%s' "$body" | _json_string last_error)
            [[ -z "$err" && "$(printf '%s' "$body" | _json_string active_profile)" == "$profile" ]] && return 0
            echo "  The switch to '$profile' did not succeed: ${err:-it is not the active loadout}" >&2
            return 1
        fi
        (( SECONDS < deadline )) || return 2
        sleep 2
    done
}

# loadout_stop [query]: POST /stop (stops every managed GPU service) and wait for it to
# finish: the manager accepts /stop at once and stops in the background (#275),
# so the outcome comes from GET /status (_loadout_wait_stopped). Returns
#   0  everything stopped
#   2  the manager cannot be reached at all (connection refused / no such host)
#   1  anything else (401/403 from auth enforcement, 409 = a switch is running,
#      a service would not stop (last_error), 5xx, timeout); the reason is
#      printed to stderr, never swallowed.
# Sends LOADOUT_API_KEY as a Bearer token when set. The query "?keep_resume=true"
# is for a stop around a reboot: it does not count as the operator's Stop (#406).
loadout_stop() {
    local code body_file rc=0
    body_file=$(mktemp)
    code=$(_loadout_post 180 "$body_file" "$LOADOUT_API/stop${1:-}" 2>/dev/null) || rc=$?
    if [[ $rc -eq 0 && "$code" == 2* ]]; then
        rm -f "$body_file"
        _loadout_wait_stopped
        return $?
    fi
    if [[ $rc -eq 6 || $rc -eq 7 ]]; then
        rm -f "$body_file"
        return 2
    fi
    echo "  POST /stop failed (HTTP ${code:-000}, curl exit $rc): $(cat "$body_file" 2>/dev/null)" >&2
    rm -f "$body_file"
    return 1
}

# loadout_profile_uses_gpu <profile> <gpu-index>: does the profile reserve that
# GPU (its exclusive_gpus in loadout-manager/profiles.yaml)? Returns 0 yes,
# 1 no, 2 when the profile or file cannot be found (callers should treat that
# as "yes"). Read with awk on purpose, like the JSON above: no yaml dependency.
# Env: LOADOUT_PROFILES_FILE (default $REPO_ROOT/loadout-manager/profiles.yaml)
loadout_profile_uses_gpu() {
    local profile="$1" gpu="$2"
    local file="${LOADOUT_PROFILES_FILE:-${REPO_ROOT:-.}/loadout-manager/profiles.yaml}"
    local gpus
    [[ -r "$file" ]] || return 2
    gpus=$(awk -v p="$profile" '
        $0 ~ "^  " p ":[[:space:]]*$"            { inb = 1; found = 1; next }
        inb && /^  [A-Za-z0-9_-]+:[[:space:]]*$/ { inb = 0 }
        inb && /^    exclusive_gpus:/            { print; exit }
        END { if (!found) exit 3 }' "$file") || return 2
    gpus=$(printf '%s' "$gpus" | sed 's/^[^[]*\[//; s/\].*//' | tr -d "\"' " | tr ',' ' ')
    case " $gpus " in *" $gpu "*) return 0 ;; *) return 1 ;; esac
}

# ── Resume marker (#406) ─────────────────────────────────────────────────────
# POST /stop clears the manager's active_profile, so a script that stops the
# GPUs around a reboot (update-system.sh driver) records the loadout first and
# start-all.sh activates it again. The file holds the profile name and the
# manager's last_switched and last_stopped at that moment: a later activation or
# operator Stop changes one of them, so the marker never overrides what the
# operator chose afterwards.
loadout_resume_file() {
    printf '%s' "${LOADOUT_RESUME_FILE:-${REPO_ROOT:-.}/scripts/.resume-loadout}"
}

# loadout_resume_profile: the profile name in the marker, or nothing.
loadout_resume_profile() {
    local file
    file=$(loadout_resume_file)
    [[ -r "$file" ]] || return 0
    sed -n '1p' "$file"
}

# loadout_resume_save: call after loadout_read_state and before POST /stop.
# A named loadout is recorded; "idle" (nothing to restore) removes a marker; no
# active profile keeps an existing one that still applies (written by an earlier
# run that stopped the loadout and did not get to the reboot). Returns 1 if it
# cannot be written.
loadout_resume_save() {
    local file
    file=$(loadout_resume_file)
    case "$LOADOUT_ACTIVE_PROFILE" in
        "") if [[ -e "$file" ]] && loadout_resume_superseded; then rm -f "$file"; fi ;;
        idle) rm -f "$file" ;;
        *) printf '%s\n%s\n%s\n' "$LOADOUT_ACTIVE_PROFILE" "$LOADOUT_LAST_SWITCHED" "$LOADOUT_LAST_STOPPED" 2>/dev/null > "$file" ;;
    esac
}

# loadout_resume_superseded: 0 when the state just read shows a choice made after
# the marker was written (a loadout is active or being switched to, something was
# activated since, or the operator pressed Stop).
loadout_resume_superseded() {
    [[ "$LOADOUT_SWITCHING" == "true" || -n "$LOADOUT_ACTIVE_PROFILE" ]] && return 0
    [[ "$(sed -n '2p' "$(loadout_resume_file)")" != "$LOADOUT_LAST_SWITCHED" \
        || "$(sed -n '3p' "$(loadout_resume_file)")" != "$LOADOUT_LAST_STOPPED" ]]
}
