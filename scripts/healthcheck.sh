#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 14 — Operations Runbook: Health Check Script
# Verifies all AI workstation services are operational
# Usage: bash scripts/healthcheck.sh      (exit 0 = no failures, 1 = at least one)
#
# The GPU-managed services (vLLM, ComfyUI, Kohya) are derived from the loadout
# manager's GET :8800/status (running_services), not hard-coded, so the check
# follows whichever loadout is active. If /status is unreachable that is its
# own failure and only the always-on services are checked. If the loadout
# manager enforces API keys, export LOADOUT_API_KEY so /status can be read.
# Every service listed there has to run.
#
# Every running container whose Docker healthcheck says "unhealthy" is a failure,
# named with where to look; "starting" is not one (a neutral line). It only reads:
# nothing is restarted. When `docker inspect` gives no health state at all, that is
# a warning.
#
# It warns when not all of the checkout is applied (the records of update.sh).
# It fails when Authentik has no owner account yet (lib/first-owner.sh).
# After mark-data-disk.sh, a storage root without the data-disk marker is a failure.
# A docker call that gets no answer in time ends the run with exit 1, so a hung
# Docker does not hold the timer (lib/docker-limit.sh).
#
# HOST STEP (not done by this script or its PR): once this version is deployed,
# enable the timer so it runs unattended:
#   sudo systemctl enable --now ai-workstation-healthcheck.timer
# The timer and service are installed by scripts/setup-systemd-service.sh.

# No -e: a failed check is counted and the others still run.
set -u

usage() {
    cat <<'USAGE'
Usage: bash scripts/healthcheck.sh [-h|--help]

Checks the services, the Postgres app role passwords and the backups, and prints
the deployed version and the GPU status. Changes nothing. Which GPU services are
required follows the active loadout (:8800/status): every service it lists has to
run. A running container whose Docker healthcheck says "unhealthy" is a failure;
one that is still "starting" is not. Warns when the last update.sh did not finish,
or the checkout is not what it last applied, and when the Docker health states
cannot be read.
Warns when n8n, Open WebUI or Dify has no owner account yet, or the Loadout Manager
API answers without a key; fails when Authentik has no owner account yet.
After mark-data-disk.sh, fails when the data disk is not the marked one (not
mounted, another disk), is mounted read-only or does not answer.

Environment:
  LOADOUT_API_KEY    key for /status, when the Loadout Manager requires one
  DISABLED_SERVICES  optional services that are not required while they do not
                     run (default: the value in docker/.env)
  WORKSTATION_HOST   address in the printed Authentik link (default: the value
                     in docker/.env, else a built-in one)
  DOCKER_CALL_TIMEOUT
                     seconds Docker has to answer one call (default 30)
  STORAGE_ROOT       where the data disk is mounted (default /data)
  DATA_DISK_TIMEOUT  seconds the data disk has to answer (default 10)

DIFY_AT_BOOT=true in docker/.env makes Dify required.

Exit status: 0 no failure (warnings do not fail), 1 at least one failure or
Docker does not answer, 2 a bad argument.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Counters
HEALTHY=0
UNHEALTHY=0
WARNINGS=0

# Locate the deployed tree and its deploy stamp. sync-and-deploy.ps1 writes
# scripts/.deployed-commit (key=value lines) into the synced tree.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$(dirname "${BASH_SOURCE[0]}")/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$(dirname "${BASH_SOURCE[0]}")/lib/optional-services.sh"  # DISABLED_SERVICES (#385)
source "$(dirname "${BASH_SOURCE[0]}")/lib/db-roles.sh"  # DB role passwords (#475)
source "$(dirname "${BASH_SOURCE[0]}")/lib/first-owner.sh"  # unclaimed apps, open API (#579)
source "$(dirname "${BASH_SOURCE[0]}")/lib/boot-services.sh"  # DIFY_AT_BOOT, overseer_configured
source "$(dirname "${BASH_SOURCE[0]}")/lib/docker-limit.sh"  # a time limit on every docker call
source "$(dirname "${BASH_SOURCE[0]}")/lib/data-disk.sh"  # data_disk_check
REPO_DIR="$(dirname "$SCRIPT_DIR")"
STAMP_FILE="$SCRIPT_DIR/.deployed-commit"

# status_matches CODE ALLOWED
# ALLOWED is a pipe-separated list of exact HTTP codes, e.g. "200|302".
# Exact matching only: no ranges and no blanket 3xx, so 000 (connection
# refused), 4xx and 5xx keep failing unless a check lists them explicitly.
status_matches() {
    local code=$1
    local allowed=$2
    case "|$allowed|" in
        *"|$code|"*) return 0 ;;
    esac
    return 1
}

# Check function
# Usage: check_service NAME URL [ALLOWED_CODES] [METHOD]
# ALLOWED_CODES is a single code or a pipe-separated set (default "200").
check_service() {
    local name=$1
    local url=$2
    local expected_code=${3:-200}
    local method=${4:-GET}

    local result
    # bounded: the boot runs this, and a service that accepts and never answers
    # would otherwise hold it until systemd killed the start
    result=$(curl -sf --max-time 10 -o /dev/null -w "%{http_code}" -X "$method" "$url" 2>/dev/null)
    # Normalise a missing code (e.g. curl itself absent) to curl's own "no response" value
    result=${result:-000}

    if status_matches "$result" "$expected_code"; then
        echo -e "  ${GREEN}✓${NC} $name"
        HEALTHY=$(( HEALTHY + 1 ))
        return 0
    else
        echo -e "  ${RED}✗${NC} $name (HTTP $result, expected $expected_code)"
        UNHEALTHY=$(( UNHEALTHY + 1 ))
        return 1
    fi
}

# container_running NAME: exact container name, State.Running == true.
# (Replaces `docker ps | grep -q name`, which also matched substrings such as
# "mcp-fetch-old" and any other column of the ps output.)
container_running() {
    [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = "true" ]
}

# check_container NAME CONTAINER: required, for a container without a port to ask.
# State.Running is also true while Docker waits to restart a container that crashed,
# so this goes by State.Status and names the crash loop. A container that stays up for
# a while between crashes is mostly "running" and can still pass.
check_container() {
    local status
    status=$(docker inspect -f '{{.State.Status}}' "$2" 2>/dev/null)
    case "$status" in
        running)
            echo -e "  ${GREEN}✓${NC} $1"
            HEALTHY=$(( HEALTHY + 1 ))
            return 0 ;;
        restarting) echo -e "  ${RED}✗${NC} $1 (keeps restarting, see: docker logs --tail 50 $2)" ;;
        *) echo -e "  ${RED}✗${NC} $1" ;;
    esac
    UNHEALTHY=$(( UNHEALTHY + 1 ))
    return 1
}

# check_optional NAME CONTAINER URL [ALLOWED_CODES] [METHOD]
# Optional service: skipped only when its container is not running. If the
# container IS running, an unhealthy answer is a failure. (The old pattern
# "if curl -sf URL; then check" reported a running-but-broken service as
# "not running", so it could never fail.) One the host opted out of
# (DISABLED_SERVICES) and that is not running says "disabled" instead.
# A service the active loadout lists is not optional (check_listed). Caddy and
# Langfuse, which a boot starts, warn when deployed and not running.
check_optional() {
    local name=$1 container=$2
    shift 2
    if container_running "$container"; then
        check_service "$name" "$@"
    elif service_disabled "$container"; then
        echo -e "  ${YELLOW}◇${NC} $name (disabled)"
    else
        echo -e "  ${YELLOW}◇${NC} $name (not running)"
    fi
}

# check_listed NAME CONTAINER URL [ALLOWED_CODES]: required while the active loadout
# lists the service (running_services, named like its container), else optional.
check_listed() {
    if in_running_services "$2"; then
        check_service "$1" "${@:3}"
    else
        check_optional "$@"
    fi
}

# check_batch NAME: a listed batch job (restart: no). Once training is done its
# container has exited with code 0 while the loadout still lists it: a warning. Every
# other way of not running is a failure, as for any listed service.
check_batch() {
    if [ "$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$1" 2>/dev/null)" = "exited 0" ]; then
        echo -e "  ${YELLOW}⚠${NC} $1 (finished with exit code 0; the loadout still lists it)"
        WARNINGS=$(( WARNINGS + 1 ))
    else
        check_container "$1" "$1"
    fi
}

# check_dify NAME CONTAINER URL [ALLOWED_CODES]: required when the boot starts Dify
# (DIFY_AT_BOOT=true, DIFY_WANTED=1), so that a Dify that is down fails; else optional.
check_dify() {
    if [ "$DIFY_WANTED" -eq 1 ]; then
        check_service "$1" "${@:3}"
    else
        check_optional "$@"
    fi
}

# check_wanted NAME CONTAINER: required, unless the host opted out of the service
# (DISABLED_SERVICES, #385) and it is not running.
check_wanted() {
    if service_disabled "$2" && ! container_running "$2"; then
        echo -e "  ${YELLOW}◇${NC} $1 (disabled)"
    else
        check_container "$1" "$2"
    fi
}

# Each Postgres app role must accept the password docker/.env holds for it (#475):
# pg_isready passes while Langfuse crash-loops on a stale one. A rejected password
# fails the check when a service logs in with the role, else it is a warning. A
# database that is not running prints nothing here (its own check covers it).
check_db_role_passwords() {
    local container admin role key consumer state name stale=0
    while read -r container admin role key consumer <&3; do
        state=$(db_role_state "$REPO_DIR/docker/.env" "$container" "$role" "$key")
        name="DB role $role ($container)"
        case "$state" in
            absent|stopped) ;;
            ok)
                echo -e "  ${GREEN}✓${NC} $name accepts $key"
                HEALTHY=$(( HEALTHY + 1 )) ;;
            rejected)
                stale=1
                if db_role_is_used "$consumer"; then
                    echo -e "  ${RED}✗${NC} $name: $(db_role_reason "$state" "$key")"
                    UNHEALTHY=$(( UNHEALTHY + 1 ))
                else
                    echo -e "  ${YELLOW}⚠${NC} $name: $(db_role_reason "$state" "$key"); no service uses it"
                    WARNINGS=$(( WARNINGS + 1 ))
                fi ;;
            unset)
                if db_role_is_used "$consumer"; then
                    echo -e "  ${YELLOW}⚠${NC} $name: $(db_role_reason "$state" "$key")"
                    WARNINGS=$(( WARNINGS + 1 ))
                else
                    echo -e "  ${YELLOW}◇${NC} $name: $(db_role_reason "$state" "$key")"
                fi ;;
            *)
                echo -e "  ${YELLOW}⚠${NC} $name: $(db_role_reason "$state" "$key")"
                WARNINGS=$(( WARNINGS + 1 )) ;;
        esac
    done 3<<<"$DB_ROLE_ROWS"
    if [ "$stale" -eq 1 ]; then
        echo "    fix: bash scripts/init-secrets.sh --sync-db-role-passwords (docs/troubleshooting-runbook.md)"
    fi
}

# vllm_port SERVICE: host port a vLLM service publishes (from docker/compose.inference.yml)
vllm_port() {
    case "$1" in
        vllm-pair-a)       echo 8000 ;;
        vllm-pair-b)       echo 8001 ;;
        vllm-4gpu)         echo 8002 ;;
        vllm-embed)        echo 8003 ;;
        vllm-huihui-fp8)       echo 8004 ;;
        vllm-huihui-coder-fp8) echo 8005 ;;
        vllm-huihui)           echo 8014 ;;   # bf16; 8004/8005 belong to the FP8 loadout
        vllm-huihui-coder)     echo 8015 ;;
        *) # unknown vllm-* service: ask docker for its published port
           docker port "$1" 8000/tcp 2>/dev/null | head -n1 | sed 's/.*://' ;;
    esac
}

# in_running_services NAME: NAME is in the loadout manager's running_services
in_running_services() {
    local s
    for s in $RUNNING_SERVICES; do [ "$s" = "$1" ] && return 0; done
    return 1
}

# OpenHands overseer (compose.codegen.yml, opt-in; #291). It is meant to run
# when docker/.env has OVERSEER_API_TOKEN (deploy-phase11.sh starts it then):
#   running      -> GET :3004/health must answer 200 (no token needed), and
#                   Docker's healthcheck must not say unhealthy; a body with
#                   "openhands": false is a warning (the overseer is up, but
#                   cannot reach OpenHands, so no task can start)
#   not running  -> a failure when the token is set, otherwise skipped; also
#                   skipped when OpenHands, which it needs, is in DISABLED_SERVICES
# The token itself is only tested for presence, never printed. Its Docker healthcheck
# is judged here, so check_docker_health leaves it out.
check_overseer() {
    local name="OpenHands overseer (:3004)" body health
    if ! container_running openhands-overseer; then
        if service_disabled openhands; then   # deploy-phase11.sh does not start it then
            echo -e "  ${YELLOW}◇${NC} $name (needs openhands, which is disabled)"
        elif [ -n "$(env_file_value "$REPO_DIR/docker/.env" OVERSEER_API_TOKEN 2>/dev/null)" ] \
                && ! REPO_ROOT="$REPO_DIR" overseer_configured; then   # nor then
            echo -e "  ${YELLOW}⚠${NC} $name (not started: OVERSEER_SUPERVISOR=bedrock needs both BEDROCK_AWS_* keys in docker/.env)"
            WARNINGS=$(( WARNINGS + 1 ))
        elif [ -n "$(env_file_value "$REPO_DIR/docker/.env" OVERSEER_API_TOKEN 2>/dev/null)" ]; then
            echo -e "  ${RED}✗${NC} $name (not running, but OVERSEER_API_TOKEN is set in docker/.env; start it: bash scripts/deploy-phase11.sh)"
            UNHEALTHY=$(( UNHEALTHY + 1 ))
        else
            echo -e "  ${YELLOW}◇${NC} $name (not running; opt-in)"
        fi
        return 0
    fi
    health=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' openhands-overseer 2>/dev/null)
    if ! body=$(curl -sf --max-time 5 http://localhost:3004/health 2>/dev/null); then
        echo -e "  ${RED}✗${NC} $name (/health does not answer)"
        UNHEALTHY=$(( UNHEALTHY + 1 ))
    elif [ "$health" = unhealthy ]; then
        echo -e "  ${RED}✗${NC} $name (Docker healthcheck: unhealthy; see: docker logs --tail 50 openhands-overseer)"
        UNHEALTHY=$(( UNHEALTHY + 1 ))
    else
        if [ "$health" = starting ]; then   # as check_docker_health: not a failure
            echo -e "  ${GREEN}✓${NC} $name (Docker healthcheck: still starting)"
        else
            echo -e "  ${GREEN}✓${NC} $name"
        fi
        HEALTHY=$(( HEALTHY + 1 ))
        if grep -Eq '"problems": ?\[[^]]*database cannot be' <<<"$body"; then
            echo -e "  ${YELLOW}⚠${NC} The overseer's database cannot be read or written: tasks stand still until it can (check the disk; docker logs openhands-overseer)"
            WARNINGS=$(( WARNINGS + 1 ))
        elif grep -Eq '"openhands": ?false' <<<"$body"; then
            echo -e "  ${YELLOW}⚠${NC} The overseer cannot reach OpenHands: no task can start until it can"
            WARNINGS=$(( WARNINGS + 1 ))
        elif grep -Eq '"problems": ?\[[^]]*reviewing model' <<<"$body"; then
            echo -e "  ${YELLOW}⚠${NC} The overseer's reviewing model does not answer or refuses: tasks are paused or wait (docker logs openhands-overseer)"
            WARNINGS=$(( WARNINGS + 1 ))
        elif grep -Eq '"problems": ?\["' <<<"$body"; then
            echo -e "  ${YELLOW}⚠${NC} The overseer cannot start new tasks: it is still cleaning up after an earlier one (docker logs openhands-overseer)"
            WARNINGS=$(( WARNINGS + 1 ))
        fi
    fi
}

# Every running container with a Docker healthcheck (MCP servers report "unhealthy"
# when they hang, #1055): "unhealthy" is a failure, named with where to look;
# "starting" is a neutral line (it turns into healthy or unhealthy by itself); one
# without a healthcheck is left to the checks above. Only reads: nothing is restarted.
# The overseer is judged by check_overseer, so it is not counted again here.
# A `docker ps` that fails at once is a neutral line: the checks above say what is down.
# A `docker inspect` that gives no line for any of them (it failed as a whole) is a
# warning, not a failure: as with `docker ps`, a Docker that cannot be asked is no
# service that is down, but here no other check shows that the states went unread.
# One container gone since `docker ps` makes the call fail too, but the others are
# still printed and judged.
check_docker_health() {
    local names states name health ok=0
    if ! names=$(docker ps --format '{{.Names}}' 2>/dev/null); then
        echo -e "  ${YELLOW}◇${NC} Containers could not be listed (docker ps failed)"
        return 0
    fi
    names=$(grep -vx 'openhands-overseer' <<<"$names" | grep -v '^$')
    [ -n "$names" ] || { echo -e "  ${YELLOW}◇${NC} No other running containers"; return 0; }
    # One call for all of them.
    # shellcheck disable=SC2086  # names are words
    states=$(docker inspect -f '{{.Name}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' $names 2>/dev/null)
    if ! grep -q '^/' <<<"$states"; then
        echo -e "  ${YELLOW}⚠${NC} Docker health states could not be read for $(wc -w <<<"$names" | tr -d ' ') running container(s) (docker inspect failed or gave nothing)"
        WARNINGS=$(( WARNINGS + 1 ))
        return 0
    fi
    while read -r name health; do
        name=${name#/}
        case "$health" in
            unhealthy)
                echo -e "  ${RED}✗${NC} $name (Docker healthcheck: unhealthy; see: docker logs --tail 50 $name)"
                UNHEALTHY=$(( UNHEALTHY + 1 )) ;;
            starting)
                echo -e "  ${YELLOW}◇${NC} $name (Docker healthcheck: still starting)" ;;
            healthy) ok=$(( ok + 1 )) ;;
        esac
    done <<<"$states"
    echo -e "  ${GREEN}✓${NC} $ok container(s) report healthy"
}

check_command() {
    local name=$1
    local cmd=$2
    
    if eval "$cmd" &>/dev/null; then
        echo -e "  ${GREEN}✓${NC} $name"
        HEALTHY=$(( HEALTHY + 1 ))
        return 0
    else
        echo -e "  ${RED}✗${NC} $name"
        UNHEALTHY=$(( UNHEALTHY + 1 ))
        return 1
    fi
}

# Print the deploy stamp and warn (never fail) if it is missing, stale or dirty.
# Stale = stamp commit differs from the local git HEAD; only checkable when a
# .git is present (the git checkout has one; an Archive/Rsync copy does not).
check_deploy_stamp() {
    echo -e "${BLUE}Deployment:${NC}"

    local head_full="" head_short="" head_branch=""
    if [ -e "$REPO_DIR/.git" ] && command -v git &>/dev/null; then
        head_full=$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null)
        head_short=$(git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null)
        head_branch=$(git -C "$REPO_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null)
    fi

    if [ ! -r "$STAMP_FILE" ]; then
        echo -e "  ${YELLOW}⚠${NC} No deploy stamp (${STAMP_FILE##*/}) — deployed version unknown; re-sync with sync-and-deploy.ps1"
        WARNINGS=$(( WARNINGS + 1 ))
        if [ -n "$head_full" ]; then
            echo "  Local git HEAD: $head_short ($head_branch)"
        fi
        return 0
    fi

    local s_short s_full s_branch s_time s_dirty
    s_short=$(sed -n 's/^short=//p' "$STAMP_FILE" | head -n1 | tr -d '\r')
    s_full=$(sed -n 's/^full=//p' "$STAMP_FILE" | head -n1 | tr -d '\r')
    s_branch=$(sed -n 's/^branch=//p' "$STAMP_FILE" | head -n1 | tr -d '\r')
    s_time=$(sed -n 's/^timestamp=//p' "$STAMP_FILE" | head -n1 | tr -d '\r')
    s_dirty=$(sed -n 's/^dirty=//p' "$STAMP_FILE" | head -n1 | tr -d '\r')

    echo "  Deployed: ${s_short:-unknown} (${s_branch:-unknown}) at ${s_time:-unknown}, dirty=${s_dirty:-unknown}"
    echo "  Full SHA: ${s_full:-unknown}"

    if [ "$s_dirty" = "true" ]; then
        echo -e "  ${YELLOW}⚠${NC} Deployed from a working tree with uncommitted changes — commit does not fully identify the code"
        WARNINGS=$(( WARNINGS + 1 ))
    fi

    if [ -z "$head_full" ]; then
        # No local .git (normal for an rsync deployment): nothing to compare against.
        return 0
    fi

    local match=""
    if [ -n "$s_full" ] && [ "$s_full" != "unknown" ]; then
        if [ "$s_full" = "$head_full" ]; then match=yes; else match=no; fi
    elif [ -n "$s_short" ] && [ "$s_short" != "unknown" ]; then
        case "$head_full" in
            "$s_short"*) match=yes ;;
            *) match=no ;;
        esac
    fi

    if [ "$match" = "yes" ]; then
        echo -e "  ${GREEN}✓${NC} Stamp matches local git HEAD ($head_short)"
    elif [ "$match" = "no" ]; then
        echo -e "  ${YELLOW}⚠${NC} Stamp (${s_short:-?}) differs from local git HEAD ($head_short) — deployment may be stale"
        WARNINGS=$(( WARNINGS + 1 ))
    else
        echo -e "  ${YELLOW}⚠${NC} Deploy stamp has no usable commit; cannot compare with local git HEAD ($head_short)"
        WARNINGS=$(( WARNINGS + 1 ))
    fi
}

# update_running LOCK: another process holds update.sh's lock. Shared and released at
# once; only asked when there is something to warn about.
update_running() {
    command -v flock &>/dev/null && [ -r "$1" ] || return 1
    ( exec 9<"$1" && flock -n -s 9 ) 2>/dev/null
    [ $? -eq 1 ]
}

# What update.sh has nothing to do for, as it sorts changed paths: files that are read
# each time they are used, tests, tools and docs. Any other path counts.
UPDATE_NO_ACTION=(':(exclude)docs' ':(exclude)changelog.d' ':(exclude).github' ':(exclude)*.md'
    ':(exclude)scripts' ':(exclude)configs/authentik' ':(exclude)configs/kohya' ':(exclude)configs/axolotl'
    ':(exclude)ui/tests' ':(exclude)ui/tools' ':(exclude)loadout-manager/tests' ':(exclude)overseer/tests'
    ':(exclude)docker/mcp/tests' ':(exclude)docker/mcp/*/tests/*' ':(exclude)configs/prometheus/tests')

# update_relation APPLIED HEAD: where HEAD stands to the commit update.sh last applied:
# same (nothing to apply) | newer | older | other (another line) | unknown
update_relation() {
    local applied rc=0
    applied=$(git -C "$REPO_DIR" rev-parse --verify --quiet "$1^{commit}" 2>/dev/null) \
        || { echo unknown; return; }
    git -C "$REPO_DIR" diff --quiet "$applied" "$2" -- . "${UPDATE_NO_ACTION[@]}" 2>/dev/null || rc=$?
    case "$rc" in
        0) echo same ;;
        1) if git -C "$REPO_DIR" merge-base --is-ancestor "$applied" "$2" 2>/dev/null; then echo newer
           elif git -C "$REPO_DIR" merge-base --is-ancestor "$2" "$applied" 2>/dev/null; then echo older
           else echo other
           fi ;;
        *) echo unknown ;;
    esac
}

# Is all of the checkout applied? update.sh records the commit it last applied in
# .last-applied-commit and, while a stack is not finished, what ran in it in
# .last-applied-commit.running. A run that succeeds records HEAD and removes the
# second. Warnings only. Neither file (update.sh never ran here): nothing to say.
# A command is given only where it cannot pull something newer or undo a rollback:
# `update.sh --to HEAD` applies what is checked out, when HEAD is not behind the record.
UPDATE_CAUSE=""   # the reason, for the summary
UPDATE_CMD=""     # the command to run, when there is a safe one
check_update_state() {
    local state_file="${UPDATE_STATE_FILE:-$SCRIPT_DIR/.last-applied-commit}"
    local run_file="$state_file.running" applied="" listed="" head="" short="" why=""
    local relation=same detail="" cmd=""
    if [ -r "$state_file" ]; then
        applied=$(head -n1 "$state_file" | tr -d '[:space:]')
    fi
    if [ -s "$run_file" ]; then
        listed=$(awk 'NF > 1 { printf "%s%s", sep, $2; sep = ", " }' "$run_file" 2>/dev/null)
        listed=${listed:-see ${run_file##*/}}
    fi
    [ -n "$applied$listed" ] || return 0

    if ! command -v git &>/dev/null; then why="git is not installed"
    elif [ ! -e "$REPO_DIR/.git" ]; then why="there is no .git here"
    elif ! head=$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null); then
        why="git cannot read this checkout, see: git -C $REPO_DIR status"
    elif [ -n "$applied" ]; then
        relation=$(update_relation "$applied" "$head")
        [ "$relation" != unknown ] || why="the recorded commit cannot be compared with HEAD"
    fi
    [ -z "$why" ] || relation=unknown
    [ "$relation" != same ] || [ -n "$listed" ] || return 0

    if update_running "$run_file.lock"; then
        echo -e "  ${YELLOW}◇${NC} update.sh is running now: results may be transient"
        return 0
    fi

    [ -z "$head" ] || short=$(git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null)
    case "$relation" in
        newer)
            UPDATE_CAUSE="the checkout is not all applied"
            detail="the checkout ($short) is ahead of what update.sh last applied (${applied:0:7})" ;;
        older)
            UPDATE_CAUSE="the checkout is older than what update.sh last applied"
            detail="the checkout ($short) is older than what update.sh last applied (${applied:0:7})" ;;
        other)
            UPDATE_CAUSE="the checkout is on another line than what update.sh last applied"
            detail="the checkout ($short) is on another line than what update.sh last applied (${applied:0:7})" ;;
        unknown)
            UPDATE_CAUSE="the checkout could not be compared"
            detail="could not compare the checkout with what update.sh last applied: $why" ;;
    esac
    if [ -n "$listed" ]; then
        UPDATE_CAUSE="the last update did not finish"
        detail="the last update did not finish (still to start again: $listed)${detail:+; $detail}"
    fi
    echo -e "  ${YELLOW}⚠${NC} ${detail^}"
    WARNINGS=$(( WARNINGS + 1 ))

    case "$relation" in
        newer|same)
            cmd="bash scripts/update.sh --to $short"
            if git -C "$REPO_DIR" symbolic-ref -q HEAD &>/dev/null; then
                UPDATE_CMD=$cmd
                echo "    fix: $cmd (applies what is checked out, pulls nothing newer)"
            else
                echo "    fix: update.sh refuses a detached HEAD: git switch -c <new-branch>, then $cmd"
            fi ;;
        older|other)
            echo "    first decide which commit this host should run: an update would change what runs" ;;
    esac
}

# What lib/docker-limit.sh says when a docker call ($1) gets no answer in time.
docker_gave_up() {
    echo -e "  ${RED}✗${NC} Docker does not answer (no reply to 'docker $1' within ${DOCKER_LIMIT}s): stopped here, nothing further was checked. See: systemctl status docker"
}

# A write of docker/.env that did not finish: the scripts that start stacks refuse, which
# is why services can be down (after a reboot, say). Read-only, a warning: nothing is
# removed or restored here.
ENV_WRITE_PENDING=0
check_env_write() {
    env_file_pending "$REPO_DIR/docker/.env" || return 0
    ENV_WRITE_PENDING=1
    echo -e "${BLUE}Configuration:${NC}"
    echo -e "  ${YELLOW}⚠${NC} $(env_file_pending_note "$REPO_DIR/docker/.env")"
    WARNINGS=$(( WARNINGS + 1 ))
    echo ""
}

# Is the storage root on the data disk (lib/data-disk.sh)? A machine that has set no
# marker gets one line, which counts as nothing.
check_data_disk() {
    local root=${STORAGE_ROOT:-/data}
    data_disk_check "$root" rw || true
    [ "$DATA_DISK_STATE" != unset ] || [ -n "$DATA_DISK_SAYS" ] || return 0
    case "$DATA_DISK_STATE" in
        ok)
            echo -e "  ${GREEN}✓${NC} Data disk: $root holds this machine's marker"
            HEALTHY=$(( HEALTHY + 1 )) ;;
        bad)
            echo -e "  ${RED}✗${NC} $DATA_DISK_SAYS"
            UNHEALTHY=$(( UNHEALTHY + 1 )) ;;
        unsure)
            echo -e "  ${YELLOW}⚠${NC} $DATA_DISK_SAYS"
            WARNINGS=$(( WARNINGS + 1 )) ;;
        *) echo -e "  ${YELLOW}◇${NC} $DATA_DISK_SAYS" ;;
    esac
    echo ""
}

# Apps still waiting for their first user, and a Loadout API without a key (#579).
# Warnings: the services work, but anyone who reaches them can take them over. An answer
# that cannot be read is a warning too, never "fine".
# Authentik without an owner is a failure.
FIRST_OWNER_OPEN=""
AUTHENTIK_NO_OWNER=""
check_first_owners() {
    local state name note
    while IFS='|' read -r state name note <&3; do
        case "$state|$name" in
            "ok|"*)      echo -e "  ${GREEN}✓${NC} $name $note" ;;
            "skipped|"*) echo -e "  ${YELLOW}◇${NC} $name ($note)" ;;
            "open|Authentik")
                echo -e "  ${RED}✗${NC} $name: $note"
                UNHEALTHY=$(( UNHEALTHY + 1 ))
                AUTHENTIK_NO_OWNER=1 ;;
            *)
                echo -e "  ${YELLOW}⚠${NC} $name: $note"
                WARNINGS=$(( WARNINGS + 1 ))
                [ "$state" != open ] || FIRST_OWNER_OPEN="$FIRST_OWNER_OPEN, $name" ;;
        esac
    done 3< <(first_owner_rows)
    FIRST_OWNER_OPEN=${FIRST_OWNER_OPEN#, }
    [ -z "$FIRST_OWNER_OPEN$AUTHENTIK_NO_OWNER" ] || echo "    fix: $FIRST_OWNER_DOC"
}

# The nightly backup (#578), without root: the run directories are readable by root only,
# so the runs come from the loadout manager's /metrics (no key needed; api/backup.py
# reads their manifests), and the timer from systemctl. A failed or overdue backup and a
# stopped timer are failures; anything that cannot be told is a warning, never a pass.
check_backups() {
    # "20 min", "5 h": rounded down, but hours round up once over the limit, so an
    # overdue age never reads "26 h (limit 26 h)"
    backup_age() {
        if [ "$1" -lt 60 ]; then echo "under 1 min"
        elif [ "$1" -lt 3600 ]; then echo "$(( $1 / 60 )) min"
        elif [ "$1" -gt "$overdue_after" ]; then echo "$(( ($1 + 3599) / 3600 )) h"
        else echo "$(( $1 / 3600 )) h"
        fi
    }
    local metrics data ok age success_age load state
    local timer=ai-workstation-backup.timer overdue_after=$(( 26 * 3600 ))   # as alerts.yml
    local journal="journalctl -u ai-workstation-backup"
    echo -e "${BLUE}Backups:${NC}"

    metrics=$(curl -sf --max-time 10 http://localhost:8800/metrics 2>/dev/null)
    data=$(sed -n 's/^loadout_backup_data_available \([0-9]*\)$/\1/p' <<<"$metrics")
    ok=$(sed -n 's/^loadout_backup_last_run_success \([0-9]*\)$/\1/p' <<<"$metrics")
    age=$(sed -n 's/^loadout_backup_last_run_age_seconds \([0-9]*\)$/\1/p' <<<"$metrics")
    success_age=$(sed -n 's/^loadout_backup_last_success_age_seconds \([0-9]*\)$/\1/p' <<<"$metrics")

    if [ "$data" = 0 ]; then
        echo -e "  ${YELLOW}⚠${NC} No backup data: no finished backup run could be read, so nothing shows the data is backed up"
        WARNINGS=$(( WARNINGS + 1 ))
    elif [ "$data" != 1 ] || [ -z "$ok" ] || [ -z "$age" ]; then
        echo -e "  ${YELLOW}⚠${NC} Backup result unknown: no backup metrics from the loadout manager (:8800/metrics)"
        WARNINGS=$(( WARNINGS + 1 ))
    else
        if [ "$ok" = 1 ]; then
            echo -e "  ${GREEN}✓${NC} Last backup succeeded ($(backup_age "$age") ago)"
            HEALTHY=$(( HEALTHY + 1 ))
        else
            echo -e "  ${RED}✗${NC} Last backup failed ($(backup_age "$age") ago): see its MANIFEST.txt and $journal"
            UNHEALTHY=$(( UNHEALTHY + 1 ))
        fi
        if [ -z "$success_age" ]; then
            echo -e "  ${RED}✗${NC} Backup overdue: no run has succeeded"
            UNHEALTHY=$(( UNHEALTHY + 1 ))
        elif [ "$success_age" -gt "$overdue_after" ]; then
            echo -e "  ${RED}✗${NC} Backup overdue: last successful run $(backup_age "$success_age") ago (limit 26 h)"
            UNHEALTHY=$(( UNHEALTHY + 1 ))
        elif [ "$ok" != 1 ]; then
            echo "    last successful run $(backup_age "$success_age") ago"
        fi
    fi

    load=$(systemctl show -p LoadState --value "$timer" 2>/dev/null)
    case "$load" in
        "")
            echo -e "  ${YELLOW}⚠${NC} $timer: state unknown (systemctl cannot reach systemd)"
            WARNINGS=$(( WARNINGS + 1 )) ;;
        not-found)
            echo -e "  ${YELLOW}⚠${NC} $timer is not installed: no nightly backup (sudo bash scripts/install-backup-timer.sh)"
            WARNINGS=$(( WARNINGS + 1 )) ;;
        *)
            state=$(systemctl is-active "$timer" 2>/dev/null)
            if [ "$state" = active ]; then
                echo -e "  ${GREEN}✓${NC} $timer is active"
                HEALTHY=$(( HEALTHY + 1 ))
            else
                echo -e "  ${RED}✗${NC} $timer is ${state:-not active}: no nightly backup (sudo systemctl start $timer)"
                UNHEALTHY=$(( UNHEALTHY + 1 ))
            fi ;;
    esac
}

echo -e "${BLUE}=== AI Workstation Health Check ===${NC}"
echo -e "Time: $(date)"
echo ""

# 0. Deployment stamp — is the code on this host the code in the repo?
# Warnings only: a stale or unstamped deployment does not fail the health check.
check_deploy_stamp
check_update_state
echo ""
check_env_write
check_data_disk

# 1. Docker and basic infrastructure
echo -e "${BLUE}Infrastructure:${NC}"
# Ask once first: a hung Docker ends the run here (lib/docker-limit.sh).
docker ps -q &>/dev/null || true
check_command "Docker daemon" "docker info &>/dev/null"
check_command "Docker compose" "docker compose version &>/dev/null"

# 2. Storage services
echo ""
echo -e "${BLUE}Storage Services:${NC}"
check_service "MinIO (S3)" "http://localhost:9000/minio/health/live" "200"
# Console serves its login SPA with 200 unauthenticated; the former 403 expectation was
# wrong (TASK-120). Only 200 is accepted: 403 or a redirect would mean something changed.
check_service "MinIO Console" "http://localhost:9001" "200"
check_service "Qdrant (Vector DB)" "http://localhost:6333/" "200"
# Postgres speaks no HTTP. The old check expected HTTP 000 from :5432, which is
# exactly what a dead Postgres returns, so it passed when Postgres was down.
check_command "PostgreSQL (pg_isready)" "docker exec postgres pg_isready"
check_db_role_passwords

# 3. Monitoring services
echo ""
echo -e "${BLUE}Monitoring Services:${NC}"
check_service "Prometheus" "http://localhost:9091/-/healthy" "200"
check_service "Alertmanager" "http://localhost:9093/-/healthy" "200"
check_service "Grafana" "http://localhost:3001/api/health" "200"
check_service "Node Exporter" "http://localhost:9100/metrics" "200"
# cAdvisor redirects / to /containers/ (307), so 307 is healthy; 200 kept in case that changes
check_service "cAdvisor" "http://localhost:8989/" "200|307"
check_container "DCGM Exporter" dcgm-exporter

# 4. Authentication & Gateway
echo ""
echo -e "${BLUE}Authentication & Gateway:${NC}"
# Unauthenticated IdP redirects / to its login/flow page (302), which is correct behaviour
check_service "Authentik" "http://localhost:9080" "200|302"
# No published port. Its background tasks (e-mail, blueprints, outposts) run here.
check_container "Authentik worker" authentik-worker
# A running container is not a serving database: ask Postgres itself.
check_command "Authentik PostgreSQL (pg_isready)" "docker exec authentik-postgres pg_isready"
check_container "Authentik Redis" authentik-redis
# Caddy (HTTPS gateway, phase 13; optional): /.health answers without auth. -k: the
# certificate comes from Caddy's internal CA, which this host need not trust (#291).
# Deployed means what it means to start-all.sh, which then starts it at boot: the
# Caddyfile of phase 13 is there and CADDY_ENABLED is not false.
CADDYFILE="${CADDYFILE:-/data/caddy/Caddyfile}"
if container_running caddy; then
    check_command "Caddy (https://localhost/.health)" "curl -skf --max-time 5 -o /dev/null https://localhost:443/.health"
elif service_disabled caddy || REPO_ROOT="$REPO_DIR" caddy_disabled; then
    echo -e "  ${YELLOW}◇${NC} Caddy (disabled)"
elif [ -f "$CADDYFILE" ]; then
    echo -e "  ${YELLOW}⚠${NC} Caddy (not running, but $CADDYFILE is deployed: the https:// addresses are down. Start: docker compose -f docker/compose.caddy.yml up -d)"
    WARNINGS=$(( WARNINGS + 1 ))
else
    echo -e "  ${YELLOW}◇${NC} Caddy (not running)"
fi

# 5. GPU Orchestration
echo ""
echo -e "${BLUE}GPU Orchestration:${NC}"
check_service "Loadout Manager" "http://localhost:8800/health" "200"

# Ask the loadout manager what should be running. Everything GPU-managed below
# is derived from this. Unreachable /status is its own failure.
LOADOUT_STATUS_OK=0
LOADOUT_LAST_ERROR=""
LOADOUT_SWITCHING=0
ACTIVE_PROFILE=""
RUNNING_SERVICES=""
# The key goes to curl as a config line on stdin (-K -), not on its command line
# where `ps` shows it to every local user (#394). No key: an empty config.
auth_cfg=""
if [ -n "${LOADOUT_API_KEY:-}" ]; then
    auth_cfg=${LOADOUT_API_KEY//\\/\\\\}
    auth_cfg=${auth_cfg//\"/\\\"}
    auth_cfg="header = \"X-API-Key: $auth_cfg\""
fi
if status_json=$(printf '%s\n' "$auth_cfg" | curl -sf --max-time 10 --noproxy '*' -K - http://localhost:8800/status 2>/dev/null) && [ -n "$status_json" ]; then
    LOADOUT_STATUS_OK=1
    ACTIVE_PROFILE=$(echo "$status_json" | sed -n 's/.*"active_profile":"\([^"]*\)".*/\1/p')
    # "last_error":null when the last switch/stop succeeded, else a JSON string.
    # A failed switch leaves running_services empty AND sets last_error, so this
    # is what tells "nothing active" from "the switch failed".
    if echo "$status_json" | grep -Eq '"last_error": ?[^ n]|"last_error": ?n[^u]'; then
        LOADOUT_LAST_ERROR=$(echo "$status_json" | sed -nE 's/.*"last_error": ?"(([^"\\]|\\.)*)".*/\1/p')
        LOADOUT_LAST_ERROR=${LOADOUT_LAST_ERROR:-"(see GET :8800/status)"}
    fi
    echo "$status_json" | grep -Eq '"switching": ?true' && LOADOUT_SWITCHING=1
    RUNNING_SERVICES=$(echo "$status_json" | grep -o '"running_services":\[[^]]*\]' \
        | sed 's/^[^[]*\[//; s/\]$//' | tr -d '"' | tr ',' ' ')
    # A listed service the host opted out of since (DISABLED_SERVICES) is only
    # required while it runs, as check_wanted has it.
    wanted_services=""
    for svc in $RUNNING_SERVICES; do
        if service_disabled "$svc" && ! container_running "$svc"; then
            echo -e "  ${YELLOW}◇${NC} $svc (disabled)"
        else
            wanted_services="$wanted_services $svc"
        fi
    done
    RUNNING_SERVICES="${wanted_services# }"
    echo -e "  ${GREEN}✓${NC} Loadout status (/status)"
    HEALTHY=$(( HEALTHY + 1 ))
    if [ -n "$LOADOUT_LAST_ERROR" ]; then
        echo -e "  ${RED}✗${NC} Loadout manager reports a failed switch/stop: $LOADOUT_LAST_ERROR"
        UNHEALTHY=$(( UNHEALTHY + 1 ))
    fi
    if [ "$LOADOUT_SWITCHING" -eq 1 ]; then
        echo -e "  ${YELLOW}⚠${NC} A loadout switch is in progress; GPU service results may be transient"
        WARNINGS=$(( WARNINGS + 1 ))
    fi
else
    echo -e "  ${RED}✗${NC} Loadout status (/status unreachable; GPU services not checked, always-on services only)"
    UNHEALTHY=$(( UNHEALTHY + 1 ))
fi

# 6. Inference services
echo ""
echo -e "${BLUE}Inference Services (loadout: ${ACTIVE_PROFILE:-unknown}):${NC}"
if [ "$LOADOUT_STATUS_OK" -eq 1 ]; then
    if [ -z "$RUNNING_SERVICES" ]; then
        # Empty without last_error = nothing active (e.g. after /stop): a warning.
        # Empty WITH last_error was already counted as a failure above.
        echo -e "  ${YELLOW}⚠${NC} Loadout manager reports no running services (no active loadout)"
        WARNINGS=$(( WARNINGS + 1 ))
    fi
    for svc in $RUNNING_SERVICES; do
        case "$svc" in
            vllm-*)
                port=$(vllm_port "$svc")
                if [ -z "$port" ]; then
                    echo -e "  ${RED}✗${NC} $svc (no published port found)"
                    UNHEALTHY=$(( UNHEALTHY + 1 ))
                else
                    check_service "$svc (:$port)" "http://localhost:$port/health" "200"
                fi ;;
            # checked in their own sections below
            comfyui|rembg|kohya|whisper|label-studio|jupyterlab) ;;
            axolotl) check_batch "$svc" ;;
            # the rest of compose.training.yml and compose.studio.yml, and anything new
            *) check_container "$svc" "$svc" ;;
        esac
    done
fi
# vllm-embed is always checked when its container is up, even if /status is
# unreachable or does not list it (it is not part of every loadout).
if container_running vllm-embed && ! in_running_services vllm-embed; then
    check_service "vllm-embed (:8003)" "http://localhost:8003/health" "200"
fi
# ComfyUI and Kohya are loadout-managed GPU services too: required only when listed.
if in_running_services comfyui; then
    check_service "ComfyUI" "http://localhost:8188/system_stats" "200"
fi
# rembg: required when the active loadout lists it (image-studio). Otherwise
# optional: deploy-phase04.sh starts it too, and a loadout switch stops it.
check_listed "rembg" rembg "http://localhost:8190/api" "200"
check_service "Open WebUI" "http://localhost:3000" "200"
check_service "SearXNG" "http://localhost:8080" "200"

# 7. Training services (optional)
echo ""
echo -e "${BLUE}Training Services:${NC}"
if [ "$LOADOUT_STATUS_OK" -eq 1 ]; then
    if in_running_services kohya; then
        check_service "Kohya" "http://localhost:7860" "200"
    else
        echo -e "  ${YELLOW}◇${NC} Kohya (not in active loadout)"
    fi
else
    check_optional "Kohya" kohya "http://localhost:7860" "200"
fi
# Unauthenticated / redirects to the login page (302)
check_listed "Label Studio" label-studio "http://localhost:8081" "200|302"
# base_url=/jupyter (compose.training.yml): / is a 404; the login page is a 200
check_listed "JupyterLab" jupyterlab "http://localhost:8888/jupyter/login" "200|302"

# 8. Agentic services
echo ""
echo -e "${BLUE}Agentic Services:${NC}"
check_service "n8n" "http://localhost:5678" "200"
check_optional "OpenHands" openhands "http://localhost:3003" "200"
check_overseer
DIFY_WANTED=0
dify_at_boot "$REPO_DIR/docker/.env" && DIFY_WANTED=1
dify_problem=$(dify_at_boot_problem "$REPO_DIR/docker/.env")
if [ -n "$dify_problem" ]; then
    echo -e "  ${YELLOW}⚠${NC} $dify_problem"
    WARNINGS=$(( WARNINGS + 1 ))
fi
check_dify "Dify API" dify-api "http://localhost:5001/health" "200"
# 200 only once the database is migrated (500 = MIGRATION_ENABLED missing, #244)
check_dify "Dify console API (/console/api/setup)" dify-api "http://localhost:5001/console/api/setup" "200"
check_dify "Dify Web" dify-web "http://localhost:3010" "200|307"
if [ "$DIFY_WANTED" -eq 1 ] || container_running dify-api; then
    check_container "Dify worker" dify-worker
    check_container "Dify beat" dify-beat
    check_container "Dify plugin daemon" dify-plugin-daemon
    # Dify's outbound requests and code nodes go through it (#305)
    check_container "Dify SSRF proxy" dify-ssrf-proxy
    check_container "Dify Redis" dify-redis
    check_container "Dify code sandbox" dify-sandbox
fi
# Dify has its own Postgres (not the storage one); checked when it is deployed
if [ "$DIFY_WANTED" -eq 1 ] || container_running dify-db; then
    check_command "Dify PostgreSQL (pg_isready)" "docker exec dify-db pg_isready"
else
    echo -e "  ${YELLOW}◇${NC} Dify PostgreSQL (not running)"
fi
check_wanted "MCP Filesystem Server" mcp-filesystem
check_wanted "MCP Fetch Server" mcp-fetch
check_wanted "MCP Browser Server" mcp-browser
# The only way in and out of mcp-fetch and mcp-browser (#68).
if container_running mcp-fetch || container_running mcp-browser; then
    check_container "MCP relay (in front of fetch and browser)" mcp-relay
    check_container "MCP egress proxy" mcp-egress
fi

# 9. Voice services
echo ""
echo -e "${BLUE}Voice Services:${NC}"
check_listed "Whisper (Speech-to-Text)" whisper "http://localhost:9099/health" "200"
# Port 5000 is piper-openai, the OpenAI TTS adapter in front of Piper (no /api/synthesize)
check_optional "Piper (Text-to-Speech)" piper-openai "http://localhost:5000/health" "200"

# 10. Observability
echo ""
echo -e "${BLUE}Observability:${NC}"
# In the storage stack, which start-all.sh starts: where that stack's Postgres is
# there, a Langfuse that does not run is worth a warning.
if ! container_running langfuse && ! service_disabled langfuse \
        && docker inspect -f '{{.State.Status}}' postgres &>/dev/null; then
    echo -e "  ${YELLOW}⚠${NC} Langfuse (not running, but the storage stack is deployed. Start: docker compose -f docker/compose.storage.yml up -d --no-deps langfuse)"
    WARNINGS=$(( WARNINGS + 1 ))
else
    check_optional "Langfuse" langfuse "http://localhost:3002" "200|307"
fi

# 10b. Docker's own healthchecks, for every running container that has one
echo ""
echo -e "${BLUE}Docker Healthchecks:${NC}"
check_docker_health

# Unclaimed apps and the open API
echo ""
echo -e "${BLUE}Owner Accounts & API Access:${NC}"
check_first_owners

# 11. GPU Status
echo ""
echo -e "${BLUE}GPU Status:${NC}"
if command -v nvidia-smi &>/dev/null; then
    echo "  GPU Summary:"
    nvidia-smi --query-gpu=index,name,temperature.gpu,utilization.gpu,memory.used,memory.total \
        --format=csv,noheader,nounits 2>/dev/null | \
        while read -r line; do
            echo "$line" | awk -F', ' '{printf "    GPU%s: %.2f°C | %s%% util | %s/%sM\n", $1,$3,$4,$5,$6}'
        done || echo -e "    ${YELLOW}(nvidia-smi not available)${NC}"
    
    # Persistence mode keeps the driver loaded between CUDA processes. The packaged
    # nvidia-persistenced unit starts the daemon with --no-persistence-mode, so the
    # service can be "active" while every GPU is Disabled (scripts/enable-gpu-persistence.sh).
    # A degradation, not an outage: warn only.
    persist_all=$(nvidia-smi --query-gpu=persistence_mode --format=csv,noheader 2>/dev/null || true)
    if [ -n "$persist_all" ] && grep -qvi '^ *enabled *$' <<<"$persist_all"; then
        echo -e "  ${YELLOW}⚠${NC} Persistence mode is not Enabled on every GPU (fix: bash scripts/enable-gpu-persistence.sh --apply)"
        WARNINGS=$(( WARNINGS + 1 ))
    fi

    # Uncorrected ECC errors since the driver loaded: the count the
    # GPUECCDoublebitError alert uses. A card with ECC off answers [N/A].
    ecc_gpus=$(nvidia-smi --query-gpu=index,ecc.errors.uncorrected.volatile.total \
        --format=csv,noheader 2>/dev/null | \
        awk -F', *' '$2 ~ /^[0-9]+$/ && $2 > 0 { printf "%sGPU%s: %s", sep, $1, $2; sep = ", " }' || true)
    if [ -n "$ecc_gpus" ]; then
        echo -e "  ${RED}⚠${NC} Uncorrected ECC errors (${ecc_gpus}): stop the workloads and reboot. If they come back, suspect the card; details: nvidia-smi -q -d ECC,ROW_REMAPPER"
        WARNINGS=$(( WARNINGS + 1 ))
    fi
else
    echo -e "  ${YELLOW}◇${NC} nvidia-smi not available"
fi

# 12. Active Loadout Profile
echo ""
echo -e "${BLUE}Active Loadout Profile:${NC}"
if [ "$LOADOUT_STATUS_OK" -eq 1 ]; then
    echo -e "  Profile: ${GREEN}${ACTIVE_PROFILE:-none}${NC}"
    echo -e "  Services: ${RUNNING_SERVICES:-none}"
else
    echo -e "  ${RED}(unable to reach Loadout Manager /status)${NC}"
fi

# 13. Storage and Resource Usage
echo ""
echo -e "${BLUE}Storage & Resources:${NC}"
if df /data &>/dev/null; then
    # Counted as on the dashboard and by the FilesystemCritical alert: used is all
    # that is not available, root's reserved blocks included (df's Use% leaves
    # them out, and reads lower).
    read -r disk_used disk_total disk_pct disk_high < <(df -Pk /data | awk '
        function human(k,    i) {
            for (i = 1; k >= 1024 && i < 5; i++) k /= 1024
            return sprintf(k < 10 ? "%.1f%s" : "%.0f%s", k, substr("KMGTP", i, 1))
        }
        NR == 2 && $2 > 0 {
            used = $2 - $4
            print human(used), human($2), sprintf("%.1f", 100 * used / $2), (100 * used > 85 * $2)
        }')
    if [ -n "$disk_pct" ]; then
        echo "  Data volume: $disk_used used of $disk_total ($disk_pct%)"

        # Check if usage is high
        if [ "$disk_high" -eq 1 ]; then
            echo -e "  ${YELLOW}⚠ Storage >85% full${NC}"
            WARNINGS=$(( WARNINGS + 1 ))
        fi
    fi
fi

# System RAM
if command -v free &>/dev/null; then
    # The share from bytes: `free -h` may give the two in different units.
    ram_pct=$(free -b | awk 'NR==2 && $2 > 0 {printf "%.0f", 100 * $3 / $2}')
    free -h | awk -v pct="$ram_pct" 'NR==2 {printf "  System RAM: %s used of %s (%s%%)\n", $3, $2, pct}'
fi

# 14. Backups
echo ""
check_backups

# Summary
echo ""
echo -e "${BLUE}Summary:${NC}"
total=$((HEALTHY + UNHEALTHY))
if [ $UNHEALTHY -eq 0 ] && [ -n "$UPDATE_CAUSE" ]; then
    echo -e "  ${YELLOW}⚠ No failed checks, but $UPDATE_CAUSE${NC} ($HEALTHY/$total running)"
elif [ $UNHEALTHY -eq 0 ]; then
    echo -e "  ${GREEN}✓ All services healthy${NC} ($HEALTHY/$total running)"
elif [ $UNHEALTHY -le 3 ]; then
    echo -e "  ${YELLOW}⚠ Minor issues detected${NC} ($HEALTHY/$total healthy, $UNHEALTHY failed)"
else
    echo -e "  ${RED}✗ Multiple failures${NC} ($HEALTHY/$total healthy, $UNHEALTHY failed)"
fi

if [ $WARNINGS -gt 0 ]; then
    echo -e "  ${YELLOW}⚠ $WARNINGS warning(s)${NC}"
fi
# repeated here: `systemctl status` shows only the end of the timer's output
if [ "$DATA_DISK_STATE" = bad ]; then
    echo -e "  ${RED}✗${NC} $DATA_DISK_SAYS"
fi
if [ -n "$AUTHENTIK_NO_OWNER" ]; then
    echo -e "  ${RED}✗${NC} Authentik has no owner account yet (see Owner Accounts & API Access above)"
fi
if [ -n "$FIRST_OWNER_OPEN" ]; then
    echo -e "  ${YELLOW}⚠${NC} Open to anyone who reaches it: $FIRST_OWNER_OPEN (see Owner Accounts & API Access above)"
fi
if [ -n "$UPDATE_CAUSE" ]; then
    echo -e "  ${YELLOW}⚠${NC} ${UPDATE_CAUSE^}: ${UPDATE_CMD:+$UPDATE_CMD, }see Deployment above"
fi
if [ "$ENV_WRITE_PENDING" -eq 1 ]; then
    echo -e "  ${YELLOW}⚠${NC} A write of docker/.env did not finish: stacks are not started (see Configuration above)"
fi

echo ""
echo -e "Check Grafana dashboards at ${BLUE}https://ai.local/grafana/${NC}"
echo -e "View Authentik admin at ${BLUE}http://${WORKSTATION_HOST}:9080/if/admin/${NC}"

# Exit with appropriate code
[ $UNHEALTHY -eq 0 ]
