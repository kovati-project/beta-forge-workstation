#!/usr/bin/env bash
# Shared helper: what start-all.sh (the boot) starts of each stack, GPU services
# aside. update.sh leaves a stopped service the boot does not start stopped (#406):
# the systemd unit stops the database stacks without removing their containers, so
# an update would otherwise start e.g. the whole Dify stack after a reboot.
#
# Usage: source "$REPO_ROOT/scripts/lib/boot-services.sh"

# CADDY_ENABLED=false in docker/.env.
caddy_disabled() {
    local v
    v="$(sed -n 's/^CADDY_ENABLED=//p' "${REPO_ROOT:-.}/docker/.env" 2>/dev/null | tail -n 1 | tr -d '\r"'"'"' ' | tr '[:upper:]' '[:lower:]')"
    [[ "$v" == false ]]
}

# boot_starts <compose file> <service>. Keep in step with the `up` calls in
# start-all.sh (scripts/tests/test-gpu-safe-start.sh compares the two).
boot_starts() {
    case "$1" in
        compose.agentic.yml)  [[ " n8n mcp-filesystem mcp-fetch mcp-browser " == *" $2 "* ]] ;;
        compose.training.yml) [[ "$2" == label-studio ]] ;;
        compose.voice.yml)    [[ "$2" == piper || "$2" == piper-openai ]] ;;
        compose.studio.yml)   return 1 ;;
        compose.caddy.yml)    ! caddy_disabled ;;
        *)                    return 0 ;;
    esac
}

# A one-shot (`restart: "no"`) is normally exited, so "stopped" says nothing
# about it: it goes with the services it prepares (a test checks the names).
is_one_shot() { [[ "$1" == *-init || "$1" == *-init-permissions ]]; }   # <service>
