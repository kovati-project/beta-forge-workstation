#!/usr/bin/env bash
# Test harness for the Langfuse and Qdrant verdicts of scripts/validate-phase09.sh.
# The rest of that script: test-validate-phases.sh.
#
# The script runs as a copy in a throwaway repo with /data/ rewritten to a
# scratch directory, against stub `docker`, `curl` and `sleep` first on PATH.
# Nothing touches Docker or the network, and no wait takes real time.
#
# Usage: bash scripts/tests/test-validate-phase09.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
[[ -n "$WORK" && -d "$WORK" ]] || { echo "mktemp -d gave no directory" >&2; exit 1; }
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; grep -E '[✓✗⊘]|-  |Langfuse|Phase 09 ' <<<"${OUT:-}" | sed 's/^/       /'; fi
}
says()    { grep -qF -- "$1" <<<"$OUT"; }
lacks()   { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()   { [[ "$RC" -eq "$1" ]]; }
crosses() { [[ "$(grep -c '✗' <<<"$OUT")" -eq "$1" ]]; }
asked()   { grep -qF -- "$1" "$LOG"; }
never_asked() { ! asked "$1"; }
ready()     { rc_is 0 && says 'Phase 09 READY'; }
not_ready() { rc_is 1 && lacks 'Phase 09 READY' && crosses 1; }

# ── throwaway repo ────────────────────────────────────────────────────────────
REPO="$WORK/repo"
DATA="$WORK/data"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/configs/postgres" \
    "$DATA/minio" "$DATA/documents/research" "$DATA/documents/code" "$DATA/documents/security"
sed "s#/data/#$DATA/#g" "$ROOT/scripts/validate-phase09.sh" > "$REPO/scripts/validate-phase09.sh"
grep -q "$DATA/minio" "$REPO/scripts/validate-phase09.sh" || { echo "FAIL: /data/ was not rewritten"; exit 1; }
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
for f in configs/postgres/init.sql scripts/sync-checkpoints.sh scripts/setup-qdrant.py scripts/ingest-documents.py; do
    : > "$REPO/$f"
done

# ── stubs ─────────────────────────────────────────────────────────────────────
# Knobs:
#   STUB_LANGFUSE     the Langfuse container as <status>:<health>, or "missing".
#                     Several words: one per look, the last one stays.
#   STUB_PAGE         what :3002 answers (000: no answer), in the same way
#   STUB_QDRANT       what /collections answers
#   STUB_RUNNING      running container names, for `docker ps`
#   STUB_DOCKER_DOWN  set: docker answers nothing
BIN="$WORK/bin"
LOG="$WORK/calls.log"
export LOG WORK
mkdir -p "$BIN"
cat > "$BIN/next" <<'EOF'
#!/usr/bin/env bash
# next <name> <word...>: the word for this call of <name>
name=$1
shift
n=$(cat "$WORK/seen.$name" 2>/dev/null || echo 0)
echo $(( n + 1 )) > "$WORK/seen.$name"
(( n < $# )) || n=$(( $# - 1 ))
shift "$n"
echo "$1"
EOF
cat > "$BIN/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
[[ -z "${STUB_DOCKER_DOWN:-}" ]] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
if [[ "$1" == inspect && "${!#}" == langfuse ]]; then
    # shellcheck disable=SC2086  # a list of words
    now=$(next docker ${STUB_LANGFUSE:-running:healthy})
    # as docker: an empty line, and the reason on stderr
    [[ "$now" != missing ]] || { echo; echo "Error: No such container: langfuse" >&2; exit 1; }
    case "$*" in
        *.State.Status*) echo "${now%%:*} ${now#*:}" ;;
        *.State.Health*) echo "${now#*:}" ;;
        *) echo "stub docker: unhandled: $*" >&2; exit 99 ;;
    esac
    exit 0
fi
case "$*" in
    "ps -q") echo 0123456789ab ;;
    "compose version") ;;
    "ps --format {{.Names}}") for n in ${STUB_RUNNING:-}; do echo "$n"; done ;;
    "exec postgres pg_isready -h 127.0.0.1 -U admin") ;;
    "compose -f docker/compose.storage.yml config") ;;
    "compose -f docker/compose.storage.yml config --services") printf '%s\n' minio qdrant postgres langfuse ;;
    *) echo "stub docker: unhandled: $*" >&2; exit 99 ;;
esac
EOF
cat > "$BIN/curl" <<'EOF'
#!/usr/bin/env bash
url="" fail=0 want_code=0 discard=0
for a in "$@"; do
    case "$a" in
        http*) url=$a ;;
        /dev/null) discard=1 ;;
        -w) want_code=1 ;;
        --*) ;;
        -*f*) fail=1 ;;
    esac
done
echo "curl $url" >> "$LOG"
code=200
case "$url" in
    http://localhost:3002*) # shellcheck disable=SC2086  # a list of words
        code=$(next page ${STUB_PAGE:-200}) ;;
    */collections) code=${STUB_QDRANT:-200} ;;
esac
case "$url" in
    */api/public/health) code=${STUB_HEALTH_ROUTE:-$code} ;;
esac
[[ "$code" != 000 ]] || { (( ! want_code )) || printf '%s' "$code"; exit 7; }
if (( fail && code >= 400 )); then (( ! want_code )) || printf '%s' "$code"; exit 22; fi
[[ "$discard" == 0 ]] || { (( ! want_code )) || printf '%s' "$code"; exit 0; }
case "$url" in
    */collections) echo '{"result":{"collections":[]},"status":"ok"}' ;;
    */api/public/health) echo '{"status":"OK","version":"2"}' ;;
    *) echo '<html>page</html>' ;;
esac
(( ! want_code )) || printf '%s' "$code"
EOF
cat > "$BIN/sleep" <<'EOF'
#!/usr/bin/env bash
echo "sleep $*" >> "$LOG"
EOF
chmod +x "$BIN"/*

run() { # run [VAR=value ...]: sets OUT and RC
    : > "$LOG"
    rm -f "$WORK"/seen.*
    OUT=$(cd "$REPO" && env -u DISABLED_SERVICES -u PHASE09_TIMEOUT PATH="$BIN:$PATH" "$@" \
        timeout 60 bash scripts/validate-phase09.sh 2>&1 </dev/null)
    RC=$?
}

echo "validate-phase09.sh: a healthy installation"
run
check "exits 0 and says READY"                        ready
check "  Langfuse passes"                             says '✓ Langfuse responding on :3002'
run STUB_HEALTH_ROUTE=503
check "a failing health route: named, with its code"  says '✗ Langfuse: http://localhost:3002/api/public/health does not pass (HTTP 503'
run
check "  without a wait"                              never_asked 'sleep'
run STUB_PAGE=307
check "a redirect is an answer"                       ready
run STUB_LANGFUSE=running:none
check "no health check, page answers: READY"          ready
check "  Langfuse passes"                             says '✓ Langfuse responding on :3002'

echo "validate-phase09.sh: Langfuse broken"
run STUB_LANGFUSE=missing STUB_PAGE=000
check "no container: NOT READY"                       not_ready
check "  says so, with the next step"                 says '✗ Langfuse container is missing (deploy it: bash scripts/deploy-phase09.sh)'
run STUB_LANGFUSE=exited:unhealthy STUB_PAGE=000
check "stopped: NOT READY"                            not_ready
check "  says so"                                     says '✗ Langfuse container is exited, not running (check: docker logs --tail 50 langfuse)'
run STUB_LANGFUSE=exited:none
check "stopped, something else answers on :3002"      not_ready
run STUB_LANGFUSE=created:starting STUB_PAGE=000
check "created and never started: NOT READY"          not_ready
check "  says to deploy: there is no log yet"         says '✗ Langfuse container is created, not running (deploy it: bash scripts/deploy-phase09.sh)'
run STUB_LANGFUSE=paused:healthy STUB_PAGE=000
check "paused: NOT READY"                             not_ready
check "  says to unpause it"                          says '✗ Langfuse container is paused, not running (run: docker unpause langfuse)'
run STUB_LANGFUSE=restarting:unhealthy
check "restarting: NOT READY"                         not_ready
check "  says so"                                     says '✗ Langfuse keeps restarting'
run STUB_LANGFUSE=running:unhealthy STUB_PAGE=000
check "unhealthy, no answer: NOT READY"               not_ready
check "  says so"                                     says '✗ Langfuse is unhealthy'
check "  at once"                                     never_asked 'sleep'
run STUB_LANGFUSE=running:unhealthy STUB_PAGE=500
check "unhealthy, page answers 500: NOT READY"        not_ready
check "  at once"                                     never_asked 'sleep'
run STUB_LANGFUSE=running:unhealthy PHASE09_TIMEOUT=6
check "stays unhealthy though the page answers"       not_ready
check "  says it waits"                               says 'Langfuse is unhealthy: waiting up to 6s for its health check'
check "  after waiting, within the limit"             bash -c 'n=$(grep -c "^sleep" "$0"); (( n >= 1 && n <= 3 ))' "$LOG"
check "  says so"                                     says '✗ Langfuse is unhealthy'
run STUB_PAGE=500
check "healthy, page answers 500: NOT READY"          not_ready
check "  names the code"                              says '✗ Langfuse not responding on :3002 (HTTP 500; check: docker logs langfuse)'
check "  without a wait"                              never_asked 'sleep'
run STUB_PAGE=000
check "healthy, no answer: NOT READY"                 not_ready
check "  says so"                                     says '✗ Langfuse not responding on :3002 (no answer; check: docker logs langfuse)'
run STUB_LANGFUSE=running:none STUB_PAGE=000 PHASE09_TIMEOUT=6
check "no health check, no answer: NOT READY"         not_ready
check "  after waiting"                               asked 'sleep'
check "  says so, and how long it waited"             says '✗ Langfuse not responding on :3002 (no answer after 6s; check: docker logs langfuse)'
run STUB_LANGFUSE=running:none STUB_PAGE=500 PHASE09_TIMEOUT=6
check "no health check, page answers 500: NOT READY"  not_ready
check "  names the code"                              says '(HTTP 500'

echo "validate-phase09.sh: Langfuse just started"
run STUB_LANGFUSE="running:starting running:starting running:starting running:healthy"
check "healthy after a while: READY"                  ready
check "  it says it waits"                            says 'Langfuse is starting: waiting up to 120s for its health check'
check "  and waited"                                  asked 'sleep 2'
run STUB_LANGFUSE=running:starting PHASE09_TIMEOUT=6
check "still starting after the wait: NOT READY"      not_ready
check "  says so, and to run it again"                says '✗ Langfuse is still starting after 6s: wait a minute, then run this again'
# at most 6 s of 2 s pauses; fewer when the looks themselves took a second
check "  the wait is bounded"                         bash -c 'n=$(grep -c "^sleep" "$0"); (( n >= 1 && n <= 3 ))' "$LOG"
run STUB_LANGFUSE="running:unhealthy running:unhealthy running:healthy"
check "unhealthy after a long first start: READY"     ready
check "  and waited"                                  asked 'sleep 2'
run STUB_LANGFUSE="running:starting running:unhealthy running:healthy"
check "starting, unhealthy, then healthy: READY"      ready
run STUB_LANGFUSE="running:starting running:starting running:unhealthy" PHASE09_TIMEOUT=6
check "turns unhealthy during the wait: NOT READY"    not_ready
check "  says so"                                     says '✗ Langfuse is unhealthy'
check "  one limit for both"                          bash -c 'n=$(grep -c "^sleep" "$0"); (( n >= 1 && n <= 3 ))' "$LOG"
run STUB_LANGFUSE="running:starting running:unhealthy" STUB_PAGE=000
check "turns unhealthy, no answer: NOT READY"         not_ready
check "  no wait past that"                           bash -c '(( $(grep -c "^sleep" "$0") == 1 ))' "$LOG"
run STUB_LANGFUSE="running:starting restarting:starting" PHASE09_TIMEOUT=6
check "crashes during the wait: NOT READY"            not_ready
check "  says so"                                     says '✗ Langfuse keeps restarting'
run STUB_LANGFUSE="running:none restarting:none" STUB_PAGE=000 PHASE09_TIMEOUT=4
check "no health check, crashes during the wait"      not_ready
check "  says so"                                     says '✗ Langfuse keeps restarting'
run STUB_LANGFUSE="running:none exited:none" STUB_PAGE=000 PHASE09_TIMEOUT=4
check "no health check, exits during the wait"        not_ready
check "  says so"                                     says '✗ Langfuse container is exited, not running'
run STUB_LANGFUSE=running:none STUB_PAGE="000 000 200" PHASE09_TIMEOUT=30
check "no health check, answers after a while: READY" ready
check "  Langfuse passes"                             says '✓ Langfuse responding on :3002'
run STUB_LANGFUSE="running:starting running:healthy" PHASE09_TIMEOUT=soon
check "a timeout that is a word: warned about"        says "PHASE09_TIMEOUT 'soon' is not a whole number of seconds; using 120"
check "  and 120 is used"                             says 'waiting up to 120s'

echo "validate-phase09.sh: docker does not answer"
run STUB_DOCKER_DOWN=1
check "fails"                                         rc_is 1
check "  says it could not ask"                       says '✗ Langfuse not checked: cannot query docker (try: docker ps)'
check "  not that the container is missing"           lacks 'Langfuse container is missing'

echo "validate-phase09.sh: DISABLED_SERVICES"
run DISABLED_SERVICES=langfuse STUB_LANGFUSE=missing STUB_PAGE=000
check "switched off, no container: READY"             ready
check "  says it is not checked"                      says '-  Langfuse is in DISABLED_SERVICES; not checked'
check "  the page is not asked"                       never_asked ':3002'
check "  no manual Langfuse step"                     lacks 'langfuse.ai.local'
printf 'DISABLED_SERVICES=label-studio,langfuse\n' > "$REPO/docker/.env"
run STUB_LANGFUSE=exited:none STUB_PAGE=000
check "switched off in docker/.env, stopped: READY"   ready
check "  says it is not checked"                      says '-  Langfuse is in DISABLED_SERVICES; not checked'
rm -f "$REPO/docker/.env"
run DISABLED_SERVICES=langfuse STUB_RUNNING=langfuse
check "switched off but running and healthy: READY"   ready
check "  it is checked"                               says '✓ Langfuse responding on :3002'
run DISABLED_SERVICES=langfuse STUB_RUNNING=langfuse STUB_LANGFUSE=running:unhealthy STUB_PAGE=000
check "switched off but running and broken: fails"    not_ready
check "  says how to leave it out"                    says 'docker stop langfuse'
run DISABLED_SERVICES=label-studio STUB_LANGFUSE=missing
check "another service switched off: still wanted"    says '✗ Langfuse container is missing'
run
check "wanted: the manual Langfuse step is listed"    says 'langfuse.ai.local'

echo "validate-phase09.sh: Qdrant"
for code in 401 403; do
    run STUB_QDRANT=$code
    check "HTTP $code: NOT READY"                     not_ready
    check "  says it gives no access"                 says "✗ Qdrant REST API on :6333 gives no access (HTTP $code)"
    check "  says where to look"                      says 'QDRANT__SERVICE__API_KEY'
    check "  not that it does not respond"            lacks 'Qdrant REST API not responding'
done
run STUB_QDRANT=500
check "HTTP 500: NOT READY"                           not_ready
check "  names the code"                              says '✗ Qdrant REST API not responding on :6333 (HTTP 500; check: docker logs qdrant)'
run STUB_QDRANT=000
check "no answer: NOT READY"                          not_ready
check "  says so"                                     says '✗ Qdrant REST API not responding on :6333 (no answer; check: docker logs qdrant)'

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
