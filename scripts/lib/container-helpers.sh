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
# external:; test-script-defects.sh checks that). caddy-config is not counted: it holds
# only Caddy's autosave. Sets LEFT_VOLUMES (named ones) and LEFT_ANONYMOUS (those
# Docker named itself), each a space-separated list. Returns 1 when the mounts cannot
# be read.
volumes_left_behind() {
    local mounts vol dest
    LEFT_VOLUMES="" LEFT_ANONYMOUS=""
    mounts=$(docker inspect --type container --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{.Destination}}{{println}}{{end}}{{end}}' "$1") || return 1
    while read -r vol dest; do
        if [[ "$vol" =~ ^[0-9a-f]{64}$ ]]; then
            LEFT_ANONYMOUS+="${LEFT_ANONYMOUS:+ }$vol($dest)"
        elif [[ -n "$vol" && "$vol" != "${2}_"* && ! "$vol" =~ (^|_)caddy-config$ ]]; then
            LEFT_VOLUMES+="${LEFT_VOLUMES:+ }$vol"
        fi
    done <<<"$mounts"
}

# check_orphan <container_name> <expected_compose_project_name>: may remove_orphan go
# on? Returns 1, saying why, when it may not. Removes nothing. Sets ORPHAN (1: the
# container is there under another project), ORPHAN_PROJECT and LEFT_*.
check_orphan() {
    local cname="$1"
    local expected_project="$2"
    local proj running vol n new=""
    ORPHAN="" ORPHAN_PROJECT="" LEFT_VOLUMES="" LEFT_ANONYMOUS=""
    # --type container: an image, volume or network may have the same name.
    docker inspect --type container "$cname" &>/dev/null || return 0
    proj=$(docker inspect --type container --format '{{index .Config.Labels "com.docker.compose.project"}}' "$cname" 2>/dev/null || true)
    [[ "$proj" != "$expected_project" ]] || return 0
    ORPHAN=1 ORPHAN_PROJECT=$proj
    running=$(docker inspect --type container --format '{{.State.Running}}' "$cname" 2>/dev/null || true)
    # Explicit returns: a caller in an `if` or `||` runs this without `set -e`.
    if ! volumes_left_behind "$cname" "$expected_project"; then
        echo "  [idempotency] STOPPING: cannot read the volumes of container $cname (project: ${proj:-none}), so it is not removed. Check: docker inspect $cname" >&2
        return 1
    fi
    if [[ -n "$LEFT_VOLUMES" && "${REMOVE_ORPHAN_NEW_VOLUMES:-0}" != "1" ]]; then
        for vol in $LEFT_VOLUMES; do
            n="${expected_project}_<name>"
            [[ -z "$proj" || "$vol" != "${proj}_"* ]] || n="${expected_project}_${vol#"${proj}_"}"
            new+="${new:+ }$n"
        done
        {
            echo "  [idempotency] STOPPING: a new $cname (project $expected_project, not ${proj:-none}) would not use this one's data; not removed"
            echo "    data stays in: $LEFT_VOLUMES   (the new one gets: $new)"
            # postgres and dify-db: backup.sh takes an SQL dump of them while they run.
            # Anything else that runs is stopped first, so that no write comes after the copy.
            case "$running:$cname" in
                true:postgres)
                    echo "    1. docker stop langfuse; sudo bash scripts/backup.sh   (stops what writes to it)" ;;
                true:dify-db)
                    echo "    1. docker stop dify-api dify-worker dify-beat dify-plugin-daemon; sudo bash scripts/backup.sh" ;;
                true:*)
                    echo "    1. docker stop $cname; sudo bash scripts/backup.sh   (stopped first: later writes would be left behind)" ;;
                *:postgres | *:dify-db)
                    echo "    1. docker start $cname (for an SQL dump); sudo bash scripts/backup.sh; docker stop $cname"
                    echo "       If it will not start (port taken?), back up anyway: a failed dump and exit 1 are then expected" ;;
                *)
                    echo "    1. sudo bash scripts/backup.sh" ;;
            esac
            echo "       It knows only the compose files' volume names (not dify-redis-data; Prometheus only as: sudo BACKUP_PROMETHEUS=1 bash scripts/backup.sh)"
            echo "    2. Copy that run's folder out of /data/backups: old runs are removed after 30 days"
            if [[ "$running" == "true" && ( "$cname" == postgres || "$cname" == dify-db ) ]]; then
                echo "    3. Run this again with REMOVE_ORPHAN_NEW_VOLUMES=1 and, as it runs, REMOVE_ORPHAN_FORCE=1 (both count for every container of the run, later phases too)"
            else
                echo "    3. Run this again with REMOVE_ORPHAN_NEW_VOLUMES=1 (counts for every container of the run, later phases too)"
            fi
            echo "    4. Restore into the NEW volume, from the run of step 1 (a later one holds it empty):"
            echo "       \"Docker Volume Corruption\" in docs/troubleshooting-runbook.md"
        } >&2
        return 1
    fi
    if [[ "$running" == "true" && "${REMOVE_ORPHAN_FORCE:-0}" != "1" ]]; then
        {
            echo "  [idempotency] REFUSING to remove running container $cname"
            echo "    compose project: ${proj:-none} (expected: $expected_project)"
            echo "    image:           $(docker inspect --type container --format '{{.Config.Image}}' "$cname" 2>/dev/null || echo unknown)"
            echo "    Remove it yourself if it is safe to lose:  docker rm -f $cname"
            echo "    or re-run with REMOVE_ORPHAN_FORCE=1 to let this script do it."
        } >&2
        return 1
    fi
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
    check_orphan "$1" "$2" || return 1
    [[ -n "$ORPHAN" ]] || return 0
    echo "  [idempotency] Removing orphaned container $1 (project: ${ORPHAN_PROJECT:-none})"
    docker rm -f "$1" || return 1
    if [[ -n "$LEFT_VOLUMES" ]]; then
        echo "    Kept, not used by the new one: $LEFT_VOLUMES"
        echo "    If you need that data, restore it into the new volume from a backup made before this removal:"
        echo "    \"Docker Volume Corruption\" in docs/troubleshooting-runbook.md"
    fi
    [[ -z "$LEFT_ANONYMOUS" ]] || echo "    Unnamed volumes, kept, the new one gets others: $LEFT_ANONYMOUS"
}

# remove_orphans <expected_compose_project_name> <container_name>...: remove_orphan for
# each, but nothing is removed when one of them stops it; each of those is reported.
remove_orphans() {
    local project=$1 c rc=0 held=0
    shift
    # Said above the reports: one backup has to come after every stop they ask for.
    for c in "$@"; do
        check_orphan "$c" "$project" 2>/dev/null || [[ -z "$LEFT_VOLUMES" ]] || held=$((held + 1))
    done
    if (( held > 1 )) && [[ "${REMOVE_ORPHAN_NEW_VOLUMES:-0}" != "1" ]]; then
        echo "  [idempotency] Several containers below: run what each step 1 has before backup.sh, then back up ONCE, then the rest." >&2
    fi
    for c in "$@"; do check_orphan "$c" "$project" || rc=1; done
    (( rc == 0 )) || return 1
    for c in "$@"; do remove_orphan "$c" "$project" || return 1; done
}
