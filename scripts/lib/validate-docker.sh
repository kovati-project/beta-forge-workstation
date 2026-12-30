#!/usr/bin/env bash
# Shared helper of validate-phase*.sh: Docker that hangs, Ctrl-C, and a Docker that
# cannot be asked. Sourcing this puts the time limit of lib/docker-limit.sh on every
# docker call.
#
# Usage: source "$REPO_ROOT/scripts/lib/validate-docker.sh"
#        docker_ask || check_fail "$DOCKER_WHY"    # once, before anything asks Docker
# DOCKER_ANSWERS=0 afterwards: what a container does is then not known, so a check that
# asks Docker says "not checked", never "not running". COMPOSE_ANSWERS=0: `docker
# compose` does not work either (it needs no daemon and no permission).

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
