#!/usr/bin/env bash
# migrate-network.sh on a real Docker: what `network connect --alias` and
# `disconnect` do with running and stopped containers. For CI only: it runs when
# MIGRATE_NETWORK_REAL_DOCKER=1, which the workflow sets.
#
# The script runs from a copy whose two network names are replaced by names of this
# run, so it sees only the containers made here. Creates and removes only its own
# mn-test-<random> networks and containers. Needs docker and alpine.

# shellcheck disable=SC2016  # the single-quoted words after `eval` are expanded by eval
set -uo pipefail

if [ "${MIGRATE_NETWORK_REAL_DOCKER:-}" != 1 ]; then
    echo "Not run: this test uses the real Docker and is for CI (see its header)." >&2
    exit 2
fi

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
P="mn-test-$$-$RANDOM$RANDOM"
SRC="$P-src"
DST="$P-dst"
IMAGE=alpine
CTRS=("$P-up" "$P-down" "$P-new" "$P-foreign" "$P-holder")
WORK="$(mktemp -d)" || exit 1
cleanup() {
    docker rm -f "${CTRS[@]}" >/dev/null 2>&1
    docker network rm "$SRC" "$DST" >/dev/null 2>&1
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

mkdir -p "$WORK/scripts" "$WORK/docker"
cp -R "$REPO/scripts/lib" "$WORK/scripts/"
sed -e "s/^TARGET=\"ai-workstation\"\$/TARGET=\"$DST\"/" -e "s/^SOURCE=\"docker_default\"\$/SOURCE=\"$SRC\"/" \
    "$REPO/scripts/migrate-network.sh" > "$WORK/scripts/migrate-network.sh"
for line in "TARGET=\"$DST\"" "SOURCE=\"$SRC\""; do
    grep -qx "$line" "$WORK/scripts/migrate-network.sh" || die "the network names were not replaced"
done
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
for c in up down new; do
    check "$c is on the new network only" [ "$(networks "$P-$c")" = "$DST" ]
done
check "the container without compose labels stays" [ "$(networks "$P-foreign")" = "$SRC" ]
check "aliases of a running container are kept" eval 'has_alias "$P-up" "$P-svc-up" && has_alias "$P-up" "$P-extra"'
check "...and of stopped ones" eval 'has_alias "$P-down" "$P-svc-down" && has_alias "$P-new" "$P-svc-new"'
check "an alias another container has there is not given" eval '! has_alias "$P-up" "$P-dup"'
check "the alias resolves on the new network" resolves "$P-svc-up"

echo "start without the old network"
docker rm -f "$P-foreign" >/dev/null || die "rm $P-foreign"
check "the old network can be removed" docker network rm "$SRC"
for c in down new; do
    check "$c starts" docker start "$P-$c"
    check "...and its alias resolves" resolves "$P-svc-$c"
done
OUT=$(bash "$WORK/scripts/migrate-network.sh" 2>&1); RC=$?
check "again: nothing to migrate, exit 0" eval '[ "$RC" -eq 0 ] && has "nothing to migrate"'

echo
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
