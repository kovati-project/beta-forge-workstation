#!/usr/bin/env bash
# Tests of the container log limits: scripts/lib/docker-logs.sh, and step 6 of
# deploy-phase02.sh, which adds them to an existing /etc/docker/daemon.json without
# losing what else is in it. Also when steps 5 and 6 restart Docker: only when
# daemon.json was written since Docker started, Docker is not running or it has no
# nvidia runtime. The --post-reboot path runs from a copy with
# /etc/docker replaced by a temp directory; sudo, docker, systemctl and the rest are
# stubs. No root, network or Docker needed.
#
# Usage: bash scripts/tests/test-docker-logs.sh   (exit 0 = all passed)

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
has() { grep -qF -- "$1" <<< "$OUT"; }
lacks() { ! has "$1"; }
# json <file> <python expression over d>: is it true for the parsed file?
json() { python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(not eval(sys.argv[2]))' "$1" "$2"; }

STUB="$WORK/bin"
ETC="$WORK/etc-docker"
CONF="$ETC/daemon.json"
COPY="$WORK/repo"
STATE="$WORK/state"        # the stub daemon: when it started, what it loaded, "stopped"
mkdir -p "$STUB" "$ETC" "$STATE" "$COPY/scripts/lib" "$COPY/configs/drivers" "$WORK/home" "$WORK/data"
cp "$REPO"/scripts/lib/{nvidia-driver,docker-logs}.sh "$COPY/scripts/lib/"
printf 'exit 0\n' > "$COPY/scripts/enable-gpu-persistence.sh"
# shellcheck disable=SC2016  # the pattern is the script's literal text
sed -e 's#\[\[ \$EUID -ne 0 \]\]#true#' -e "s#/etc/docker#$ETC#g" \
    -e "s#/data\([/ \"';]\|\$\)#$WORK/data\1#g" \
    "$REPO/scripts/deploy-phase02.sh" > "$COPY/scripts/deploy-phase02.sh"

# sudo runs a command only when it works on the temp /etc/docker (and the stub
# docker); nvidia-ctk does what the real one does: it adds its runtime and formats
# the file its own way. A restart makes the stub daemon load daemon.json and takes
# the time of it. STUB_INTERRUPT: the run is killed where it would restart Docker.
# STUB_START_FAILS: Docker does not start. STUB_NO_START_TIME: systemd gives none.
cat > "$STUB/sudo" <<'EOS'
#!/usr/bin/env bash
case "$1" in
  nvidia-ctk)
    exec python3 - "$STUB_ETC/daemon.json" <<'PY'
import json, os, sys
p = sys.argv[1]
text = open(p).read() if os.path.exists(p) else ""
try: d = json.loads(text) if text.strip() else {}
except ValueError: sys.exit(0)   # the real one stops here; the script's own check is what is tested
d.setdefault("runtimes", {})["nvidia"] = {"args": [], "path": "nvidia-container-runtime"}
open(p, "w").write(json.dumps(d, indent=4, sort_keys=True))
PY
    ;;
  docker) exec "$@" ;;
  systemctl)
    [ "$*" != "systemctl is-active --quiet docker" ] || { [ ! -e "$STUB_STATE/stopped" ]; exit; }
    if [ "$2" = show ]; then
      # only the one property, as epoch seconds: anything else gives no time
      [ "$*" = "systemctl show docker --property=ExecMainStartTimestamp --value --timestamp=unix" ] \
        && [ -z "${STUB_NO_START_TIME:-}" ] && echo "@$(cat "$STUB_STATE/started")"
      exit 0
    fi
    echo "$*" >> "$STUB_LOG"
    [ "$*" = "systemctl restart docker" ] || exit 0
    if [ -n "${STUB_INTERRUPT:-}" ]; then
      # only ever the script under test
      tr '\0' ' ' < "/proc/$PPID/cmdline" | grep -q "deploy-phase02.sh" && kill -KILL "$PPID"
      exit 1
    fi
    echo "(stub: docker restarts)"
    # Docker refuses to start while the new settings are in the file.
    if [ -n "${STUB_START_FAILS:-}" ] \
        || { [ -n "${STUB_BAD_CONF:-}" ] && grep -q max-size "$STUB_ETC/daemon.json" 2>/dev/null; }; then
      : > "$STUB_STATE/stopped"
      exit 1
    fi
    rm -f "$STUB_STATE/stopped" "$STUB_STATE/loaded"
    [ ! -e "$STUB_ETC/daemon.json" ] || command cp "$STUB_ETC/daemon.json" "$STUB_STATE/loaded"
    date +%s > "$STUB_STATE/started"
    exit 0 ;;
  test|cat|tee|cp|rm|mkdir|stat|touch)
    for a in "${@:2}"; do
      case "$a" in "$STUB_ETC"|"$STUB_ETC"/*) exec "$@" ;; esac
    done
    [ "$1" = tee ] && cat > /dev/null
    exit 0 ;;
esac
exit 0
EOS
cat > "$STUB/docker" <<'EOS'
#!/usr/bin/env bash
case "$1" in
  ps) [ -z "${STUB_DOCKER_DOWN:-}" ] || exit 1
      [ -z "${STUB_CONTAINERS:-}" ] || echo "id1 id2" | tr ' ' '\n' ;;
  inspect) printf '%s\n' "$STUB_CONTAINERS" ;;
  info) [ ! -e "$STUB_STATE/stopped" ] || exit 1
    # STUB_INFO_FAILS=n: the first n calls get no answer. STUB_INFO_NULL: exit 0, none.
    echo x >> "$STUB_STATE/info-calls"
    [ "$(wc -l < "$STUB_STATE/info-calls")" -gt "${STUB_INFO_FAILS:-0}" ] || exit 1
    [ -z "${STUB_INFO_NULL:-}" ] || { echo null; exit 0; }
    exec python3 - "$STUB_STATE/loaded" <<'PY'
import json, sys
try: conf = json.load(open(sys.argv[1]))
except (OSError, ValueError): conf = {}
print(json.dumps({"runc": {"path": "runc"}, **conf.get("runtimes", {})}, separators=(",", ":")))
PY
    ;;
esac
exit 0
EOS
printf '#!/usr/bin/env bash\ncase "$*" in *name*) printf "GPU\\nGPU\\nGPU\\nGPU\\n" ;; *driver_version*) echo 595.0 ;; esac\n' > "$STUB/nvidia-smi"
printf '#!/usr/bin/env bash\necho "tester docker"\n' > "$STUB/groups"
for c in dpkg nvcc curl; do printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/$c"; done
# The waits between tries of docker info are only recorded; the 1 s before a restart
# is real, as the stub daemon takes its start time from the clock.
cat > "$STUB/sleep" <<'EOS'
#!/usr/bin/env bash
[ "$1" != 2 ] || { echo "$1" >> "$STUB_STATE/waits"; exit 0; }
exec /bin/sleep "$@"
EOS
chmod +x "$STUB"/*
for c in sudo docker nvidia-smi; do
    [ "$(PATH="$STUB:$PATH" command -v "$c")" = "$STUB/$c" ] || { echo "ABORT: $c is not stubbed" >&2; exit 1; }
done

run_phase02() {
    : > "$WORK/log"
    rm -f "$STATE/info-calls" "$STATE/waits"
    OUT=$(env PATH="$STUB:$PATH" HOME="$WORK/home" USER=tester STUB_LOG="$WORK/log" STUB_ETC="$ETC" \
        STUB_STATE="$STATE" \
        "$@" bash "$COPY/scripts/deploy-phase02.sh" --post-reboot 2>&1)
    RC=$?
}
restarts() { grep -c '^systemctl restart docker$' "$WORK/log"; }
backups() { find "$ETC" -name 'daemon.json.bak-*' | wc -l; }
# No daemon.json, and a Docker that has been running for a while.
fresh() { rm -f "${ETC:?}"/* "${STATE:?}"/*; echo $(($(date +%s) - 500)) > "$STATE/started"; }
# When daemon.json was last written, and when Docker started.
written() { stat -c %Y "$CONF"; }
started() { cat "$STATE/started"; }
info_calls() { wc -l < "$STATE/info-calls"; }
# Do two files hold the same settings?
same_json() { python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1])) != json.load(open(sys.argv[2])))' "$1" "$2"; }
# Does the daemon have what is in daemon.json?
loaded() {
    python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1])) != json.load(open(sys.argv[2])))' \
        "$CONF" "$STATE/loaded"
}
# A host where phase 02 has run: daemon.json as given, written before Docker started,
# which has loaded it.
deployed() {
    fresh; printf '%s' "$1" > "$CONF"; cp "$CONF" "$STATE/loaded"
    touch -d "@$(($(date +%s) - 1000))" "$CONF"
}
# Is the restart announced, and before it happens?
announced() {
    local say restart
    say=$(grep -n "Restarting Docker: .*$1" <<< "$OUT" | head -1 | cut -d: -f1)
    restart=$(grep -n '(stub: docker restarts)' <<< "$OUT" | head -1 | cut -d: -f1)
    [ -n "$say" ] && [ -n "$restart" ] && [ "$say" -lt "$restart" ]
}
LIMITS='d["log-driver"] == "json-file" and d["log-opts"] == {"max-size": "100m", "max-file": "3"}'

echo "deploy-phase02.sh: no daemon.json"
fresh; run_phase02
[ "$RC" = 0 ] || echo "$OUT"
check "exits 0"                                    test "$RC" = 0
check "the limits are set"                         json "$CONF" "$LIMITS"
check "nvidia is the default runtime"              json "$CONF" 'd["default-runtime"] == "nvidia" and "nvidia" in d["runtimes"]'
check "docker has loaded the file"                 loaded
check "the restart is announced first"             announced "daemon.json was written since it started"

echo "deploy-phase02.sh: a second run"
BACKUPS=$(backups); WRITTEN=$(written); sleep 1; run_phase02
check "exits 0"                                    test "$RC" = 0
check "says there is nothing to do"                has "daemon.json already configured"
check "no new backup"                              test "$(backups)" = "$BACKUPS"
check "docker is not restarted"                    test "$(restarts)" = 0
check "says why not"                               has "not restarted"
check "nothing announces a restart"                lacks "Restarting Docker"
check "the file keeps its time"                    test "$(written)" = "$WRITTEN"

CTK='{"default-runtime": "nvidia", "log-driver": "json-file", "log-opts": {"max-size": "10m"}, "runtimes": {"nvidia": {"args": [], "path": "nvidia-container-runtime"}}}'
echo "deploy-phase02.sh: Docker is not running"
deployed "$CTK"; : > "$STATE/stopped"; run_phase02
check "exits 0"                                    test "$RC" = 0
check "it is started"                              test "$(restarts)" = 1
check "and it says why"                            announced "not running"

echo "deploy-phase02.sh: Docker runs without the nvidia runtime"
deployed "$CTK"; echo '{}' > "$STATE/loaded"; run_phase02
check "exits 0"                                    test "$RC" = 0
check "it is restarted"                            test "$(restarts)" = 1
check "and it says why"                            announced "no nvidia runtime"
check "docker has loaded the file"                 loaded

echo "deploy-phase02.sh: nvidia-ctk changes its entry"
OLD_ENTRY=${CTK/'"path": "nvidia-container-runtime"'/'"path": "/old/nvidia-container-runtime"'}
deployed "$OLD_ENTRY"; run_phase02
check "docker is restarted once"                   test "$(restarts)" = 1
check "docker has loaded the file"                 loaded

echo "deploy-phase02.sh: stopped between nvidia-ctk's change and the restart"
deployed "$OLD_ENTRY"; run_phase02 STUB_INTERRUPT=1
check "the run is stopped"                         test "$RC" != 0
check "the file is changed, docker has the old one" bash -c '! cmp -s "$1" "$2"' _ "$CONF" "$STATE/loaded"
run_phase02
check "the next run exits 0"                       test "$RC" = 0
check "and restarts docker"                        test "$(restarts)" = 1
check "docker has loaded the file"                 loaded
run_phase02
check "the run after that does not"                test "$(restarts)" = 0

echo "deploy-phase02.sh: stopped between step 6's change and the restart"
NO_LIMIT_CONF=${CTK/', "log-opts": {"max-size": "10m"}'/}
deployed "$NO_LIMIT_CONF"; run_phase02 STUB_INTERRUPT=1
check "the run is stopped"                         test "$RC" != 0
check "the limits are in the file"                 json "$CONF" "$LIMITS"
run_phase02
check "the next run exits 0"                       test "$RC" = 0
check "and restarts docker"                        test "$(restarts)" = 1
check "docker has loaded the limits"               loaded
run_phase02
check "the run after that does not"                test "$(restarts)" = 0

echo "deploy-phase02.sh: stopped before the restart, then the host was rebooted"
deployed "$NO_LIMIT_CONF"; run_phase02 STUB_INTERRUPT=1
sleep 1; cp "$CONF" "$STATE/loaded"; date +%s > "$STATE/started"
run_phase02
check "exits 0"                                    test "$RC" = 0
check "no second restart"                          test "$(restarts)" = 0

echo "deploy-phase02.sh: an edit by hand that Docker never loaded"
deployed "$NO_LIMIT_CONF"; printf '%s' "$CTK" > "$CONF"; run_phase02
check "exits 0"                                    test "$RC" = 0
check "docker is restarted"                        test "$(restarts)" = 1
check "and it says why"                            announced "daemon.json was written since it started"
check "docker has loaded the edit"                 loaded

echo "deploy-phase02.sh: daemon.json is a link"
# The time that counts is that of the file it points to.
linked() {   # linked <settings>: as deployed, through a link older than Docker's start
    deployed "$1"; mv "$CONF" "$ETC/real.json"; ln -s real.json "$CONF"
    touch -h -d "@$(($(date +%s) - 2000))" "$CONF"
}
linked "$CTK"; WRITTEN=$(stat -L -c %Y "$CONF"); run_phase02
check "nothing changed: not restarted"             test "$(restarts)" = 0
check "the file keeps its own time"                test "$(stat -L -c %Y "$CONF")" = "$WRITTEN"
check "it is still a link"                         test -L "$CONF"
linked "$NO_LIMIT_CONF"; printf '%s' "$CTK" > "$ETC/real.json"; run_phase02
check "edited by hand: restarted"                  test "$(restarts)" = 1
check "docker has loaded the edit"                 loaded

echo "deploy-phase02.sh: written in the second Docker started, or the one before"
deployed "$CTK"; touch -d "@$(started)" "$CONF"; run_phase02
check "the same second: restarted"                 test "$(restarts)" = 1
deployed "$CTK"; touch -d "@$(($(started) - 1))" "$CONF"; run_phase02
check "a second earlier: not restarted"            test "$(restarts)" = 0

echo "deploy-phase02.sh: systemd gives no start time"
deployed "$CTK"; run_phase02 STUB_NO_START_TIME=1
check "exits 0"                                    test "$RC" = 0
check "docker is restarted"                        test "$(restarts)" = 1
check "and it says why"                            announced "cannot tell whether it has loaded"

echo "deploy-phase02.sh: docker info fails and then answers"
deployed "$CTK"; run_phase02 STUB_INFO_FAILS=2
check "exits 0"                                    test "$RC" = 0
check "no restart"                                 test "$(restarts)" = 0
check "it was asked again"                         test "$(info_calls)" = 3
check "after a wait each time"                     test "$(cat "$STATE/waits")" = $'2\n2'
deployed "$CTK"; echo '{}' > "$STATE/loaded"; run_phase02 STUB_INFO_FAILS=1
check "without the nvidia runtime: restarted"      test "$(restarts)" = 1
check "and it says why"                            announced "no nvidia runtime"

echo "deploy-phase02.sh: docker info never answers"
for how in STUB_INFO_FAILS=99 STUB_INFO_NULL=1; do
    deployed "$CTK"; run_phase02 "$how"
    check "$how: stops"                            test "$RC" = 1
    check "$how: says what did not answer"         has "'sudo docker info' gives no answer, so it was not restarted"
    check "$how: no restart"                       test "$(restarts)" = 0
    check "$how: five tries"                       test "$(info_calls)" = 5
    check "$how: the runtime is not blamed"        lacks "no nvidia runtime"
done

echo "deploy-phase02.sh: a deployed host"
deployed "$CTK"; run_phase02
check "no restart"                                 test "$(restarts)" = 0

echo "deploy-phase02.sh: the owner's settings"
fresh
echo '{"bip": "10.9.0.1/24", "dns": ["9.9.9.9"], "log-opts": {"labels": "a"}, "runtimes": {"other": {"path": "x"}}}' > "$CONF"
run_phase02
check "exits 0"                                    test "$RC" = 0
check "the limits are added"                       json "$CONF" 'd["log-opts"] == {"labels": "a", "max-size": "100m", "max-file": "3"}'
check "the other settings stay"                    json "$CONF" 'd["bip"] == "10.9.0.1/24" and d["dns"] == ["9.9.9.9"] and "other" in d["runtimes"]'
check "the previous version is kept"               test "$(backups)" = 1
check "docker restarts for the new settings"       test "$(restarts)" = 2

echo "deploy-phase02.sh: default-runtime set, no limit (was skipped before)"
fresh; echo '{"default-runtime": "runc"}' > "$CONF"; run_phase02
check "the limits are added"                       json "$CONF" "$LIMITS"
check "the default runtime stays"                  json "$CONF" 'd["default-runtime"] == "runc"'

echo "deploy-phase02.sh: a limit or driver of the owner's"
fresh; echo '{"default-runtime": "nvidia", "log-opts": {"max-size": "10m"}}' > "$CONF"; run_phase02
check "their max-size stays"                       json "$CONF" 'd["log-opts"] == {"max-size": "10m"}'
fresh; echo '{"default-runtime": "nvidia", "log-driver": "journald"}' > "$CONF"; run_phase02
check "journald gets no json-file options"         json "$CONF" 'd["log-driver"] == "journald" and "log-opts" not in d'

fresh; echo '{"default-runtime": "nvidia", "log-driver": ""}' > "$CONF"; run_phase02
check "an empty driver gets the limits"            json "$CONF" "$LIMITS"

echo "deploy-phase02.sh: daemon.json is not valid JSON"
fresh; printf '{"bip": "10.9.0.1/24"}\n{}\n' > "$CONF"; cp "$CONF" "$WORK/before"; run_phase02
check "stops"                                      test "$RC" = 1
check "says so"                                    has "is not valid, so it was left as it is"
check "the file is unchanged"                      cmp -s "$CONF" "$WORK/before"

echo "deploy-phase02.sh: docker does not start with the new file"
fresh; echo '{"bip": "10.9.0.1/24"}' > "$CONF"; run_phase02 STUB_BAD_CONF=1
check "stops"                                      test "$RC" = 1
check "says the old file is back"                  has "the old one was put back"
check "it is"                                      json "$CONF" 'd["bip"] == "10.9.0.1/24" and "log-opts" not in d'
check "docker is started again with it"            test "$(tail -1 "$WORK/log")" = "systemctl restart docker"
check "docker has loaded it"                       loaded

echo "deploy-phase02.sh: the same on a deployed host, where only step 6 restarts"
deployed "$NO_LIMIT_CONF"; cp "$CONF" "$WORK/before"; WRITTEN=$(written); run_phase02 STUB_BAD_CONF=1
check "stops"                                      test "$RC" = 1
check "the old settings are back"                   same_json "$CONF" "$WORK/before"
check "with its old time"                          test "$(written)" = "$WRITTEN"
check "docker runs"                                test ! -e "$STATE/stopped"
check "with the old file"                          loaded
run_phase02
check "the next run exits 0"                       test "$RC" = 0
check "and restarts for step 6 only"               test "$(restarts)" = 1
check "docker has loaded the limits"               loaded

echo "deploy-phase02.sh: docker does not start with the old file either"
deployed "$NO_LIMIT_CONF"; cp "$CONF" "$WORK/before"; run_phase02 STUB_START_FAILS=1
check "stops"                                      test "$RC" = 1
check "the old settings are back all the same"      same_json "$CONF" "$WORK/before"
check "docker was tried twice"                     test "$(restarts)" = 2
run_phase02
check "the next run starts docker"                 announced "it is not running"
check "exits 0"                                    test "$RC" = 0
check "docker has loaded the limits"               loaded

echo "deploy-phase02.sh: containers from before"
fresh; run_phase02 STUB_CONTAINERS=$'/old json-file \n/new json-file 100m'
check "warns about the one without a limit"        has "1 container(s) have no log size limit"
check "names it"                                   grep -qE '⚠.* old$' <<< "$OUT"
run_phase02 STUB_CONTAINERS=$'/a json-file 100m\n/b journald '
check "no warning when all have one"               lacks "no log size limit"

# shellcheck source=../lib/docker-logs.sh
source "$REPO/scripts/lib/docker-logs.sh"
state() { printf '%s' "$1" > "$WORK/s.json"; docker_log_limit_state "$WORK/s.json"; }
echo "docker_log_limit_state"
check "no file"                                    test "$(docker_log_limit_state "$WORK/none.json")" = unlimited
check "empty file"                                 test "$(state '')" = unlimited
check "only log-driver (passed the old check)"     test "$(state '{"log-driver": "json-file"}')" = unlimited
check "max-size"                                   test "$(state '{"log-opts": {"max-size": "100m"}}')" = limited
check "max-size -1 means no limit"                 test "$(state '{"log-opts": {"max-size": "-1"}}')" = unlimited
check "another driver"                             test "$(state '{"log-driver": "local"}')" = limited
check "an empty driver is the default one"         test "$(state '{"log-driver": ""}')" = unlimited
check "an empty max-size is no limit"              test "$(state '{"log-opts": {"max-size": ""}}')" = unlimited
check "broken file"                                test "$(state '{')" = unreadable

echo "containers_without_log_limit"
list() { env PATH="$STUB:$PATH" "$@" bash -c 'source "$0"; containers_without_log_limit' "$REPO/scripts/lib/docker-logs.sh"; }
check "lists only json-file without a limit"       test "$(list STUB_CONTAINERS=$'/a json-file \n/b json-file 5m\n/c json-file -1\n/d local ' | paste -sd' ')" = "a c"
check "no containers"                              test -z "$(list X=1)"
list STUB_DOCKER_DOWN=1 > /dev/null; DOWN_RC=$?
check "docker down is an error, not an empty list" test "$DOWN_RC" = 1

# The block of the two checks that uses all this, run on its own.
echo "the audit and the phase 13 check"
for s in security-hardening-audit validate-phase13; do
    sed -n '/docker_log_limit_state/,/^echo ""$/p' "$REPO/scripts/$s.sh" | sed "s#/etc/docker#$ETC#g" > "$WORK/block.sh"
    block() { # block <daemon.json> [VAR=value]
        fresh; printf '%s' "$1" > "$CONF"; shift
        OUT=$(env PATH="$STUB:$PATH" "$@" bash -ec 'check_pass() { echo "PASS $1"; }; check_warn() { echo "WARN $1"; }
            source "$0"; source "$1"' "$REPO/scripts/lib/docker-logs.sh" "$WORK/block.sh" 2>&1)
    }
    block '{"log-opts": {"max-size": "100m"}}' STUB_CONTAINERS='/a json-file 100m'
    check "$s: all limited passes"                 test "$(grep -c '^PASS ' <<< "$OUT")/$(grep -c '^WARN ' <<< "$OUT")" = 2/0
    block '{"log-driver": "json-file"}' STUB_CONTAINERS='/a json-file '
    check "$s: no limit warns"                     has "WARN Container logs have no size limit"
    check "$s: names the container"                has "WARN 1 container(s) have no log size limit: a"
    block '{' STUB_DOCKER_DOWN=1
    check "$s: unreadable file is not a pass"      has "WARN Log size limit not checked"
    check "$s: docker down is not a pass"          has "WARN Log size limit of the containers not checked"
done

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" = 0 ]
