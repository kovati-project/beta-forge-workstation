#!/usr/bin/env bash
# Shared helper: what start-all.sh (the boot) starts of each stack, GPU services
# aside. update.sh leaves a stopped service the boot does not start stopped (#406):
# the systemd unit stops the database stacks without removing their containers, so
# an update would otherwise start e.g. the whole Dify stack after a reboot on a
# host that does not start it at boot.
#
# Usage: source "$REPO_ROOT/scripts/lib/boot-services.sh"

# shellcheck source=optional-services.sh
source "$(dirname "${BASH_SOURCE[0]}")/optional-services.sh"   # DISABLED_SERVICES (#385)

# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"           # env_file_value

# CADDY_ENABLED=false in docker/.env.
caddy_disabled() {
    local v
    v="$(env_file_value "${REPO_ROOT:-.}/docker/.env" CADDY_ENABLED | tr -d ' ' | tr '[:upper:]' '[:lower:]')"
    [[ "$v" == false ]]
}

# DIFY_AT_BOOT in docker/.env: true = the boot starts Dify too. Off unless set.
# Both take the env file as an optional argument (default: $REPO_ROOT/docker/.env).
_dify_at_boot_value() {
    env_file_value "${1:-${REPO_ROOT:-.}/docker/.env}" DIFY_AT_BOOT | tr -d ' ' | tr '[:upper:]' '[:lower:]'
}
# shellcheck disable=SC2120  # the argument is passed by healthcheck.sh
dify_at_boot() { [[ "$(_dify_at_boot_value "$@")" == true ]]; }

# Prints an error line when the setting is neither true nor false (it counts as
# false then), else nothing. The value is not printed: it may be a mispasted secret.
dify_at_boot_problem() {
    case "$(_dify_at_boot_value "$@")" in
        ""|true|false) ;;
        *) echo "DIFY_AT_BOOT in docker/.env is not understood (use true or false); treating it as false." ;;
    esac
}

# opted_out <compose file> <service>: the host switched it off in docker/.env.
# mcp-relay and mcp-egress only serve mcp-fetch and mcp-browser (#68): without both
# of those they are not wanted either.
opted_out() {
    if [[ "$2" == mcp-relay || "$2" == mcp-egress ]]; then
        service_disabled mcp-fetch && service_disabled mcp-browser
        return
    fi
    if [[ " $OPTIONAL_SERVICES " == *" $2 "* ]] && service_disabled "$2"; then return 0; fi
    [[ "$1" == compose.caddy.yml ]] && caddy_disabled
}

# overseer_configured: should the OpenHands overseer run on this host? It is opt-in:
# it needs its token in docker/.env, OpenHands, and in Bedrock mode the AWS keys.
# deploy-phase11.sh, which sets it up, has the same conditions and says which failed.
overseer_configured() {
    local env="${REPO_ROOT:-.}/docker/.env"
    [[ -n "$(env_file_value "$env" OVERSEER_API_TOKEN)" ]] || return 1
    if service_disabled openhands; then return 1; fi
    [[ "$(env_file_value "$env" OVERSEER_SUPERVISOR)" != bedrock ]] && return 0
    [[ -n "$(env_file_value "$env" BEDROCK_AWS_ACCESS_KEY_ID)" \
        && -n "$(env_file_value "$env" BEDROCK_AWS_SECRET_ACCESS_KEY)" ]]
}

# boot_starts <compose file> <service>. Keep in step with the `up` calls in
# start-all.sh (scripts/tests/test-gpu-safe-start.sh compares the two).
boot_starts() {
    if opted_out "$1" "$2"; then return 1; fi
    case "$1" in
        compose.agentic.yml)
            if [[ "$2" == dify-* ]]; then dify_at_boot
            else [[ " n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay " == *" $2 "* ]]; fi ;;
        compose.training.yml) [[ "$2" == label-studio ]] ;;
        compose.voice.yml)    [[ "$2" == piper || "$2" == piper-openai ]] ;;
        compose.codegen.yml)  [[ "$2" == openhands ]] || { [[ "$2" == openhands-overseer ]] && overseer_configured; } ;;
        compose.studio.yml)   return 1 ;;
        *)                    return 0 ;;
    esac
}

# A one-shot (`restart: "no"`) is normally exited, so "stopped" says nothing
# about it: it goes with the services it prepares (a test checks the names).
is_one_shot() { [[ "$1" == *-init || "$1" == *-init-permissions ]]; }   # <service>
