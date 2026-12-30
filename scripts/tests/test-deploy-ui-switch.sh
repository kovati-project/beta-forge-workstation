#!/usr/bin/env bash
# Test harness for #405 item 3: deploy-ui.sh (which update.sh runs when the UI or
# the loadout-manager changed) must not restart loadout-manager in the middle of
# a loadout switch. Restarting it killed the manager's background `down`/`up`,
# left the GPU stacks half switched and the manager reporting the old profile.
# It now waits (DEPLOY_UI_SWITCH_WAIT seconds) for GET /status to stop reporting
# `switching`, then refuses. The same for the manager's other work (`busy`).
#
# It builds and starts nothing while a write of docker/.env is unfinished (#561),
# nor without a docker/.env it can read, nor as root; and --docker-only needs a UI
# build. A run that ends between stopping and starting the manager says so.
#
# Runs a copy of the real deploy-ui.sh (with --docker-only: no npm) in a temp
# repo against stub `docker`, `curl` and `sleep` on PATH. Nothing touches a
# Docker daemon or the loadout-manager.
#
# Usage: bash scripts/tests/test-deploy-ui-switch.sh      (exit 0 = all passed)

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

REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/loadout-manager/static" "$REPO/ui"
# EUID cannot be set: the copy takes FAKE_EUID, by default an ordinary user.
# shellcheck disable=SC2016  # the sed program names the variables, not the shell
sed 's/\$EUID/${FAKE_EUID:-1000}/g' "$REAL_ROOT/scripts/deploy-ui.sh" > "$REPO/scripts/deploy-ui.sh"
cp "$REAL_ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
touch "$REPO/docker/compose.loadout.yml" "$REPO/loadout-manager/Dockerfile" \
      "$REPO/loadout-manager/main.py" "$REPO/loadout-manager/profiles.yaml" \
      "$REPO/loadout-manager/static/index.html" "$REPO/ui/package.json" "$REPO/docker/.env"

STUB="$WORK/bin"
mkdir -p "$STUB"
# One log for both stubs, so the order of /status reads and docker calls shows.
export STUB_LOG="$WORK/calls.log" STUB_STATUS_N="$WORK/status.n"

# docker stub: every call logged; `compose ps --quiet` finds the container
# (STUB_NONE_RUNNING=1: none); `network inspect` prints nothing (no old-subnet
# network, #161). STUB_UP_FAIL=1: `up` fails. STUB_UP_SIGNAL=NAME: the script gets
# that signal during `up`. STUB_NET_FAIL=1: ai-workstation is missing and cannot be made.
cat > "$STUB/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
case "$*" in
  *" ps --quiet "*) [ -n "${STUB_NONE_RUNNING:-}" ] || echo 0123456789ab ;;
  "--version") echo "Docker version 27.0.0, build stub" ;;
  "network inspect ai-workstation"|"network create ai-workstation")
    [ -z "${STUB_NET_FAIL:-}" ] || exit 1 ;;
  *" up -d "*)
    [ -z "${STUB_UP_SIGNAL:-}" ] || { kill -s "$STUB_UP_SIGNAL" "$PPID"; exit 1; }
    [ -z "${STUB_UP_FAIL:-}" ] || { echo "no space left on device" >&2; exit 1; } ;;
esac
exit 0
EOF
# node and npm, for the runs that build the UI: the build writes index.html.
cat > "$STUB/node" <<'EOF'
#!/usr/bin/env bash
echo v20.0.0
EOF
cat > "$STUB/npm" <<'EOF'
#!/usr/bin/env bash
echo "npm $*" >> "$STUB_LOG"
[ "$*" != "run build" ] || echo built > ../loadout-manager/static/index.html
EOF

# curl stub. GET /status reports switching:true for the first STUB_SWITCH_FOR
# reads (default 0; "always" never stops), then switching:false. STUB_STATUS_FAIL=1:
# the manager cannot be reached. STUB_SLOW_READS=" 1 2 ": those reads (from 0) get
# no answer in time; STUB_GONE_AFTER=n: from read n on, refused. STUB_KEY=k: as in
# appliance mode, 401 unless k comes as a Bearer token on stdin (-K -). /health answers.
# STUB_BUSY_FOR=n: not switching but busy with STUB_BUSY until the n-th read ("always"
# never stops). STUB_IDLE_FIELDS: more fields of an idle answer (none: an older manager).
cat > "$STUB/curl" <<'EOF'
#!/usr/bin/env bash
url="" cfg=""
for a in "$@"; do case "$a" in http*) url=$a ;; esac; done
case " $* " in *" -K - "*) cfg=$(cat) ;; esac
case "$url" in
  */status)
    if [ -n "${STUB_KEY:-}" ]; then
      [[ "$*" != *nk_* ]] || echo "key on argv" >> "$STUB_LOG"
      if [ "$cfg" != "header = \"Authorization: Bearer $STUB_KEY\"" ]; then
        echo "status refused" >> "$STUB_LOG"
        case "$*" in *'%{http_code}'*) printf 401; exit 0 ;; esac
        exit 22
      fi
    fi
    [ -n "${STUB_STATUS_FAIL:-}" ] && { echo "status unreachable" >> "$STUB_LOG"; exit 7; }
    n=$(cat "$STUB_STATUS_N" 2>/dev/null || echo 0); echo $((n + 1)) > "$STUB_STATUS_N"
    case "${STUB_SLOW_READS:-}" in *" $n "*) echo "status slow" >> "$STUB_LOG"; exit 28 ;; esac
    [ -n "${STUB_GONE_AFTER:-}" ] && [ "$n" -ge "$STUB_GONE_AFTER" ] && { echo "status unreachable" >> "$STUB_LOG"; exit 7; }
    if [ "${STUB_SWITCH_FOR:-0}" = always ] || [ "$n" -lt "${STUB_SWITCH_FOR:-0}" ]; then
      echo "status switching" >> "$STUB_LOG"
      echo '{"active_profile":"inference-4gpu","switching":true,"running_services":[]}'
    elif [ "${STUB_BUSY_FOR:-0}" = always ] || [ "$n" -lt "${STUB_BUSY_FOR:-0}" ]; then
      echo "status busy" >> "$STUB_LOG"
      echo "{\"active_profile\":\"inference-4gpu\",\"switching\":false,\"busy\":\"$STUB_BUSY\",\"restart_stops\":null}"
    else
      echo "status idle" >> "$STUB_LOG"
      echo "{\"active_profile\":\"inference-huihui-4gpu\",\"switching\":false,\"running_services\":[]${STUB_IDLE_FIELDS:-}}"
    fi ;;
  */health) [ -z "${STUB_HEALTH_DOWN:-}" ] || exit 7; echo ok ;;
esac
exit 0
EOF
# sleep stub: returns at once. After 1000 calls it ends the script under test, so a
# wait without a limit is a failed check here and not a run that hangs.
cat > "$STUB/sleep" <<'EOF'
#!/usr/bin/env bash
echo "sleep $*" >> "$STUB_LOG"
[ "$(grep -c '^sleep ' "$STUB_LOG")" -le 1000 ] || { echo "endless wait" >> "$STUB_LOG"; kill "$PPID"; }
exit 0
EOF
chmod +x "$STUB"/*

export LOADOUT_STATE_FILE="$WORK/no-such-state.json"
unset LOADOUT_API_KEY
RC=0
MODE=(--docker-only)
run() { # run [VAR=value ...]: deploy-ui.sh with the options in MODE
    : > "$STUB_LOG"; rm -f "$STUB_STATUS_N"
    RC=0
    # --default-signal: a shell cannot trap a signal it inherited as ignored
    env --default-signal=HUP,INT,TERM PATH="$STUB:$PATH" "$@" \
        bash "$REPO/scripts/deploy-ui.sh" ${MODE[@]+"${MODE[@]}"} > "$WORK/out" 2> "$WORK/err" < /dev/null || RC=$?
}
rc_is() { [ "$RC" = "$1" ]; }
rc_nonzero() { [ "$RC" != 0 ]; }
restarted() { grep -Eq '^docker compose .* (stop|up -d) loadout-manager$' "$STUB_LOG"; }
not_restarted() { ! restarted; }
# The first line that stops or starts the manager comes after an idle /status read,
# and no switching or busy read comes after that one.
restart_after_switch_ended() {
    local first_restart last_switching last_idle
    first_restart=$(grep -nE '^docker compose .* (stop|up -d) loadout-manager$' "$STUB_LOG" | head -n1 | cut -d: -f1)
    last_switching=$(grep -nE '^status (switching|busy)$' "$STUB_LOG" | tail -n1 | cut -d: -f1)
    last_idle=$(grep -n '^status idle$' "$STUB_LOG" | tail -n1 | cut -d: -f1)
    [ -n "$first_restart" ] && [ -n "$last_switching" ] && [ -n "$last_idle" ] \
        && [ "$last_switching" -lt "$last_idle" ] && [ "$last_idle" -lt "$first_restart" ]
}
out_has() { grep -Eq "$1" "$WORK/out" "$WORK/err"; }

echo "deploy-ui.sh during a loadout switch (#405)"
run STUB_SWITCH_FOR=3
check "switch that ends: exits 0"                               rc_is 0
check "switch that ends: waited, restarted only after it ended" restart_after_switch_ended
check "switch that ends: says it is waiting"                    out_has 'loadout switch is in progress'

run STUB_SWITCH_FOR=always DEPLOY_UI_SWITCH_WAIT=20
check "switch that never ends: exits non-zero"                  rc_nonzero
check "switch that never ends: the manager is not stopped or restarted" not_restarted
check "switch that never ends: says why"                        out_has 'loadout switch is still in progress after 20s'

# one unanswered read is not the end of a switch; state.json never records one
for reads in " 1 " " 1 2 " " 0 "; do
    run STUB_SWITCH_FOR=4 STUB_SLOW_READS="$reads"
    check "slow reads$reads: exits 0"                           rc_is 0
    check "slow reads$reads: restarted only after it ended"     restart_after_switch_ended
done
run STUB_SWITCH_FOR=always STUB_GONE_AFTER=1 DEPLOY_UI_SWITCH_WAIT=20
check "gone mid-switch: exits non-zero"                         rc_nonzero
check "gone mid-switch: the manager is not stopped or restarted" not_restarted
check "gone mid-switch: says it stopped answering"              out_has 'stopped answering during a loadout switch'
# the limit counts the time the reads take, not only the sleeps: here 5 s each
sleeps=$(LOADOUT_IDLE_WAIT=20 bash -c '
    source "$0"
    loadout_read_state() { SECONDS=$((SECONDS + 5)); LOADOUT_SWITCHING=true; LOADOUT_SOURCE=api; }
    n=0; sleep() { SECONDS=$((SECONDS + 5)); n=$((n + 1)); }
    rc=0; loadout_wait_idle >/dev/null || rc=$?
    echo "$rc $n"' "$REPO/scripts/lib/loadout-state.sh")
check "slow answers count towards the limit"                    bash -c 'case "$0" in "1 1"|"1 2") ;; *) echo "rc and sleeps: $0"; exit 1 ;; esac' "$sleeps"

# appliance mode refuses GET /status without a key, and state.json never records a switch
no_key_shown() { ! grep -q '^key on argv$' "$STUB_LOG" && ! out_has 'nk_'; }
refusals_warned() { [ "$(grep -c 'WARNING: the Loadout Manager refuses GET /status (HTTP 401; '"$1" "$WORK/err")" = 1 ]; }
no_sleep() { ! grep -q '^sleep ' "$STUB_LOG"; }
for from in environment docker/.env; do
    if [ "$from" = environment ]; then
        run STUB_KEY=nk_good LOADOUT_API_KEY=nk_good STUB_SWITCH_FOR=3
    else
        echo 'LOADOUT_API_KEY=nk_good' > "$REPO/docker/.env"
        run STUB_KEY=nk_good STUB_SWITCH_FOR=3
        : > "$REPO/docker/.env"
    fi
    check "401, key from $from: exits 0"                        rc_is 0
    check "401, key from $from: restarted only after the switch ended" restart_after_switch_ended
    check "401, key from $from: never on argv, never printed"   no_key_shown
    check "401, key from $from: no warning"                     bash -c '! grep -q WARNING "$0"' "$WORK/err"
done
run STUB_KEY=nk_good LOADOUT_API_KEY=nk_bad STUB_SWITCH_FOR=always
check "401, refused key: exits 0, restarted as before"          eval 'rc_is 0 && restarted'
check "401, refused key: does not wait"                         no_sleep
check "401, refused key: one warning, saying so"                refusals_warned 'it does not accept LOADOUT_API_KEY)'
check "401, refused key: never on argv, never printed"          no_key_shown
run STUB_KEY=nk_good STUB_SWITCH_FOR=always
check "401, no key: exits 0, restarted as before"               eval 'rc_is 0 && restarted'
check "401, no key: does not wait"                              no_sleep
check "401, no key: one warning, saying so"                     refusals_warned 'no LOADOUT_API_KEY in'
run STUB_STATUS_FAIL=1
check "manager unreachable: no word of a key"                   bash -c '! grep -q "refuses GET" "$0"' "$WORK/err"
# the waits after a POST /activate and /stop read /status with the key too
for call in "loadout_wait_switched inference-huihui-4gpu" "_loadout_wait_stopped"; do
    : > "$STUB_LOG"; rm -f "$STUB_STATUS_N"
    check "401, ${call%% *}: reads with the key" env PATH="$STUB:$PATH" STUB_KEY=nk_good LOADOUT_API_KEY=nk_good \
        LOADOUT_SWITCH_WAIT=2 LOADOUT_STOP_WAIT=2 bash -c 'source "$0"; '"$call" "$REPO/scripts/lib/loadout-state.sh"
done

echo "deploy-ui.sh during other work of the manager"
run STUB_BUSY_FOR=3 STUB_BUSY="an image update" STUB_IDLE_FIELDS=',"busy":null,"restart_stops":null'
check "work that ends: exits 0"                                 rc_is 0
check "work that ends: waited, restarted only after it ended"   restart_after_switch_ended
check "work that ends: names it"                                out_has 'An image update is in progress; waiting'
check "work that ends: no word of a switch or a download"       bash -c '! grep -Eq "loadout switch|NOTE" "$0"' "$WORK/out"
run STUB_SWITCH_FOR=2 STUB_BUSY_FOR=4 STUB_BUSY="a service restart"
check "a switch, then other work: restarted only after both"    restart_after_switch_ended
check "a switch, then other work: names the switch"             out_has 'A loadout switch is in progress'
check "a switch, then other work: names the work"               out_has 'A service restart is in progress'
run STUB_BUSY_FOR=always STUB_BUSY="a secret rotation" DEPLOY_UI_SWITCH_WAIT=20
check "work that never ends: exits non-zero"                    rc_nonzero
check "work that never ends: the manager is not stopped or restarted" not_restarted
check "work that never ends: names it"                          out_has 'a secret rotation is still in progress after 20s'
for reads in " 1 " " 1 2 " " 0 "; do
    run STUB_BUSY_FOR=4 STUB_BUSY="a secret rotation" STUB_SLOW_READS="$reads"
    check "busy, slow reads$reads: exits 0"                     rc_is 0
    check "busy, slow reads$reads: restarted only after it ended" restart_after_switch_ended
done
run STUB_BUSY_FOR=always STUB_BUSY="a secret rotation" STUB_GONE_AFTER=1 DEPLOY_UI_SWITCH_WAIT=20
check "gone mid-work: exits non-zero"                           rc_nonzero
check "gone mid-work: the manager is not stopped or restarted"  not_restarted
check "gone mid-work: says it stopped answering"                out_has 'stopped answering during a secret rotation'
run STUB_KEY=nk_good LOADOUT_API_KEY=nk_good STUB_BUSY_FOR=3 STUB_BUSY="a config update"
check "appliance mode: restarted only after the work ended"     restart_after_switch_ended
# the first run above without STUB_IDLE_FIELDS is an older manager; so is this one
run
check "older manager (no busy field): restarted at once"        eval 'rc_is 0 && restarted && no_sleep'
run STUB_IDLE_FIELDS=',"busy":null,"restart_stops":"a model download"'
check "a model download: not waited for"                        eval 'rc_is 0 && restarted && no_sleep'
check "a model download: says to start it again"                out_has 'a model download is running, and a restart of loadout-manager stops it'
for work in "an image update" "an image pull of the setup wizard"; do
    run STUB_BUSY_FOR=always STUB_BUSY="$work" DEPLOY_UI_SWITCH_WAIT=10
    check "$work that hangs: says how to end it"                eval 'rc_nonzero && not_restarted && grep -q "docker restart loadout-manager" "$WORK/err"'
done
for work in "a secret rotation" "a secret rotation (also an image pull of the setup wizard)" "an image pull of the setup wizard (also a service start)"; do
    run STUB_BUSY_FOR=always STUB_BUSY="$work" DEPLOY_UI_SWITCH_WAIT=10
    check "$work: no advice to cut it off"                      eval 'rc_nonzero && not_restarted && ! grep -q "docker restart loadout-manager" "$WORK/err"'
done
run STUB_BUSY_FOR=always STUB_BUSY="a rollback" DEPLOY_UI_SWITCH_WAIT=0
check "a limit of 0: refuses at once"                           eval 'rc_nonzero && not_restarted && no_sleep'

echo "a DEPLOY_UI_SWITCH_WAIT that is not a number of seconds"
ended() { ! grep -q '^endless wait$' "$STUB_LOG"; }
warned() { grep -q 'WARNING: DEPLOY_UI_SWITCH_WAIT is not a number of seconds; using 600' "$WORK/err"; }
not_warned() { ! warned; }
for bad in 10m -5 1.5 ' 20' 'a[0]' 1234567; do
    run STUB_SWITCH_FOR=always DEPLOY_UI_SWITCH_WAIT="$bad"
    check "'$bad': the wait ends"                               ended
    check "'$bad': warns and uses the default of 600s"          warned
    check "'$bad': refuses after 600s"                          out_has 'loadout switch is still in progress after 600s'
    check "'$bad': the manager is not stopped or restarted"     not_restarted
done
for good in '=600' '020=20' '0600=600' '08=8' '0=0'; do
    run STUB_SWITCH_FOR=always DEPLOY_UI_SWITCH_WAIT="${good%%=*}"
    check "'${good%%=*}': refuses after ${good#*=}s"            out_has "loadout switch is still in progress after ${good#*=}s"
    check "'${good%%=*}': no warning"                           not_warned
done
run DEPLOY_UI_SWITCH_WAIT=10m
check "'10m', no switch: exits 0"                               rc_is 0
check "'10m', no switch: the manager is restarted"              restarted

run
check "no switch: exits 0"                                      rc_is 0
check "no switch: the manager is restarted"                     restarted

run STUB_STATUS_FAIL=1
check "manager unreachable: exits 0"                            rc_is 0
check "manager unreachable: the manager is restarted"           restarted

echo "an unfinished write of docker/.env (#561)"
printf 'A=fake' > "$REPO/docker/.env"
printf 'A=fake-a\nB=fake-b\n' > "$REPO/docker/.env.bak-write-abc123"
run
check "unfinished write: exits non-zero"                        rc_nonzero
check "unfinished write: nothing built, stopped or started"     bash -c '! grep -Eq "^docker (compose|network)" "$STUB_LOG"'
check "unfinished write: says how to restore"                   out_has 'docker/\.env && rm '
rm -f "$REPO"/docker/.env*

nothing_done() { ! grep -Eq '^(npm (ci|install|run)|docker (compose .* (build|stop|up)|network create))' "$STUB_LOG"; }
echo "no docker/.env to read"
run
check "missing: exits non-zero"                                 rc_nonzero
check "missing: nothing built, stopped or started"              nothing_done
check "missing: names the file"                                 out_has 'docker/\.env not found'
MODE=()
run
check "missing, full run: exits non-zero before npm"            eval 'rc_nonzero && nothing_done'
MODE=(--build-only)
run
# shellcheck disable=SC2016  # expanded by eval
check "missing, --build-only: needs no such file"               eval 'rc_is 0 && grep -q "^npm run build$" "$STUB_LOG"'
MODE=(--docker-only)
: > "$REPO/docker/.env"; chmod 000 "$REPO/docker/.env"
if [ ! -r "$REPO/docker/.env" ]; then      # root reads it all the same
    run
    check "unreadable: exits non-zero"                          rc_nonzero
    check "unreadable: nothing built, stopped or started"       nothing_done
    check "unreadable: says so"                                 out_has 'docker/\.env is not readable'
fi
chmod 600 "$REPO/docker/.env"

echo "--docker-only without a UI build"
rm -f "$REPO/loadout-manager/static/index.html"
run
check "no index.html: exits non-zero"                           rc_nonzero
check "no index.html: nothing built, stopped or started"        nothing_done
check "no index.html: says to build the UI"                     out_has 'bash scripts/deploy-ui\.sh --build-only'
MODE=()
run
check "no index.html, full run: builds it and restarts"         eval 'rc_is 0 && restarted'
MODE=(--docker-only)

echo "as root"
for mode in "" --build-only --docker-only; do
    read -ra MODE <<<"$mode"
    run FAKE_EUID=0
    check "root ${mode:-full run}: exits non-zero"              rc_nonzero
    check "root ${mode:-full run}: nothing built, stopped or started" nothing_done
    check "root ${mode:-full run}: says why"                    out_has 'not root'
done
MODE=(--help)
run FAKE_EUID=0
check "root --help: exits 0"                                    rc_is 0
MODE=(--docker-only)

# Stopped for the restart and then not started: the script says it, with the command.
echo "the run ends between stopping and starting the manager"
start_cmd="docker compose -f $REPO/docker/compose.loadout.yml up -d loadout-manager"
told() { grep -q 'was stopped for the restart and may still be stopped' "$WORK/err" && grep -qF -- "$start_cmd" "$WORK/err"; }
not_told() { ! out_has 'may still be stopped'; }
stopped_first() { grep -Eq '^docker compose .* stop loadout-manager$' "$STUB_LOG"; }
run STUB_UP_FAIL=1
check "up fails: exits 1"                                       rc_is 1
check "up fails: the manager had been stopped"                  stopped_first
check "up fails: says so, with the command to start it"         told
for case in HUP=129 INT=130 TERM=143; do
    run STUB_UP_SIGNAL="${case%=*}"
    check "${case%=*} during up: exits ${case#*=}"              rc_is "${case#*=}"
    check "${case%=*} during up: says so"                       told
done
run STUB_UP_FAIL=1 STUB_NONE_RUNNING=1
check "up fails, nothing was running: no word of a stop"        eval 'rc_nonzero && not_told'
run STUB_HEALTH_DOWN=1
check "no health after up (it was started): no word of a stop"  eval 'rc_is 1 && not_told'
run STUB_NET_FAIL=1
check "the network cannot be made: exits non-zero"              rc_nonzero
check "the network cannot be made: the manager is not stopped"  not_restarted
run
check "a run that goes well: no word of a stop"                 eval 'rc_is 0 && not_told'

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
