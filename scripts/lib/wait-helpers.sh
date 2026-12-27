#!/usr/bin/env bash
# Shared helpers: wait for a service instead of sleeping a fixed time (#291).
# Same pattern as wait_for_models in deploy-phase03.sh: poll until it answers,
# give up after a limit, and let the caller decide whether that is fatal.

# The limits count the sleeps and the time the probes themselves take (#455): a
# port that hangs costs `curl --max-time` per probe. Time is measured around the
# probe only, so a test that stubs `sleep` still ends.

# wait_for_url <url> <seconds> [interval]: 0 once `curl -sf <url>` succeeds,
# 1 when it still fails after <seconds> (0: one probe). Extra curl options (e.g.
# -k) can be given in WAIT_CURL_OPTS.
wait_for_url() {
    local url=$1 limit=$2 step=${3:-2} waited=0 max started
    while :; do
        max=5    # not past the limit, but at least 1 s for the last probe
        if (( limit > 0 && limit - waited < max )); then
            max=$(( limit > waited ? limit - waited : 1 ))
        fi
        started=$SECONDS
        # shellcheck disable=SC2086  # WAIT_CURL_OPTS is a word list on purpose
        if curl -sf --max-time "$max" ${WAIT_CURL_OPTS:-} -o /dev/null "$url" &>/dev/null; then return 0; fi
        waited=$(( waited + SECONDS - started ))
        if (( waited >= limit )); then return 1; fi
        sleep "$step"
        waited=$(( waited + step ))
    done
}

# wait_for_containers <seconds> <name>...: 0 once every named container is
# running, 1 when one still is not after <seconds>. Exact names only.
wait_for_containers() {
    local limit=$1 waited=0 c all started
    shift
    while :; do
        all=1
        started=$SECONDS
        for c in "$@"; do
            [ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null)" = "true" ] || { all=0; break; }
        done
        if (( all )); then return 0; fi
        waited=$(( waited + SECONDS - started ))
        if (( waited >= limit )); then return 1; fi
        sleep 2
        waited=$(( waited + 2 ))
    done
}

# wait_for_healthy <seconds> <container>: 0 once Docker reports the container's
# healthcheck as healthy. 1 at once when it is unhealthy or has no healthcheck,
# and 1 when it is still starting (or not there yet) after <seconds>. Prints
# the last status it saw on stdout, so a caller can say why.
wait_for_healthy() {
    local limit=$1 c=$2 waited=0 status started
    while :; do
        started=$SECONDS
        status=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$c" 2>/dev/null)
        case "$status" in
            healthy) echo "$status"; return 0 ;;
            unhealthy|none) echo "$status"; return 1 ;;
        esac
        waited=$(( waited + SECONDS - started ))
        if (( waited >= limit )); then echo "${status:-missing}"; return 1; fi
        sleep 2
        waited=$(( waited + 2 ))
    done
}
