#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Migrate workstation containers from docker_default to ai-workstation.
#
# Run this once after updating compose files to add the named network, or any
# time containers end up on docker_default instead of ai-workstation.
#
# Running and stopped containers are moved, those of this project only (by their
# compose labels), each with the network aliases it has on docker_default.
#
# A container that was created on docker_default looks for that network at every
# start, also after it was moved: keep the network until it has been recreated.
#
# Usage:
#   bash scripts/migrate-network.sh          # migrate and disconnect
#   bash scripts/migrate-network.sh --check  # report only, no changes
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/migrate-network.sh [--check] [-h|--help]

Moves this project's containers, running or stopped, from the docker_default
network to ai-workstation, creating that network when it is missing. A moved
container keeps its aliases, but none that another container already has there.

Left where they are, and named: containers of others, and services that their
compose file keeps off ai-workstation.

A container created on docker_default needs that network at every start, also
after it was moved, until it is recreated. When the network is gone, this
project's containers that need it are named (exit 1).

  --check  report only, change nothing; exit 1 if something is left to do
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
help_arg "$@"
CHECK_ONLY=false
if [[ "${1-}" == --check ]]; then CHECK_ONLY=true; shift; fi
[ $# -eq 0 ] || usage_error "unknown argument: $1"

TARGET="ai-workstation"
SOURCE="docker_default"
COMPOSE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/docker"

# Services that their compose file does not put on ai-workstation, as
# <compose file>:<service>. A test compares this list with the compose files.
KEPT_OFF=" compose.agentic.yml:dify-db compose.agentic.yml:dify-redis
 compose.agentic.yml:dify-sandbox compose.agentic.yml:mcp-browser
 compose.agentic.yml:mcp-egress compose.agentic.yml:mcp-fetch
 compose.auth.yml:authentik compose.auth.yml:authentik-worker
 compose.auth.yml:postgres compose.auth.yml:redis "
KEPT_OFF=" ${KEPT_OFF//$'\n'/} "

# The command that recreates one of them from its compose file. -p with the project it
# has now: named volumes belong to the project, and another name starts with empty ones.
RECREATE="docker compose -p <project> --env-file docker/.env -f docker/<file> up -d --force-recreate --no-deps <service>"
RECREATE_NOTE="<project>: the one the container has now, or its volumes stay behind. A database: back it up first. See docs/troubleshooting-runbook.md."

die() { echo "ERROR: $*" >&2; exit 1; }

# our_file <project> <working dir> <config files>: prints the compose file of this
# project that a container with these labels was made from; fails for any other.
# It is ours when that file has the name of one of ours, and either the folder it was
# made from is that of a copy of this repository (this checkout included), or the
# project name is the one we declare in the file.
our_file() {
    local path file parts
    IFS=, read -r -a parts <<<"$3"
    for path in ${parts[@]+"${parts[@]}"}; do
        file=${path##*/}
        [[ "$file" == compose.*.yml && -f "$COMPOSE_DIR/$file" ]] || continue
        if [[ -f "$2/$file" && -f "$2/../scripts/migrate-network.sh" ]] \
            || { [[ -n "$1" ]] && grep -qx "name: $1" "$COMPOSE_DIR/$file"; }; then
            echo "$file"
            return 0
        fi
    done
    return 1
}

# containers_on <network>: the ids of its containers, stopped ones included
# (`docker network inspect` lists only the running ones).
containers_on() {
    docker ps -aq --no-trunc --filter "network=$1" \
        || die "cannot list the containers on $1 (see above)"
}

# inspect <id> <format>
inspect() {
    docker inspect --type container --format "$2" "$1" \
        || die "cannot inspect container $1 (see above); run this again"
}

# aliases_on <id> <network>: one per line
aliases_on() {
    inspect "$1" "{{with index .NetworkSettings.Networks \"$2\"}}{{range .Aliases}}{{println .}}{{end}}{{end}}"
}

NETWORKS=$(docker network ls --format '{{.Name}}') \
    || die "Docker daemon not reachable (see above); nothing was checked or changed"

# Create target network if it doesn't exist
MISSING=false
if ! grep -qx "$TARGET" <<<"$NETWORKS"; then
    if [[ "$CHECK_ONLY" == true ]]; then
        echo "  MISSING  network $TARGET does not exist"
        MISSING=true
    else
        echo "Creating $TARGET network..."
        docker network create "$TARGET"
        echo "  ✓ Created $TARGET"
    fi
fi

IDS=""
if grep -qx "$SOURCE" <<<"$NETWORKS"; then
    IDS=$(containers_on "$SOURCE")
fi

# Sort them: to move, kept off the target by compose, or not ours.
declare -A ID_OF STATE_OF MODE_OF
MOVE=()
KEPT=()
OTHERS=()
for id in $IDS; do
    info=$(inspect "$id" '{{.Name}}
{{.State.Status}}
{{index .Config.Labels "com.docker.compose.project"}}
{{index .Config.Labels "com.docker.compose.service"}}
{{index .Config.Labels "com.docker.compose.project.working_dir"}}
{{index .Config.Labels "com.docker.compose.project.config_files"}}
{{.HostConfig.NetworkMode}}')
    { read -r name; read -r state; read -r project; read -r service; read -r dir; read -r files; read -r mode; } <<<"$info" || true
    name=${name#/}
    ID_OF[$name]=$id
    MODE_OF[$name]=$mode
    STATE_OF[$name]=""
    [[ "$state" == running ]] || STATE_OF[$name]=" ($state)"
    if ! file=$(our_file "$project" "$dir" "$files"); then
        if [[ -n "$project" ]]; then
            OTHERS+=("$name${STATE_OF[$name]} — compose project $project, from $dir")
        else
            OTHERS+=("$name${STATE_OF[$name]} — not made by compose")
        fi
    elif [[ "$KEPT_OFF" == *" $file:$service "* ]]; then
        KEPT+=("$name${STATE_OF[$name]} — $service in docker/$file")
    else
        MOVE+=("$name")
    fi
done
if (( ${#MOVE[@]} )); then
    mapfile -t MOVE < <(printf '%s\n' "${MOVE[@]}" | sort)
fi

if (( ${#OTHERS[@]} )); then
    echo "Not this project's, left on $SOURCE:"
    printf '  . %s\n' "${OTHERS[@]}"
    echo ""
fi
if (( ${#KEPT[@]} )); then
    echo "Kept off $TARGET by their compose file, left on $SOURCE:"
    printf '  . %s\n' "${KEPT[@]}"
    echo "  Each gets its own networks when it is recreated from that file (a database: back it up first)."
    echo "  Until then, containers that were moved cannot reach them."
    echo ""
fi

# Without the source network, a container created on it cannot be started. A moved one
# has nothing on it any more, so look at what each container was created on.
STRANDED=()
if ! grep -qx "$SOURCE" <<<"$NETWORKS"; then
    ALL=$(docker ps -aq --no-trunc) || die "cannot list the containers (see above)"
    if [[ -n "$ALL" ]]; then
        # shellcheck disable=SC2086,SC2016  # one argument per id; a Go template
        infos=$(docker inspect --type container --format '{{.Name}}|{{.HostConfig.NetworkMode}}|{{.State.Status}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.project.working_dir"}}|{{index .Config.Labels "com.docker.compose.project.config_files"}}' $ALL) \
            || die "cannot inspect the containers (see above); run this again"
        while IFS='|' read -r name mode state project dir files; do
            [[ "$mode" == "$SOURCE" ]] || continue
            our_file "$project" "$dir" "$files" >/dev/null || continue
            STRANDED+=("${name#/} ($state)")
        done <<<"$infos"
    fi
fi
if (( ${#STRANDED[@]} )); then
    echo "Created on the network $SOURCE, which is gone: they cannot be started without it."
    printf '  . %s\n' "${STRANDED[@]}"
    echo "  Create it, run this script again, then start them:  docker network create $SOURCE"
    echo "  Or recreate each:  $RECREATE"
    echo "  $RECREATE_NOTE"
    exit 1
fi

if (( ${#MOVE[@]} == 0 )); then
    if [[ -z "$IDS" ]]; then
        echo "  ✓ No containers on $SOURCE — nothing to migrate"
    else
        echo "  ✓ No container of this project to move — nothing to migrate"
    fi
    [[ "$MISSING" == false ]] || exit 1
    exit 0
fi

echo "Containers on $SOURCE:"
for c in "${MOVE[@]}"; do
    echo "  - $c${STATE_OF[$c]}"
done
echo ""

if [[ "$CHECK_ONLY" == true ]]; then
    echo "Run without --check to migrate them."
    exit 1
fi

# Names that already lead to a container on the target (or will: a container's own
# name always does). A second one under the same name would get part of its traffic.
declare -A TAKEN
for c in "${MOVE[@]}"; do TAKEN[$c]=${ID_OF[$c]}; done
ON_TARGET=$(containers_on "$TARGET")
for id in $ON_TARGET; do
    name=$(inspect "$id" '{{.Name}}')
    names=$(aliases_on "$id" "$TARGET")
    for a in "${name#/}" $names; do TAKEN[$a]=$id; done
done

echo "Migrating to $TARGET..."
MIGRATED=0
FAILED=0
NEEDED=false  # a moved container was created on the source network
for c in "${MOVE[@]}"; do
    id=${ID_OF[$c]}
    # shellcheck disable=SC2016  # a Go template
    nets=$(inspect "$id" '{{range $n, $_ := .NetworkSettings.Networks}}{{println $n}}{{end}}')
    aliases=$(aliases_on "$id" "$SOURCE")
    # On both networks already (an interrupted run): it has there what it was given then.
    there=""
    on_target=false
    if grep -qx "$TARGET" <<<"$nets"; then
        on_target=true
        there=$(aliases_on "$id" "$TARGET")
    fi
    opts=()
    given=()
    lost=()
    without=()
    # Docker adds the container's name and short id by itself.
    for a in $aliases; do
        [[ "$a" != "$c" && "$a" != "${id:0:12}" ]] || continue
        if grep -qxF -- "$a" <<<"$there"; then
            given+=("$a")
        elif [[ -n "${TAKEN[$a]:-}" && "${TAKEN[$a]}" != "$id" ]]; then
            lost+=("$a")
        elif [[ "$on_target" == true ]]; then
            without+=("$a")
        else
            opts+=(--alias "$a")
            given+=("$a")
        fi
    done
    # Connect to ai-workstation first. Docker refuses that for a container that is on it
    # already, which then only has to leave the old network.
    if { [[ "$on_target" == true ]] \
             || docker network connect ${opts[@]+"${opts[@]}"} "$TARGET" "$id"; } \
            && docker network disconnect "$SOURCE" "$id"; then
        echo "  ✓ $c"
        for a in ${given[@]+"${given[@]}"}; do TAKEN[$a]=$id; done
        for a in ${lost[@]+"${lost[@]}"}; do
            echo "      not given the name '$a': another container has it on $TARGET"
        done
        for a in ${without[@]+"${without[@]}"}; do
            echo "      does not have the name '$a' on $TARGET: it was connected there without it"
        done
        (( MIGRATED++ )) || true
        [[ "${MODE_OF[$c]}" != "$SOURCE" ]] || NEEDED=true
    else
        echo "  ⚠  $c — not migrated, see the error above"
        (( FAILED++ )) || true
    fi
done

echo ""
echo "Done: $MIGRATED migrated, $FAILED failed"
if [[ "$NEEDED" == true ]]; then
    echo "Keep the network $SOURCE: containers created on it need it at every start until recreated (docker network prune and system prune remove it)."
    echo "Recreate each:  $RECREATE"
    echo "  $RECREATE_NOTE"
fi
[[ "$FAILED" -eq 0 ]]
