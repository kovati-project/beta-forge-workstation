#!/usr/bin/env bash
# The docker networks validate-phase13.sh and security-hardening-audit.sh check:
# the ones docker/compose.*.yml define. scripts/tests/test-phase13-networks.sh
# fails when these lists and the compose files differ.
#
# There is no network per service tier: the stacks share ai-workstation (ai-inference,
# ai-storage, ... are compose project names only). What is separated is Authentik's
# and Dify's databases, on networks with `internal: true` (no route outside).

# Present on every install (deploy-all, loadout manager, Authentik).
PHASE13_NETWORKS=(ai-workstation ai-loadout ai-auth ai-auth-backend)
# Only there when Dify is deployed.
PHASE13_OPTIONAL_NETWORKS=(ai-agentic_dify-internal ai-agentic_dify-backend)
# Those of the above that must have `internal: true`.
PHASE13_INTERNAL_NETWORKS=(ai-auth-backend ai-agentic_dify-internal ai-agentic_dify-backend)

# network_listed <name> <list>: is exactly this name a line of
# `docker network ls --format '{{.Name}}'` output? (ai-auth is not ai-auth-backend.)
network_listed() {
    grep -Fxq -- "$1" <<< "$2"
}

# network_internal <name>: prints true or false; fails when it cannot be inspected.
network_internal() {
    docker network inspect --format '{{.Internal}}' "$1" 2>/dev/null
}
