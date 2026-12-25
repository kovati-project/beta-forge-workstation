#!/usr/bin/env bash
# Shared helper: refuse to run `docker compose -f docker/compose.loadout.yml up`
# against an ai-loadout network that predates the pinned subnet (#161).
#
# compose.loadout.yml now pins the ai-loadout subnet (LOADOUT_NET_SUBNET, default
# 172.29.250.0/24) so Caddy can hold a fixed address on it and loadout-manager can
# trust X-Authentik-* from that address alone. Docker cannot change the subnet of an
# existing network. Compose notices the difference, stops loadout-manager and then
# fails to remove the network while Caddy is still attached (verified with Compose
# 5.8), which would leave loadout-manager STOPPED. Checking first means nothing is
# stopped until the operator has done the one-time recreate below.
#
# Usage: source "$REPO_ROOT/scripts/lib/loadout-network.sh"
#        check_loadout_network || exit 1
# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"  # env_file_value
check_loadout_network() {
    local repo_root env_file want have
    repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
    env_file="$repo_root/docker/.env"
    want="${LOADOUT_NET_SUBNET:-}"
    if [[ -z "$want" ]]; then
        want="$(env_file_value "$env_file" LOADOUT_NET_SUBNET)"
        want="${want// /}"
    fi
    want="${want:-172.29.250.0/24}"

    # No network (first deploy) or no Docker answer: compose creates it as pinned.
    have="$(docker network inspect ai-loadout --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}' 2>/dev/null)" || return 0
    [[ -n "$have" ]] || return 0
    case " $have" in *" $want "*) return 0 ;; esac

    cat >&2 <<EOF
ERROR: the ai-loadout network has subnet ${have% } but docker/compose.loadout.yml now pins ${want}.
       Docker cannot change a network's subnet in place, and 'docker compose up' would stop
       loadout-manager and then fail to replace the network while Caddy is attached.
       Recreate it once (about a minute of downtime for the UI and the Caddy-fronted apps):

         docker stop caddy
         docker compose -f docker/compose.loadout.yml down
         docker network rm ai-loadout 2>/dev/null || true
         docker compose -f docker/compose.loadout.yml up -d
         docker compose -f docker/compose.caddy.yml up -d

       If ${want} collides with another network on this host, set LOADOUT_NET_SUBNET and
       CADDY_LOADOUT_IP in docker/.env first (see docker/.env.example).
EOF
    return 1
}
