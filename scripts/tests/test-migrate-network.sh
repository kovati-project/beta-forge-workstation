#!/usr/bin/env bash
# Stub tests for migrate-network.sh. docker is a stand-in that keeps networks and
# containers as files; the script runs from a copy with this repository's compose
# files. No daemon, network or root needed. PyYAML reads the compose files
# ($PYTHON, default python3).
#
# What Docker really does with stopped containers and aliases is checked by
# test-migrate-network-docker.sh, in CI only.
#
# Usage: bash scripts/tests/test-migrate-network.sh   (exit 0 = all passed)

# shellcheck disable=SC2016  # the single-quoted words after `eval` are expanded by eval
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
check() {
    local desc=$1
    shift
    if "$@"; then PASSES=$((PASSES + 1)); echo "  ok   $desc"
    else FAILS=$((FAILS + 1)); echo "  FAIL $desc"; fi
}
has()  { grep -qF -- "$1" <<<"$OUT"; }
hasnt() { ! has "$1"; }
rc_is() { [[ "$RC" -eq "$1" ]]; }
logged() { grep -qxF -- "$1" "$WORK/log"; }
unchanged() { ! grep -qE '^docker network (create|connect|disconnect)' "$WORK/log"; }

STUB="$WORK/bin"
COPY="$WORK/repo"
D="$WORK/docker-state"
mkdir -p "$STUB" "$COPY/scripts" "$COPY/docker"
cp -R "$REPO/scripts/lib" "$COPY/scripts/"
cp "$REPO/scripts/migrate-network.sh" "$COPY/scripts/"
cp "$REPO"/docker/compose.*.yml "$COPY/docker/"

# $STUB_STATE/net/<network>: the network exists. $STUB_STATE/c/<name>/: id, state,
# labels (project, service, working dir, config files) and on/<network> with the
# aliases there. As Docker does: `network inspect` lists running containers only,
# `ps -a` lists all, connect refuses a container that is on the network already.
cat > "$STUB/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
d=$STUB_STATE
die() { echo "$*" >&2; exit 1; }
[ -z "${STUB_DOWN:-}" ] || die "Cannot connect to the Docker daemon"
find_c() { # <id or name>
    local c
    for c in "$d"/c/*; do
        if [ "${c##*/}" = "$1" ] || [ "$(cat "$c/id")" = "$1" ]; then echo "$c"; return; fi
    done
    die "Error: No such container: $1"
}
case "$1" in
network)
    case "$2" in
    ls) ls "$d/net" ;;
    create) : > "$d/net/$3" ;;
    inspect)
        [ -e "$d/net/$3" ] || die "Error: No such network: $3"
        if [ "${4:-}" = --format ]; then
            for c in "$d"/c/*; do
                [ -e "$c/on/$3" ] && [ "$(cat "$c/state")" = running ] && printf '%s ' "${c##*/}"
            done
            echo
        fi ;;
    connect)
        shift 2
        aliases=()
        while [ "$1" = --alias ]; do aliases+=("$2"); shift 2; done
        c=$(find_c "$2") || exit 1
        [ "${c##*/}" != "${STUB_NO_CONNECT:-}" ] || die "Error: cannot connect"
        [ -e "$d/net/$1" ] || die "Error: No such network: $1"
        [ ! -e "$c/on/$1" ] || die "Error: endpoint already exists in network $1"
        printf '%s\n' ${aliases[@]+"${aliases[@]}"} > "$c/on/$1" ;;
    disconnect)
        c=$(find_c "$4") || exit 1
        [ "${c##*/}" != "${STUB_NO_DISCONNECT:-}" ] || die "Error: cannot disconnect"
        rm "$c/on/$3" || exit 1 ;;
    *) die "stub: network $2" ;;
    esac ;;
ps)
    net="" all=""
    for a in "$@"; do case "$a" in network=*) net=${a#network=} ;; -a*) all=1 ;; esac; done
    [ "${net:-every}" != "${STUB_NO_PS:-}" ] || die "Error: cannot list"
    for c in "$d"/c/*; do
        [ -d "$c" ] && { [ -z "$net" ] || [ -e "$c/on/$net" ]; } \
            && { [ -n "$all" ] || [ "$(cat "$c/state")" = running ]; } && cat "$c/id"
    done
    exit 0 ;;
start) # as Docker does: the network a container was created on has to exist
    c=$(find_c "$2") || exit 1
    mode=$(cat "$c/mode")
    [ -z "$mode" ] || [ -e "$d/net/$mode" ] || die "Error: network $mode not found"
    echo running > "$c/state" ;;
inspect)
    shift
    format="" refs=()
    while [ $# -gt 0 ]; do
        case "$1" in --type) shift 2 ;; --format) format=$2; shift 2 ;; *) refs+=("$1"); shift ;; esac
    done
    if [[ "$format" == *"NetworkMode}}|"* ]]; then
        [ -z "${STUB_NO_SCAN:-}" ] || die "Error: cannot inspect"
        for ref in "${refs[@]}"; do
            c=$(find_c "$ref") || exit 1
            { read -r project; read -r _; read -r wd; read -r files; } < "$c/labels"
            echo "/${c##*/}|$(cat "$c/mode")|$(cat "$c/state")|$project|$wd|$files"
        done
        exit 0
    fi
    c=$(find_c "${refs[0]}") || exit 1
    [ "${c##*/}" != "${STUB_NO_INSPECT:-}" ] || die "Error: cannot inspect"
    case "$format" in
    *State.Status*) echo "/${c##*/}"; cat "$c/state" "$c/labels" "$c/mode" ;;
    *.Aliases*) net=${format#*Networks \"}; cat "$c/on/${net%%\"*}" 2>/dev/null; exit 0 ;;
    *println\ \$n*) ls "$c/on" ;;
    "{{.Name}}") echo "/${c##*/}" ;;
    *) die "stub: unknown format $format" ;;
    esac ;;
*) die "stub: $1" ;;
esac
EOF
chmod +x "$STUB/docker"

reset() { # reset <network>...
    rm -rf "${D:?}"; mkdir -p "$D/net" "$D/c"
    local n
    for n in "$@"; do : > "$D/net/$n"; done
}
# ctr <name> <state> <project> <service> <working dir> <config files>
ctr() {
    mkdir -p "$D/c/$1/on"
    printf '%s' "$1" | sha256sum | cut -c1-64 > "$D/c/$1/id"
    echo "$2" > "$D/c/$1/state"
    printf '%s\n' "$3" "$4" "$5" "$6" > "$D/c/$1/labels"
    : > "$D/c/$1/mode"
}
# join <name> <network> [alias...]; as older Docker, the short id is an alias too.
# The first network is the one the container was created on (NetworkMode).
join() {
    local c=$1 n=$2
    shift 2
    [ -s "$D/c/$c/mode" ] || echo "$n" > "$D/c/$c/mode"
    printf '%s\n' "$@" "$(cut -c1-12 "$D/c/$c/id")" > "$D/c/$c/on/$n"
}
# ours <name> <state> <compose file> <service>: made from this checkout, on docker_default
ours() {
    ctr "$1" "$2" docker "$4" "$COPY/docker" "$COPY/docker/$3"
    join "$1" docker_default "$1" "$4"
}
on() { [ -e "$D/c/$1/on/$2" ]; }
moved() { on "$1" ai-workstation && ! on "$1" docker_default; }
stayed() { on "$1" docker_default && ! on "$1" ai-workstation; }
aliases() { grep . "$D/c/$1/on/ai-workstation" | sort | tr '\n' ' ' | sed 's/ $//'; }

run() { # run [VAR=value...] [-- ARGS...]
    local vars=()
    while [ $# -gt 0 ] && [ "$1" != -- ]; do vars+=("$1"); shift; done
    [ $# -eq 0 ] || shift
    : > "$WORK/log"
    OUT=$(env PATH="$STUB:$PATH" STUB_LOG="$WORK/log" STUB_STATE="$D" ${vars[@]+"${vars[@]}"} \
        bash "$COPY/scripts/migrate-network.sh" "$@" 2>&1)
    RC=$?
}

two() { # [network...]: a and b of this project on docker_default
    reset docker_default "$@"
    ours a running compose.storage.yml a
    ours b running compose.storage.yml b
}

echo "--check and arguments"
two
run -- --check
check "no target network: exit 1" rc_is 1
check "...and says so" has "MISSING"
check "...also names what is to move" has "- a"
check "...and changes nothing" unchanged
two ai-workstation
run -- --check
check "containers to migrate: exit 1" rc_is 1
check "...and lists them" eval 'has "- a" && has "- b"'
check "...and changes nothing" unchanged
reset ai-workstation
run -- --check
check "no old network: exit 0" rc_is 0
check "...nothing to migrate" has "nothing to migrate"
two ai-workstation
run -- --chekc
check "a mistyped option is refused" rc_is 2
check "...and nothing is migrated" stayed a

echo "moving"
two
run
check "exit 0" rc_is 0
check "creates the network" logged "docker network create ai-workstation"
check "both containers are moved" eval 'moved a && moved b'
check "connects before it disconnects" eval \
    '[ "$(grep -E "^docker network (dis)?connect" "$WORK/log" | head -2 | awk "{print \$3}" | tr "\n" " ")" = "connect disconnect " ]'
check "counts them" has "Done: 2 migrated, 0 failed"
run
check "again: nothing to do, exit 0" rc_is 0
check "...and says so" has "nothing to migrate"

two ai-workstation
join a ai-workstation a
run
check "a container on both networks (an interrupted run): exit 0" rc_is 0
check "...leaves the old network" moved a
run -- --check
check "...so --check is satisfied afterwards" rc_is 0

# a was connected without two of its names; b, moved after it, has one of them too
reset docker_default ai-workstation
ours a running compose.storage.yml a
join a docker_default a db extra web
echo web > "$D/c/a/on/ai-workstation"   # connected by hand, one name only
ours b running compose.storage.yml b
join b docker_default b db
run
check "on both networks without a name: exit 0" rc_is 0
check "...what it has there stays as it is" eval '[ "$(aliases a)" = web ]'
check "...it is not connected again" eval '! grep -E "^docker network connect .* $(cat "$D/c/a/id")$" "$WORK/log"'
check "...each missing name is said" eval \
    'has "does not have the name '\''db'\'' on ai-workstation: it was connected there without it" && has "not have the name '\''extra'\''"'
check "...not the one it has" hasnt "name 'web'"
check "...and a later container can still get such a name" eval '[ "$(aliases b)" = db ] && hasnt "not given the name"'

reset docker_default
run -- --check
check "no target network and nothing to move: --check exit 1" rc_is 1
check "...and says both" eval 'has "MISSING" && has "nothing to migrate"'

two ai-workstation
run STUB_NO_CONNECT=a
check "a container that cannot be connected: exit 1" rc_is 1
check "...keeps its old network" stayed a
check "...shows Docker's reason" has "cannot connect"
check "...and the others are migrated" moved b
reset docker_default ai-workstation
ours a running compose.storage.yml a
run STUB_NO_DISCONNECT=a
check "a container that cannot leave the old network: exit 1" rc_is 1
check "...is not reported as migrated" has "0 migrated, 1 failed"

echo "stopped containers"
reset docker_default ai-workstation
ours up running compose.storage.yml up
ours down exited compose.storage.yml down
ours new created compose.storage.yml new
run -- --check
check "--check: exit 1" rc_is 1
check "...lists them with their state" eval 'has "- down (exited)" && has "- new (created)"'
run
check "they are moved" eval 'moved down && moved new'
check "...and counted" has "Done: 3 migrated, 0 failed"
reset docker_default ai-workstation
ours down exited compose.storage.yml down
run -- --check
check "only a stopped one left: --check exit 1" rc_is 1

echo "only this project's containers"
OLD="$WORK/old-checkout"
mkdir -p "$OLD/docker" "$OLD/scripts" "$WORK/other/docker"
cp "$COPY/docker/compose.storage.yml" "$OLD/docker/"
cp "$COPY/docker/compose.storage.yml" "$WORK/other/docker/"
: > "$OLD/scripts/migrate-network.sh"
others() {
    reset docker_default ai-workstation
    ctr plain running "" "" "" ""
    join plain docker_default
    ctr foreign running docker web "$WORK/other/docker" "$WORK/other/docker/docker-compose.yml"
    join foreign docker_default web
    # the same file name, project and service names as ours, somewhere else
    ctr postgres exited docker postgres "$WORK/other/docker" "$WORK/other/docker/compose.storage.yml"
    join postgres docker_default postgres
    # our folder, with a file we do not have
    ctr extra running docker extra "$COPY/docker" "$COPY/docker/mine.yml"
    join extra docker_default extra
}
others
run
check "containers of others only: exit 0" rc_is 0
check "...they stay" eval 'stayed plain && stayed foreign && stayed postgres && stayed extra'
check "...are named" eval \
    'has ". plain — not made by compose" && has ". foreign — compose project docker" && has ". postgres (exited)" && has ". extra"'
check "...and nothing is changed" unchanged
run -- --check
check "...--check: exit 0, nothing of ours is left" rc_is 0
# a file that is there, but is not one of our compose files: in this checkout, in another copy
: > "$COPY/docker/mine.yml"
: > "$OLD/docker/compose.mine.yml"
others
ctr added running docker added "$OLD/docker" "$OLD/docker/compose.mine.yml"
join added docker_default added
run
check "a file that is there but not one of ours: they stay" eval 'stayed extra && stayed added && unchanged'
rm "$COPY/docker/mine.yml"
others
ctr old exited docker minio "$OLD/docker" "$OLD/docker/compose.storage.yml"
join old docker_default minio
ctr named running ai-storage qdrant "$WORK/gone/docker" "$WORK/gone/docker/compose.storage.yml"
join named docker_default qdrant
ctr over running docker grafana "$COPY/docker" "$COPY/docker/compose.monitoring.yml,$WORK/other/o.yml"
join over docker_default grafana
ln -s "$COPY" "$WORK/link"
ctr linked running myname piper "$WORK/link/docker" "$WORK/link/docker/compose.voice.yml"
join linked docker_default piper
run
check "from another copy of the repository: moved" moved old
check "under our project name, the folder gone: moved" moved named
check "with an override file: moved" moved over
check "through a link to this checkout: moved" moved linked
check "...next to them the others stay" eval 'stayed plain && stayed foreign && stayed postgres && stayed extra'
check "...exit 0" rc_is 0

echo "services kept off ai-workstation"
reset docker_default ai-workstation
ours dify-db exited compose.agentic.yml dify-db
ours authentik-postgres running compose.auth.yml postgres
ours postgres running compose.storage.yml postgres
run
check "exit 0" rc_is 0
check "their databases are not moved onto it" eval 'stayed dify-db && stayed authentik-postgres'
check "...and are named" eval \
    'has ". dify-db (exited) — dify-db in docker/compose.agentic.yml" && has ". authentik-postgres"'
check "...and what that means meanwhile is said" has "containers that were moved cannot reach them"
check "the shared postgres, same service name, is moved" moved postgres
run -- --check
check "--check: exit 0" rc_is 0

# The list in the script against the compose files.
listed=$(sed -n '/^KEPT_OFF="/,/"$/p' "$REPO/scripts/migrate-network.sh" \
    | grep -o 'compose\.[a-z]*\.yml:[a-z0-9-]*' | sort)
composed=$("${PYTHON:-python3}" - "$REPO"/docker/compose.*.yml <<'EOF'
import os, sys, yaml
for path in sys.argv[1:]:
    conf = yaml.safe_load(open(path))
    names = {k: (v or {}).get("name", k) for k, v in (conf.get("networks") or {}).items()}
    for service, spec in conf["services"].items():
        if "network_mode" in spec:  # none or host: no network of ours to begin with
            continue
        if "ai-workstation" not in [names.get(k, k) for k in spec.get("networks") or ["default"]]:
            print(f"{os.path.basename(path)}:{service}")
EOF
)
composed=$(sort <<<"$composed")
check "the list of them matches the compose files" eval '[ -n "$composed" ] && [ "$listed" = "$composed" ]'

echo "aliases"
reset docker_default ai-workstation
ours ctr-web running compose.webui.yml web
join ctr-web docker_default ctr-web web www
ours ctr-off exited compose.webui.yml off
run
check "the service name and other aliases are kept" eval '[ "$(aliases ctr-web)" = "web www" ]'
check "...of a stopped one too" eval '[ "$(aliases ctr-off)" = "off" ]'
check "...not the short id or the container's name" eval \
    '! grep -E "network connect" "$WORK/log" | grep -qE -- "--alias ([0-9a-f]{12}|ctr-web|ctr-off) "'

reset docker_default ai-workstation
ctr holder exited ai-storage postgres "$COPY/docker" "$COPY/docker/compose.storage.yml"
join holder ai-workstation postgres
ctr cache running "" "" "" ""
join cache ai-workstation
ours old-pg running compose.storage.yml postgres
join old-pg docker_default old-pg postgres db cache
ours one running compose.webui.yml twin
ours two running compose.studio.yml twin
run
check "an alias that another container has there is not given" eval '[ "$(aliases old-pg)" = "db" ]'
check "...and that is said" eval "has \"not given the name 'postgres'\" && has \"not given the name 'cache'\""
check "two that shared one: the first gets it" eval '[ "$(aliases one)" = twin ] && [ -z "$(aliases two)" ]'
check "...and all are moved" eval 'moved old-pg && moved one && moved two'
check "...exit 0" rc_is 0

reset docker_default ai-workstation
ours alpha running compose.webui.yml web
join alpha docker_default alpha web zeta
ours zeta running compose.studio.yml zeta
run
check "the name of a container that is moved later is not given either" eval '[ "$(aliases alpha)" = web ]'
check "...and that is said" has "not given the name 'zeta'"

echo "what was created on the old network"
two ai-workstation
run
check "after a move: says the old network has to stay" has "Keep the network docker_default"
check "...and where to read how to recreate" \
    has "How to recreate one depends on the service: docs/troubleshooting-runbook.md, \"Services Can't Communicate\"."
check "...no command to copy" hasnt "docker compose"
check "...once, not per container" eval '[ "$(grep -c "How to recreate" <<<"$OUT")" -eq 1 ]'
run
check "...not again when nothing is moved" hasnt "Keep the network"
reset docker_default ai-workstation
ours a running compose.storage.yml a
echo other_net > "$D/c/a/mode"   # connected to docker_default later, not created on it
run
check "a moved container created elsewhere: no such note" eval 'moved a && hasnt "Keep the network"'
two ai-workstation
run -- --check
check "...and none from --check" hasnt "Keep the network"

gone() { # moved earlier, one still attached, kept off, of others; then the network goes
    reset docker_default ai-workstation
    ours a running compose.storage.yml a
    ours b exited compose.storage.yml b
    ctr foreign exited docker web "$WORK/other/docker" "$WORK/other/docker/docker-compose.yml"
    join foreign docker_default web
    run
    ours left exited compose.storage.yml left
    ours dify-db exited compose.agentic.yml dify-db
    ctr new exited ai-webui new "$COPY/docker" "$COPY/docker/compose.webui.yml"
    join new ai-workstation new
    rm "$D/net/docker_default"
}
for args in --check ""; do
    gone
    run -- $args
    check "the network gone $args: exit 1" rc_is 1
    check "...names those of this project that need it" eval \
        'has ". a (running)" && has ". b (exited)" && has ". left (exited)" && has ". dify-db (exited)"'
    check "...not others, nor one created elsewhere" eval 'hasnt ". foreign" && hasnt ". new"'
    check "...says the way out" eval 'has "run this script again, then start those you need:  docker network create docker_default"'
    check "...and no recreate command" hasnt "docker compose"
    check "...says they cannot be started again" has "cannot be started again without it"
    check "...and changes nothing" unchanged
    check "...with one listing and one inspect of them all" eval \
        '[ "$(grep -c "^docker ps " "$WORK/log")" -eq 1 ] && [ "$(grep -c "^docker inspect " "$WORK/log")" -eq 1 ]'
done
start() { PATH="$STUB:$PATH" STUB_LOG="$WORK/log" STUB_STATE="$D" docker start "$1" >/dev/null 2>&1; }
check "(the stand-in refuses the start, as Docker does)" eval '! start b'
: > "$D/net/docker_default"
run
check "the network created again: the run moves what is still on it" eval 'rc_is 0 && moved left'
check "...and they start" eval 'start a && start b && start left'

reset ai-workstation
ctr new running ai-webui new "$COPY/docker" "$COPY/docker/compose.webui.yml"
join new ai-workstation new
run -- --check
check "a host that never had the old network: exit 0" rc_is 0
check "...and nothing but that there is nothing to do" eval '[ "$OUT" = "  ✓ No containers on docker_default — nothing to migrate" ]'
run STUB_NO_PS=every -- --check
check "the containers cannot all be listed: exit 1, said" eval 'rc_is 1 && has "cannot list the containers"'
run STUB_NO_SCAN=1 -- --check
check "...nor inspected: exit 1, said" eval 'rc_is 1 && has "cannot inspect the containers"'

echo "the runbook section the script points to"
RB="$REPO/docs/troubleshooting-runbook.md"
check "it is there" grep -qx "### Services Can't Communicate" "$RB"
check "...with the command that the real-Docker test runs" eval \
    '[ "$(awk "/<!-- recreate-command/{f=1} f && /^ *docker compose /{sub(/^ +/, \"\"); print; exit}" "$RB")" = "docker compose -p <project> --env-file docker/.env -f docker/<file> up -d --force-recreate --no-deps <service>" ]'
documented=$(sed -n 's/^ *- `\([a-z-]*\)`: `\([a-z-]*-init-permissions\)`$/\1 \2/p' "$RB" | sort)
needed=$("${PYTHON:-python3}" - "$REPO"/docker/compose.*.yml <<'EOF'
import sys, yaml
for path in sys.argv[1:]:
    for service, spec in yaml.safe_load(open(path))["services"].items():
        for other in spec.get("depends_on") or []:
            if other.endswith("-init-permissions"):
                print(service, other)
EOF
)
needed=$(sort <<<"$needed")
check "...and the init services the compose files have" eval '[ -n "$needed" ] && [ "$documented" = "$needed" ]'

echo "docker does not answer"
for args in "" --check; do
    two ai-workstation
    run STUB_DOWN=1 -- $args
    check "daemon down $args: exit 1" rc_is 1
    check "...says that, not that a network is missing" eval \
        'has "daemon not reachable" && hasnt "MISSING" && hasnt "nothing to migrate"'
    run STUB_NO_PS=docker_default -- $args
    check "the containers cannot be listed $args: exit 1" rc_is 1
    check "...its own message" eval \
        'has "cannot list the containers on docker_default" && hasnt "nothing to migrate"'
    run STUB_NO_INSPECT=b -- $args
    check "a container cannot be inspected $args: exit 1" rc_is 1
    check "...its own message" has "cannot inspect container"
    check "...and nothing is changed" unchanged
done
two ai-workstation
run STUB_NO_PS=ai-workstation
check "the target's containers cannot be listed: exit 1" rc_is 1
check "...before anything is moved" unchanged

echo "the test on a real Docker"
: > "$WORK/log"
OUT=$(env -u MIGRATE_NETWORK_REAL_DOCKER PATH="$STUB:$PATH" STUB_LOG="$WORK/log" STUB_STATE="$D" \
    bash "$REPO/scripts/tests/test-migrate-network-docker.sh" 2>&1)
RC=$?
check "refuses to run without the workflow's variable" rc_is 2
check "...before any docker call" eval '[ ! -s "$WORK/log" ]'

echo
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
