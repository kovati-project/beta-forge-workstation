#!/usr/bin/env bash
# Test harness for #384: update.sh --to <tag|commit>. Also, with the same real git: the
# Docker 28 check of mcp-fetch and mcp-browser (#68) stops before the checkout moves.
#
# Real git (an "origin" repository and a clone of it, both temporary) with stub
# `docker` and `curl`: the ref handling is what is under test, so git is not
# stubbed. Nothing touches Docker, the network, /data or this repository.
#
# Usage: bash scripts/tests/test-update-target.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}

# Keep the user's and the system's git config out (signing, hooks, pull.rebase).
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid
export GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid

# ── stubs ─────────────────────────────────────────────────────────────────────
STUB="$WORK/bin"
mkdir -p "$STUB"
# docker: one existing service (piper) in compose.voice.yml; STUB_UP_FAIL=1 makes `up` fail.
# STUB_MCP / STUB_MCP_RUNNING: MCP containers that exist / run; STUB_DOCKER_VERSION: the
# server's version (set but empty: it cannot be read).
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_DOCKER_LOG"
case "$*" in
  version*) echo "${STUB_DOCKER_VERSION-29.1.3}" ;;
  "inspect --type container "*) [[ " ${STUB_MCP:-} " == *" ${!#} "* ]] || exit 1 ;;
  "ps -a "*) echo piper ;;
  "ps "*) for c in ${STUB_MCP_RUNNING:-}; do echo "$c"; done ;;
  compose*" config --services") echo piper ;;
  compose*" up "*) [ -z "${STUB_UP_FAIL:-}" ] || exit 1 ;;
esac
exit 0
STUBEOF
printf '#!/usr/bin/env bash\nexit 7\n' > "$STUB/curl"
chmod +x "$STUB"/*

# ── origin with three commits, and a host clone at the first ──────────────────
ORIGIN="$WORK/origin"
HOST="$WORK/host"
git init -q -b main "$ORIGIN"
mkdir -p "$ORIGIN/scripts/lib" "$ORIGIN/docker"
cp "$REAL_ROOT"/scripts/update.sh "$REAL_ROOT"/scripts/init-secrets.sh "$ORIGIN/scripts/"
cp "$REAL_ROOT"/scripts/lib/*.sh "$ORIGIN/scripts/lib/"
printf 'docker/.env\nscripts/.last-applied-commit\n' > "$ORIGIN/.gitignore"
# commit_voice <n>: a change to compose.voice.yml, so each step has something to apply
commit_voice() {
    printf 'services:\n  piper:\n    image: piper:%s\n' "$1" > "$ORIGIN/docker/compose.voice.yml"
    git -C "$ORIGIN" add -A
    git -C "$ORIGIN" commit -qm "v$1"
}
commit_voice 1
git clone -q "$ORIGIN" "$HOST"
printf 'MCP_AUTH_TOKEN=tok-test\n' > "$HOST/docker/.env"
# committed after the clone: the host only gets these by fetching
commit_voice 2; C2=$(git -C "$ORIGIN" rev-parse HEAD); git -C "$ORIGIN" tag -a -m two v0.2
commit_voice 3; C3=$(git -C "$ORIGIN" rev-parse HEAD)
C1=$(git -C "$ORIGIN" rev-parse "$C2~1")
# a commit on another line, reachable only through a tag
git -C "$ORIGIN" checkout -q -b side "$C1"; commit_voice 9; git -C "$ORIGIN" tag other
git -C "$ORIGIN" checkout -q main

export STUB_DOCKER_LOG="$WORK/docker.log"
STATE="$HOST/scripts/.last-applied-commit"
RC=0
# run [VAR=value ...] [-- arg ...]: update.sh in the host clone.
run() {
    local -a envs=()
    while [ $# -gt 0 ] && [ "$1" != -- ]; do envs+=("$1"); shift; done
    [ $# -eq 0 ] || shift
    : > "$STUB_DOCKER_LOG"
    RC=0
    env PATH="$STUB:$PATH" UPDATE_STATE_FILE="$STATE" N8N_CONFIG_FILE="$WORK/n8n-config" \
        SYSTEMD_UNIT_FILE="$WORK/no-unit" LOADOUT_STATE_FILE="$WORK/no-state" ${envs[@]+"${envs[@]}"} \
        bash "$HOST/scripts/update.sh" "$@" > "$WORK/out" 2> "$WORK/err" < /dev/null || RC=$?
}
head_is()  { [ "$(git -C "$HOST" rev-parse HEAD)" = "$1" ]; }
state_is() { [ "$(cat "$STATE" 2>/dev/null)" = "$1" ]; }
out_has()  { grep -Eq -- "$1" "$WORK/out" "$WORK/err"; }
err_has()  { grep -Eq -- "$1" "$WORK/err"; }
applied()  { grep -q 'compose.voice.yml up -d' "$STUB_DOCKER_LOG"; }
refused()  { [ "$RC" != 0 ] && head_is "$1" && ! [ -s "$STUB_DOCKER_LOG" ] && [ ! -e "$STATE" ]; }

echo "update.sh --to: refusals change nothing"
run -- --to v9.9
check "unknown ref: refused"                     refused "$C1"
check "unknown ref: says so"                     err_has "Unknown ref 'v9.9'"
git -C "$HOST" fetch -q; git -C "$HOST" reset -q --hard "$C2"
run -- --to other
check "diverged target: refused"                 refused "$C2"
check "diverged target: says why"                err_has 'not a descendant of HEAD'
run -- --to "$C1"
check "older target: refused (no downgrade)"     refused "$C2"
git -C "$HOST" checkout -q --detach "$C1"
run -- --to "$C3"
check "detached HEAD: refused"                   refused "$C1"
check "detached HEAD: says how to fix it"        err_has 'HEAD is detached.*git checkout main'
git -C "$HOST" checkout -q main; git -C "$HOST" reset -q --hard "$C1"
for bad in "--to" "--to=" "--too v0.2" "v0.2"; do
    # shellcheck disable=SC2086
    run -- $bad
    check "bad arguments '$bad': refused, nothing pulled" refused "$C1"
done
run -- --to -x
check "a ref starting with '-' is refused"       refused "$C1"
run -- --help
check "--help: prints usage, changes nothing"    bash -c '[ "$0" = 0 ] && grep -q "^Usage:" "$1"' "$RC" "$WORK/out"
check "--help: nothing ran"                      head_is "$C1"

echo "update.sh --to: fast-forward"
run -- --to v0.2
check "tag not fetched yet: exits 0"             test "$RC" = 0
check "tag: HEAD is the tagged commit, not the newest" head_is "$C2"
check "tag: still on the branch"                 test "$(git -C "$HOST" symbolic-ref --short HEAD)" = main
check "tag: the change is applied"               applied
check "tag: recorded as applied"                 state_is "$C2"
run -- --to v0.2
check "same target again: already up to date"    out_has 'Already up to date'
run -- --to="$C3"
check "--to=<commit>: HEAD moves there"          head_is "$C3"
check "--to=<commit>: recorded"                  state_is "$C3"

echo "update.sh --to: the retry record (#188)"
git -C "$HOST" reset -q --hard "$C1"; rm -f "$STATE"
run STUB_UP_FAIL=1 -- --to v0.2
check "failed run: exits non-zero"               test "$RC" != 0
check "failed run: not recorded as applied"      state_is "$C1"
check "failed run: the retry advice keeps the pin" out_has "scripts/update.sh --to ${C2:0:7} again"
run -- --to v0.2
check "retry: applies the failed change again"   applied
check "retry: says so"                           out_has 'did not finish cleanly|retrying everything since'
check "retry: now recorded"                      state_is "$C2"

echo "update.sh without --to is unchanged"
run
check "plain run: pulls the newest"              head_is "$C3"
check "plain run: recorded"                      state_is "$C3"
git -C "$HOST" reset -q --hard "$C1"; rm -f "$STATE"
run STUB_UP_FAIL=1
check "plain failed run: advice names no target" out_has 'run scripts/update.sh again'

echo "update.sh and a Docker older than 28 (#68)"
reset_host() { git -C "$HOST" reset -q --hard "$C1"; rm -f "$STATE" "$STATE.running"; }
# nothing pulled, applied or recorded
stopped() { [ "$RC" != 0 ] && head_is "$C1" && ! grep -q '^docker compose' "$STUB_DOCKER_LOG" && [ ! -e "$STATE" ]; }
went_on() { [ "$RC" = 0 ] && head_is "$C3" && applied; }
reset_host
run STUB_DOCKER_VERSION=27.5.1 STUB_MCP=mcp-fetch
check "Docker 27, a container: stops before the pull"       stopped
check "...says which services need 28, and why"             err_has 'mcp-fetch and mcp-browser: Docker 28 or newer is needed, as older ones cannot isolate'
check "...says what to do"                                  err_has 'DISABLED_SERVICES \(docker/.env\) and stop them'
check "...says nothing changed"                             err_has 'Update stopped: nothing was pulled or changed'
reset_host
run STUB_DOCKER_VERSION=26.1.4 STUB_MCP=mcp-browser -- --to v0.2
check "Docker 26, --to: stops, HEAD not moved"              stopped
check "...the advice keeps the pin"                         err_has "scripts/update.sh --to ${C2:0:7} again"
reset_host
run STUB_DOCKER_VERSION= STUB_MCP=mcp-fetch
check "version unreadable, a container: stops"              stopped
check "...says it could not be read"                        err_has 'could not be read'
# pulled by hand earlier: the stacks are not recreated either
git -C "$HOST" reset -q --hard "$C3"; echo "$C1" > "$STATE"
run STUB_DOCKER_VERSION=27.5.1 STUB_MCP=mcp-fetch
check "already pulled: applies nothing"                     bash -c '[ "$0" != 0 ] && ! grep -q "^docker compose" "$1"' "$RC" "$STUB_DOCKER_LOG"
check "already pulled: the record is kept as it was"        state_is "$C1"
reset_host
run STUB_DOCKER_VERSION=27.5.1
check "Docker 27, no container: the update goes on"         went_on
check "...and says so"                                      out_has 'Docker 28 or newer is needed'
reset_host
run STUB_DOCKER_VERSION=27.5.1 STUB_MCP="mcp-fetch mcp-browser" DISABLED_SERVICES=mcp-fetch,mcp-browser
check "Docker 27, both off and stopped: the update goes on" went_on
check "...without a word about Docker"                      bash -c '! grep -q "Docker 28" "$0" "$1"' "$WORK/out" "$WORK/err"
reset_host
run STUB_DOCKER_VERSION=27.5.1 STUB_MCP=mcp-browser STUB_MCP_RUNNING=mcp-browser DISABLED_SERVICES=mcp-fetch,mcp-browser
check "Docker 27, one off but running: stops"               stopped
check "...and names that one only"                          bash -c 'grep -q "mcp-browser: Docker 28" "$0" && ! grep -q mcp-fetch "$0"' "$WORK/err"
reset_host
run STUB_DOCKER_VERSION=28.0.0 STUB_MCP="mcp-fetch mcp-browser"
check "Docker 28: the update goes on"                       went_on
check "...without a word about Docker"                      bash -c '! grep -q "Docker 28" "$0" "$1"' "$WORK/out" "$WORK/err"

# The command healthcheck.sh gives for a checkout that is not all applied, run with the
# real update.sh and git. It must apply what is checked out and pull nothing newer.
echo "healthcheck.sh: its advice, run"
HC_STUB="$WORK/hc-bin"
mkdir -p "$HC_STUB"
for c in nvidia-smi systemctl; do printf '#!/usr/bin/env bash\nexit 1\n' > "$HC_STUB/$c"; done
chmod +x "$HC_STUB"/*
cp "$REAL_ROOT/scripts/healthcheck.sh" "$HOST/scripts/"
health() {
    env PATH="$HC_STUB:$STUB:$PATH" UPDATE_STATE_FILE="$STATE" CADDYFILE="$WORK/no-Caddyfile" \
        DISABLED_SERVICES= bash "$HOST/scripts/healthcheck.sh" > "$WORK/hc" 2>&1
}
# advice: the --to argument of the fix line, empty when there is none
advice() { sed -n 's/^    fix: .*bash scripts\/update\.sh --to \([0-9a-f]*\).*/\1/p' "$WORK/hc"; }
no_warning() { ! grep -qi "did not finish\|not all applied\|older than\|could not compare" "$WORK/hc"; }
# follow WHAT: run the advised command; the checkout stays, and is then all applied
follow() {
    local head to
    head=$(git -C "$HOST" rev-parse HEAD)
    health
    to=$(advice)
    check "$1: advises the checked out commit"  test -n "$to" -a "$to" = "$(git -C "$HOST" rev-parse --short HEAD)"
    run -- --to "$to"
    check "$1: the command exits 0"             test "$RC" = 0
    check "$1: HEAD is where it was, not the newest" head_is "$head"
    check "$1: it is recorded, nothing left"    bash -c '[ "$(cat "$0")" = "$1" ] && [ ! -s "$0.running" ]' "$STATE" "$head"
    check "$1: the stack was applied"           applied
    health
    check "$1: the health check is quiet then"  no_warning
}
# host RECORD HEAD: the clone there, with that record
host() { git -C "$HOST" reset -q --hard "$2"; rm -f "$STATE" "$STATE.running"; echo "$1" > "$STATE"; }
check "origin is ahead of what the cases check out" test "$(git -C "$ORIGIN" rev-parse main)" != "$C2"
host "$C1" "$C1"
run STUB_UP_FAIL=1 STUB_MCP_RUNNING=piper -- --to "$C2"
check "a failed pinned update: exit non-zero, piper still to start" \
    bash -c '[ "$1" != 0 ] && grep -q piper "$2"' _ "$RC" "$STATE.running"
follow "after a failed pinned update"
host "$C1" "$C2"
follow "HEAD moved by hand"
host "$C2" "$C2"
echo "compose.voice.yml piper" > "$STATE.running"
follow "only .running left, HEAD at the record"
host "$C1" "$C2"
git -C "$HOST" checkout -q --detach
health
check "detached HEAD: says to make a branch first"  grep -q "git switch -c <new-branch>, then bash scripts/update.sh --to" "$WORK/hc"
run -- --to "$(advice)"
check "detached HEAD: update.sh does refuse it"     bash -c '[ "$0" != 0 ] && grep -q "HEAD is detached" "$1"' "$RC" "$WORK/err"
git -C "$HOST" switch -q -c from-detached
follow "detached HEAD, after git switch -c"
git -C "$HOST" switch -q main
host "$C2" "$C1"
health
check "rolled back: says the checkout is older"     grep -qi "older than what update.sh last applied" "$WORK/hc"
check "rolled back: no command to run"              bash -c '! grep -q "scripts/update.sh" "$0"' "$WORK/hc"

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
