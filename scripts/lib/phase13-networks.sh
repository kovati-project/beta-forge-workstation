#!/usr/bin/env bash
# The docker networks validate-phase13.sh and security-hardening-audit.sh check:
# the ones docker/compose.*.yml define. scripts/tests/test-phase13-networks.sh
# fails when these lists and the compose files differ.
#
# There is no network per service tier: the stacks share ai-workstation (ai-inference,
# ai-storage, ... are compose project names only). What is separated is Authentik's
# and Dify's databases, on networks with `internal: true` (no route outside).

# Present on every install (deploy-all, loadout manager, Authentik). Their names are
# set with `name:`, so they are the same under any compose project name.
PHASE13_NETWORKS=(ai-workstation ai-loadout ai-auth ai-auth-backend)
# Those of the above that must have `internal: true`.
PHASE13_INTERNAL_NETWORKS=(ai-auth-backend)
# Dify's networks, only there when Dify is deployed; all must be internal. These are
# the compose keys: the network is <project>_<key>, and COMPOSE_PROJECT_NAME changes
# the project, so they are found by compose's label.
PHASE13_DIFY_NETWORKS=(dify-internal dify-backend)

# network_listed <name> <list>: is exactly this name a line of
# `docker network ls --format '{{.Name}}'` output? (ai-auth is not ai-auth-backend.)
network_listed() {
    grep -Fxq -- "$1" <<< "$2"
}

# network_internal <name>: prints true or false; fails when it cannot be inspected.
network_internal() {
    docker network inspect --format '{{.Internal}}' "$1" 2>/dev/null
}

# dify_network_names <compose key>: the names of the networks compose created for
# it, one per line, none when there is no Dify; fails when docker cannot be asked.
dify_network_names() {
    docker network ls --filter "label=com.docker.compose.network=$1" --format '{{.Name}}' 2>/dev/null
}
