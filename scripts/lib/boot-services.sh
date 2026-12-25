#!/usr/bin/env bash
# Shared helper: what start-all.sh (the boot) starts of each stack, GPU services
# aside. update.sh leaves a stopped service the boot does not start stopped (#406):
# the systemd unit stops the database stacks without removing their containers, so
# an update would otherwise start e.g. the whole Dify stack after a reboot.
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

# boot_starts <compose file> <service>. Keep in step with the `up` calls in
# start-all.sh (scripts/tests/test-gpu-safe-start.sh compares the two).
boot_starts() {
    if opted_out "$1" "$2"; then return 1; fi
    case "$1" in
        compose.agentic.yml)  [[ " n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay " == *" $2 "* ]] ;;
        compose.training.yml) [[ "$2" == label-studio ]] ;;
        compose.voice.yml)    [[ "$2" == piper || "$2" == piper-openai ]] ;;
        compose.studio.yml)   return 1 ;;
        *)                    return 0 ;;
    esac
}

# A one-shot (`restart: "no"`) is normally exited, so "stopped" says nothing
# about it: it goes with the services it prepares (a test checks the names).
is_one_shot() { [[ "$1" == *-init || "$1" == *-init-permissions ]]; }   # <service>
