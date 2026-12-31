#!/usr/bin/env bash
# migrate-network.sh on a real Docker: what `network connect --alias` and
# `disconnect` do with running and stopped containers. For CI only: it runs when
# MIGRATE_NETWORK_REAL_DOCKER=1, which the workflow sets.
#
# The script runs from a copy whose two network names are replaced by names of this
# run, so it sees only the containers made here. The last part makes a container
# with compose as an old host has it, moves it and runs the recreate command of
# docs/troubleshooting-runbook.md. Creates and removes only its own mn-test-<random> networks,
# containers and volumes. Needs docker with compose, and alpine.

# shellcheck disable=SC2016  # the single-quoted words after `eval` are expanded by eval
set -uo pipefail

if [ "${MIGRATE_NETWORK_REAL_DOCKER:-}" != 1 ]; then
    echo "Not run: this test uses the real Docker and is for CI (see its header)." >&2
    exit 2
fi

docker compose version >/dev/null 2>&1 || { echo "FAIL: 'docker compose' is not available here; this test needs it." >&2; exit 1; }
unset COMPOSE_PROJECT_NAME COMPOSE_FILE COMPOSE_PROFILES COMPOSE_ENV_FILES

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
P="mn-test-$$-$RANDOM$RANDOM"
SRC="$P-src"
DST="$P-dst"
IMAGE=alpine
OLD_PROJECT="${P}old"           # the project the compose-made container starts under
OLD_NET="${OLD_PROJECT}_default"
CTRS=("$P-up" "$P-down" "$P-new" "$P-foreign" "$P-holder" "$P-left" "$P-both" "$P-cmp" "$P-cinit" "$P-cidle")
# the ${P}_ ones only if compose is run without -p
VOLUMES=("${OLD_PROJECT}_data" "${OLD_PROJECT}_kept" "${P}_data" "${P}_kept")
WORK="$(mktemp -d)" || exit 1
cleanup() {
    local project ids
    docker rm -f "${CTRS[@]}" >/dev/null 2>&1
    # a recreate that stops half-way can leave a container under another name
    for project in "$OLD_PROJECT" "$P"; do
        ids=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
        # shellcheck disable=SC2086  # one argument per id
        [ -z "$ids" ] || docker rm -f $ids >/dev/null 2>&1
    done
    docker network rm "$SRC" "$DST" "$OLD_NET" >/dev/null 2>&1
    docker volume rm "${VOLUMES[@]}" >/dev/null 2>&1
    rm -rf "$WORK"
}
trap cleanup EXIT

PASSES=0
FAILS=0
check() {
    local desc=$1
    shift
    if "$@"; then PASSES=$((PASSES + 1)); echo "  ok   $desc"
    else FAILS=$((FAILS + 1)); echo "  FAIL $desc"; fi
}
has() { grep -qF -- "$1" <<<"$OUT"; }
die() { echo "setup failed: $*" >&2; exit 1; }

# copy_script <folder> <old network>: the script with this run's network names
copy_script() {
    local line
    mkdir -p "$1/scripts" "$1/docker"
    cp -R "$REPO/scripts/lib" "$1/scripts/"
    sed -e "s/^TARGET=\"ai-workstation\"\$/TARGET=\"$DST\"/" -e "s/^SOURCE=\"docker_default\"\$/SOURCE=\"$2\"/" \
        "$REPO/scripts/migrate-network.sh" > "$1/scripts/migrate-network.sh"
    for line in "TARGET=\"$DST\"" "SOURCE=\"$2\""; do
        grep -qx "$line" "$1/scripts/migrate-network.sh" || die "the network names were not replaced"
    done
}
copy_script "$WORK" "$SRC"
echo "name: $P" > "$WORK/docker/compose.mntest.yml"

# ctr <run|create> <suffix> <network> <alias>...
ctr() {
    local how=$1 name="$P-$2" net=$3 a opts=()
    shift 3
    for a in "$@"; do opts+=(--network-alias "$a"); done
    [ "$name" = "$P-foreign" ] || opts+=(--label "com.docker.compose.project=$P"
        --label "com.docker.compose.service=${name##*-}"
        --label "com.docker.compose.project.working_dir=$WORK/docker"
        --label "com.docker.compose.project.config_files=$WORK/docker/compose.mntest.yml")
    [ "$how" = create ] || opts+=(-d)
    docker "$how" --name "$name" --network "$net" --stop-timeout 1 "${opts[@]}" "$IMAGE" sleep 600 >/dev/null \
        || die "cannot $how $name"
}
docker network create "$SRC" >/dev/null || die "network $SRC"
docker network create "$DST" >/dev/null || die "network $DST"
ctr run up "$SRC" "$P-svc-up" "$P-extra" "$P-dup"
ctr run down "$SRC" "$P-svc-down"
ctr create new "$SRC" "$P-svc-new"
ctr run foreign "$SRC" "$P-svc-foreign"
ctr run holder "$DST" "$P-dup"
docker stop "$P-down" >/dev/null || die "stop $P-down"

networks() { docker inspect --format '{{range $n, $_ := .NetworkSettings.Networks}}{{println $n}}{{end}}' "$1" | grep . ; }
aliases() { docker inspect --format "{{range (index .NetworkSettings.Networks \"$DST\").Aliases}}{{println .}}{{end}}" "$1"; }
has_alias() { grep -qx "$2" <<<"$(aliases "$1")"; }
resolves() { docker exec "$P-holder" getent hosts "$1" >/dev/null; }

echo "what Docker lists"
listed=$(docker ps -a --filter "network=$SRC" --format '{{.Names}}')
check "ps -a --filter network= lists the stopped and the never started container" \
    eval 'grep -qx "$P-down" <<<"$listed" && grep -qx "$P-new" <<<"$listed"'

echo "migrate-network.sh"
OUT=$(bash "$WORK/scripts/migrate-network.sh" --check 2>&1); RC=$?
echo "$OUT"
check "--check: exit 1" [ "$RC" -eq 1 ]
check "...reports the stopped ones" eval 'has "- $P-down (exited)" && has "- $P-new (created)"'
OUT=$(bash "$WORK/scripts/migrate-network.sh" 2>&1); RC=$?
echo "$OUT"
check "exit 0, three moved" eval '[ "$RC" -eq 0 ] && has "Done: 3 migrated, 0 failed"'
check "says that the old network has to stay" has "Keep the network $SRC"
for c in up down new; do
    check "$c is on the new network only" [ "$(networks "$P-$c")" = "$DST" ]
done
check "the container without compose labels stays" [ "$(networks "$P-foreign")" = "$SRC" ]
check "aliases of a running container are kept" eval 'has_alias "$P-up" "$P-svc-up" && has_alias "$P-up" "$P-extra"'
check "...and of stopped ones" eval 'has_alias "$P-down" "$P-svc-down" && has_alias "$P-new" "$P-svc-new"'
check "an alias another container has there is not given" eval '! has_alias "$P-up" "$P-dup"'
check "the alias resolves on the new network" resolves "$P-svc-up"

# only_new <suffix>: on the new network only, and its alias resolves there
only_new() {
    check "$1 is on the new network only" [ "$(networks "$P-$1")" = "$DST" ]
    check "...and its alias resolves" resolves "$P-svc-$1"
}
migrate() { OUT=$(bash "$WORK/scripts/migrate-network.sh" "$@" 2>&1); RC=$?; echo "$OUT"; }
remove_old() { check "the old network can be removed" docker network rm "$SRC"; }
create_old() { docker network create "$SRC" >/dev/null || die "network $SRC"; }

echo "start with the old network still there"
for c in down new; do
    check "$c starts" docker start "$P-$c"
    only_new "$c"
done
check "up restarts" docker restart "$P-up"
only_new up

echo "without the old network"
docker rm -f "$P-foreign" >/dev/null || die "rm $P-foreign"
docker stop "$P-up" "$P-down" "$P-new" >/dev/null || die "stop"
remove_old
migrate --check
check "--check: exit 1" [ "$RC" -eq 1 ]
check "...names all three" eval 'has ". $P-up (exited)" && has ". $P-down (exited)" && has ". $P-new (exited)"'
check "...and the way out" has "docker network create $SRC"
# Not asserted: a later Docker may start it without the network.
echo "  a start without the network says:"
docker start "$P-down" 2>&1 | sed 's/^/    /'
docker stop "$P-down" >/dev/null 2>&1

echo "the way out"
create_old
migrate
check "exit 0" [ "$RC" -eq 0 ]
for c in up down new; do
    check "$c starts" docker start "$P-$c"
    only_new "$c"
done

echo "a stopped container that was still attached when the network went"
ctr create left "$SRC" "$P-svc-left"
remove_old
migrate --check
check "--check names it" has ". $P-left (created)"
create_old
migrate
check "the run moves it" eval '[ "$RC" -eq 0 ] && has "Done: 1 migrated, 0 failed"'
check "left starts" docker start "$P-left"
only_new left

echo "a container connected to both networks by hand"
ctr run both "$SRC" "$P-svc-both" "$P-both-extra"
docker network connect --alias "$P-svc-both" "$DST" "$P-both" || die "connect $P-both"
migrate
check "exit 0" [ "$RC" -eq 0 ]
check "says which name it lacks" has "does not have the name '$P-both-extra' on $DST"
check "...not the one it has" eval '! has "name '"'"'$P-svc-both'"'"'"'
only_new both

migrate
check "again: nothing to migrate, exit 0" eval '[ "$RC" -eq 0 ] && has "nothing to migrate"'

echo "the runbook's recreate command, on containers made with compose"
HOST="$WORK/old-host"
FILE=compose.mnreal.yml
SVC="$P-csvc"     # container $P-cmp, running; needs the init service
IDLE="$P-cidle"   # stopped when it is moved
INIT="$P-cinit"   # one-shot that hands a file to $SVC's volume
copy_script "$HOST" "$OLD_NET"
echo "MN_MARK=$P" > "$HOST/docker/.env"
# compose_file [network]: without one, as on an old host (the project's default network)
compose_file() {
    printf '%s\n' "name: $P" "services:" \
        "  $INIT:" "    image: $IMAGE" "    container_name: $INIT" "    network_mode: none" \
        '    command: ["sh", "-c", "echo ok > /data/handed"]' "    volumes:" "      - data:/data" \
        "  $SVC:" "    image: $IMAGE" "    container_name: $P-cmp" \
        '    command: ["sleep", "600"]' "    stop_grace_period: 1s" "    volumes:" "      - data:/data" \
        "    depends_on:" "      $INIT:" "        condition: service_completed_successfully" \
        "  $IDLE:" "    image: $IMAGE" "    container_name: $IDLE" \
        '    command: ["sleep", "600"]' "    stop_grace_period: 1s" "    volumes:" "      - kept:/data" \
        "volumes:" "  data:" "  kept:"
    [ $# -eq 0 ] || printf '%s\n' "networks:" "  default:" "    name: $1" "    external: true"
}
compose_file > "$HOST/docker/$FILE"
(cd "$HOST" && docker compose -p "$OLD_PROJECT" --env-file docker/.env -f "docker/$FILE" up -d) || die "compose up"
compose_file "$DST" > "$HOST/docker/$FILE"   # the file as it is today
docker exec "$P-cmp" sh -c "echo $P > /data/marker" || die "marker"
docker exec "$IDLE" sh -c "echo $P > /data/marker" || die "marker"
docker stop "$IDLE" >/dev/null || die "stop $IDLE"
marker() { [ "$(docker exec "$1" cat /data/marker)" = "$P" ]; }
volumes() { docker volume ls -q --filter "name=$P" | sort | tr '\n' ' '; }
label() { docker inspect --format "{{index .Config.Labels \"com.docker.compose.$2\"}}" "$1"; }
running() { [ "$(docker inspect --format '{{.State.Running}}' "$1")" = "$2" ]; }
created_on_new() { [ "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$1")" = "$DST" ]; }
# works <container> <service>
works() {
    check "...$1 runs" running "$1" true
    check "...on the new network only" [ "$(networks "$1")" = "$DST" ]
    check "...its service name resolves" resolves "$2"
    check "...and the marker is in its volume" marker "$1"
}
check "one starts on the project's default network only" [ "$(networks "$P-cmp")" = "$OLD_NET" ]

OUT=$(bash "$HOST/scripts/migrate-network.sh" 2>&1); RC=$?
echo "$OUT"
check "both moved" eval '[ "$RC" -eq 0 ] && has "Done: 2 migrated, 0 failed"'
check "says that the old network has to stay" has "Keep the network $OLD_NET"

runbook=$(awk '/<!-- recreate-command/{f=1} f && /^ *docker compose /{sub(/^ +/, ""); print; exit}' \
    "$REPO/docs/troubleshooting-runbook.md")
check "the runbook has the command" [ -n "$runbook" ]
# command_for <container>: the runbook's line, filled in as the runbook says
command_for() {
    local cmd=$runbook
    cmd=${cmd//<project>/$(label "$1" project)}
    cmd=${cmd//<file>/$(basename "$(label "$1" project.config_files)")}
    echo "${cmd//<service>/$(label "$1" service)}"
}
run_in_host() { echo "  running: $1"; (cd "$HOST" && bash -c "$1"); }

# the init service: the same command ending in "up --no-deps <init service>"
init_cmd=$(command_for "$P-cmp")
init_cmd="${init_cmd%% up -d *} up --no-deps $INIT"
docker exec "$P-cmp" rm /data/handed || die "the init service left no file"
check "the init command works" run_in_host "$init_cmd"
check "...and hands the same volume its file again" docker exec "$P-cmp" test -f /data/handed

recreate=$(command_for "$P-cmp")
check "the command works" run_in_host "$recreate"
works "$P-cmp" "$SVC"
check "...it was created on the new network" created_on_new "$P-cmp"

idle_cmd=$(command_for "$IDLE")
idle_cmd=${idle_cmd/ up -d / up --no-start }
check "for the stopped one, with --no-start, it works" run_in_host "$idle_cmd"
check "...it is not running" running "$IDLE" false
check "...it is on the new network only" [ "$(networks "$IDLE")" = "$DST" ]
check "...and was created on it" created_on_new "$IDLE"
check "...with its volume" \
    [ "$(docker inspect --format '{{range .Mounts}}{{.Name}}{{end}}' "$IDLE")" = "${OLD_PROJECT}_kept" ]
check "no other volume was made" [ "$(volumes)" = "${OLD_PROJECT}_data ${OLD_PROJECT}_kept " ]

# Not asserted: what a given compose does without -p. It cannot reach the volumes above,
# which belong to the other project.
echo "  the same command without -p says:"
project=$(label "$P-cmp" project)
(cd "$HOST" && bash -c "${recreate//-p $project /}") 2>&1 | sed 's/^/    /'
echo "  volumes of this run afterwards: $(volumes)"
check "the container and its data are as before" marker "$P-cmp"

check "the old network can be removed" docker network rm "$OLD_NET"
check "one restarts" docker restart "$P-cmp"
works "$P-cmp" "$SVC"
check "the other starts" docker start "$IDLE"
works "$IDLE" "$IDLE"

echo
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
