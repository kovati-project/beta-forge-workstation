#!/usr/bin/env bash
# Test harness for #291: the OpenHands overseer step of deploy-phase11.sh, and
# the overseer checks in validate-phase11.sh.
#   - run from any directory, the step reads the repo's docker/.env (before the
#     `cd "$REPO_ROOT"`, it silently skipped the overseer from elsewhere)
#   - opt-in: no docker/.env, no or an empty OVERSEER_API_TOKEN, or bedrock
#     without its credentials skip it, and each skip says why
#   - with a token: builds and starts it, waits for Docker's healthcheck, probes
#     :3004/health and runs the doctor; any of those failing fails the phase
#   - the token is never printed
#
# Runs copies of the real scripts in a temporary repo with stub docker, curl,
# sudo and sleep on PATH. Nothing touches Docker, /data or the network.
#
# Usage: bash scripts/tests/test-deploy-phase11-overseer.sh      (exit 0 = all passed)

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

# ── a throwaway repo ─────────────────────────────────────────────────────────
REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$WORK/elsewhere" "$WORK/bin"
cp "$REAL_ROOT/scripts/deploy-phase11.sh" "$REAL_ROOT/scripts/validate-phase11.sh" "$REPO/scripts/"
cp "$REAL_ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$REAL_ROOT/docker/compose.codegen.yml" "$REPO/docker/"
TOKEN=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef

# ── stubs ────────────────────────────────────────────────────────────────────
# docker. Knobs (env):
#   STUB_HEALTH=healthy|unhealthy|starting|none   openhands-overseer's health (default healthy)
#   STUB_UP_FAIL=1       `compose ... up ... openhands-overseer` fails
#   STUB_DOCTOR_FAIL=1   `exec openhands-overseer python -m overseer doctor` fails
#   STUB_DOCKER_DOWN=1   the daemon does not answer (compose still renders files)
#   STUB_NO_COMPOSE=1    no compose plugin
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$CALL_LOG"
if [ "$1" = compose ]; then
  [ -z "${STUB_NO_COMPOSE:-}" ] || exit 1
  # like compose, `config` needs the file it is given, from where it is run
  case "$*" in *" config") [ -f "$3" ] || exit 1 ;; esac
elif [ -n "${STUB_DOCKER_DOWN:-}" ]; then
  exit 1
fi
case "$1" in
  inspect)
    c=${!#}
    case "$*" in
      *Health*)
        [ "$c" = openhands-overseer ] || exit 1
        echo "${STUB_HEALTH:-healthy}"; exit 0 ;;
    esac
    exit 1 ;;                                   # no orphan containers
  compose)
    case "$*" in
      *" up "*openhands-overseer*) [ -n "${STUB_UP_FAIL:-}" ] && { echo "stub: up failed" >&2; exit 1; } ;;
    esac
    exit 0 ;;
  exec)
    case "$*" in
      *"overseer doctor"*) [ -n "${STUB_DOCTOR_FAIL:-}" ] && { echo "  FAIL  OpenHands: stub"; exit 1; }
                           echo "  PASS  OpenHands: stub"; exit 0 ;;
    esac
    exit 0 ;;
esac
exit 0
EOF
# curl. STUB_OVERSEER_DOWN=1: :3004 refuses connections. OpenHands' /api/settings
# fails, so the settings sync is skipped. Everything else answers.
cat > "$WORK/bin/curl" <<'EOF'
#!/usr/bin/env bash
url=""
for a in "$@"; do case "$a" in http*) url=$a ;; esac; done
echo "curl $url" >> "$CALL_LOG"
case "$url" in
  *:3004/*) [ -n "${STUB_OVERSEER_DOWN:-}" ] && exit 7; echo '{"ok":true,"openhands":true,"active_tasks":0}' ;;
  */api/settings) exit 22 ;;
  *) echo '{"data":[{"id":"qwen3.8-27b"},{"id":"nomic-embed-text"}]}' ;;
esac
exit 0
EOF
printf '#!/usr/bin/env bash\necho "sudo $*" >> "$CALL_LOG"\n' > "$WORK/bin/sudo"
printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/bin/sleep"
chmod +x "$WORK"/bin/*

LOG="$WORK/calls.log"
OUT=""
RC=0
# run <script> [VAR=value...]: run a copied script from $WORK/elsewhere (not the
# repo), with a short overseer timeout. Sets OUT and RC.
run() {
    local script=$1
    shift
    : > "$LOG"
    OUT=$(cd "$WORK/elsewhere" && env CALL_LOG="$LOG" PATH="$WORK/bin:$PATH" \
        PHASE11_OVERSEER_TIMEOUT=6 "$@" bash "$REPO/scripts/$script" 2>&1 </dev/null)
    RC=$?
}
said()       { grep -q -- "$1" <<<"$OUT"; }
called()     { grep -q -- "$1" "$LOG"; }
not_called() { ! grep -q -- "$1" "$LOG"; }
no_token()   { ! grep -q "$TOKEN" <<<"$OUT"; }
set_env()    { printf "$1" > "$REPO/docker/.env"; chmod 600 "$REPO/docker/.env"; }

echo "deploy-phase11.sh overseer step (#291)"

rm -f "$REPO/docker/.env"
run deploy-phase11.sh
check "no docker/.env: exits 0"                               test "$RC" -eq 0
check "no docker/.env: says so"                               said "Overseer skipped: docker/.env not found"
check "no docker/.env: the overseer is not started"           not_called "up .*openhands-overseer"

set_env 'WORKSTATION_HOST=test.host\n'
run deploy-phase11.sh
check "no token: exits 0"                                     test "$RC" -eq 0
check "no token: skip names the opt-in command"               said "init-secrets.sh --ensure-overseer-token"
check "no token: the overseer is not started"                 not_called "up .*openhands-overseer"
check "no token: OpenHands itself is still started"           called "compose -f docker/compose.codegen.yml up -d openhands"
check "no token: the closing text lists OpenHands"            said "OpenHands (autonomous agent): *https://openhands.ai.local"
check "no token: the closing text says the overseer was skipped" said "OpenHands overseer: *skipped (opt-in"
check "no token: it does not call the overseer ready"         bash -c '! grep -q "Overseer: *ready" <<<"$1"' _ "$OUT"
check "no token: OpenHands is in the steps, then validation"  bash -c 'grep -q "^6. Test OpenHands" <<<"$1" && grep -q "^7. Run validation" <<<"$1"' _ "$OUT"

set_env 'OVERSEER_API_TOKEN=\n'
run deploy-phase11.sh
check "empty token: skipped like a missing one"               bash -c '[ "$1" -eq 0 ] && grep -q "no OVERSEER_API_TOKEN" <<<"$2"' _ "$RC" "$OUT"

set_env "OVERSEER_API_TOKEN=$TOKEN\nOVERSEER_SUPERVISOR=bedrock\nBEDROCK_AWS_ACCESS_KEY_ID=AKIAEXAMPLE\n"
run deploy-phase11.sh
check "bedrock without the secret key: skipped, exit 0"       bash -c '[ "$1" -eq 0 ] && grep -q "OVERSEER_SUPERVISOR=bedrock needs" <<<"$2"' _ "$RC" "$OUT"
check "bedrock without credentials: not started"              not_called "up .*openhands-overseer"
run validate-phase11.sh STUB_HEALTH=missing STUB_OVERSEER_DOWN=1
check "bedrock without credentials: validate warns, no failure" bash -c 'grep -q "Overseer not started" <<<"$1" && ! grep -q "container not healthy" <<<"$1"' _ "$OUT"

set_env "OVERSEER_API_TOKEN=''\n"
run deploy-phase11.sh
check "token '': skipped like a missing one"                  said "no OVERSEER_API_TOKEN"
run validate-phase11.sh
check "token '': validate does not count it as configured"    said "Overseer not configured"

set_env "OVERSEER_API_TOKEN=$TOKEN\nDISABLED_SERVICES=openhands\n"
run deploy-phase11.sh
check "openhands disabled: skipped with the reason, exit 0"   bash -c '[ "$1" -eq 0 ] && grep -q "Overseer skipped: openhands is in DISABLED_SERVICES" <<<"$2"' _ "$RC" "$OUT"
check "openhands disabled: nothing is started"                not_called " up "
check "openhands disabled: closing text says it was not started" said "OpenHands (autonomous agent): *not started: openhands is in DISABLED_SERVICES"
check "openhands disabled: no address or test step for it"    bash -c '! grep -q "openhands.ai.local\|Test OpenHands" <<<"$1"' _ "$OUT"
check "openhands disabled: validation is step 6"              said "^6. Run validation"
check "openhands disabled: overseer listed as skipped"        said "OpenHands overseer: *skipped"

set_env "WORKSTATION_HOST=test.host\nOVERSEER_API_TOKEN=$TOKEN\n"
run deploy-phase11.sh
check "token set, run from another directory: exits 0"        test "$RC" -eq 0
check "token set: builds and starts the overseer"             called "compose -f docker/compose.codegen.yml up -d --build openhands-overseer"
check "token set: its data directory goes to uid 10001"       called "sudo chown 10001:10001 /data/openhands/overseer"
check "token set: waits for Docker's healthcheck"             called "docker inspect -f .*Health.* openhands-overseer"
check "token set: probes :3004/health on the host"            called "curl http://localhost:3004/health"
check "token set: runs the doctor"                            called "exec openhands-overseer python -m overseer doctor"
check "token set: reports it ready"                           said "✓ Overseer ready on :3004"
check "token set: the closing text lists it as ready"         said "OpenHands overseer: *ready on :3004"
check "token set: the token is never printed"                 no_token

set_env "OVERSEER_API_TOKEN=\"$TOKEN\"\n"
run deploy-phase11.sh
check "quoted token: started"                                 called "up -d --build openhands-overseer"

set_env "OVERSEER_API_TOKEN=$TOKEN\nOVERSEER_SUPERVISOR=bedrock\nBEDROCK_AWS_ACCESS_KEY_ID=AKIAEXAMPLE\nBEDROCK_AWS_SECRET_ACCESS_KEY=secret\n"
run deploy-phase11.sh
check "bedrock with credentials: started, exit 0"             bash -c '[ "$1" -eq 0 ] && grep -q "up -d --build openhands-overseer" "$2"' _ "$RC" "$LOG"

set_env "OVERSEER_API_TOKEN=$TOKEN\n"
run deploy-phase11.sh STUB_UP_FAIL=1
check "compose up fails: the phase fails"                     test "$RC" -ne 0
check "compose up fails: says so"                             said "could not start openhands-overseer"

run deploy-phase11.sh STUB_HEALTH=unhealthy
check "unhealthy: the phase fails"                            test "$RC" -ne 0
check "unhealthy: names the status and the logs"              bash -c 'grep -q "status: unhealthy" <<<"$1" && grep -q "docker logs" <<<"$1"' _ "$OUT"
check "unhealthy: the doctor is not run"                      not_called "overseer doctor"

run deploy-phase11.sh STUB_HEALTH=starting
check "still starting after the timeout: the phase fails"     bash -c '[ "$1" -ne 0 ] && grep -q "not healthy after 6s (status: starting)" <<<"$2"' _ "$RC" "$OUT"

run deploy-phase11.sh STUB_OVERSEER_DOWN=1
check ":3004 not answering on the host: the phase fails"      bash -c '[ "$1" -ne 0 ] && grep -q "localhost:3004/health does not answer" <<<"$2"' _ "$RC" "$OUT"

run deploy-phase11.sh STUB_DOCTOR_FAIL=1
check "doctor fails: the phase fails"                         test "$RC" -ne 0
check "doctor fails: says so"                                 said "overseer doctor reported failures"
check "doctor fails: the token is never printed"              no_token

# set -u: nothing but PATH (no PHASE11_OVERSEER_TIMEOUT, DISABLED_SERVICES,
# DEPLOY_WARNINGS_FILE, HOME or USER), with no docker/.env, with one that has none of
# the optional keys, and with only the token.
echo "set -u: a bare environment"
bare() { # bare <script> [VAR=value...]: as run, with env -i
    local script=$1
    shift
    : > "$LOG"
    OUT=$(cd "$WORK/elsewhere" && env -i CALL_LOG="$LOG" PATH="$WORK/bin:/usr/bin:/bin" \
        "$@" bash "$REPO/scripts/$script" 2>&1 </dev/null)
    RC=$?
}
# ran <exit> <text>: that status, that text, and no unbound variable on the way
ran() {
    [ "$RC" -eq "$1" ] && said "$2" && ! said "unbound variable" \
        || { tail -5 <<<"$OUT" | sed 's/^/       /'; return 1; }
}
rm -f "$REPO/docker/.env"
bare deploy-phase11.sh
check "deploy, no docker/.env"                                ran 0 "=== Setup Complete ==="
# no container runs and the scratch repo has no editor configs, so exit 1
bare validate-phase11.sh
check "validate, no docker/.env"                              ran 1 "Overseer not configured"
set_env 'A=fake\n'
bare deploy-phase11.sh
check "deploy, a docker/.env without the optional keys"       ran 0 "=== Setup Complete ==="
bare validate-phase11.sh
check "validate, the same"                                    ran 1 "Overseer not configured"
bare deploy-phase11.sh DISABLED_SERVICES=openhands
check "deploy, openhands disabled"                            ran 0 "=== Setup Complete ==="
bare validate-phase11.sh DISABLED_SERVICES=openhands
check "validate, openhands disabled"                          ran 1 "Overseer not checked"
set_env "OVERSEER_API_TOKEN=$TOKEN\n"
bare deploy-phase11.sh
check "deploy, only the token: the overseer is started"       ran 0 "✓ Overseer ready on :3004"
bare validate-phase11.sh
check "validate, only the token"                              ran 1 "openhands-overseer container healthy"

echo "validate-phase11.sh overseer checks (#291)"

set_env 'WORKSTATION_HOST=test.host\n'
run validate-phase11.sh
check "no token: the overseer is not required"                bash -c '! grep -q "✗.*verseer" <<<"$1" && grep -q "Overseer not configured" <<<"$1"' _ "$OUT"

set_env "OVERSEER_API_TOKEN=$TOKEN\n"
run validate-phase11.sh
check "token set, healthy: both overseer checks pass"         bash -c 'grep -q "✓ openhands-overseer container healthy" <<<"$1" && grep -q "✓ Overseer API answering on :3004" <<<"$1"' _ "$OUT"
run validate-phase11.sh STUB_HEALTH=unhealthy STUB_OVERSEER_DOWN=1
check "token set, down: both overseer checks fail"            bash -c 'grep -q "✗ openhands-overseer container not healthy" <<<"$1" && grep -q "✗ Overseer API not answering" <<<"$1"' _ "$OUT"
check "token set, down: validation exits non-zero"            test "$RC" -ne 0
check "validate: the token is never printed"                  no_token

echo "validate-phase11.sh: the repo's files, from any directory"
mkdir -p "$REPO/configs"
cp -R "$REAL_ROOT/configs/continue" "$REAL_ROOT/configs/vscode" "$REPO/configs/"
set_env "OVERSEER_API_TOKEN=$TOKEN\n"
found_all() {
    said "✓ docker/compose.codegen.yml is valid" && said "✓ File exists: configs/continue/config.yaml" \
        && said "✓ File exists: configs/continue/config.json" \
        && said "✓ File exists: configs/vscode/chatLanguageModels.json" && ! said "File missing"
}
run validate-phase11.sh
check "from another directory: they are found"                found_all
OUT=$(cd "$WORK" && env CALL_LOG="$LOG" PATH="$WORK/bin:$PATH" bash repo/scripts/validate-phase11.sh 2>&1)
check "by a relative path: they are found"                    found_all
check "...and so is the overseer step"                        said "✓ openhands-overseer container healthy"

echo "validate-phase11.sh: a tool that does not answer"
run validate-phase11.sh STUB_DOCKER_DOWN=1
check "docker does not answer: fails"                         test "$RC" -eq 1
check "...OpenHands container not checked"                    said "✗ OpenHands container not checked: cannot query docker"
check "...the overseer neither"                               said "✗ openhands-overseer container not checked: cannot query docker"
check "...neither is called down"                             bash -c '! grep -q "container not running\|not healthy" <<<"$1"' _ "$OUT"
run validate-phase11.sh STUB_NO_COMPOSE=1
check "no compose plugin: not checked"                        said "✗ docker/compose.codegen.yml not checked: docker compose does not answer"
check "...not a syntax error"                                 bash -c '! grep -q "syntax error" <<<"$1"' _ "$OUT"
if [ "$(id -u)" -ne 0 ]; then
    chmod 000 "$REPO/docker/.env"
    run validate-phase11.sh
    check "docker/.env not readable: overseer not checked"    said "Overseer not checked: docker/.env is not readable"
    check "...not: not configured"                            bash -c '! grep -q "Overseer not configured" <<<"$1"' _ "$OUT"
    chmod 600 "$REPO/docker/.env"
fi

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
