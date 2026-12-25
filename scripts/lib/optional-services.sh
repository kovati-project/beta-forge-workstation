#!/usr/bin/env bash
# Shared helper: the optional services a host has opted out of (#385).
#
# DISABLED_SERVICES in docker/.env (an exported variable wins) lists them by
# compose service name, separated by spaces or commas. Unset or empty: all of
# them are wanted, as before. start-all.sh does not create or start a listed one;
# healthcheck.sh does not require it. Neither stops or removes a container that
# is already there. A script that takes another env file (predeploy-check.sh
# --env-file) sets DISABLED_SERVICES_ENV_FILE to it before sourcing this.
# loadout-manager reads the same line, refuses to start a listed service and
# leaves it out of a loadout it starts (loadout-manager/api/optional_services.py):
# keep the two parsers, and the list below, in step.
#
# Usage: source "$REPO_ROOT/scripts/lib/optional-services.sh"
#        service_disabled langfuse && echo "opted out"

# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"  # env_file_value

OPTIONAL_SERVICES="langfuse label-studio mcp-filesystem mcp-fetch mcp-browser openhands"

_read_disabled_services() {
    local env_file value
    env_file="${DISABLED_SERVICES_ENV_FILE:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/docker/.env}"
    if [[ -n "${DISABLED_SERVICES+set}" ]]; then
        value="$DISABLED_SERVICES"
    else
        value=$(env_file_value "$env_file" DISABLED_SERVICES)
    fi
    # drop a trailing comment, quotes and CR; commas count as spaces
    value="${value%%#*}"
    value=$(printf '%s' "$value" | tr -d '\r"'"'" | tr ',\t' '  ')
    printf '%s' "$value"
}
DISABLED_SERVICES_LIST=" $(_read_disabled_services) "

# service_disabled <compose service>: did the host opt out of it?
service_disabled() { [[ "$DISABLED_SERVICES_LIST" == *" $1 "* ]]; }

# unknown_disabled_services: listed names that are not optional services (a typo,
# or a service that cannot be opted out of), space separated.
unknown_disabled_services() {
    local name out=""
    local -a listed
    read -ra listed <<< "$DISABLED_SERVICES_LIST"
    for name in ${listed[@]+"${listed[@]}"}; do
        [[ " $OPTIONAL_SERVICES " == *" $name "* ]] || out="$out $name"
    done
    printf '%s' "${out# }"
}
