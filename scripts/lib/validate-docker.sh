#!/usr/bin/env bash
# Shared helper of validate-phase*.sh: Docker that hangs, Ctrl-C, and what is missing to
# check at all: a Docker that cannot be asked, `docker compose`, a tool such as curl.
# Sourcing this puts the time limit of lib/docker-limit.sh on every docker call.
#
# Usage: source "$REPO_ROOT/scripts/lib/validate-docker.sh"
#        docker_ask || check_fail "$DOCKER_WHY"    # once, before anything asks Docker
# DOCKER_ANSWERS=0 afterwards: what a container does is then not known, so a check that
# asks Docker says "not checked", never "not running". COMPOSE_ANSWERS=0: `docker
# compose` does not work either (it needs no daemon and no permission).
#        compose_ask || check "$COMPOSE_WHY" false        # where compose files are checked
#        need_tools curl jq || check "$TOOLS_WHY" false   # host tools the checks call
#        repo_cd "$REPO_ROOT"                             # where they read the repo's files

# shellcheck source=docker-limit.sh
source "$(dirname "${BASH_SOURCE[0]}")/docker-limit.sh"

# Ctrl-C ends the script also when the docker CLI catches it and exits by itself. By
# the signal, not by `exit 130`: deploy-all.sh --validate has to stop as well, and
# bash goes on after a script that exits, whatever the status.
trap 'trap - INT; kill -s INT "$$"' INT

docker_gave_up() {   # $1: the docker command that got no answer
    printf "✗ Docker does not answer (no reply to 'docker %s' within %ss): stopped here, nothing further was checked. See: systemctl status docker\n" "$1" "$DOCKER_LIMIT"
}

DOCKER_ANSWERS=1
COMPOSE_ANSWERS=1
DOCKER_WHY=""
COMPOSE_WHY=""
TOOLS_WHY=""

# docker_ask: ask Docker once. 1 when it cannot be asked, with Docker's own reason and
# one next step in DOCKER_WHY.
docker_ask() {
    local out rc=0 step="see: systemctl status docker"
    # type -P: the program, not the function of lib/docker-limit.sh
    if [[ -z "$(type -P docker)" ]]; then
        out="docker is not installed (no docker on PATH)"
        step="install it: bash scripts/deploy-phase02.sh"
    else
        out=$(docker ps -q 2>&1 >/dev/null) || rc=$?
        (( rc != 0 )) || return 0
        # the last line, without control characters and backslashes (check() uses echo -e)
        out=$(printf '%s\n' "$out" | tr -d '\000-\010\013-\037\134\177' | awk 'NF { line = $0 } END { print substr(line, 1, 300) }')
        [[ -n "$out" ]] || out="'docker ps' failed with exit status $rc"
        case "$out" in
            *"permission denied"*)
                step="add yourself to the docker group, then log in again: sudo usermod -aG docker $(id -un)" ;;
            *"Cannot connect to the Docker daemon"*|*"failed to connect to the docker API"*)
                step="start it: sudo systemctl start docker" ;;
        esac
    fi
    DOCKER_ANSWERS=0
    docker compose version > /dev/null 2>&1 || COMPOSE_ANSWERS=0
    DOCKER_WHY="Docker cannot be asked: $out. What needs it is not checked. Next: $step"
    return 1
}

# docker_check / compose_check <description> <command>...: the caller's check(), for a
# check that asks Docker / `docker compose`.
docker_check() {
    if (( DOCKER_ANSWERS )); then check "$@"; else check "$1: not checked, cannot query docker" false; fi
}
compose_check() {
    if (( COMPOSE_ANSWERS )); then check "$@"; else check "$1: not checked, docker compose does not answer" false; fi
}

# compose_ask: does `docker compose` work? 1 when it does not while Docker itself
# answers (the plugin is missing), with what to do in COMPOSE_WHY. Without Docker,
# docker_ask has said it.
compose_ask() {
    (( DOCKER_ANSWERS )) || return 0
    ! docker compose version > /dev/null 2>&1 || return 0
    COMPOSE_ANSWERS=0
    COMPOSE_WHY="docker compose does not answer, so the compose files are not checked. Is the plugin installed? Next: sudo apt install docker-compose-plugin"
    return 1
}

# tool_missing <tool>...: 0 when one of them is not installed; NO_TOOL says which.
NO_TOOL=""
tool_missing() {
    local tool
    NO_TOOL=""
    for tool in "$@"; do
        [[ -n "$(type -P "$tool")" ]] || NO_TOOL+="${NO_TOOL:+ and }$tool"
    done
    [[ -n "$NO_TOOL" ]] || return 1
    NO_TOOL+=" not installed"
}
# need_tools <tool>...: at the start, 1 when one is missing, with the next step in
# TOOLS_WHY. The names are those of the packages too.
need_tools() {
    local tool missing=""
    for tool in "$@"; do
        [[ -n "$(type -P "$tool")" ]] || missing+="${missing:+ }$tool"
    done
    [[ -n "$missing" ]] || return 0
    TOOLS_WHY="Not installed: $missing. What needs it is not checked. Next: sudo apt install $missing"
    return 1
}
# tool_check "<tool>..." <description> <command>...: the caller's check(), for a check
# that calls these tools.
tool_check() {
    local tools=$1
    shift
    # shellcheck disable=SC2086  # one tool per word
    if tool_missing $tools; then check "$1: not checked, $NO_TOOL" false; else check "$@"; fi
}

# lacks_tool <what> <tool>...: 0 after a check_fail of the caller that <what> is not
# checked, when one of the tools is not installed.
lacks_tool() {
    local what=$1
    shift
    tool_missing "$@" || return 1
    check_fail "$what not checked: $NO_TOOL"
}

# http_check <description> <command>...: tool_check for one that asks with curl.
http_check() { tool_check "curl" "$@"; }

# http_answer <url> [<regex>] [<seconds>]: 0 when <url> answers with a body that is not
# empty and matches <regex>. Without one, a redirect counts too (a page that sends to its
# sign-in). Else returns 1: ANSWER_EMPTY is 1 for an empty body, ANSWER_WHY says what was wrong with an answer, never quoting
# it, and stays empty when the request itself failed.
http_answer() {
    local out code body
    ANSWER_WHY="" ANSWER_EMPTY=0
    out=$(curl -sf --max-time "${3:-10}" --noproxy '*' -w '\n%{http_code}' "$1" 2>/dev/null) || return 1
    code=${out##*$'\n'}
    body=${out%$'\n'*}
    [[ "$code" != 3?? || -n "${2:-}" ]] || return 0
    if [[ "$body" != *[![:space:]]* ]]; then
        ANSWER_EMPTY=1
        ANSWER_WHY="$1 answers HTTP $code with an empty body"
    elif [[ -n "${2:-}" && ! "$body" =~ $2 ]]; then
        ANSWER_WHY="$1 answers HTTP $code, but not as this service does (is another program on that port?)"
    else
        return 0
    fi
    return 1
}

# answer_check <description> <url> [<regex>]: http_check with http_answer, and says what
# was wrong with an answer.
answer_check() {
    ANSWER_WHY=""
    http_check "$1" "http_answer $(printf '%q ' "${@:2}")"
    [[ -z "$ANSWER_WHY" ]] || echo "   $ANSWER_WHY"
}

# repo_cd <repo root>: change to it, for checks that read the repo's files. A relative
# path in the environment still means the folder the script was started in.
repo_cd() {
    local name
    for name in LOADOUT_STATE_FILE TMPDIR DOCKER_CONFIG DOCKER_CERT_PATH; do
        [[ -z "${!name:-}" || "${!name}" == /* ]] || printf -v "$name" '%s' "$PWD/${!name}"
    done
    cd "$1" || exit 1
}

# docker_within <factor> <command>...: for what runs inside a container (`docker exec`),
# which can take longer than Docker's own answers, or hang while Docker is fine. The
# docker calls of <command> get <factor> times the limit, and one that runs into it
# returns 124 and sets DOCKER_SILENT to the seconds; the script goes on.
DOCKER_SILENT=""
docker_within() {
    local DOCKER_LIMIT=$(( DOCKER_LIMIT * $1 )) DOCKER_SOFT=1
    shift
    DOCKER_SILENT=""
    "$@"
}
