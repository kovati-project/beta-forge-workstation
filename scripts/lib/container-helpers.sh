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

# volumes_left_behind <container> <compose_project>: the volumes of the container that
# a new one of that project would not use. Compose names a service's volumes
# <project>_<volume>, and no compose file here gives one a fixed name (name: or
# external:; test-script-defects.sh checks that). Sets LEFT_VOLUMES (named ones) and
# LEFT_ANONYMOUS (those Docker named itself), each a space-separated list. Returns 1
# when the mounts cannot be read.
volumes_left_behind() {
    local mounts vol dest
    LEFT_VOLUMES="" LEFT_ANONYMOUS=""
    mounts=$(docker inspect --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{.Destination}}{{println}}{{end}}{{end}}' "$1") || return 1
    while read -r vol dest; do
        if [[ "$vol" =~ ^[0-9a-f]{64}$ ]]; then
            LEFT_ANONYMOUS+="${LEFT_ANONYMOUS:+ }$vol($dest)"
        elif [[ -n "$vol" && "$vol" != "${2}_"* ]]; then
            LEFT_VOLUMES+="${LEFT_VOLUMES:+ }$vol"
        fi
    done <<<"$mounts"
}

# remove_orphan: remove a container if it exists under a different Compose project.
# Prevents "container name already in use" on re-runs where a previous deployment
# used a different project name or the container was started manually.
#
# A container with a named volume that the new one would not use is not removed,
# running or not: the new one would start without that data. remove_orphan names the
# volumes and returns 1 (callers run under `set -e`, so the phase stops).
# REMOVE_ORPHAN_NEW_VOLUMES=1 accepts it; the old volumes are kept. It stops too
# when the mounts cannot be read.
#
# A RUNNING container is never removed: it is serving something, and `docker rm -f`
# would kill it. remove_orphan prints what it is and how to remove it by hand,
# then returns 1. Stop it yourself, or set REMOVE_ORPHAN_FORCE=1 to accept the
# removal (#169). That does not accept new volumes, nor the other way round.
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
            # Explicit returns: a caller in an `if` runs this without `set -e`.
            if ! volumes_left_behind "$cname" "$expected_project"; then
                echo "  [idempotency] STOPPING: cannot read the volumes of container $cname (project: ${proj:-none}), so it is not removed. Check: docker inspect $cname" >&2
                return 1
            fi
            if [[ -n "$LEFT_VOLUMES" && "${REMOVE_ORPHAN_NEW_VOLUMES:-0}" != "1" ]]; then
                {
                    echo "  [idempotency] STOPPING: a new $cname would not use the volumes of this one"
                    echo "    compose project: ${proj:-none} (expected: $expected_project)"
                    echo "    volumes:         $LEFT_VOLUMES"
                    echo "    The data stays in them. Created again under $expected_project, the service gets"
                    echo "    volumes of that project, empty where they are new. Nothing was done to $cname."
                    echo "    To go on:"
                    echo "      1. While the container exists: bash scripts/backup.sh"
                    echo "         (it finds the compose files' volume names under any project, not other"
                    echo "         names or dify-redis-data; Prometheus only with BACKUP_PROMETHEUS=1)"
                    if [[ "$running" != "true" && "$LEFT_VOLUMES" =~ (postgres|dify-db)-data ]]; then
                        echo "         (A stopped database gets no SQL dump; its volume is archived all the same.)"
                    fi
                    echo "      2. Run this again with REMOVE_ORPHAN_NEW_VOLUMES=1 (it counts for every container of the run)."
                    [[ "$running" != "true" ]] || echo "         It is running, so REMOVE_ORPHAN_FORCE=1 is needed as well."
                    echo "      3. To restore into the new volume: \"Docker Volume Corruption\" in"
                    echo "         docs/troubleshooting-runbook.md"
                } >&2
                return 1
            fi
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
            docker rm -f "$cname" || return 1
            [[ -z "$LEFT_VOLUMES" ]] || echo "    Not used by the new one, and kept: $LEFT_VOLUMES"
            [[ -z "$LEFT_ANONYMOUS" ]] || echo "    Unnamed volumes, kept, the new one gets others: $LEFT_ANONYMOUS"
        fi
    fi
}
