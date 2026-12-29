#!/usr/bin/env bash
# Shared helpers: wait for a service instead of sleeping a fixed time (#291).
# Same pattern as wait_for_models in deploy-phase03.sh: poll until it answers,
# give up after a limit, and let the caller decide whether that is fatal.

# The limits count the sleeps and the time the probes themselves take (#455): a
# port that hangs costs `curl --max-time` per probe. Time is measured around the
# probe only, so a test that stubs `sleep` still ends.

# wait_seconds <value> <default> [what]: <value> as a decimal number of seconds, with
# blanks around it or leading zeros. Anything else warns on stderr and gives <default>.
# In (( )) a value like "60s" or "08" is an error that reads as "limit not reached".
# A script checks its setting here, with its name and default, where it reads it; the
# functions below check again (300) for a caller that did not.
wait_seconds() {
    if [[ "$1" =~ ^[[:space:]]*([0123456789]{1,6})[[:space:]]*$ ]]; then
        echo "$(( 10#${BASH_REMATCH[1]} ))"
    else
        echo "WARNING: ${3:-wait limit} '$1' is not a whole number of seconds; using $2" >&2
        echo "$2"
    fi
}

# wait_for_url <url> <seconds> [interval]: 0 once `curl -sf <url>` succeeds,
# 1 when it still fails after <seconds> (0: one probe). Extra curl options (e.g.
# -k) can be given in WAIT_CURL_OPTS.
wait_for_url() {
    local url=$1 limit step waited=0 max started
    limit=$(wait_seconds "$2" 300)
    step=$(wait_seconds "${3:-2}" 2 "wait interval")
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
    local limit waited=0 c all started
    limit=$(wait_seconds "$1" 300)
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

# wait_steady_containers <name>...: for containers that were just started. Docker lists
# one that is restarting after a crash as running, so each also has to be not restarting
# and keep one start time for 5 s (as wait_db_healthy in databases.sh). Looked at
# together, 10 s at most for all of them. 1 when one does not; NOT_STEADY names those.
# A container that stays up longer than that between two crashes still passes.
wait_steady_containers() {
    local waited=0 c state running restarting started
    local -a pending=("$@") still
    local -A seen=() since=()
    NOT_STEADY=""
    while (( ${#pending[@]} )); do
        still=()
        for c in "${pending[@]}"; do
            # the format of wait_db_healthy; the health is not looked at here
            state=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} {{.State.Running}} {{.State.Restarting}} {{.State.StartedAt}}' "$c" 2>/dev/null) || state=""
            read -r _ running restarting started <<< "$state"
            if [[ "$running" != true || "$restarting" != false ]]; then
                seen[$c]=""
            elif [[ "${seen[$c]:-}" != "$started" ]]; then
                seen[$c]=$started
                since[$c]=$waited
            elif (( waited - since[$c] >= 5 )); then
                continue
            fi
            still+=("$c")
        done
        pending=(${still[@]+"${still[@]}"})
        (( ${#pending[@]} && waited < 10 )) || break
        sleep 1
        waited=$(( waited + 1 ))
    done
    NOT_STEADY="${pending[*]-}"
    [[ -z "$NOT_STEADY" ]]
}

# wait_for_healthy <seconds> <container>: 0 once Docker reports the container's
# healthcheck as healthy. 1 at once when it is unhealthy or has no healthcheck,
# and 1 when it is still starting (or not there yet) after <seconds>. Prints
# the last status it saw on stdout, so a caller can say why.
wait_for_healthy() {
    local limit c=$2 waited=0 status started
    limit=$(wait_seconds "$1" 300)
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
