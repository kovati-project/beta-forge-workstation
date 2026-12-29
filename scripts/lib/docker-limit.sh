#!/usr/bin/env bash
# Shared helper: a time limit on every docker call, so that a Docker that hangs ends a
# check instead of holding it (and the timer behind it) for ever. Sourcing this wraps
# `docker`, also for the calls made by other libs. healthcheck.sh and predeploy-check.sh.
#
# Ask once first with docker_answers and stop when it says no: the limit on the later
# calls is only a safety net, and they must not each wait for it.
#
# Usage: source "$REPO_ROOT/scripts/lib/docker-limit.sh"
#        docker_answers || exit 1      # say "Docker does not answer" first
# DOCKER_CALL_TIMEOUT: seconds for one call (default 30; 0 counts as the default).

# shellcheck source=wait-helpers.sh
source "$(dirname "${BASH_SOURCE[0]}")/wait-helpers.sh"   # wait_seconds

DOCKER_LIMIT=$(wait_seconds "${DOCKER_CALL_TIMEOUT:-30}" 30 DOCKER_CALL_TIMEOUT)
(( DOCKER_LIMIT > 0 )) || DOCKER_LIMIT=30

# timeout runs the docker on PATH, not this function. -k: kill one that ignores TERM.
docker() { timeout -k 5 "$DOCKER_LIMIT" docker "$@"; }

# docker_answers: ask the daemon once. False only when no answer came in time: a Docker
# that is stopped or refuses answers at once, and the checks then say what fails.
docker_answers() {
    local rc=0
    docker ps -q >/dev/null 2>&1 || rc=$?
    (( rc != 124 && rc != 137 ))
}
