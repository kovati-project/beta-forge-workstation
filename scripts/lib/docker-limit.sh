#!/usr/bin/env bash
# Shared helper: a time limit on every docker call, so that a Docker that hangs ends a
# check instead of holding it (and the timer behind it) for ever. Sourcing this wraps
# `docker`, also for the calls made by other libs. healthcheck.sh, predeploy-check.sh,
# reset-secrets.sh and setup-minio-buckets.sh; validate-phase*.sh through
# lib/validate-docker.sh.
#
# A call that gets no answer in time ends the whole script with exit 1, so that no later
# call waits again: from a $(...) or a <(...) too, hence the signal and the mark below.
#
# Usage: source "$REPO_ROOT/scripts/lib/docker-limit.sh"
#        docker_gave_up() { echo "Docker does not answer (docker $1)"; }   # the caller's words
#        docker ps -q >/dev/null 2>&1 || true      # ask once first
# DOCKER_CALL_TIMEOUT: seconds for one call (default 30; 0 counts as the default).

# shellcheck source=wait-helpers.sh
source "$(dirname "${BASH_SOURCE[0]}")/wait-helpers.sh"   # wait_seconds

DOCKER_LIMIT=$(wait_seconds "${DOCKER_CALL_TIMEOUT:-30}" 30 DOCKER_CALL_TIMEOUT)
(( DOCKER_LIMIT > 0 )) || DOCKER_LIMIT=30

exec {DOCKER_OUT}>&1     # the script's own output: a call may be redirected or captured
# "gave up", seen by every subshell: a file that is removed at once. Without one (no
# temporary file to be had) a subshell could wait a second time.
DOCKER_MARK=""
if _docker_mark=$(mktemp 2>/dev/null); then
    exec {DOCKER_MARK}<>"$_docker_mark"
    rm -f "$_docker_mark"
fi
trap 'exit 1' USR1
# Ctrl-C ends the script also when the docker CLI catches it and exits by itself.
trap 'exit 130' INT

# docker_now "${EPOCHREALTIME:-}": DOCKER_NOW in microseconds, whatever the locale's decimal
# sign. Not $SECONDS: in whole seconds, a call of a few ms can count as 1 s. Only bash
# before 5.0, which has no EPOCHREALTIME, falls back to it.
docker_now() { local t=${1:-$SECONDS.000000}; DOCKER_NOW=${t//[!0-9]/}; }

unset DOCKER_SOFT     # only a caller in this script may set it, not the environment
docker() {
    docker_now "${EPOCHREALTIME:-}"
    local rc=0 started=$DOCKER_NOW
    if [[ -n "$DOCKER_MARK" && -s /dev/fd/$DOCKER_MARK ]]; then exit 1; fi
    # --foreground: docker stays in the script's process group, so Ctrl-C reaches it.
    # timeout runs the docker on PATH, not this function. -k: kill one that ignores TERM.
    timeout --foreground -k 5 "$DOCKER_LIMIT" docker "$@" || rc=$?
    # 124 and 137 can also come from the command of a `docker exec`: only after the limit
    # Half a second short counts as reached: after a real hang the time is only a few ms
    # over the limit, so a small step back of the clock would hide the hang.
    docker_now "${EPOCHREALTIME:-}"
    if (( (rc == 124 || rc == 137) && DOCKER_NOW - started >= DOCKER_LIMIT * 1000000 - 500000 )); then
        # A caller that handles it itself (docker_within, lib/validate-docker.sh).
        if [[ -n "${DOCKER_SOFT:-}" ]]; then DOCKER_SILENT=$DOCKER_LIMIT; return 124; fi
        [[ -z "$DOCKER_MARK" ]] || echo gone >&"$DOCKER_MARK"
        docker_gave_up "$1" >&"$DOCKER_OUT"
        kill -s USR1 $$      # the script itself, from a subshell too
        exit 1               # this shell, or the subshell the call is in
    fi
    return "$rc"
}
