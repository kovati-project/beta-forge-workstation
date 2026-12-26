#!/usr/bin/env bash
# The docker networks validate-phase13.sh and security-hardening-audit.sh check:
# the ones docker/compose.*.yml define. scripts/tests/test-phase13-networks.sh
# fails when these lists and the compose files differ.
#
# There is no network per service tier: the stacks share ai-workstation (ai-inference,
# ai-storage, ... are compose project names only). What is separated is Authentik's
# and Dify's databases, and mcp-browser and mcp-fetch, on networks with
# `internal: true` (no route outside).

# Present on every install (deploy-all, loadout manager, Authentik). Their names are
# set with `name:`, so they are the same under any compose project name.
PHASE13_NETWORKS=(ai-workstation ai-loadout ai-auth ai-auth-backend)
# Those of the above that must have `internal: true`.
PHASE13_INTERNAL_NETWORKS=(ai-auth-backend)
# Dify's networks, only there when Dify is deployed; all must be internal. These are
# the compose keys: the network is <project>_<key>, and COMPOSE_PROJECT_NAME changes
# the project. Either one existing means Dify is deployed, so the other is expected.
PHASE13_DIFY_NETWORKS=(dify-internal dify-backend)
# The network of mcp-browser and mcp-fetch (#68), a compose key too; it must be
# internal when it is there. mcp-outbound is the internet side of mcp-egress.
PHASE13_MCP_NETWORK=mcp-isolated
# shellcheck disable=SC2034  # read by the test that compares the lists
PHASE13_OPEN_NETWORKS=(mcp-outbound)

# docker_isolates_gateway: does this Docker know the isolated gateway mode of
# mcp-isolated (28 and newer)? Without it the host stays reachable from that network,
# or the network cannot be created. 0 = yes, 1 = too old, 2 = docker did not say.
docker_isolates_gateway() {
    local version
    version=$(docker version --format '{{.Server.Version}}' 2>/dev/null) || return 2
    [[ "$version" =~ ^([0-9]+)\. ]] || return 2
    (( 10#${BASH_REMATCH[1]} >= 28 )) || return 1
}

# network_listed <name> <list>: is exactly this name a line of
# `docker network ls --format '{{.Name}}'` output? (ai-auth is not ai-auth-backend.)
network_listed() {
    grep -Fxq -- "$1" <<< "$2"
}

# network_internal <name>: prints true or false; fails when it cannot be inspected.
network_internal() {
    docker network inspect --format '{{.Internal}}' "$1" 2>/dev/null
}

# compose_network_names <compose key>: the names of the networks compose created for
# it, one per line, none when there are none; fails when docker cannot be asked.
# The label alone also matches another project's network that has this key under a
# name of its own, so the name must be <project>_<key> too.
compose_network_names() {
    local listed name project
    listed=$(docker network ls --filter "label=com.docker.compose.network=$1" \
        --format '{{.Name}} {{.Label "com.docker.compose.project"}}' 2>/dev/null) || return 1
    while read -r name project; do
        if [[ -n "$project" && "$name" == "${project}_$1" ]]; then echo "$name"; fi
    done <<< "$listed"
}

# find_dify_networks: sets DIFY_FOUND (network names), DIFY_MISSING (keys with no
# network) and DIFY_UNKNOWN (keys docker could not be asked about). DIFY_FOUND empty
# means Dify is not deployed; otherwise a missing key is a partly deployed Dify.
find_dify_networks() {
    local key names net
    DIFY_FOUND=() DIFY_MISSING=() DIFY_UNKNOWN=()
    for key in "${PHASE13_DIFY_NETWORKS[@]}"; do
        if ! names=$(compose_network_names "$key"); then
            DIFY_UNKNOWN+=("$key")
        elif [[ -z "$names" ]]; then
            DIFY_MISSING+=("$key")
        else
            while IFS= read -r net; do DIFY_FOUND+=("$net"); done <<< "$names"
        fi
    done
}

# find_mcp_network: sets MCP_FOUND to the names of the MCP servers' network, empty
# when they are not deployed; fails when docker cannot be asked.
find_mcp_network() {
    local names net
    MCP_FOUND=()
    names=$(compose_network_names "$PHASE13_MCP_NETWORK") || return 1
    while IFS= read -r net; do [[ -z "$net" ]] || MCP_FOUND+=("$net"); done <<< "$names"
}
