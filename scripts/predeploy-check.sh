#!/usr/bin/env bash
# predeploy-check.sh: what would `docker compose up` do to the running host?
#
# Read-only. For every container that docker compose created, compares its
# config hash with the hash the checkout's compose files would produce now:
#
#   unchanged   `up` leaves the container alone
#   RECREATE    `up` replaces it (expected for services this deploy changes).
#               "made from another folder": the hash matches in the folder the
#               container was made from, but not in this checkout's docker/
#   IMAGE       the definition is the same, but the container's image differs:
#               the one its reference names on this host now is another one, so
#               `up` replaces it. Or "not compared": that could not be read
#   MISMATCH    it belongs to another compose project than the file declares;
#               `up` would fail on container_name or start a duplicate
#   NOT-IN-REPO no compose file defines the service any more, or it is another
#               app's container that only shares a service name with ours
#   disabled    an optional service the host opted out of (DISABLED_SERVICES)
#               whose container is not in use (not running, restarting or
#               paused): update.sh leaves it alone, so there is nothing to
#               compare. One still in use is checked like any other, as
#               update.sh still updates it (opting out stops nothing)
#   NOT-CHECKED could not be compared: a compose file does not render (`docker
#               compose config` fails), or `docker ps` failed. A container that
#               no rendered file declares for its project is listed this way too
#               while a file does not render, as it may belong to that file
#
# The hash depends on the project directory: the same file run from
# /home/kasemo/share/... and from /srv/src/... resolves relative bind mounts to
# different paths and recreates the container. Each container is checked with
# its own project and working directory (its compose labels), and, when that is
# another folder than this checkout's docker/, with this one too, which is what
# update.sh applies (checkout paths: scripts/README.md, Deployment model).
#
# It also logs in to the running databases as each app role with the password in
# the env file (#475): STALE means the role does not accept it (init.sql only runs
# on an empty volume), and a recreated consumer would fail to connect. NOT-CHECKED
# means a role that a service uses could not be tested, for example while its
# database is starting or restarting. A database that is stopped or not there is
# skipped.
#
# It lists apps that still wait for their first user, and says so when the Loadout
# Manager API answers without a key (#579), with the runbook section that fixes each.
#
# It reports an unfinished write of the env file (FILE.bak-write-*): the deploy
# scripts start nothing until that is resolved.
#
# It says when Docker is older than 28, which mcp-fetch and mcp-browser need (#68).
#
# It asks Docker once first. When a docker call gets no answer within
# DOCKER_CALL_TIMEOUT seconds (default 30), it says NOT-CHECKED and stops there.
#
# Exit status: 0 if no vLLM container would be recreated (also for its image),
# nothing is in MISMATCH or NOT-CHECKED (a container, a file or a role), no role
# a service logs in with is STALE, no write is unfinished and Docker is new
# enough, 1 otherwise (also when Docker does not answer), 2 on usage errors.
#
# Usage: bash scripts/predeploy-check.sh [--env-file FILE] [--all]
#   --env-file  env file for interpolation (default docker/.env; must be
#               readable: run as the user who owns it)
#   --all       also list unchanged containers

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_DIR="$REPO_ROOT/docker"
ENV_FILE="$COMPOSE_DIR/.env"
SHOW_ALL=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --env-file)
            [[ -n "${2:-}" ]] || { echo "--env-file needs a file: --env-file FILE" >&2; exit 2; }
            ENV_FILE="$2"; shift 2 ;;
        --all)      SHOW_ALL=1; shift ;;
        -h|--help)  sed -n '2,62p' "$0"; exit 0 ;;
        *)          echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

# shellcheck source=lib/env-file.sh
source "$REPO_ROOT/scripts/lib/env-file.sh"

bad=0
# First, so it is said even when the file is gone or no longer renders (read-only).
if env_file_pending "$ENV_FILE"; then
    printf 'UNFINISHED WRITE: %s\n\n' "$(env_file_pending_note "$ENV_FILE")"
    bad=1
fi

if [[ ! -r "$ENV_FILE" ]]; then
    echo "cannot read env file $ENV_FILE (run as its owner, or pass --env-file)" >&2
    exit 2
fi
command -v docker >/dev/null || { echo "docker not found" >&2; exit 2; }
# shellcheck source=lib/docker-limit.sh
source "$REPO_ROOT/scripts/lib/docker-limit.sh"    # a time limit on every docker call
docker_gave_up() {   # $1: the docker command that got no answer
    printf "\nNOT-CHECKED: Docker does not answer (no reply to 'docker %s' within %ss): stopped here, the rest was not checked. See: systemctl status docker\n" "$1" "$DOCKER_LIMIT"
}
# Ask once first: a hung Docker ends the run here.
docker ps -q >/dev/null 2>&1 || true

dc() { docker compose --env-file "$ENV_FILE" "$@"; }

# DISABLED_SERVICES comes from the same env file, not the checkout's docker/.env.
# shellcheck disable=SC2034  # read by lib/optional-services.sh
DISABLED_SERVICES_ENV_FILE="$ENV_FILE"
# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh"   # service_disabled, OPTIONAL_SERVICES
# shellcheck source=lib/phase13-networks.sh
source "$REPO_ROOT/scripts/lib/phase13-networks.sh"    # docker_isolates_gateway
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"   # volumes_left_behind

# (project, service) -> compose file, compose file -> declared project, and for a
# container of another project: (service, container_name) -> compose file, service
# -> compose file (for <project>-<service>-N of our own projects). Service keys
# repeat across files (both compose.auth.yml and compose.storage.yml have a
# "postgres"), and other apps use them too, so a container is matched by its
# project first and by its service only together with its name.
declare -A FILE_OF FILE_OF_PS FILE_OF_NAMED PROJECT_OF OUR_PROJECT IMAGE_OF
not_rendered=""
for f in "$COMPOSE_DIR"/compose.*.yml; do
    b="$(basename "$f")"
    # compose's own error is dropped: it can quote values from the env file.
    if ! services="$(dc -f "$f" --profile '*' config --services 2>/dev/null)" ||
       ! rendered="$(dc -f "$f" --profile '*' config --format json 2>/dev/null \
           | python3 -c 'import json, sys
conf = json.load(sys.stdin)
print(conf.get("name", ""))
for service, spec in conf.get("services", {}).items():
    print(service, spec.get("container_name") or "", spec.get("image") or "", sep="|")' 2>/dev/null)"; then
        printf 'NOT-CHECKED: docker/%s does not render, so its containers cannot be compared.\n' "$b"
        printf "  see why: docker compose --env-file %q -f %q --profile '*' config --quiet\n" "$ENV_FILE" "$f"
        printf '  (that error can quote values from the env file: do not paste it anywhere)\n\n'
        not_rendered="${not_rendered:+$not_rendered, }$b"
        bad=1
        continue
    fi
    declared="${rendered%%$'\n'*}"
    PROJECT_OF[$b]="$declared"
    [[ -z "$declared" ]] || OUR_PROJECT[$declared]=1
    while IFS='|' read -r s cname image; do   # the project's own line has one field
        [[ -z "$cname" ]] || FILE_OF_NAMED["$s/$cname"]="$b"
        [[ -z "$image" ]] || IMAGE_OF["$b/$s"]="$image"
    done <<<"$rendered"
    while read -r s; do
        [[ -z "$s" ]] && continue
        FILE_OF[$s]="$b"
        FILE_OF_PS["${PROJECT_OF[$b]}/$s"]="$b"
    done <<<"$services"
done

fmt='{{.Names}}|{{.Label "com.docker.compose.project"}}|{{.Label "com.docker.compose.service"}}|{{.Label "com.docker.compose.project.working_dir"}}|{{.Label "com.docker.compose.config-hash"}}|{{.State}}'
# Not read through <(...): that would hide a failed `docker ps` as "no containers".
if ! containers="$(docker ps -a --format "$fmt" | sort -t'|' -k2,2 -k1,1)"; then
    printf 'NOT-CHECKED: cannot list containers (docker ps failed), so none were compared.\n\n'
    containers=""
    bad=1
fi

# As in deploy-phase08.sh, but also for one that is opted out and in use: update.sh
# still updates that.
mcp_isolated=""
for c in mcp-fetch mcp-browser; do
    if ! service_disabled "$c" || grep -qE "^$c\|.*\|(running|restarting|paused)\$" <<<"$containers"; then
        mcp_isolated="${mcp_isolated:+$mcp_isolated and }$c"
    fi
done
if [[ -n "$mcp_isolated" ]]; then
    rc=0
    docker_isolates_gateway || rc=$?
    case "$rc" in
        0) ;;
        1) printf 'DOCKER TOO OLD: %s: Docker 28 or newer is needed, as older ones cannot isolate their network.\n' "$mcp_isolated"
           printf '  Upgrade Docker, or put both in DISABLED_SERVICES (%s) and stop them.\n\n' "$(basename "$ENV_FILE")"
           bad=1 ;;
        *) printf "NOT-CHECKED: Docker's version, which must be 28 or newer for %s: docker version --format '{{.Server.Version}}'\n\n" "$mcp_isolated"
           bad=1 ;;
    esac
fi

# The hash compose would compute for $service in this directory; uses the loop's
# $project, $file and $service.
hash_in() {
    dc -p "$project" --project-directory "$1" -f "$COMPOSE_DIR/$file" \
        --profile '*' config --hash "$service" 2>/dev/null | awk '{print $2}'
}
# compare_image <container> <reference>: sets IMAGE_NOTE, empty when the container
# runs the image the reference names on this host (or the file names none). As
# report_database in lib/databases.sh. Not in a $(...): a hung Docker ends the run.
compare_image() {
    local running latest
    IMAGE_NOTE=""
    [[ -n "$2" ]] || return 0
    running=$(docker inspect --format '{{.Image}}' "$1" 2>/dev/null) || running=""
    latest=$(docker image inspect --format '{{.Id}}' "$2" 2>/dev/null) || latest=""
    if [[ -z "$running" || -z "$latest" ]]; then
        IMAGE_NOTE="image not compared: cannot read it for the container or for $2"
    elif [[ "$running" != "$latest" ]]; then
        IMAGE_NOTE="image differs: not the one $2 names on this host"
    fi
}

printf '%-12s %-22s %-16s %s\n' STATUS CONTAINER PROJECT NOTE
while IFS='|' read -r name project service wd hash cstate; do
    [[ -z "$project" || -z "$service" ]] && continue      # not a compose container
    file="${FILE_OF_PS[$project/$service]:-}"
    # Its own file may be one that did not render: matching a same-named service of
    # another file would report a MISMATCH and say to remove the container.
    if [[ -z "$file" && -n "$not_rendered" ]]; then
        printf '%-12s %-22s %-16s %s\n' NOT-CHECKED "$name" "$project" "($cstate) may belong to a file that does not render: $not_rendered"
        continue
    fi
    # A leftover of ours has a name one of our files creates. Matching the service
    # alone would say to remove another app's `postgres` or `redis`.
    [[ -n "$file" ]] || file="${FILE_OF_NAMED[$service/$name]:-}"
    if [[ -z "$file" && -n "${OUR_PROJECT[$project]:-}" && "$name" =~ ^"$project-$service"-[0-9]+$ ]]; then
        file="${FILE_OF[$service]:-}"
    fi
    if [[ -z "$file" ]]; then
        note="no compose file defines '$service'"
        [[ -z "${FILE_OF[$service]:-}" ]] || note="not ours: no compose file creates a container of this name"
        printf '%-12s %-22s %-16s %s\n' NOT-IN-REPO "$name" "$project" "($cstate) $note"
        continue
    fi
    # update.sh skips an opted-out service only when it is not in use: `docker ps`
    # without -a, which lists running, restarting and paused containers.
    opted_out=0
    if [[ " $OPTIONAL_SERVICES " == *" $service "* ]] && service_disabled "$service"; then
        case "$cstate" in
            running|restarting|paused) opted_out=1 ;;
            *)
                printf '%-12s %-22s %-16s %s\n' disabled "$name" "$project" "($cstate) in DISABLED_SERVICES: update.sh does not start or recreate it while it is not running"
                continue ;;
        esac
    fi
    declared="${PROJECT_OF[$file]:-}"
    if [[ -n "$declared" && "$declared" != "$project" ]]; then
        note="$file declares project '$declared'; remove this container before 'up'"
        # A container_name alone does not say whose it is: another app may use the same.
        if [[ -n "${FILE_OF_NAMED[$service/$name]:-}" ]]; then
            note="takes the name our '$service' needs ($file, project '$declared'); look before 'up': if it is our leftover remove it, if it is another app's rename it"
        fi
        if ! volumes_left_behind "$name" "$declared" 2>/dev/null; then
            note="$note (its volumes cannot be read: check them first)"
        elif [[ -n "$LEFT_VOLUMES" ]]; then
            note="$note (a new one would not use the data in $LEFT_VOLUMES: back up first: sudo bash scripts/backup.sh)"
        fi
        printf '%-12s %-22s %-16s %s\n' MISMATCH "$name" "$project" "$note"
        bad=1
        continue
    fi
    if [[ ! -d "$wd" ]]; then
        printf '%-12s %-22s %-16s %s\n' RECREATE "$name" "$project" "working dir $wd no longer exists"
        [[ "$name" == vllm-* ]] && bad=1
        continue
    fi
    if ! new="$(hash_in "$wd")"; then
        printf '%-12s %-22s %-16s %s\n' NOT-CHECKED "$name" "$project" "$file does not render with --project-directory $wd"
        bad=1
        continue
    fi
    status=RECREATE
    if [[ "$new" != "$hash" ]]; then
        note="$file (--project-directory $wd)"
    else
        # update.sh passes no --project-directory, so from this checkout it is
        # $COMPOSE_DIR, which gives relative mounts other paths.
        here="$new"
        if [[ "$wd" != "$COMPOSE_DIR" ]] && ! here="$(hash_in "$COMPOSE_DIR")"; then
            printf '%-12s %-22s %-16s %s\n' NOT-CHECKED "$name" "$project" "$file does not render with --project-directory $COMPOSE_DIR"
            bad=1
            continue
        fi
        if [[ "$here" != "$hash" ]]; then
            note="$file: made from another folder ($wd), would be recreated from $COMPOSE_DIR"
        else
            compare_image "$name" "${IMAGE_OF[$file/$service]:-}"
            if [[ -z "$IMAGE_NOTE" ]]; then
                [[ $SHOW_ALL == 1 ]] && printf '%-12s %-22s %-16s %s\n' unchanged "$name" "$project" "$file"
                continue
            fi
            status=IMAGE
            note="$file: $IMAGE_NOTE"
        fi
    fi
    # an image that was not compared is no sign of a restart
    if [[ "$name" == vllm-* && "$note" != *"image not compared"* ]]; then note="$note  <-- vLLM would restart"; bad=1; fi
    (( opted_out )) && note="$note  (in DISABLED_SERVICES but $cstate: update.sh still updates it)"
    printf '%-12s %-22s %-16s %s\n' "$status" "$name" "$project" "$note"
done <<<"$containers"

echo
echo "Keys in docker/.env.example missing from $(basename "$ENV_FILE") (names only):"
# A key counts as present in every line form the reader takes (lib/env-file.sh:
# `export KEY=`, indented, `KEY =`, after a BOM; not inside a quoted value over several
# lines; group 4 of the pattern is its name), and in the forms only compose takes: a
# second assignment on a line and `KEY: value` (env_file_names).
# LC_ALL=C: comm must see the order sort wrote, whatever the host locale is.
assigns="$(env_file_key_pattern '([A-Z][A-Z0-9_]*)')"
missing="$(LC_ALL=C comm -23 \
    <(grep -oE '^#? ?[A-Z][A-Z0-9_]*=' "$COMPOSE_DIR/.env.example" | tr -d '# =' | LC_ALL=C sort -u) \
    <({ LC_ALL=C sed -nE "$(env_file_sed_skip "$ENV_FILE")s/$assigns.*/\4/p" "$ENV_FILE"
        env_file_names "$ENV_FILE"; } | LC_ALL=C sort -u))"
if [[ -n "$missing" ]]; then
    sed 's/^/  /' <<<"$missing"
    echo "  (commented keys in .env.example are optional)"
else
    echo "  none"
fi

# shellcheck source=lib/db-roles.sh
source "$REPO_ROOT/scripts/lib/db-roles.sh"
echo
echo "Database role passwords ($(basename "$ENV_FILE") against the running databases):"
stale=0
untested=0
while read -r container _ role key consumer <&3; do
    state="$(db_role_state "$ENV_FILE" "$container" "$role" "$key")"
    case "$state" in
        ok)             printf '  %-8s %s\n' ok "$container/$role" ;;
        absent|stopped) printf '  %-8s %s\n' skipped "$container/$role (container $state)" ;;
        rejected)
            stale=1
            note="$(db_role_reason "$state" "$key")"
            if db_role_is_used "$consumer"; then bad=1; else note="$note; no service uses it"; fi
            printf '  %-8s %s\n' STALE "$container/$role: $note" ;;
        *)
            note="$(db_role_reason "$state" "$key")"
            if db_role_is_used "$consumer"; then
                untested=1; bad=1
                printf '  %-8s %s\n' NOT-CHECKED "$container/$role: $note"
            else
                printf '  %-8s %s\n' unknown "$container/$role: $note; no service uses it"
            fi ;;
    esac
done 3<<<"$DB_ROLE_ROWS"
if [[ $stale == 1 ]]; then
    echo "  fix: bash scripts/init-secrets.sh --sync-db-role-passwords (docs/troubleshooting-runbook.md)"
fi
if [[ $untested == 1 ]]; then
    echo "  a role that was not tested is no pass: see the reason on its line. If its database is still starting, run this again once it is up."
fi

# shellcheck source=lib/first-owner.sh
source "$REPO_ROOT/scripts/lib/first-owner.sh"
echo
echo "Owner accounts and API access (does not change the exit status):"
unclaimed=0
while IFS='|' read -r state name note <&3; do
    [[ "$state" != open ]] || { unclaimed=1; state=OPEN; }
    printf '  %-8s %s\n' "$state" "$name: $note"
done 3< <(first_owner_rows)
if [[ $unclaimed == 1 ]]; then
    echo "  fix: $FIRST_OWNER_DOC"
fi

exit "$bad"
