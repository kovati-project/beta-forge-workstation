#!/usr/bin/env bash
# Shared helpers for the deploy scripts.

# The compose files join an external network named ai-workstation, which none of
# them creates: on a fresh host `up` fails without it. Idempotent; call it before
# the first `up` of such a file.
ensure_workstation_network() {
    docker network inspect ai-workstation &>/dev/null && return 0
    docker network create ai-workstation && return 0
    echo "ERROR: could not create the docker network ai-workstation" >&2
    return 1
}

# remove_orphan: remove a container if it exists under a different Compose project.
# Prevents "container name already in use" on re-runs where a previous deployment
# used a different project name or the container was started manually.
#
# A RUNNING container is never removed: it is serving something, and `docker rm -f`
# would kill it. remove_orphan prints what it is and how to remove it by hand,
# then returns 1 (callers run under `set -e`, so the phase stops). Stop it
# yourself, or set REMOVE_ORPHAN_FORCE=1 to accept the removal (#169).
#
# Usage: remove_orphan <container_name> <expected_compose_project_name>
remove_orphan() {
    local cname="$1"
    local expected_project="$2"
    if docker inspect "$cname" &>/dev/null; then
        local proj running
        proj=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$cname" 2>/dev/null || true)
        if [[ "$proj" != "$expected_project" ]]; then
            running=$(docker inspect --format '{{.State.Running}}' "$cname" 2>/dev/null || true)
            if [[ "$running" == "true" && "${REMOVE_ORPHAN_FORCE:-0}" != "1" ]]; then
                {
                    echo "  [idempotency] REFUSING to remove running container $cname"
                    echo "    compose project: ${proj:-none} (expected: $expected_project)"
                    echo "    image:           $(docker inspect --format '{{.Config.Image}}' "$cname" 2>/dev/null || echo unknown)"
                    echo "    Remove it yourself if it is safe to lose:  docker rm -f $cname"
                    echo "    or re-run with REMOVE_ORPHAN_FORCE=1 to let this script do it."
                } >&2
                return 1
            fi
            echo "  [idempotency] Removing orphaned container $cname (project: ${proj:-none})"
            docker rm -f "$cname"
        fi
    fi
}
