#!/usr/bin/env bash
# Shared helper: which containers hold a database. They are never recreated by
# update.sh, start-all.sh, deploy-phase09.sh, deploy-phase13.sh or the systemd unit
# (#233, #406): a new image or definition is applied by hand, after a backup.
# Also: which settings docker/.env must hold once one is there (require_db_settings).
#
# Usage: source "$REPO_ROOT/scripts/lib/databases.sh"
#
# The functions need REPO_ROOT and, from the caller:
#   require_db_settings   service_disabled (lib/optional-services.sh)
#   up_keeping_databases  container_exists (lib/loadout-state.sh), service_disabled
#                         (lib/optional-services.sh), log_step, log_error;
#                         when a database or Redis does not get healthy, sets
#                         START_FAILED=1 and UNHEALTHY_DBS (their containers; empty
#                         otherwise)
#   report_database       warn, and MANUAL=() (databases to recreate by hand)
#
# Who starts what before its dependents:
#   up_keeping_databases  every database and Redis of the file that is not running; a
#                         missing one is created. Used by start-all.sh and the deploy
#                         phases, for the storage and auth stacks; start-all.sh also
#                         for Dify's services when DIFY_AT_BOOT=true.
#   update.sh             (its own loop, with wait_for_services and blocked_by) the
#                         ones with a container that are running, started by a boot,
#                         or needed by a long-running service it applies (so a stopped
#                         dify-db is started when dify-api is applied). A dependency is
#                         followed only through services it applies and one-shots. It
#                         never creates one: without a container, what depends on it
#                         is not applied. A one-shot starts none: it is not run while
#                         its database is down and nothing running needs it.

# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"  # env_file_compose, env_file_complete

# Database containers, as <compose file>:<compose service>.
# Keep in step with REPORT_ONLY in loadout-manager/api/db_gate.py (a test checks it).
# The systemd unit stops these files' stacks with `stop`, not `down` (tests check it).
DB_SERVICES=" compose.storage.yml:postgres compose.storage.yml:qdrant \
 compose.auth.yml:postgres compose.agentic.yml:dify-db "
is_db_service() { [[ "$DB_SERVICES" == *" $1:$2 "* ]]; }   # <compose file> <service>

# Waited for like a database before what depends on them starts, but applied and
# recreated like any other service: not in DB_SERVICES, so that a new image, password
# or healthcheck still reaches them.
WAIT_ONLY_SERVICES=" compose.auth.yml:redis compose.agentic.yml:dify-redis "
is_wait_only_service() { [[ "$WAIT_ONLY_SERVICES" == *" $1:$2 "* ]]; }   # <compose file> <service>

# The container name of a compose service; it differs from the service name only
# in compose.auth.yml (`postgres` is also the shared database's container name).
container_of() { # <compose file> <service>
    case "$1:$2" in
        compose.auth.yml:postgres) echo authentik-postgres ;;
        compose.auth.yml:redis)    echo authentik-redis ;;
        *)                         echo "$2" ;;
    esac
}

# db_wait_seconds <variable> <default> <min> <max>: the variable if it is one to four
# ASCII digits (with ASCII blanks around them or not) in that range; else the default,
# with a warning unless it is unset or blank. The warning names only the variable: the
# value may be anything, a mispasted secret included. _seconds in
# loadout-manager/api/db_gate.py has the same rule, and both are checked against
# scripts/tests/db-wait-settings.cases.
db_wait_seconds() {
    local LC_ALL=C   # elsewhere [0-9] and [[:space:]] match more than ASCII
    local raw="${!1:-}" value
    if [[ "$raw" =~ ^[[:space:]]*([0-9]{1,4})[[:space:]]*$ ]]; then
        value=$((10#${BASH_REMATCH[1]}))
        if [ "$value" -ge "$3" ] && [ "$value" -le "$4" ]; then
            echo "$value"
            return 0
        fi
    fi
    [[ "$raw" =~ ^[[:space:]]*$ ]] || echo "$1 is not a whole number from $3 to $4; using $2." >&2
    echo "$2"
}

# wait_db_healthy <container>...: give databases (and Redis) that were just started
# their healthchecks before their clients start (they are started with --no-deps, so
# compose does not wait for them). All are looked at in turn, every 2 seconds, until
# each is healthy or one shared deadline passes: several that fail cost one timeout
# together, not one each, which keeps a boot within the systemd unit's TimeoutStartSec.
# A container without a healthcheck (a database made before the compose file had one,
# and never recreated) has to be running, not restarting and have kept one start
# time for DB_STABLE_INTERVAL seconds (default 5, 1 to 300; for DB_WAIT_TIMEOUT
# when that is shorter), so that a crash loop does not pass. The interval does not
# change how often anything is looked at, so a long one neither delays the others nor
# hides a restart. A container that cannot be inspected is not healthy. The deadline is
# DB_WAIT_TIMEOUT seconds (default 180, 0 to 3600) of pauses, none of which passes
# it. The same rules and ranges as loadout-manager/api/db_gate.py, and both are checked
# against scripts/tests/db-wait-verdicts.cases. Returns 1 if any is not healthy;
# NOT_HEALTHY names those.
wait_db_healthy() {
    local waited=0 limit gap need
    local name state health running restarting started pause
    local -a pending=("$@") still
    local -A seen=() since=()   # since: when the start time in seen was first looked at
    NOT_HEALTHY=""
    limit=$(db_wait_seconds DB_WAIT_TIMEOUT 180 0 3600)
    gap=$(db_wait_seconds DB_STABLE_INTERVAL 5 1 300)
    need=$((gap < limit ? gap : limit))
    while [ "${#pending[@]}" -gt 0 ]; do
        still=()
        for name in "${pending[@]}"; do
            if ! state=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} {{.State.Running}} {{.State.Restarting}} {{.State.StartedAt}}' "$name"); then
                echo "Cannot inspect the container $name, so it does not count as healthy." >&2
                NOT_HEALTHY="${NOT_HEALTHY:+$NOT_HEALTHY }$name"
                continue
            fi
            read -r health running restarting started <<< "$state"
            case "$health" in
                healthy) continue ;;
                none)
                    if [[ "$running" == true && "$restarting" == false ]]; then
                        if [[ -z "${seen[$name]:-}" || "$started" != "${seen[$name]}" ]]; then
                            seen[$name]=$started
                            since[$name]=$waited
                        elif [ $((waited - since[$name])) -ge "$need" ]; then
                            continue
                        fi
                    else
                        seen[$name]=""
                    fi ;;
            esac
            still+=("$name")
        done
        pending=(${still[@]+"${still[@]}"})
        [ "${#pending[@]}" -gt 0 ] && [ "$waited" -lt "$limit" ] || break
        pause=$((limit - waited < 2 ? limit - waited : 2))
        sleep "$pause"
        waited=$((waited + pause))
    done
    for name in ${pending[@]+"${pending[@]}"}; do
        NOT_HEALTHY="${NOT_HEALTHY:+$NOT_HEALTHY }$name"
    done
    [ -z "$NOT_HEALTHY" ]
}

# wait_for_services <compose file> <service>...: wait_db_healthy for their containers.
# UNHEALTHY_SVCS (the services, for blocked_by) and UNHEALTHY_DBS (their containers)
# name the ones that did not get there, in the order given; the caller reports them.
wait_for_services() {
    local file="$1" svc container
    local -a containers=()
    shift
    UNHEALTHY_SVCS="" UNHEALTHY_DBS=""
    for svc in "$@"; do containers+=("$(container_of "$file" "$svc")"); done
    ! wait_db_healthy ${containers[@]+"${containers[@]}"} || return 0
    for svc in "$@"; do
        container=$(container_of "$file" "$svc")
        [[ " $NOT_HEALTHY " == *" $container "* ]] || continue
        UNHEALTHY_SVCS="${UNHEALTHY_SVCS:+$UNHEALTHY_SVCS }$svc"
        UNHEALTHY_DBS="${UNHEALTHY_DBS:+$UNHEALTHY_DBS }$container"
    done
}

# compose_dependencies <compose file path> <service>: the services it names under
# depends_on (map, list or [inline] form). Read from the file itself, so there is no
# second list to keep in step.
compose_dependencies() {
    awk -v s="$2" '
        /^[^ #]/     { in_services = /^services:/; in_svc = 0; next }
        in_services && /^  [^ #]/ { in_svc = ($1 == s ":"); in_dep = 0; next }
        !in_svc || /^[ \t]*(#|$)/ { next }
        in_dep && /^    +- /      { gsub(/["\047]/, "", $2); print $2; next }
        /^    [^ ]/ {
            in_dep = /^    depends_on:/
            if (in_dep && match($0, /\[[^]]*\]/)) {
                list = substr($0, RSTART + 1, RLENGTH - 2); gsub(/[,"\047]/, " ", list); print list
            }
            next
        }
        in_dep && /^      [^ ][^:]*:/ { sub(/:.*/, "", $1); print $1 }' "$1"
}

# depends_on_any <compose file path> <service> <services> [<via>]: does the service
# depend, directly or through another service, on one of the space separated
# <services>? With <via> (space separated, may be empty), only the services listed
# there are followed to what they depend on.
depends_on_any() {
    local dep
    [ -n "$3" ] || return 1
    for dep in $(compose_dependencies "$1" "$2"); do
        [[ " $3 " != *" $dep "* ]] || return 0
        [[ -z "${4+set}" || " $4 " == *" $dep "* ]] || continue
        ! depends_on_any "$1" "$dep" "$3" ${4+"$4"} || return 0
    done
    return 1
}

# blocked_by <compose file path> <service> <services> [<via>]: which of the space
# separated <services> it depends on (as depends_on_any), as container names, comma
# separated. Prints an empty line when none.
blocked_by() {
    local dep out=""
    for dep in $3; do
        ! depends_on_any "$1" "$2" "$dep" ${4+"$4"} || out="${out:+$out, }$(container_of "$(basename "$1")" "$dep")"
    done
    echo "$out"
}

# up_keeping_databases <compose file> [<prefix>]: `up -d` on the file's default
# services (with <prefix>, only those whose name starts with it), except that a
# database container is only created when it is missing and started when it is
# stopped, never recreated (#233, #406). update.sh leaves a new database image or
# definition for the operator to apply after a backup; a start must not do it instead.
# Redis (WAIT_ONLY_SERVICES) is brought up like any service, but ahead of the rest.
# When one of either does not get healthy, the services that depend on it are not started.
# Among the services named on one `up`, compose still waits for their depends_on
# conditions, --no-deps or not (Dify: dify-api healthy before worker, beat and web).
up_keeping_databases() {
    local file="$1" full="$REPO_ROOT/docker/$1" all svc container why
    local -a kept_dbs=() new_dbs=() wait_only=() with_init=() others=() start_init=() start=()
    UNHEALTHY_DBS=""
    all=$(docker compose -f "$full" config --services) || return 1
    # no match fails: an empty list must not pass as "nothing to start"
    [[ -z "${2:-}" ]] || all=$(grep -- "^$2" <<< "$all") || return 1
    for svc in $all; do
        if service_disabled "$svc"; then
            log_step "  $svc is in DISABLED_SERVICES; not starting it."
        elif is_db_service "$file" "$svc"; then
            if container_exists "$(container_of "$file" "$svc")"; then kept_dbs+=("$svc")
            else new_dbs+=("$svc"); fi
        elif is_wait_only_service "$file" "$svc"; then wait_only+=("$svc")
        elif [[ "$svc" == *-init-permissions ]] && grep -qx -- "${svc%-init-permissions}" <<< "$all"; then
            continue  # a one-shot that runs with its service (#68), never on its own
        elif grep -qx -- "$svc-init-permissions" <<< "$all"; then with_init+=("$svc")
        else others+=("$svc"); fi
    done

    KEPT_DATABASES=(${kept_dbs[@]+"${kept_dbs[@]}"})   # for report_kept_databases

    # A new database gets its dependencies: qdrant's init has to hand it its volume.
    # An existing one does not (--no-deps), which keeps that init away from a
    # container that may predate the non-root qdrant.
    if [ "${#kept_dbs[@]}" -gt 0 ]; then
        docker compose -f "$full" up -d --no-recreate --no-deps "${kept_dbs[@]}" || return 1
    fi
    if [ "${#new_dbs[@]}" -gt 0 ]; then
        docker compose -f "$full" up -d --no-recreate "${new_dbs[@]}" || return 1
    fi
    if [ "${#wait_only[@]}" -gt 0 ]; then
        docker compose -f "$full" up -d --no-deps "${wait_only[@]}" || return 1
    fi
    wait_for_services "$file" ${kept_dbs[@]+"${kept_dbs[@]}"} ${new_dbs[@]+"${new_dbs[@]}"} \
        ${wait_only[@]+"${wait_only[@]}"}
    for container in $UNHEALTHY_DBS; do
        log_error "$container is not healthy yet; check: docker logs $container"
        START_FAILED=1
    done
    # What depends on an unhealthy one is left as it is; the rest is started.
    # compose would not hold it back itself: see --no-deps below.
    for svc in "${with_init[@]}" "${others[@]}"; do
        why=$(blocked_by "$full" "$svc" "$UNHEALTHY_SVCS")
        if [ -n "$why" ]; then
            log_error "Not started: $svc, which depends on $why. Run this again once that is healthy."
        elif [[ " ${with_init[*]} " == *" $svc "* ]]; then start_init+=("$svc")
        else start+=("$svc"); fi
    done
    # Init-backed services without --no-deps, so compose runs the init first (their
    # only dependency). Everything else with it, so no database is recreated on the way.
    if [ "${#start_init[@]}" -gt 0 ]; then
        docker compose -f "$full" up -d "${start_init[@]}" || return 1
    fi
    if [ "${#start[@]}" -gt 0 ]; then
        docker compose -f "$full" up -d --no-deps "${start[@]}" || return 1
    fi
}

# configured_image <compose file path> <service>: the image reference compose resolves
# for that service. Not `config --images <service>`: it also prints the images of the
# services it depends on, in no fixed order (qdrant's init container runs postgres).
configured_image() {
    docker compose -f "$1" config "$2" 2>/dev/null | awk -v s="$2" '
        /^[^ ]/     { in_services = ($0 == "services:"); in_svc = 0; next }
        in_services && /^  [^ ]/ { in_svc = ($0 == "  " s ":"); next }
        in_svc && /^    image: / { sub(/^    image: /, ""); gsub(/["\047]/, ""); print }'
}

# recovery_hint <container>: what to say with a printed stop-then-recreate command: the
# stop may work and the recreate not. api/stack.py: recovery_hint.
recovery_hint() {
    printf '%s\n' "If the recreate fails after the stop, the database stays down: \`docker start $1\` brings the old container back. If compose had already created the new container, this starts that one: check \`docker logs $1\`. If it was the old one, the container has not been recreated yet: fix the error and run the command again. If there is no such container, it was removed (its data is kept outside it), or \`docker ps -a\` shows it under a name like \`<hash>_$1\`: fix the error, then run the \`docker compose\` part of the command again, in the repository directory."
}

# report_database <compose file path> <service>: say whether the database container
# is behind (other image, or changed definition) and how to apply it.
report_database() {
    local full="$1" svc="$2" file container running running_ref ref latest want have cmd reason="" changed=""
    file=$(basename "$full")
    container=$(container_of "$file" "$svc")
    cmd="docker compose --env-file docker/.env -f docker/$file up -d --no-deps $svc"
    # A database that waits for a one-shot <svc>-init-permissions (qdrant, #68) must be
    # recreated without --no-deps, so the init hands it its volume first.
    if grep -qx -- "$svc-init-permissions" < <(docker compose -f "$full" config --services 2>/dev/null); then
        cmd="docker compose --env-file docker/.env -f docker/$file up -d $svc"
    fi
    # A recreate stops the old container with its old stop timeout (10 s unless set),
    # so stop it first and give the database 60 s to shut down cleanly.
    cmd="docker stop -t 60 $container && $cmd"
    running=$(docker inspect --format '{{.Image}}' "$container" 2>/dev/null) || running=""
    ref=$(configured_image "$full" "$svc") || ref=""
    latest=""
    if [[ -n "$ref" ]]; then
        latest=$(docker image inspect --format '{{.Id}}' "$ref" 2>/dev/null) || latest=""
    fi
    # the definition (ports, environment, volumes, ...) against the one the
    # container was created with
    want=$(docker compose -f "$full" config --hash "$svc" 2>/dev/null | awk -v s="$svc" '$1==s{print $2}') || want=""
    have=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.config-hash"}}' "$container" 2>/dev/null) || have=""
    if [[ -n "$want" && -n "$have" && "$want" != "$have" ]]; then
        reason="its definition changed"
    fi
    if [[ -n "$running" && -n "$latest" && "$running" != "$latest" ]]; then
        reason="${reason:+$reason and }it does not run the pulled image $ref"
    fi
    if [[ -n "$reason" ]]; then
        # another reference (a new pin), not just a newer pull of the same tag
        running_ref=$(docker inspect --format '{{.Config.Image}}' "$container" 2>/dev/null) || running_ref=""
        if [[ -n "$ref" && -n "$running_ref" && "$ref" != "$running_ref" ]]; then
            changed=" The image reference changed from $running_ref to $ref; read its upgrade notes first, a new major version can need more than a recreate (Postgres: dump and restore)."
        fi
        MANUAL+=("$container: $reason.$changed Back up first: bash scripts/backup.sh volumes ; then: $cmd")
        warn "Manual update needed: ${MANUAL[-1]}"
        warn "  $(recovery_hint "$container")"
    elif [[ -z "$running" || -z "$latest" || -z "$want" || -z "$have" ]]; then
        warn "$file: $container was not recreated (database), and whether it is current could not be checked. To apply after a backup: $cmd"
        warn "  $(recovery_hint "$container")"
    fi
}

# report_kept_databases <compose file>: report_database for each database the last
# up_keeping_databases found already there.
report_kept_databases() {
    local svc
    for svc in ${KEPT_DATABASES[@]+"${KEPT_DATABASES[@]}"}; do
        report_database "$REPO_ROOT/docker/$1" "$svc"
    done
}

# print_database_notes: repeat report_database's manual commands in the summary.
print_database_notes() {
    [[ ${#MANUAL[@]} -gt 0 ]] || return 0
    warn "Databases are never recreated by this script. Manual update needed:"
    local m
    for m in "${MANUAL[@]}"; do
        warn "  $m"
        warn "    $(recovery_hint "${m%%:*}")"   # an entry starts with its container
    done
    echo ""
}

# The settings of docker/.env that the data of a database stack was made with, as
# <setting>:<its database's container>. The compose files give them no default and no
# script adds one later, so a stack that is there needs them in the file. Not listed:
# what a script adds to an older docker/.env (MCP_AUTH_TOKEN, LANGFUSE_SALT, ...).
# AUTHENTIK_SECRET_KEY is the last secret init-secrets.sh generates, so it also shows a
# file that was cut short before it.
DB_SETTINGS=" POSTGRES_ADMIN_PASSWORD:postgres LANGFUSE_DB_PASSWORD:postgres \
 AUTHENTIK_PG_PASSWORD:authentik-postgres AUTHENTIK_SECRET_KEY:authentik-postgres \
 DIFY_DB_PASSWORD:dify-db "

# db_deployed <container> <all container names> <all volume names>: is this database
# there already, as its container or as the data it keeps? Nothing else counts.
db_deployed() {
    local dir=/data/authentik/postgres   # as compose.auth.yml mounts it: not STORAGE_ROOT
    ! grep -qxF -- "$1" <<< "$2" || return 0
    case "$1" in
        postgres) grep -qxF -- ai-storage_postgres-data <<< "$3" ;;
        dify-db)  grep -qxF -- ai-agentic_dify-db-data <<< "$3" ;;
        # A directory, not a volume. PostgreSQL keeps it at 0700 under its own user, so
        # not being able to look inside says it has been there. Before the first start
        # deploy-phase13.sh leaves it empty and readable.
        authentik-postgres)
            [[ -d "$dir" && ( ! -r "$dir" || ! -x "$dir" || -e "$dir/PG_VERSION" ) ]] ;;
    esac
}

# require_db_settings <env file>: stop on an incomplete settings file, before anything is
# added to it or a stack is touched. Every setting of DB_SETTINGS whose database is
# already there must have a value (LANGFUSE_DB_PASSWORD: unless Langfuse is in
# DISABLED_SERVICES). Docker is asked only when one has none; if it cannot say what is
# there, that is a stop too. Only names are printed, never values, and the file is not
# changed. Needs service_disabled (lib/optional-services.sh).
# Returns 1, with the reason and the way back on stderr.
require_db_settings() {
    local file=$1 item key db value present="" volumes="" answered=1 rc=0 quoted
    local -a lacking=() stop=()
    # there, but not a file that can be read: what the caller does next says so
    [[ ! -e "$file" || ( -f "$file" && -r "$file" ) ]] || return 0
    env_file_complete "$file" || return 1   # an unfinished write has its own way back
    for item in $DB_SETTINGS; do
        key=${item%:*}
        if [[ "$key" == LANGFUSE_* ]] && service_disabled langfuse; then continue; fi
        # as compose takes it: an exported variable, even an empty one, wins over the file
        if value=$(printenv "$key"); then
            [[ -z "$value" ]] || continue
        elif env_file_compose "$file" "$key"; then
            continue
        fi
        lacking+=("$item")
    done
    (( ${#lacking[@]} )) || return 0
    { present=$(docker ps -a --format '{{.Names}}') \
        && volumes=$(docker volume ls --format '{{.Name}}'); } || answered=0
    for item in "${lacking[@]}"; do
        key=${item%:*} db=${item#*:}
        if (( ! answered )); then stop+=("$key (database: $db)")
        elif db_deployed "$db" "$present" "$volumes"; then stop+=("$key (database: $db, already there)")
        fi
    done
    (( ${#stop[@]} )) || return 0
    {
        if [[ -e "$file" ]]; then echo "ERROR: $file is incomplete. It has no value for:"
        else echo "ERROR: $file is missing. It has to give a value for:"; fi
        printf '    %s\n' "${stop[@]}"
        (( answered )) || echo "  Docker did not say which containers and volumes exist, so these count as needed."
        env_file_can_edit "$file" "${lacking[0]%:*}" 2>/dev/null || rc=$?
        (( rc != 4 )) || echo "  The quote opened on line $ENV_FILE_BAD_LINE is never closed, so compose reads nothing from the file."
        echo "  Nothing was started and nothing was added to the file."
        echo "  Put it back from a copy by writing into it (do not replace it: the Loadout Manager"
        echo "  mounts this one file):"
        # The shell empties the file before `cat` runs: test the copy and keep the file first.
        # -f: with <date-time> left in, b is the backup folder, and -s is true for a folder.
        printf -v quoted '%q' "$file"
        echo "    b=/data/backups/<date-time>/docker-env"
        echo "    (umask 077; sudo test -f \"\$b\" && sudo test -s \"\$b\" && { [ ! -f $quoted ] || cp $quoted $quoted.bak-before-restore-\$(date +%Y%m%d-%H%M%S); } && sudo cat \"\$b\" > $quoted)"
        echo "  If the last \`sudo cat\` fails, the .bak-before-restore- copy beside the file has the old one."
        echo "  Take the newest backup run that still has these settings. Without a copy, add the"
        echo "  lines with the values the stacks were set up with. Do not run init-secrets.sh"
        echo "  without an option: it makes new passwords, which the existing databases refuse."
    } >&2
    return 1
}
