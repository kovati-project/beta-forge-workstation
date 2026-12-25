#!/usr/bin/env bash
# Test harness for #401: update.sh applies monitoring config changes to the
# running containers.
#
# Runs a copy of the real update.sh in a temporary clone of a temporary git repo
# (real git: the pull and the diff are what is under test), against stub `docker`
# and `curl` on PATH. Nothing touches a Docker daemon or the network. It can NOT
# prove how the real services react to SIGHUP, /-/reload or a restart.
#
# Usage: bash scripts/tests/test-update-monitoring.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; sed 's/^/       | /' "$OUT" | tail -15; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
did()     { grep -qF -- "$1" "$LOG"; }
did_not() { ! grep -qF -- "$1" "$LOG"; }

# ── stubs ─────────────────────────────────────────────────────────────────────
# docker knobs: STUB_CONTAINERS (they exist), STUB_RECREATE (get a new id on
# `up`), STUB_PROMTOOL_FAIL=1, STUB_INIT_FAIL=1; curl: STUB_RELOAD_FAIL=1.
mkdir -p "$WORK/bin"
cat > "$WORK/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
case "$1" in
  ps) for c in ${STUB_CONTAINERS:-}; do echo "$c"; done ;;
  inspect)
    name=${!#}
    case " ${STUB_CONTAINERS:-} " in *" $name "*) ;; *) echo; exit 1 ;; esac
    case "$*" in *State.Status*) echo "${STUB_STATUS:-running}"; exit 0 ;; esac
    cat "$STUB_IDS/$name" 2>/dev/null || echo "id-$name" ;;
  exec) [ -z "${STUB_PROMTOOL_FAIL:-}" ] || { echo "stub: promtool: FAILED" >&2; exit 1; } ;;
  compose)
    case " $* " in
      *" config --services "*)
        printf '%s\n' prometheus grafana dcgm-exporter alertmanager-init-permissions alertmanager ;;
      *" run "*) [ -z "${STUB_INIT_FAIL:-}" ] || exit 1 ;;
      *" up "*)
        for c in ${STUB_RECREATE:-}; do
          case " $* " in *" $c "*) echo "new-$c" > "$STUB_IDS/$c" ;; esac
        done ;;
    esac ;;
esac
exit 0
STUB
cat > "$WORK/bin/curl" <<'STUB'
#!/usr/bin/env bash
echo "curl $*" >> "$STUB_LOG"
[ -z "${STUB_RELOAD_FAIL:-}" ] || { echo "curl: (22) 500" >&2; exit 22; }
STUB
chmod +x "$WORK/bin/docker" "$WORK/bin/curl"

# ── a temporary origin with the files update.sh needs ─────────────────────────
ORIGIN="$WORK/origin"
mkdir -p "$ORIGIN/scripts/lib" "$ORIGIN/docker"
cp "$REAL_ROOT"/scripts/update.sh "$REAL_ROOT"/scripts/init-secrets.sh "$ORIGIN/scripts/"
cp "$REAL_ROOT"/scripts/lib/*.sh "$ORIGIN/scripts/lib/"
cp "$REAL_ROOT"/docker/compose.monitoring.yml "$ORIGIN/docker/"
printf 'scripts/.last-applied-commit\ndocker/.env*\n' > "$ORIGIN/.gitignore"
g() { git -c user.name=test -c user.email=test@example.invalid -c commit.gpgsign=false "$@"; }
g -C "$ORIGIN" init -q
g -C "$ORIGIN" add -A
g -C "$ORIGIN" commit -qm start

ALL_SERVICES="prometheus grafana dcgm-exporter alertmanager"
ALL_CONFIGS="configs/prometheus/prometheus.yml configs/alertmanager/alertmanager.yml
    configs/dcgm/counters.csv configs/grafana/provisioning/dashboard.json"

# run <name> "<files the pull brings>" [VAR=value ...]: a fresh clone that is one
# commit behind, then its update.sh. Sets OUT, LOG, CLONE and RC.
run() {
    local name=$1 files=$2 f
    shift 2
    CLONE="$WORK/$name"
    OUT="$WORK/$name.out"
    LOG="$WORK/$name.log"
    mkdir -p "$WORK/$name.ids"
    : > "$LOG"
    g clone -q "$ORIGIN" "$CLONE"
    printf 'MCP_AUTH_TOKEN=tok-not-a-real-secret\n' > "$CLONE/docker/.env"
    for f in $files; do
        mkdir -p "$ORIGIN/$(dirname "$f")"
        echo "# $name" >> "$ORIGIN/$f"
    done
    g -C "$ORIGIN" add -A
    g -C "$ORIGIN" commit -qm "$name"
    env PATH="$WORK/bin:$PATH" STUB_LOG="$LOG" STUB_IDS="$WORK/$name.ids" \
        STUB_CONTAINERS="$ALL_SERVICES" "$@" \
        bash "$CLONE/scripts/update.sh" > "$OUT" 2>&1
    RC=$?
}
recorded() { [ "$(cat "$CLONE/scripts/.last-applied-commit")" = "$(git -C "$CLONE" rev-parse HEAD)" ]; }
not_recorded() { ! recorded; }

echo "every monitoring config changed, containers kept"
run all "$ALL_CONFIGS"
check "exit 0"                                  [ "$RC" -eq 0 ]
check "the monitoring stack is applied"         did "compose.monitoring.yml up -d"
check "prometheus: checked with promtool"       did "docker exec prometheus promtool check config /etc/prometheus/prometheus.yml"
check "prometheus: SIGHUP"                      did "docker kill -s HUP prometheus"
check "alertmanager: live config updated"       did "run --rm --no-deps alertmanager-init-permissions"
check "alertmanager: /-/reload"                 did "-X POST http://127.0.0.1:9093/-/reload"
check "grafana restarted"                       did "docker restart grafana"
check "dcgm-exporter restarted"                 did "docker restart dcgm-exporter"
check "recorded as applied"                     recorded

echo "only the alert rules changed"
run rules "configs/prometheus/alerts.yml"
check "prometheus: SIGHUP"                      did "docker kill -s HUP prometheus"
check "alertmanager untouched"                  did_not "9093"
check "nothing restarted"                       did_not "docker restart"

echo "only the DCGM counters changed"
run dcgm "configs/dcgm/counters.csv"
check "dcgm-exporter restarted"                 did "docker restart dcgm-exporter"
check "prometheus not reloaded"                 did_not "HUP"

echo "containers recreated by the compose step"
run recreated "$ALL_CONFIGS" STUB_RECREATE="$ALL_SERVICES"
check "exit 0"                                  [ "$RC" -eq 0 ]
check "no SIGHUP"                               did_not "HUP"
check "no restart"                              did_not "docker restart"
check "no reload"                               did_not "/-/reload"

echo "an invalid Prometheus config"
run badprom "configs/prometheus/alerts.yml" STUB_PROMTOOL_FAIL=1
check "exit non-zero"                           [ "$RC" -ne 0 ]
check "no SIGHUP"                               did_not "HUP"
check "not recorded as applied, so retried"     not_recorded
check "says the config is invalid"              grep -q "prometheus: the new config is invalid" "$OUT"

echo "Prometheus is not running, so promtool cannot be run in it"
run promdown "configs/prometheus/alerts.yml" STUB_PROMTOOL_FAIL=1 STUB_STATUS=restarting
check "exit non-zero"                           [ "$RC" -ne 0 ]
check "no SIGHUP"                               did_not "HUP"
check "says it is not running"                  grep -q "prometheus: not running" "$OUT"
check "does not call the config invalid"        bash -c '! grep -q "config is invalid" "$0"' "$OUT"
run badam "configs/alertmanager/alertmanager.yml" STUB_RELOAD_FAIL=1
check "exit non-zero"                           [ "$RC" -ne 0 ]
check "says so"                                 grep -q "alertmanager: reload failed" "$OUT"

echo "the live config cannot be prepared"
run badinit "configs/alertmanager/alertmanager.yml" STUB_INIT_FAIL=1
check "exit non-zero"                           [ "$RC" -ne 0 ]
check "no reload"                               did_not "/-/reload"

echo "monitoring never deployed"
run none "$ALL_CONFIGS" STUB_CONTAINERS=""
check "exit 0"                                  [ "$RC" -eq 0 ]
check "nothing started, signalled or restarted" bash -c '! grep -Eq " up | run |HUP|restart|curl " "$0"' "$LOG"

echo "files nothing reads"
run unread "configs/prometheus/tests/alerts_test.yml configs/alertmanager/README.md"
check "no stack applied"                        grep -q "No compose files changed" "$OUT"

echo "compose file and configs in one pull"
run both "docker/compose.monitoring.yml configs/prometheus/alerts.yml"
check "the stack is applied once"               [ "$(grep -c "Applying compose.monitoring.yml" "$OUT")" -eq 1 ]
check "prometheus: SIGHUP"                      did "docker kill -s HUP prometheus"

echo ""
echo "passed: $PASSES, failed: $FAILS"
[ "$FAILS" -eq 0 ]
