#!/usr/bin/env bash
# Test harness for scripts/healthcheck.sh. Runs the real script against stub
# `curl` / `docker` on PATH, so it needs no Docker daemon, no GPU and no network.
# What it can NOT prove: that the real curl/docker/pg_isready answer the way the
# stubs do, or that the live services expose these endpoints.
#
# Usage: bash scripts/tests/test-healthcheck.sh      (exit 0 = all tests passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "$HERE/.." && pwd)/healthcheck.sh"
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

STUB="$WORK/bin"
mkdir -p "$STUB"
export AK_STUB="$HERE/fixtures/authentik_db.py"
export STUB_AK_ASKED="$WORK/ak-asked" STUB_AK_ANSWERS="$WORK/ak-answers"

# curl stub. Knobs (env):
#   STUB_STATUS_JSON=...      body of GET :8800/status
#   STUB_STATUS_DOWN=1        :8800/status fails (connection refused)
#   STUB_DOWN_PORTS="a b"     every request to these localhost ports fails (000)
#   STUB_N8N, STUB_WEBUI, STUB_DIFY   body of the app's setup status (default: claimed)
#   STUB_SCHEDULE_CODE=200    status of GET :8800/schedule without a key (default 401)
#   STUB_CURL_LOG=file        every requested URL is appended here
#   STUB_OVERSEER_BODY=...    body of GET :3004/health (default: OpenHands reachable)
#   STUB_METRICS=...          body of GET :8800/metrics (default: a backup 2 h ago);
#                             set and empty = the request fails
# Everything else answers 200.
cat > "$STUB/curl" <<'STUBEOF'
#!/usr/bin/env bash
url="" want_code=0 to_file=0
while [ $# -gt 0 ]; do
  case "$1" in
    -w) want_code=1; shift 2 ;;
    -o) to_file=1; shift 2 ;;
    -X|-H|--max-time) shift 2 ;;
    -*) shift ;;
    *) url=$1; shift ;;
  esac
done
echo "$url" >> "${STUB_CURL_LOG:-/dev/null}"
port=${url#*://}; port=${port#*:}; port=${port%%/*}
case "$url" in
  *flows/executor*|*:9080/setup*|*:9080/if/*) echo "$url" >> "${STUB_AK_ASKED:-/dev/null}" ;;
esac
for p in ${STUB_DOWN_PORTS:-}; do
  if [ "$p" = "$port" ]; then [ "$want_code" = 1 ] && printf 000; exit 7; fi
done
case "$url" in
  *:3004/health)
    printf '%s' "${STUB_OVERSEER_BODY:-{\"ok\":true,\"openhands\":true,\"active_tasks\":0\}}"; exit 0 ;;
  */status)
    if [ -n "${STUB_STATUS_DOWN:-}" ]; then exit 7; fi
    printf '%s' "${STUB_STATUS_JSON:-}"; exit 0 ;;
  *:8800/metrics)
    body=${STUB_METRICS-"loadout_backup_data_available 1
loadout_backup_last_run_success 1
loadout_backup_last_run_age_seconds 7200
loadout_backup_last_success_age_seconds 7200"}
    [ -n "$body" ] || exit 7
    printf '%s\n' "$body"; exit 0 ;;
esac
case "$url" in
  *:5678/rest/settings)     body=${STUB_N8N-'{"data":{"userManagement":{"showSetupOnFirstLoad":false}}}'} ;;
  *:3000/api/config)        body=${STUB_WEBUI-'{"status":true,"name":"Open WebUI"}'} ;;
  *:5001/console/api/setup) body=${STUB_DIFY-'{"step":"finished","setup_at":"2026-12-25T00:00:00"}'} ;;
  *:8800/schedule)          printf '%s' "${STUB_SCHEDULE_CODE:-401}"; exit 0 ;;
  *) body="" ;;
esac
[ "$to_file" = 1 ] || [ -z "$body" ] || printf '%s\n' "$body"
[ "$want_code" = 1 ] && printf 200
exit 0
STUBEOF

# docker stub. Knobs (env):
#   STUB_RUNNING="a b"   containers `docker inspect` reports as running
#   STUB_PG_DOWN="a b"   `docker exec <name> pg_isready` fails for these containers
#   STUB_RESTARTING="a b" containers in a crash loop: State.Running is true for them too
#   STUB_UNHEALTHY="a b" running containers whose Docker healthcheck says unhealthy
#   STUB_STARTING="a b"  running containers whose Docker healthcheck is still starting
#   STUB_NO_HEALTH="a b" running containers without a Docker healthcheck
#                        (every other running container reports healthy)
#   STUB_EXITED="a:0 b:1" stopped containers with their exit code
#   STUB_HANG="ps info"  these docker subcommands never answer (all = every one)
#   STUB_HANG_ON="a b"   `docker inspect` of these containers never answers
#   STUB_PS_FAIL=1       `docker ps` fails at once (a stopped Docker)
#   STUB_GONE="a b"      listed by `docker ps`, but gone by the time `docker inspect` asks
#   STUB_HEALTH_FAIL=fail the one `docker inspect` of every container's health fails as a
#                        whole: an error and exit 1; =empty: exit 0 and no output
#   STUB_EXEC_RC=137     `docker exec` ends at once with this status
#   STUB_SLEEP_ON=word   the call of this subcommand or container sleeps 3 s, after
#                        creating STUB_SLEEP_MARK; STUB_CATCHES_INT=1: Ctrl-C then ends
#                        it with a normal exit 130, as the docker CLI does
#   STUB_DOCKER_LOG=file every docker call is appended here
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "$*" >> "${STUB_DOCKER_LOG:-/dev/null}"
for h in ${STUB_HANG:-}; do
  if [ "$h" = all ] || [ "$h" = "$1" ]; then exec sleep 300; fi
done
if [ "$1" = inspect ]; then
  for h in ${STUB_HANG_ON:-}; do [ "${!#}" != "$h" ] || exec sleep 300; done
fi
if [ -n "${STUB_SLEEP_ON:-}" ] && { [ "$1" = "$STUB_SLEEP_ON" ] || [ "${!#}" = "$STUB_SLEEP_ON" ]; }; then
  [ -z "${STUB_CATCHES_INT:-}" ] || trap 'exit 130' INT
  : > "$STUB_SLEEP_MARK"
  sleep 3
  : > "$STUB_SLEEP_MARK.done"   # not reached when Ctrl-C gets to this call
fi
[ "$1" != exec ] || [ -z "${STUB_EXEC_RC:-}" ] || exit "$STUB_EXEC_RC"
case "$1" in
  ps)
    [ -z "${STUB_PS_FAIL:-}" ] || exit 1
    # `docker ps --format {{.Names}}`: the running containers, crash loops included
    case "$*" in
      *--format*) for r in ${STUB_RUNNING:-} ${STUB_RESTARTING:-} ${STUB_GONE:-}; do echo "$r"; done ;;
    esac ;;
  info) echo "Server Version: stub" ;;
  compose) echo "Docker Compose version stub" ;;
  inspect)
    health_of() {
      local r
      for r in ${STUB_NO_HEALTH:-}; do [ "$r" = "$1" ] && return 0; done
      for r in ${STUB_UNHEALTHY:-}; do [ "$r" = "$1" ] && { echo unhealthy; return 0; }; done
      for r in ${STUB_STARTING:-}; do [ "$r" = "$1" ] && { echo starting; return 0; }; done
      for r in ${STUB_RUNNING:-}; do [ "$r" = "$1" ] && { echo healthy; return 0; }; done
      return 1
    }
    # `docker inspect -f '{{.Name}} <health>' a b ...`: a line for each, "/name status"
    if [ "$2" = -f ] && [[ "$3" == "{{.Name}} "* ]]; then
      case "${STUB_HEALTH_FAIL:-}" in
        fail) echo "Error response from daemon: stub failure" >&2; exit 1 ;;
        empty) exit 0 ;;
      esac
      rc=0
      shift 3
      for c in "$@"; do
        if h=$(health_of "$c"); then echo "/$c $h"
        else echo "Error: No such object: $c" >&2; rc=1; fi
      done
      exit "$rc"
    fi
    c=${!#}
    for e in ${STUB_EXITED:-}; do
      if [ "${e%:*}" = "$c" ]; then
        case "$*" in
          *State.ExitCode*) echo "exited ${e#*:}" ;;
          *State.Status*) echo exited ;;
          *) echo false ;;
        esac
        exit 0
      fi
    done
    case "$*" in
      *Health*) health_of "$c" && exit 0 ;;
    esac
    up=true; loop=true
    case "$*" in *State.Status*) up=running; loop=restarting ;; esac
    for r in ${STUB_RESTARTING:-}; do [ "$r" = "$c" ] && { echo "$loop"; exit 0; }; done
    for r in ${STUB_RUNNING:-}; do [ "$r" = "$c" ] && { echo "$up"; exit 0; }; done
    echo "Error: No such object: $c" >&2; exit 1 ;;
  exec)
    # Authentik's database: STUB_AK_LAYOUT, STUB_AK_CASE, or a fault by STUB_AK_DB
    if [ "$4 $5" = "authentik-postgres psql" ]; then
      case "${STUB_AK_DB:-}" in
        down) exit 2 ;;
        hang) exec sleep 300 ;;
        cancel)   # what psql does when statement_timeout ends the query
          case "$*" in
            *to_regclass*) ;;
            *) echo "ERROR:  canceling statement due to statement timeout" >&2; exit 1 ;;
          esac ;;
        half) case "$*" in *to_regclass*) ;; *) echo open; exit 2 ;; esac ;;
        twice) case "$*" in *to_regclass*) ;; *) printf 'open\nopen\n'; exit 0 ;; esac ;;
        other) case "$*" in *to_regclass*) ;; *) echo t; exit 0 ;; esac ;;
        odd-layout) case "$*" in *to_regclass*) echo "device users; /setup" ;; *) echo open ;; esac
          exit 0 ;;
      esac
      exec python3 -I -B "$AK_STUB" "$@"
    fi
    if [ "$3" = pg_isready ]; then
      for d in ${STUB_PG_DOWN:-}; do
        if [ "$d" = "$2" ]; then echo "/var/run/postgresql:5432 - no response"; exit 2; fi
      done
      echo "/var/run/postgresql:5432 - accepting connections"; exit 0
    fi
    echo "stub docker: unhandled: $*" >&2; exit 99 ;;
  *) echo "stub docker: unhandled: $*" >&2; exit 99 ;;
esac
STUBEOF
# nvidia-smi stub. STUB_PERSIST=Disabled makes every GPU report that persistence mode;
# STUB_ECC holds the uncorrected ECC count of each GPU (default: 0 0 0 0), STUB_ECC=fail
# makes that query fail the way nvidia-smi does for a field it does not know.
# The GPU summary query is answered field by field: 1000 MiB used, 23000 free, 24000 total.
cat > "$STUB/nvidia-smi" <<'STUBEOF'
#!/usr/bin/env bash
case "$*" in
  *--query-gpu=index,name,*)
    fields=""
    for a in "$@"; do case "$a" in --query-gpu=*) fields=${a#*=} ;; esac; done
    echo "$fields" | sed 's/index/0/; s/name/Stub GPU/; s/temperature.gpu/40/; s/utilization.gpu/5/
        s/memory.used/1000/; s/memory.free/23000/; s/memory.total/24000/; s/,/, /g' ;;
  *persistence_mode*) for i in 0 1 2 3; do echo "${STUB_PERSIST:-Enabled}"; done ;;
  *index,ecc.errors.uncorrected.volatile.total*)
    if [ "${STUB_ECC:-}" = fail ]; then echo 'Field "ecc" is not a valid field to query.'; exit 2; fi
    i=0; for n in ${STUB_ECC:-0 0 0 0}; do echo "$i, $n"; i=$((i + 1)); done ;;
  *) : ;;
esac
STUBEOF
# systemctl stub, for the backup timer. STUB_TIMER_LOAD (default loaded; set and empty =
# systemd cannot be reached), STUB_TIMER_STATE (default active).
cat > "$STUB/systemctl" <<'STUBEOF'
#!/usr/bin/env bash
case "$1" in
  show)
    load=${STUB_TIMER_LOAD-loaded}
    [ -n "$load" ] || { echo "Failed to connect to bus" >&2; exit 1; }
    echo "$load" ;;
  is-active)
    state=${STUB_TIMER_STATE:-active}
    echo "$state"; [ "$state" = active ] || exit 3 ;;
  *) echo "stub systemctl: unhandled: $*" >&2; exit 99 ;;
esac
STUBEOF
# df stub, for the data volume: sizes in KiB blocks. STUB_DF="total used available"
# (default: 40 % used). Use% is df's own: used of what is used or available.
cat > "$STUB/df" <<'STUBEOF'
#!/usr/bin/env bash
read -r total used avail <<<"${STUB_DF:-100000000 40000000 55000000}"
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/stub $total $used $avail $(( (100 * used + used + avail - 1) / (used + avail) ))% /data"
STUBEOF
# free stub: 512 GiB used of 1 TiB, which `-h` prints in different units.
cat > "$STUB/free" <<'STUBEOF'
#!/usr/bin/env bash
echo "               total        used        free"
if [[ "$1" == -b ]]; then echo "Mem:  1099511627776  549755813888  549755813888"
else echo "Mem:           1.0Ti       512Gi       512Gi"; fi
STUBEOF
chmod +x "$STUB/curl" "$STUB/docker" "$STUB/nvidia-smi" "$STUB/systemctl" "$STUB/df" "$STUB/free"

# Containers the always-on checks look at.
ALWAYS_ON="authentik-postgres authentik-redis authentik-worker dcgm-exporter mcp-filesystem mcp-fetch mcp-browser mcp-relay mcp-egress"
HUIHUI_RUN="$ALWAYS_ON vllm-huihui-fp8 vllm-huihui-coder-fp8 vllm-embed"
HUIHUI_JSON='{"active_profile":"inference-huihui-fp8-dual","switching":false,"running_services":["vllm-huihui-fp8","vllm-huihui-coder-fp8","vllm-embed"],"last_error":null}'

# Never this host's own update record or deployed Caddyfile.
NO_RECORD="$WORK/no-record"
NO_CADDYFILE="$WORK/no-Caddyfile"
# run_hc VAR=val...: run the real script in a clean env; output in $WORK/out, URLs in $WORK/curl.log
run_hc() {
    : > "$WORK/curl.log"
    # DISABLED_SERVICES= : never the repo's own docker/.env
    env PATH="$STUB:$PATH" STUB_CURL_LOG="$WORK/curl.log" WORKSTATION_HOST=test.invalid DISABLED_SERVICES= \
        UPDATE_STATE_FILE="$NO_RECORD" CADDYFILE="$NO_CADDYFILE" STORAGE_ROOT="$WORK/storage" "$@" bash "$SCRIPT" > "$WORK/out" 2>&1
    return $?
}
probed() { grep -q "$1" "$WORK/curl.log"; }
not_probed() { ! grep -q "$1" "$WORK/curl.log"; }
said() { grep -q -- "$1" "$WORK/out"; }

echo "healthcheck.sh"

# 1. Huihui FP8 loadout, everything healthy: passes, probes :8004/:8005/:8003, never :8002/:8014/:8015
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "huihui loadout healthy: exit 0" test "$rc" -eq 0
check "huihui: probes vllm-huihui-fp8 :8004" probed "localhost:8004/health"
check "huihui: probes vllm-huihui-coder-fp8 :8005" probed "localhost:8005/health"
check "huihui: probes vllm-embed :8003" probed "localhost:8003/health"
check "huihui: does not demand vllm-4gpu :8002" not_probed "localhost:8002"
check "huihui fp8: does not probe the bf16 ports :8014/:8015" not_probed "localhost:801[45]"
check "huihui: reports the active profile" said "huihui"

# 2. A running vLLM service that stopped answering fails
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOWN_PORTS="8005"
rc=$?
check "huihui-coder down: exit non-zero" test "$rc" -ne 0
check "huihui-coder down: named in output" said "vllm-huihui-coder"

# 3. Postgres down fails (the old HTTP-000 check passed here)
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_PG_DOWN="postgres" STUB_DOWN_PORTS="5432"
rc=$?
check "postgres down: exit non-zero" test "$rc" -ne 0
check "postgres down: pg_isready failure reported" said "PostgreSQL (pg_isready)"

# 4. /status unreachable: its own failure, GPU services skipped, vllm-embed still checked
run_hc STUB_RUNNING="$ALWAYS_ON vllm-embed" STUB_STATUS_DOWN=1
rc=$?
check "/status unreachable: exit non-zero" test "$rc" -ne 0
check "/status unreachable: reported as its own failure" said "/status unreachable"
check "/status unreachable: no hard-coded :8002 probe" not_probed "localhost:8002"
check "/status unreachable: running vllm-embed still checked" probed "localhost:8003/health"

# 5. Default loadout lists vllm-4gpu: :8002 is required there
run_hc STUB_RUNNING="$ALWAYS_ON vllm-4gpu vllm-embed" \
    STUB_STATUS_JSON='{"active_profile":"default","running_services":["vllm-4gpu","vllm-embed"]}' \
    STUB_DOWN_PORTS="8002"
rc=$?
check "default loadout, vllm-4gpu down: exit non-zero" test "$rc" -ne 0

# 6. A running optional service that is unhealthy fails (old code said "not running")
run_hc STUB_RUNNING="$HUIHUI_RUN whisper" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOWN_PORTS="9099"
rc=$?
check "running whisper unhealthy: exit non-zero" test "$rc" -ne 0

# 7. Piper is probed with GET /health on :5000 (piper-openai has no /api/synthesize)
run_hc STUB_RUNNING="$HUIHUI_RUN piper-openai" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "piper healthy: exit 0" test "$rc" -eq 0
check "piper: probes :5000/health" probed "localhost:5000/health"
check "piper: does not probe /api/synthesize" not_probed "api/synthesize"
run_hc STUB_RUNNING="$HUIHUI_RUN piper-openai" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOWN_PORTS="5000"
rc=$?
check "piper unhealthy: exit non-zero" test "$rc" -ne 0

# 8. bf16 Huihui loadouts moved to :8014/:8015 (8004/8005 are the FP8 services)
run_hc STUB_RUNNING="$ALWAYS_ON vllm-huihui vllm-embed" \
    STUB_STATUS_JSON='{"active_profile":"inference-huihui-4gpu","switching":false,"running_services":["vllm-huihui","vllm-embed"],"last_error":null}'
rc=$?
check "bf16 huihui healthy: exit 0" test "$rc" -eq 0
check "bf16 huihui: probes :8014" probed "localhost:8014/health"
check "bf16 huihui: does not probe :8004" not_probed "localhost:8004"
run_hc STUB_RUNNING="$ALWAYS_ON vllm-huihui-coder vllm-embed" \
    STUB_STATUS_JSON='{"active_profile":"inference-huihui-coder-4gpu","running_services":["vllm-huihui-coder","vllm-embed"],"last_error":null}' \
    STUB_DOWN_PORTS="8015"
rc=$?
check "bf16 huihui-coder down on :8015: exit non-zero" test "$rc" -ne 0

# 9. A failed switch: empty running_services AND last_error set -> failure
FAILED_JSON='{"active_profile":null,"switching":false,"last_switched":null,"running_services":[],"last_error":"Switch to \"inference-huihui-4gpu\" failed: compose up exited 1"}'
run_hc STUB_RUNNING="$ALWAYS_ON" STUB_STATUS_JSON="$FAILED_JSON"
rc=$?
check "failed switch (last_error set): exit non-zero" test "$rc" -ne 0
check "failed switch: the error is reported" said "compose up exited 1"
# ... while a deliberate stop (empty services, last_error null) is only a warning
run_hc STUB_RUNNING="$ALWAYS_ON" \
    STUB_STATUS_JSON='{"active_profile":null,"switching":false,"running_services":[],"last_error":null}'
rc=$?
check "no active loadout, no error: exit 0" test "$rc" -eq 0
check "no active loadout: warns" said "no running services"
# last_error set while services run (e.g. a partial stop failure) also fails
run_hc STUB_RUNNING="$HUIHUI_RUN" \
    STUB_STATUS_JSON='{"active_profile":"inference-huihui-fp8-dual","running_services":["vllm-huihui-fp8","vllm-huihui-coder-fp8","vllm-embed"],"last_error":"Stop failed: x"}'
rc=$?
check "last_error with services running: exit non-zero" test "$rc" -ne 0
# an older manager without the key is not a failure
run_hc STUB_RUNNING="$HUIHUI_RUN" \
    STUB_STATUS_JSON='{"active_profile":"inference-huihui-fp8-dual","running_services":["vllm-huihui-fp8","vllm-huihui-coder-fp8","vllm-embed"]}'
rc=$?
check "status without last_error key: exit 0" test "$rc" -eq 0
run_hc STUB_RUNNING="$HUIHUI_RUN" \
    STUB_STATUS_JSON='{"active_profile":"inference-huihui-fp8-dual","switching":true,"running_services":["vllm-huihui-fp8","vllm-huihui-coder-fp8","vllm-embed"],"last_error":null}'
rc=$?
check "switch in progress: exit 0 with a warning" test "$rc" -eq 0
check "switch in progress: warns" said "switch is in progress"

# 10. Postgres instances other than storage
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_PG_DOWN="authentik-postgres"
rc=$?
check "authentik-postgres not accepting connections: exit non-zero" test "$rc" -ne 0
check "authentik-postgres failure is named" said "Authentik PostgreSQL"
run_hc STUB_RUNNING="$HUIHUI_RUN dify-db" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "dify-db running and healthy: exit 0" test "$rc" -eq 0
run_hc STUB_RUNNING="$HUIHUI_RUN dify-db" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_PG_DOWN="dify-db"
rc=$?
check "dify-db running but not accepting connections: exit non-zero" test "$rc" -ne 0
check "dify-db failure is named" said "Dify PostgreSQL"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "dify-db absent: skipped, exit 0" test "$rc" -eq 0

# 11. GPU persistence mode: a warning (not a failure) when any GPU has it off
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "persistence Enabled: exit 0, no persistence warning" bash -c '[ "$1" -eq 0 ] && ! grep -q "Persistence mode is not Enabled" "$2"' _ "$rc" "$WORK/out"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_PERSIST=Disabled
rc=$?
check "persistence Disabled: warns" said "Persistence mode is not Enabled"
check "persistence Disabled: names the fix" said "enable-gpu-persistence.sh"
check "persistence Disabled: still exit 0 (warning only)" test "$rc" -eq 0

# Uncorrected ECC errors: a warning that names the card
ecc() { run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_ECC="$1"; }
warnings() { sed -n 's/.*[^0-9]\([0-9]*\) warning(s).*/\1/p' "$WORK/out" | tail -n 1; }
ecc "0 0 0 0"
none=$(warnings)
check "no ECC errors: nothing said" bash -c '! grep -q "ECC" "$0"' "$WORK/out"
ecc "0 12 0 1"
rc=$?
check "ECC errors: names each card and its count" said "Uncorrected ECC errors (GPU1: 12, GPU3: 1)"
check "ECC errors: one more warning" test "$(warnings)" = "$(( ${none:-0} + 1 ))"
check "ECC errors: still exit 0 (warning only)" test "$rc" -eq 0
ecc "[N/A] [N/A] [N/A] [N/A]"
check "ECC off on the cards: nothing said" bash -c '! grep -q "ECC" "$0"' "$WORK/out"
ecc fail
rc=$?
check "the ECC query fails: nothing said, the check goes on" \
    bash -c '[ "$1" -eq 0 ] && ! grep -q "ECC" "$2" && grep -q "Active Loadout Profile" "$2"' _ "$rc" "$WORK/out"

# 12. Caddy (#291): skipped when not running, probed over HTTPS when running
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "caddy not running: skipped, exit 0" bash -c '[ "$1" -eq 0 ] && grep -q "Caddy (not running)" "$2"' _ "$rc" "$WORK/out"
check "caddy not running: not probed" not_probed "localhost:443"
run_hc STUB_RUNNING="$HUIHUI_RUN caddy" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "caddy running and healthy: exit 0" test "$rc" -eq 0
check "caddy running: /.health probed" probed "https://localhost:443/.health"
run_hc STUB_RUNNING="$HUIHUI_RUN caddy" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOWN_PORTS="443"
rc=$?
check "caddy running but /.health fails: exit non-zero" test "$rc" -ne 0
check "caddy failure is named" said "Caddy (https://localhost/.health)"

# 13. Opted-out optional services (#385) are not required
NO_MCP="authentik-postgres authentik-redis authentik-worker dcgm-exporter vllm-huihui-fp8 vllm-huihui-coder-fp8 vllm-embed"
run_hc STUB_RUNNING="$NO_MCP" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "no setting, MCP not running: exit non-zero (as before)" test "$rc" -ne 0
run_hc STUB_RUNNING="$NO_MCP" STUB_STATUS_JSON="$HUIHUI_JSON" DISABLED_SERVICES="mcp-filesystem,mcp-fetch,mcp-browser"
rc=$?
check "MCP disabled and not running: exit 0" test "$rc" -eq 0
check "MCP disabled: says so" said "MCP Filesystem Server (disabled)"
run_hc STUB_RUNNING="$NO_MCP" STUB_STATUS_JSON="$HUIHUI_JSON" DISABLED_SERVICES="mcp-fetch"
rc=$?
check "only mcp-fetch disabled: mcp-filesystem is still required" test "$rc" -ne 0
run_hc STUB_RUNNING="$NO_MCP mcp-filesystem mcp-fetch mcp-relay mcp-egress" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "mcp-browser not running: exit non-zero" test "$rc" -ne 0
check "mcp-browser not running: named" said "✗.*MCP Browser Server"
run_hc STUB_RUNNING="$NO_MCP mcp-filesystem mcp-fetch mcp-relay mcp-egress" STUB_STATUS_JSON="$HUIHUI_JSON" \
    DISABLED_SERVICES="mcp-browser"
rc=$?
check "mcp-browser disabled and not running: exit 0, says so" \
    bash -c '[ "$1" -eq 0 ] && grep -q "MCP Browser Server (disabled)" "$2"' _ "$rc" "$WORK/out"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" DISABLED_SERVICES="mcp-filesystem mcp-fetch mcp-browser"
rc=$?
check "disabled but running: still shown as checked" bash -c '[ "$1" -eq 0 ] && ! grep -q "(disabled)" "$2"' _ "$rc" "$WORK/out"
# mcp-fetch and mcp-browser are of no use without the two around them (#68)
run_hc STUB_RUNNING="${HUIHUI_RUN/ mcp-relay/}" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "mcp-fetch without mcp-relay: exit non-zero" test "$rc" -ne 0
run_hc STUB_RUNNING="$NO_MCP mcp-filesystem" STUB_STATUS_JSON="$HUIHUI_JSON" DISABLED_SERVICES="mcp-fetch mcp-browser"
rc=$?
check "neither fetch nor browser runs: the two are not required" test "$rc" -eq 0

# A service of the loadout that was opted out after it started is only required
# while it runs.
run_hc STUB_RUNNING="$ALWAYS_ON vllm-huihui-coder-fp8 vllm-embed" STUB_STATUS_JSON="$HUIHUI_JSON" \
    STUB_DOWN_PORTS="8004" DISABLED_SERVICES="vllm-huihui-fp8"
rc=$?
check "opted-out loadout service, not running: exit 0" test "$rc" -eq 0
check "opted-out loadout service: says so" said "vllm-huihui-fp8 (disabled)"
check "opted-out loadout service: not probed" not_probed "localhost:8004"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" \
    STUB_DOWN_PORTS="8004" DISABLED_SERVICES="vllm-huihui-fp8"
rc=$?
check "opted-out loadout service still running and down: exit non-zero" test "$rc" -ne 0

# Label Studio opted out (#24): "disabled", not "not running", and no failure or
# warning, also when the active loadout lists it.
warn_line() { grep -o '[0-9]* warning(s)' "$WORK/out" || echo "0 warning(s)"; }
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
base_warn=$(warn_line)
check "label-studio not running, not disabled: says not running" said "Label Studio (not running)"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" DISABLED_SERVICES="label-studio" STUB_DOWN_PORTS="8081"
rc=$?
check "label-studio disabled: exit 0" test "$rc" -eq 0
check "label-studio disabled: says disabled" said "Label Studio (disabled)"
check "label-studio disabled: not probed" not_probed "localhost:8081"
check "label-studio disabled: no extra warning" test "$(warn_line)" = "$base_warn"
LS_JSON='{"active_profile":"training-lora-image","switching":false,"running_services":["kohya","label-studio"],"last_error":null}'
run_hc STUB_RUNNING="$ALWAYS_ON kohya" STUB_STATUS_JSON="$LS_JSON" DISABLED_SERVICES="label-studio" STUB_DOWN_PORTS="8081"
rc=$?
check "label-studio disabled, in the active loadout: exit 0" test "$rc" -eq 0
check "label-studio disabled, in the active loadout: says disabled" said "label-studio (disabled)"
run_hc STUB_RUNNING="$HUIHUI_RUN label-studio" STUB_STATUS_JSON="$HUIHUI_JSON" DISABLED_SERVICES="label-studio" STUB_DOWN_PORTS="8081"
rc=$?
check "label-studio disabled but running and down: exit non-zero" test "$rc" -ne 0

# 14. Apps without an owner, and a Loadout API without a key (#579): warnings
echo "owner accounts and API access"
APPS="$HUIHUI_RUN authentik n8n open-webui dify-api dify-worker dify-beat dify-plugin-daemon dify-ssrf-proxy dify-redis dify-sandbox loadout-manager"
hc_apps() { run_hc STUB_RUNNING="$APPS" STUB_STATUS_JSON="$HUIHUI_JSON" "$@"; }
hc_apps
rc=$?
check "all claimed: exit 0" test "$rc" -eq 0
for a in "Authentik has an owner" "n8n has an owner" "Open WebUI has an owner" "Dify has an owner" "API needs a key"; do
    check "all claimed: $a" said "$a"
done
check "all claimed: only the deploy-stamp warning at most" bash -c '! grep -qE "([2-9]|[0-9]{2,}) warning" "$0"' "$WORK/out"
check "all claimed: no fix line" bash -c '! grep -q "fix: docs/troubleshooting" "$0"' "$WORK/out"

hc_apps STUB_N8N='{"data": {"userManagement": {"showSetupOnFirstLoad": true}}}' \
    STUB_WEBUI='{"onboarding":true,"status":true}' STUB_DIFY='{"step":"not_started","setup_at":null}' STUB_SCHEDULE_CODE=200
rc=$?
check "unclaimed: a warning, still exit 0" test "$rc" -eq 0
for a in n8n "Open WebUI" Dify; do check "unclaimed: $a named" said "$a: has no owner account yet"; done
check "unclaimed: Dify's line mentions its setup password" said "Dify: .*unless DIFY_INIT_PASSWORD was set"
check "open API: named" said "API: answers without a key"
check "unclaimed: points to the fix" said "fix: docs/troubleshooting-runbook.md"
check "unclaimed: repeated at the end" \
    bash -c 'tail -n 6 "$0" | grep -q "anyone who reaches it: n8n, Open WebUI, Dify, Loadout Manager API"' "$WORK/out"
section=$(sed -n 's/^FIRST_OWNER_DOC=.*, \\"\(.*\)\\""$/\1/p' "$HERE/../lib/first-owner.sh")
check "the section it points to exists" grep -qx "### $section" "$HERE/../../docs/troubleshooting-runbook.md"

hc_apps STUB_N8N='<html>starting</html>' STUB_WEBUI='{}' STUB_DIFY='' STUB_SCHEDULE_CODE=500
for a in n8n "Open WebUI" Dify; do check "unexpected answer: $a is unknown, not fine" said "$a: cannot tell"; done
check "unexpected answer: the API is unknown, not fine" said "API: cannot tell whether it needs a key (HTTP 500"
check "unexpected answer: not reported as open" bash -c '! grep -q "Open to anyone" "$0"' "$WORK/out"

# the schedule file cannot be read: the route answers, so no key was asked for
hc_apps STUB_SCHEDULE_CODE=503
check "open API with an unreadable schedule: still named as open" said "API: answers without a key"

hc_apps STUB_DOWN_PORTS="5678 3000 5001 8800"
for a in n8n "Open WebUI" Dify "Loadout Manager API"; do
    check "unreachable: $a is unknown, not fine" said "$a: cannot tell .*HTTP 000"
done

run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_AK_CASE=open STUB_DOCKER_LOG="$WORK/ak-docker.log"
rc=$?
check "not running: skipped" said "Dify (not running)"
check "not running: Authentik skipped" said "Authentik (not running)"
check "not running: not asked" not_probed "rest/settings\|api/config\|console/api/setup\|8800/schedule"
check "not running: database not asked" bash -c '! grep -q "authentik-postgres psql" "$0"' "$WORK/ak-docker.log"
check "not running: exit 0" test "$rc" -eq 0

# Authentik is asked through its database, in the table layout of each release
akrow() {   # akrow LAYOUT CASE [VAR=VALUE...]: the row of the check, from the library alone
    env PATH="$STUB:$PATH" STUB_RUNNING=authentik WORKSTATION_HOST=test.invalid \
        STUB_AK_LAYOUT="$1" STUB_AK_CASE="$2" "${@:3}" bash -c 'set -euo pipefail
            source "$0/docker-limit.sh"; source "$0/first-owner.sh"; _first_owner_authentik' "$HERE/../lib" 2>&1
}
ak_is() {   # ak_is DESCRIPTION EXPECTED-ROW akrow-arguments...
    local got
    got=$(akrow "${@:3}")
    check "$1" test "$got" = "$2"
}
AK_OK="ok|Authentik|has an owner account"
AK_CANNOT="unknown|Authentik|cannot tell whether it has an owner (no clear answer from its database)"
AK_OPEN="open|Authentik|has no owner account yet: create it at http://test.invalid:9080"
for layout in 2025.12 2026.2 2026.8 2026.11 moving; do
    case "$layout" in 2025.12|2026.2) page=/if/flow/initial-setup/ ;; *) page=/setup ;; esac
    for c in owned owned-never-signed-in akadmin-unused akadmin-off akadmin-gone; do
        ak_is "$layout, $c: has an owner" "$AK_OK" "$layout" "$c"
    done
    for c in open open-old-admin; do
        ak_is "$layout, $c: no owner, page of that release" "$AK_OPEN$page" "$layout" "$c"
    done
    for c in nobody akadmin-off-alone akadmin-signed-in member other-signs-in-elsewhere external \
            service-password; do
        ak_is "$layout, $c: cannot tell" "$AK_CANNOT" "$layout" "$c"
    done
done
ak_is "an empty password counts as none" "$AK_OPEN/if/flow/initial-setup/" 2025.12 open-empty
for fault in down cancel half twice other odd-layout; do
    ak_is "database answer '$fault': cannot tell" "$AK_CANNOT" 2025.12 open STUB_AK_DB="$fault"
done

# Both queries carry a time limit of their own
: > "$WORK/ak-docker.log"
akrow 2025.12 owned STUB_DOCKER_LOG="$WORK/ak-docker.log" >/dev/null
check "both queries have a statement timeout" test "$(grep -c \
    '^exec -e PGOPTIONS=-c statement_timeout=5000 authentik-postgres psql ' "$WORK/ak-docker.log")" = 2
# A psql that does not return ends that call, not the run: before the limit of the others
ak_started=$SECONDS
ak_is "a psql that hangs: cannot tell, after 10 s" "$AK_CANNOT" 2025.12 open STUB_AK_DB=hang
check "...not after the 30 s of another docker call" test $(( SECONDS - ak_started )) -lt 25

# A query that is cancelled or does not return: the row is a warning and the rest runs on
for setup in STUB_AK_DB=cancel "STUB_AK_DB=hang DOCKER_CALL_TIMEOUT=5"; do
    read -ra knobs <<<"$setup"
    hc_apps STUB_AK_CASE=open "${knobs[@]}"
    rc=$?
    check "$setup: exit 0" test "$rc" -eq 0
    check "$setup: cannot tell" said "Authentik: cannot tell whether it has an owner"
    check "$setup: the later apps are still asked" said "Dify has an owner"
    check "$setup: the backups are still checked" said "Last backup succeeded"
    check "$setup: the summary is there" said "All services healthy"
    check "$setup: Docker is not called hung" bash -c '! grep -q "Docker does not answer" "$0"' "$WORK/out"
done

hc_apps STUB_AK_CASE=owned
rc=$?
check "owned: exit 0" test "$rc" -eq 0
check "owned: has an owner" said "Authentik has an owner account"
check "owned: not called without one" bash -c '! grep -q "Authentik.*no owner\|Authentik: cannot" "$0"' "$WORK/out"

# Without an owner it is a failure, naming the page of that release
ak_open() {   # ak_open LAYOUT PAGE
    hc_apps STUB_AK_LAYOUT="$1" STUB_AK_CASE=open
    rc=$?
    check "$1 open: exit non-zero" test "$rc" -ne 0
    check "$1 open: names the page" said "Authentik: has no owner account yet: create it at http://test.invalid:9080$2\$"
    check "$1 open: the one failed check" said "healthy, 1 failed)"
    check "$1 open: points to the fix" said "fix: docs/troubleshooting-runbook.md"
    check "$1 open: repeated at the end" \
        bash -c 'tail -n 8 "$0" | grep -q "Authentik has no owner account yet (see Owner Accounts"' "$WORK/out"
    check "$1 open: only its own lines" bash -c '! grep -q "Open to anyone\|Authentik: whoever\|Authentik has an owner" "$0"' "$WORK/out"
}
ak_open 2025.12 /if/flow/initial-setup/
ak_open 2026.11 /setup
hc_apps STUB_AK_CASE=open STUB_N8N='{"data":{"userManagement":{"showSetupOnFirstLoad":true}}}'
check "with another app unclaimed: that one is still a warning" said "n8n: has no owner account yet"
check "with another app unclaimed: still one failure" said "healthy, 1 failed)"
check "with another app unclaimed: the two end lines apart" said "anyone who reaches it: n8n (see"

# Whatever cannot be told is a warning: never a failure, never "has an owner"
for setup in STUB_AK_CASE=member STUB_AK_DB=down; do
    hc_apps STUB_AK_CASE=open "$setup"
    rc=$?
    check "$setup: exit 0" test "$rc" -eq 0
    check "$setup: cannot tell" said "Authentik: cannot tell whether it has an owner (no clear answer"
    check "$setup: neither answer claimed" bash -c '! grep -q "Authentik.*no owner\|Authentik has an owner" "$0"' "$WORK/out"
    check "$setup: counted as a warning" said "2 warning(s)"   # and no deploy stamp
done
check "no password or hash comes out of a query" bash -c '[ -s "$0" ] && ! grep -q "HASHMARK\|pbkdf2" "$0"' "$WORK/ak-answers"
check "no request to Authentik's setup pages" test ! -s "$WORK/ak-asked"
# The tables were read in the source of the releases up to 2026.11.1. When the tag moves:
# check that they still hold the passwords and group members, then change the tag here.
check "Authentik is still the version its tables were checked for" \
    grep -qF 'AUTHENTIK_TAG:-2025.2.4}' "$HERE/../../docker/compose.auth.yml"
# Open WebUI is "claimed" when "onboarding" is missing, checked in its source at this tag.
# When the tag moves: check that /api/config still has it, then change the tag here.
check "Open WebUI is still the version its answer was checked for" \
    grep -qF 'OPEN_WEBUI_TAG:-v0.13.5}' "$HERE/../../docker/compose.webui.yml"
# the route it asks must be one that needs a key
check "GET /schedule is not an open route" bash -c 'o=$(sed -n "/^OPEN_PATHS/,/^BOOTSTRAP_PATH/p" "$0"); [ -n "$o" ] && ! grep -q "\"/schedule\"" <<<"$o"' \
    "$HERE/../../loadout-manager/api/access.py"

# 15. The nightly backup (#578): result and age from /metrics, the timer from systemctl
echo "backups"
# metrics DATA [LAST_RUN_SUCCESS RUN_AGE [SUCCESS_AGE]]
metrics() {
    printf 'loadout_manager_up 1\nloadout_backup_data_available %s\n' "$1"
    [ $# -lt 3 ] || printf 'loadout_backup_last_run_success %s\nloadout_backup_last_run_age_seconds %s\n' "$2" "$3"
    [ $# -lt 4 ] || printf 'loadout_backup_last_success_age_seconds %s\n' "$4"
}
backup_hc() { run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" "$@"; rc=$?; }
warned_only() { [ "$rc" -eq 0 ] && said "2 warning(s)"; }   # and no deploy stamp
failed() { [ "$rc" -ne 0 ]; }

backup_hc
check "recent success, timer active: exit 0" test "$rc" -eq 0
check "reports the result and age"         said "Last backup succeeded (2 h ago)"
check "reports the timer"                  said "ai-workstation-backup.timer is active"
check "no overdue line"                    bash -c '! grep -q "overdue" "$0"' "$WORK/out"

backup_hc STUB_METRICS="$(metrics 1 0 3600 90000)"
check "last run failed: exit non-zero" failed
check "last run failed: says so with its age" said "Last backup failed (1 h ago)"
check "last run failed: age of the last success" said "last successful run 25 h ago"
check "last run failed: not overdue yet" bash -c '! grep -q "overdue" "$0"' "$WORK/out"

backup_hc STUB_METRICS="$(metrics 1 1 93600 93600)"
check "26 h since success: not overdue, exit 0" test "$rc" -eq 0
backup_hc STUB_METRICS="$(metrics 1 1 93601 93601)"
check "over 26 h since success: exit non-zero" failed
check "overdue: rounds up past the limit" said "Backup overdue: last successful run 27 h ago (limit 26 h)"
check "overdue: the result line agrees" said "Last backup succeeded (27 h ago)"

backup_hc STUB_METRICS="$(metrics 1 1 1500 1500)"
check "under an hour: minutes" said "Last backup succeeded (25 min ago)"
backup_hc STUB_METRICS="$(metrics 1 0 59 3599)"
check "under a minute: says so" said "Last backup failed (under 1 min ago)"
check "under an hour: minutes for the last success" said "last successful run 59 min ago"

backup_hc STUB_METRICS="$(metrics 1 0 3600)"
check "never succeeded: exit non-zero" failed
check "never succeeded: overdue" said "no run has succeeded"

backup_hc STUB_METRICS="$(metrics 0)"
check "no backup data: a warning, not a pass" warned_only
check "no backup data: says so" said "No backup data"
check "no backup data: no success claimed" bash -c '! grep -q "Last backup succeeded" "$0"' "$WORK/out"

backup_hc STUB_METRICS=""
check "/metrics unreadable: a warning" warned_only
check "/metrics unreadable: result unknown" said "Backup result unknown"
backup_hc STUB_METRICS="loadout_manager_up 1"
check "a manager without backup metrics: result unknown" said "Backup result unknown"

backup_hc STUB_TIMER_STATE=inactive
check "timer stopped: exit non-zero" failed
check "timer stopped: says so" said "ai-workstation-backup.timer is inactive"
backup_hc STUB_TIMER_STATE=failed
check "timer failed: exit non-zero" failed
backup_hc STUB_TIMER_LOAD=not-found STUB_TIMER_STATE=inactive
check "timer not installed: a warning" warned_only
check "timer not installed: names the installer" said "install-backup-timer.sh"
backup_hc STUB_TIMER_LOAD=
check "no systemd: a warning" warned_only
check "no systemd: state unknown" said "state unknown"

# A write of docker/.env that did not finish (#561): the scripts that start stacks refuse,
# so the check says why services may be down. A copy of the scripts, with a fake docker/.env.
echo "an unfinished write of docker/.env"
R="$WORK/repo"
mkdir -p "$R/scripts" "$R/docker"
cp "$SCRIPT" "$R/scripts/"
cp -R "$HERE/../lib" "$R/scripts/"
printf 'A=fake' > "$R/docker/.env"
printf 'A=fake-a\nB=fake-b\n' > "$R/docker/.env.bak-write-abc123"
SCRIPT="$R/scripts/healthcheck.sh"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "pending write: a warning, exit 0 with healthy services" test "$rc" -eq 0
check "pending write: says so"                 said "docker/.env: a write of it did not finish"
check "pending write: counted as a warning"    said "2 warning(s)"   # and no deploy stamp
check "pending write: repeated at the end, where systemctl status shows it" \
    bash -c 'tail -n 6 "$0" | grep -q "write of docker/.env did not finish"' "$WORK/out"
check "pending write: no value is printed"     bash -c '! grep -q "fake-a\|fake-b" "$0"' "$WORK/out"
check "pending write: nothing changed"         bash -c '[ "$(cat "$0/.env")" = A=fake ] && [ -f "$0/.env.bak-write-abc123" ]' "$R/docker"
steps=$(sed -n 's/.*For the steps, run: //p' "$WORK/out" | head -n1)
( cd "$WORK" && eval "$steps" ) > "$WORK/steps" 2>&1
check "pending write: the command it gives prints the steps" grep -q 'test -s .*\.env\.bak-write-abc123 && cat ' "$WORK/steps"
run_hc STUB_RUNNING="$ALWAYS_ON" STUB_STATUS_DOWN=1
rc=$?
check "pending write with services down: fails and says why" \
    bash -c '[ "$1" -ne 0 ] && grep -q "did not finish" "$2"' _ "$rc" "$WORK/out"
cp "$R/docker/.env" "$R/docker/.env.bak-write-abc123"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
check "a copy equal to docker/.env: nothing said, kept" \
    bash -c '! grep -q "did not finish" "$0" && [ -f "$1" ]' "$WORK/out" "$R/docker/.env.bak-write-abc123"

# DIFY_AT_BOOT=true: the boot starts Dify, so a Dify that is down is a failure
echo "DIFY_AT_BOOT"
env_clean() { rm -f "$R"/docker/.env.bak-*; }
env_clean
DIFY_UP="dify-db dify-api dify-web dify-worker dify-beat dify-plugin-daemon dify-ssrf-proxy dify-redis dify-sandbox"
# the stubs answer HTTP and pg_isready for anything: "down" says so for both
dify_down() { run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOWN_PORTS="5001 3010" STUB_PG_DOWN=dify-db; rc=$?; }
for value in unset false; do
    if [ "$value" = unset ]; then printf 'A=fake\n' > "$R/docker/.env"
    else printf 'DIFY_AT_BOOT=%s\n' "$value" > "$R/docker/.env"; fi
    dify_down
    check "off ($value), Dify down: exit 0"                  test "$rc" -eq 0
    check "off ($value), Dify down: reported as not running" said "Dify API (not running)"
done
printf 'DIFY_AT_BOOT=" True "\n' > "$R/docker/.env"
dify_down
check "on, Dify down: fails"                                 test "$rc" -ne 0
for name in "Dify API (HTTP 000" "Dify console API" "Dify Web (HTTP 000" "Dify worker" "Dify beat" \
            "Dify plugin daemon" "Dify SSRF proxy" "Dify Redis" "Dify code sandbox" "Dify PostgreSQL (pg_isready)"; do
    check "on, Dify down: $name is a failure"                bash -c 'grep -F -- "$1" "$0" | grep -q "✗"' "$WORK/out" "$name"
done
run_hc STUB_RUNNING="$HUIHUI_RUN $DIFY_UP" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "on, Dify up: exit 0"                                  test "$rc" -eq 0
# DIFY_AT_BOOT does not stop for a Dify name in DISABLED_SERVICES: it is not optional
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOWN_PORTS="5001 3010" STUB_PG_DOWN=dify-db DISABLED_SERVICES=dify-web
check "on, dify-web in DISABLED_SERVICES, down: still a failure" \
    bash -c 'grep -F "Dify Web (HTTP 000" "$0" | grep -q "✗"' "$WORK/out"
# off, but Dify is running: its worker being down is still a failure
printf 'A=fake\n' > "$R/docker/.env"
run_hc STUB_RUNNING="$HUIHUI_RUN ${DIFY_UP/ dify-worker/}" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "off, Dify running, worker down: fails"                test "$rc" -ne 0
check "off, Dify running, worker down: named"                bash -c 'grep -F "Dify worker" "$0" | grep -q "✗"' "$WORK/out"
for part in "dify-redis:Dify Redis" "dify-sandbox:Dify code sandbox"; do
    run_hc STUB_RUNNING="$HUIHUI_RUN ${DIFY_UP/ ${part%%:*}/}" STUB_STATUS_JSON="$HUIHUI_JSON"
    rc=$?
    check "off, Dify running, ${part%%:*} down: fails"      test "$rc" -ne 0
    check "off, Dify running, ${part%%:*} down: named"      bash -c 'grep -F -- "$1" "$0" | grep -q "✗"' "$WORK/out" "${part#*:}"
done
printf 'DIFY_AT_BOOT=maybe-s3cret\n' > "$R/docker/.env"
dify_down
check "invalid value: treated as off, exit 0"                test "$rc" -eq 0
check "invalid value: says it is not understood"             said "DIFY_AT_BOOT in docker/.env is not understood"
check "invalid value: the value is not printed"              bash -c '! grep -q maybe-s3cret "$0"' "$WORK/out"

# OpenHands overseer (#291): opt-in. Skipped when not running and not configured;
# a failure when OVERSEER_API_TOKEN is set but the container is down; /health probed
# when running. Still in the scratch repo $R, whose docker/.env the test writes.
echo "OpenHands overseer"
printf 'A=fake\n' > "$R/docker/.env"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "overseer not running, not configured: skipped, exit 0" bash -c '[ "$1" -eq 0 ] && grep -q "OpenHands overseer (:3004) (not running; opt-in)" "$2"' _ "$rc" "$WORK/out"
check "overseer not running: not probed" not_probed "localhost:3004"
run_hc STUB_RUNNING="$HUIHUI_RUN openhands-overseer" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "overseer running and healthy: exit 0" test "$rc" -eq 0
check "overseer running: /health probed" probed "http://localhost:3004/health"
check "overseer running and healthy: reported" said "✓.*OpenHands overseer (:3004)"
run_hc STUB_RUNNING="$HUIHUI_RUN openhands-overseer" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOWN_PORTS="3004"
rc=$?
check "overseer running but /health fails: exit non-zero" test "$rc" -ne 0
check "overseer /health failure is named" said "OpenHands overseer (:3004) (/health does not answer)"
run_hc STUB_RUNNING="$HUIHUI_RUN openhands-overseer" STUB_UNHEALTHY="openhands-overseer" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "overseer Docker healthcheck unhealthy: exit non-zero" test "$rc" -ne 0
check "overseer unhealthy is named" said "Docker healthcheck: unhealthy"
check "overseer unhealthy: counted once, by its own check" \
    bash -c '[ "$(grep -c "openhands-overseer\|OpenHands overseer.*unhealthy" "$0")" = 1 ] && grep -q ", 1 failed)" "$0"' "$WORK/out"
check "overseer unhealthy: the hint names its logs" said "docker logs --tail 50 openhands-overseer"
run_hc STUB_RUNNING="$HUIHUI_RUN openhands-overseer" STUB_STARTING="openhands-overseer" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "overseer healthcheck starting: not a failure, exit 0" test "$rc" -eq 0
check "...says so" said "✓.*OpenHands overseer (:3004) (Docker healthcheck: still starting)"

echo "Docker healthchecks of every container"
# hc_failed: the number of failed checks in the summary
hc_failed() { sed -n 's/.*, \([0-9]*\) failed).*/\1/p' "$WORK/out" | tail -n 1; }
# all healthy: a line with the count, no failure
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOCKER_LOG="$WORK/docker.log"
rc=$?
check "all healthy: exit 0" test "$rc" -eq 0
check "all healthy: counted" said "✓.* $(wc -w <<<"$HUIHUI_RUN" | tr -d ' ') container(s) report healthy"
check "all healthy: none named unhealthy" bash -c '! grep -q "Docker healthcheck: unhealthy" "$0"' "$WORK/out"
check "all asked in one docker inspect" test "$(grep -c '^inspect -f {{.Name}} ' "$WORK/docker.log")" = 1
# an MCP server that hangs (#1055): a failure with its name and where to look
: > "$WORK/docker.log"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_UNHEALTHY="mcp-fetch" STUB_STATUS_JSON="$HUIHUI_JSON" \
    STUB_DOCKER_LOG="$WORK/docker.log"
rc=$?
check "unhealthy mcp-fetch: exit 1" test "$rc" -eq 1
check "...named, with a hint" \
    said "✗.*mcp-fetch (Docker healthcheck: unhealthy; see: docker logs --tail 50 mcp-fetch)"
check "...one failure" test "$(hc_failed)" = 1
# only calls that read: no restart, start, stop, kill, rm, update or compose up
check "...nothing is restarted or changed" \
    bash -c '! grep -Evq "^(ps|info|inspect|compose version|exec [a-z-]+ pg_isready)( |$)" "$0"' "$WORK/docker.log"
# two unhealthy: each a failure
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_UNHEALTHY="mcp-fetch mcp-browser" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "two unhealthy: exit 1, both counted" bash -c '[ "$1" -eq 1 ] && [ "$2" = 2 ]' _ "$rc" "$(hc_failed)"
check "...both named" bash -c 'grep -q "✗.*mcp-browser (Docker healthcheck: unhealthy" "$0"' "$WORK/out"
# starting: a neutral line, neither a failure nor a warning
healthy_warnings=$(run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"; warnings)
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STARTING="mcp-browser" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "starting mcp-browser: exit 0" test "$rc" -eq 0
check "...a neutral line" said "◇.*mcp-browser (Docker healthcheck: still starting)"
check "...not a warning" test "$(warnings)" = "$healthy_warnings"
check "...not a failure" bash -c '! grep -q "✗" "$0"' "$WORK/out"
# no healthcheck: as before, not named in this section
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_NO_HEALTH="mcp-filesystem dcgm-exporter" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "no healthcheck: exit 0" test "$rc" -eq 0
check "...not counted as healthy" said "✓.* $(( $(wc -w <<<"$HUIHUI_RUN") - 2 )) container(s) report healthy"
check "...not named in the section" \
    bash -c '! sed -n "/Docker Healthchecks:/,/^\$/p" "$0" | grep -q "mcp-filesystem\|dcgm-exporter"' "$WORK/out"
# all four together: only the unhealthy one fails
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_UNHEALTHY="mcp-relay" STUB_STARTING="mcp-egress" \
    STUB_NO_HEALTH="mcp-filesystem" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "mixed: exit 1, one failure" bash -c '[ "$1" -eq 1 ] && [ "$2" = 1 ]' _ "$rc" "$(hc_failed)"
check "...the unhealthy one named" said "✗.*mcp-relay (Docker healthcheck: unhealthy"
check "...the starting one neutral" said "◇.*mcp-egress (Docker healthcheck: still starting)"
# one container gone since `docker ps`: the call fails, but the others are still judged
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_GONE="mcp-gone" STUB_UNHEALTHY="mcp-relay" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "one container gone in between: the others judged, exit 1" bash -c '[ "$1" -eq 1 ] && [ "$2" = 1 ]' _ "$rc" "$(hc_failed)"
check "...the unhealthy one named" said "✗.*mcp-relay (Docker healthcheck: unhealthy"
check "...the healthy ones counted" said "✓.* $(( $(wc -w <<<"$HUIHUI_RUN") - 1 )) container(s) report healthy"
check "...no warning about unread states" bash -c '! grep -q "health states could not be read" "$0"' "$WORK/out"
# docker inspect fails as a whole: a warning, no green line, not a failure
for how in fail empty; do
    run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_UNHEALTHY="mcp-relay" STUB_HEALTH_FAIL=$how STUB_STATUS_JSON="$HUIHUI_JSON"
    rc=$?
    check "docker inspect $how as a whole: exit 0" test "$rc" -eq 0
    check "...a warning that the states could not be read" \
        said "⚠.*Docker health states could not be read for $(wc -w <<<"$HUIHUI_RUN" | tr -d ' ') running container(s)"
    check "...counted as one warning" test "$(warnings)" = $(( healthy_warnings + 1 ))
    check "...no line that reads as a pass" bash -c '! grep -q "container(s) report healthy" "$0"' "$WORK/out"
done
# no running container but the overseer: a neutral line, nothing asked
: > "$WORK/docker.log"
run_hc STUB_RUNNING="openhands-overseer" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOCKER_LOG="$WORK/docker.log"
check "only the overseer runs: 'No other running containers'" said "◇.*No other running containers"
check "...no count of healthy ones" bash -c '! grep -q "container(s) report healthy" "$0"' "$WORK/out"
check "...no docker inspect of the health states" bash -c '! grep -q "^inspect -f {{.Name}} " "$0"' "$WORK/docker.log"
# a crash loop that is unhealthy too: named here as well
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_UNHEALTHY="authentik-worker" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "unhealthy authentik-worker (no port to ask): exit 1" test "$rc" -eq 1
check "...named" said "✗.*authentik-worker (Docker healthcheck: unhealthy"
# docker ps fails at once: a neutral line, the run goes on
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_PS_FAIL=1
rc=$?
check "docker ps fails: said, exit 0" \
    bash -c '[ "$1" -eq 0 ] && grep -q "◇.*Containers could not be listed" "$0"' "$WORK/out" "$rc"
run_hc STUB_RUNNING="$HUIHUI_RUN openhands-overseer" STUB_STATUS_JSON="$HUIHUI_JSON" \
    STUB_OVERSEER_BODY='{"ok": true, "openhands": false, "active_tasks": 0}'
rc=$?
check "overseer cannot reach OpenHands: a warning, exit 0" bash -c '[ "$1" -eq 0 ] && grep -q "cannot reach OpenHands" "$2"' _ "$rc" "$WORK/out"
run_hc STUB_RUNNING="$HUIHUI_RUN openhands-overseer" STUB_STATUS_JSON="$HUIHUI_JSON" \
    STUB_OVERSEER_BODY='{"ok":true,"openhands":true,"problems":["settings not restored"],"active_tasks":0}'
rc=$?
check "overseer still cleaning up: a warning, exit 0" bash -c '[ "$1" -eq 0 ] && grep -q "cannot start new tasks" "$2"' _ "$rc" "$WORK/out"
run_hc STUB_RUNNING="$HUIHUI_RUN openhands-overseer" STUB_STATUS_JSON="$HUIHUI_JSON" \
    STUB_OVERSEER_BODY='{"ok":true,"openhands":true,"problems":["the overseer'"'"'s database cannot be written"],"active_tasks":1}'
rc=$?
check "overseer database unwritable: a warning naming it, exit 0" bash -c '[ "$1" -eq 0 ] && grep -q "database cannot be read or written" "$2" && ! grep -q "cannot start new tasks" "$2"' _ "$rc" "$WORK/out"
run_hc STUB_RUNNING="$HUIHUI_RUN openhands-overseer" STUB_STATUS_JSON="$HUIHUI_JSON" \
    STUB_OVERSEER_BODY='{"ok":true,"openhands":true,"problems":["the reviewing model cannot be reached","a task is paused until the reviewing model answers"],"active_tasks":2}'
rc=$?
check "overseer's model away: a warning naming it, exit 0" bash -c '[ "$1" -eq 0 ] && grep -q "reviewing model does not answer" "$2" && ! grep -q "cannot start new tasks" "$2"' _ "$rc" "$WORK/out"

SECRET_TOKEN=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
printf 'OVERSEER_API_TOKEN=%s\n' "$SECRET_TOKEN" > "$R/docker/.env"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "overseer configured but not running: exit non-zero" test "$rc" -ne 0
check "overseer configured but not running: says how to start it" said "OVERSEER_API_TOKEN is set in docker/.env; start it: bash scripts/deploy-phase11.sh"
check "overseer configured: the token is never printed" bash -c '! grep -q "$1" "$2"' _ "$SECRET_TOKEN" "$WORK/out"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" DISABLED_SERVICES=openhands
rc=$?
check "overseer configured, openhands disabled: skipped, exit 0" bash -c '[ "$1" -eq 0 ] && grep -q "needs openhands, which is disabled" "$2"' _ "$rc" "$WORK/out"
printf 'OVERSEER_API_TOKEN=%s\nOVERSEER_SUPERVISOR=bedrock\n' "$SECRET_TOKEN" > "$R/docker/.env"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "overseer in bedrock mode without keys: a warning, exit 0" bash -c '[ "$1" -eq 0 ] && grep -q "needs both BEDROCK_AWS_" "$2"' _ "$rc" "$WORK/out"
printf 'OVERSEER_API_TOKEN=\n' > "$R/docker/.env"
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "overseer token empty: not configured, skipped, exit 0" bash -c '[ "$1" -eq 0 ] && grep -q "(not running; opt-in)" "$2"' _ "$rc" "$WORK/out"

# set -u: nothing but PATH (no LOADOUT_API_KEY, DISABLED_SERVICES, WORKSTATION_HOST,
# HOME or USER), with no docker/.env and with one that has none of the optional keys.
# Still in the scratch repo $R.
echo "set -u: a bare environment"
# bare VAR=val...: output in $WORK/out, exit status in rc
bare() {
    env -i PATH="$STUB:/usr/bin:/bin" UPDATE_STATE_FILE="$NO_RECORD" CADDYFILE="$NO_CADDYFILE" "$@" \
        bash "$SCRIPT" > "$WORK/out" 2>&1
    rc=$?
}
# ran EXIT: that status, the summary reached, and no unbound variable on the way
ran() {
    [ "$rc" -eq "$1" ] && said "Summary:" && said "Check Grafana dashboards" && ! said "unbound variable" \
        || { tail -5 "$WORK/out" | sed 's/^/       /'; return 1; }
}
for envfile in none bare; do
    rm -f "$R/docker/.env"
    [ "$envfile" = none ] || printf 'A=fake\n' > "$R/docker/.env"
    bare STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
    check "docker/.env $envfile: all up, to the end"            ran 0
    bare STUB_STATUS_DOWN=1
    check "docker/.env $envfile: everything stopped, to the end" ran 1
    bare STUB_RUNNING="$ALWAYS_ON postgres dify-db"
    check "docker/.env $envfile: no /status body, to the end"    ran 1
done
bare STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" LOADOUT_API_KEY=fake-key
check "with LOADOUT_API_KEY"                                    ran 0
bare STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON='{"switching":false}' STUB_METRICS="" \
    STUB_TIMER_LOAD= STUB_DF="0 0 1" STUB_PERSIST=Disabled STUB_ECC=fail
check "no profile or services, no metrics, no systemd, df without a size" ran 0

# Back to the real script: the scratch repo's docker/.env is of no interest here.
SCRIPT="$(cd "$HERE/.." && pwd)/healthcheck.sh"
healthy() { run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" "$@"; rc=$?; }

echo "always-on services without a check before"
healthy
check "all up: exit 0"                               test "$rc" -eq 0
check "Alertmanager probed"                          probed "localhost:9093/-/healthy"
check "Authentik worker reported"                    said "✓.*Authentik worker"
check "MCP browser reported"                         said "✓.*MCP Browser Server"
healthy STUB_DOWN_PORTS="9093"
check "Alertmanager down: fails"                     test "$rc" -ne 0
check "Alertmanager down: named"                     said "✗.*Alertmanager"
run_hc STUB_RUNNING="${HUIHUI_RUN/ authentik-worker/}" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "Authentik worker down: fails"                 test "$rc" -ne 0
check "Authentik worker down: named"                 said "✗.*Authentik worker"
check "Authentik worker down: no crash loop claimed" bash -c '! grep -q "keeps restarting" "$1"' _ "$WORK/out"

echo "containers in a crash loop"
WITH_DIFY="$HUIHUI_RUN dify-db dify-api dify-web dify-worker dify-beat dify-plugin-daemon dify-ssrf-proxy dify-redis dify-sandbox"
run_hc STUB_RUNNING="$WITH_DIFY" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "none in a crash loop, Dify up: exit 0"        test "$rc" -eq 0
for name in authentik-worker authentik-redis dcgm-exporter mcp-filesystem mcp-browser mcp-relay mcp-egress \
            dify-worker dify-beat dify-plugin-daemon dify-ssrf-proxy dify-redis dify-sandbox; do
    run_hc STUB_RUNNING="${WITH_DIFY/ $name/}" STUB_RESTARTING="$name" STUB_STATUS_JSON="$HUIHUI_JSON"
    rc=$?
    check "$name: fails"                             test "$rc" -ne 0
    check "$name: says that it keeps restarting"     said "✗.*(keeps restarting, see: docker logs --tail 50 $name)"
done

echo "rembg"
STUDIO_JSON='{"active_profile":"image-studio","switching":false,"running_services":["comfyui","rembg","vllm-pair-b"],"last_error":null}'
STUDIO_RUN="$ALWAYS_ON comfyui vllm-pair-b"
run_hc STUB_RUNNING="$STUDIO_RUN rembg" STUB_STATUS_JSON="$STUDIO_JSON"
rc=$?
check "in the loadout and up: exit 0"                test "$rc" -eq 0
check "in the loadout: probed"                       probed "localhost:8190/api"
run_hc STUB_RUNNING="$STUDIO_RUN" STUB_STATUS_JSON="$STUDIO_JSON" STUB_DOWN_PORTS="8190"
rc=$?
check "in the loadout and down: fails"               test "$rc" -ne 0
check "in the loadout and down: named"               said "✗.*rembg"
healthy
check "not in the loadout, not running: exit 0"      test "$rc" -eq 0
check "not running: says so"                         said "rembg (not running)"
check "not running: not probed"                      not_probed "localhost:8190"
run_hc STUB_RUNNING="$HUIHUI_RUN rembg" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOWN_PORTS="8190"
rc=$?
check "outside a loadout, running and down: fails"   test "$rc" -ne 0

echo "GPU memory and data volume"
healthy
check "GPU memory is used of total"                  said "1000/24000M"
check "a GPU line starts with its number"            said "    GPU0: 40"
check "RAM share with mixed units"                   said "System RAM: 512Gi used of 1.0Ti (50%)"
# df counts 80.5 of 95.5 as 85 %; with the 5 reserved for root it is 85.5 % used
healthy STUB_DF="100000000 80500000 14500000"
check "reserved blocks count as used"                said "Data volume: 82G used of 95G (85.5%)"
check "over 85 %: warns"                             said "Storage >85% full"
check "over 85 %: a warning only, exit 0"            test "$rc" -eq 0
healthy STUB_DF="100000000 80000000 15000000"
check "exactly 85 %: shown"                          said "(85.0%)"
check "exactly 85 %: no warning"                     bash -c '! grep -q "Storage >85" "$0"' "$WORK/out"

# Every service a loadout can hold (the compose files the manager switches) has to run
# while /status lists it. Each missing one is one failure.
echo "services of the active loadout"
DOCKER_DIR="$HERE/../../docker"
# "service container_name" of every service of those files
managed=$(awk '
    /^[a-z]/ { in_services = /^services:/ }
    in_services && /^  [a-z0-9_-]+:[[:space:]]*$/ { svc = $1; sub(/:$/, "", svc) }
    in_services && /^    container_name:/ { print svc, $2 }
    ' "$DOCKER_DIR"/compose.{inference,training,studio}.yml)
names=$(awk '{ print $1 }' <<<"$managed")
count=$(wc -w <<<"$names")
check "the compose files were read" test "$count" -ge 15
check "a service is named like its container" awk '$1 != $2 { bad = 1 } END { exit bad }' <<<"$managed"
ALL_JSON="{\"active_profile\":\"all\",\"running_services\":[$(printf '"%s",' $names | sed 's/,$//')],\"last_error\":null}"
ALL_PORTS="8000 8001 8002 8003 8004 8005 8014 8015 8188 8190 7860 8081 8888 9099"
# the name a service is reported under
label() {
    case "$1" in
        comfyui) echo ComfyUI ;;  kohya) echo Kohya ;;  whisper) echo "Whisper (Speech-to-Text)" ;;
        label-studio) echo "Label Studio" ;;  jupyterlab) echo JupyterLab ;;  *) echo "$1" ;;
    esac
}
run_hc STUB_RUNNING="$ALWAYS_ON" STUB_STATUS_JSON="$ALL_JSON" STUB_DOWN_PORTS="$ALL_PORTS"
rc=$?
check "none of them runs: exit non-zero" test "$rc" -ne 0
for svc in $names; do
    check "$svc listed, not running: a failure" \
        bash -c 'grep "✗" "$0" | grep -qE -- "✗[^ ]* $(printf %s "$1" | sed "s/[()]/\\\\&/g")( |\$)"' "$WORK/out" "$(label "$svc")"
done
check "none of them is counted twice" test "$(sed '/Summary:/,$d' "$WORK/out" | grep -c '✗')" = "$count"
run_hc STUB_RUNNING="$ALWAYS_ON $names" STUB_STATUS_JSON="$ALL_JSON"
rc=$?
check "all of them run: exit 0" test "$rc" -eq 0

healthy
check "whisper not listed, not running: optional as before" \
    bash -c '[ "$1" -eq 0 ] && grep -q "Whisper (Speech-to-Text) (not running)" "$2"' _ "$rc" "$WORK/out"
UNSLOTH_JSON='{"active_profile":"training-unsloth","running_services":["unsloth"],"last_error":null}'
run_hc STUB_RUNNING="$ALWAYS_ON" STUB_RESTARTING=unsloth STUB_STATUS_JSON="$UNSLOTH_JSON"
rc=$?
check "a listed service in a crash loop: fails" test "$rc" -ne 0
check "...and says so" said "✗.*unsloth (keeps restarting"
run_hc STUB_RUNNING="$ALWAYS_ON" STUB_EXITED="unsloth:0" STUB_STATUS_JSON="$UNSLOTH_JSON"
rc=$?
check "a listed server that exited with 0: still a failure" test "$rc" -ne 0
TRAIN_JSON='{"active_profile":"training-lora-text","running_services":["axolotl"],"last_error":null}'
run_hc STUB_RUNNING="$ALWAYS_ON" STUB_EXITED="axolotl:0" STUB_STATUS_JSON="$TRAIN_JSON"
rc=$?
check "axolotl finished (exit code 0): exit 0" test "$rc" -eq 0
check "axolotl finished: warns" said "⚠.*axolotl (finished with exit code 0"
run_hc STUB_RUNNING="$ALWAYS_ON" STUB_EXITED="axolotl:1" STUB_STATUS_JSON="$TRAIN_JSON"
rc=$?
check "axolotl exited with an error: fails" test "$rc" -ne 0
check "axolotl exited with an error: named" said "✗.*axolotl"

echo "Caddy and Langfuse deployed but not running"
healthy
base=$(warnings)
printf 'fake\n' > "$WORK/Caddyfile"
healthy CADDYFILE="$WORK/Caddyfile"
check "Caddyfile deployed, caddy not running: exit 0" test "$rc" -eq 0
check "...warns" said "⚠.*Caddy (not running, but .* is deployed"
check "...one more warning" test "$(warnings)" = "$(( ${base:-0} + 1 ))"
run_hc STUB_RUNNING="$HUIHUI_RUN caddy" STUB_STATUS_JSON="$HUIHUI_JSON" CADDYFILE="$WORK/Caddyfile"
check "Caddyfile deployed, caddy running: no warning" test "$(warnings)" = "$base"
healthy CADDYFILE="$WORK/Caddyfile" DISABLED_SERVICES=caddy
check "caddy in DISABLED_SERVICES: says disabled" said "Caddy (disabled)"
check "...no warning" test "$(warnings)" = "$base"
# CADDY_ENABLED is read from docker/.env: the scratch repo's
printf 'CADDY_ENABLED=false\n' > "$R/docker/.env"
SCRIPT="$R/scripts/healthcheck.sh"
healthy CADDYFILE="$WORK/Caddyfile"
check "CADDY_ENABLED=false: says disabled" said "Caddy (disabled)"
check "...no warning" bash -c '! grep -q "Caddy (not running" "$0"' "$WORK/out"
SCRIPT="$(cd "$HERE/.." && pwd)/healthcheck.sh"

healthy
check "no storage stack here: Langfuse not running is not a warning" said "Langfuse (not running)"
for state in STUB_RUNNING STUB_EXITED; do
    # a running Postgres also brings its role checks: compare with the same one and Langfuse up
    if [ "$state" = STUB_RUNNING ]; then
        pg=(STUB_RUNNING="$HUIHUI_RUN postgres")
        healthy STUB_RUNNING="$HUIHUI_RUN postgres langfuse"
    else
        pg=(STUB_EXITED="postgres:0")
        healthy "${pg[@]}" STUB_RUNNING="$HUIHUI_RUN langfuse"
    fi
    with_langfuse=$(warnings)
    check "langfuse running: checked ($state)" said "✓.*Langfuse"
    healthy "${pg[@]}"
    check "storage deployed ($state), langfuse not running: exit 0" test "$rc" -eq 0
    check "...warns ($state)" said "⚠.*Langfuse (not running, but the storage stack is deployed"
    check "...one more warning ($state)" test "$(warnings)" = "$(( ${with_langfuse:-0} + 1 ))"
    healthy "${pg[@]}" DISABLED_SERVICES=langfuse
    check "langfuse disabled: says so ($state)" said "Langfuse (disabled)"
    check "...not about Langfuse ($state)" bash -c '! grep -q "Langfuse (not running" "$0"' "$WORK/out"
done

echo "a Docker that does not answer"
# The limit per docker call here. Every call that is meant to answer has to do so in
# it, also on a busy machine; the runs go side by side, so it is waited for only once.
LIMIT=5
HUNG="$WORK/hung"
mkdir -p "$HUNG"
# start NAME VAR=val...: as run_hc with that limit, in the background. The outer limit
# only keeps a script without one from holding the tests. Through a pipe, so that a
# subshell that outlives the script is waited for too.
start() {
    local name=$1
    shift
    : > "$HUNG/$name.calls"
    {
        env PATH="$STUB:$PATH" STUB_DOCKER_LOG="$HUNG/$name.calls" DISABLED_SERVICES= \
            DOCKER_CALL_TIMEOUT="$LIMIT" UPDATE_STATE_FILE="$NO_RECORD" CADDYFILE="$NO_CADDYFILE" \
            STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" "$@" \
            timeout 60 bash "$SCRIPT" 2>&1 | cat > "$HUNG/$name.out"
        echo "${PIPESTATUS[0]}" > "$HUNG/$name.rc"
    } &
}
# took NAME: the finished run the next checks are about
took() {
    cp "$HUNG/$1.out" "$WORK/out"
    cp "$HUNG/$1.calls" "$WORK/docker.log"
    rc=$(< "$HUNG/$1.rc")
}
# gave_up COMMAND: exit 1, said once, and nothing after it
gave_up() {
    [ "$rc" -eq 1 ] && said "✗.*Docker does not answer (no reply to 'docker $1' within ${LIMIT}s)" \
        && [ "$(grep -c "does not answer" "$WORK/out")" = 1 ] && ! said "Summary:"
}
# last_call PATTERN: the call that hung was the last one made
last_call() { grep -q -- "$1" <<<"$(tail -n 1 "$WORK/docker.log")"; }
start all STUB_HANG=all
start compose STUB_HANG=compose
start worker STUB_HANG_ON=authentik-worker
start postgres STUB_HANG_ON=postgres
start exec STUB_HANG=exec
start n8n STUB_HANG_ON=n8n
start apps STUB_HANG_ON="n8n open-webui"
# nothing hangs in these two: a limit that no call of a busy machine reaches
start rc137 STUB_EXEC_RC=137 DOCKER_CALL_TIMEOUT=30
start psfail STUB_PS_FAIL=1 DOCKER_CALL_TIMEOUT=30
wait
took all
check "hung: exit 1, says so" gave_up ps
check "hung: Docker is asked once, not for every check" test "$(wc -l < "$WORK/docker.log")" = 1
check "hung: the deployment lines came first" said "Deployment:"
# a later call hangs: a direct one, one in $(...), one in $( $(...) ), one in <(...)
took compose
check "a redirected call hangs later: still said" gave_up compose
check "...no call after it" last_call "^compose version"
took worker
check "a call in \$(...) hangs: gives up" gave_up inspect
check "...no call after it" last_call "^inspect .*authentik-worker"
took postgres
check "a call nested in a lib's \$(...) hangs: gives up" gave_up inspect
check "...no call after it" last_call "^inspect .*postgres"
took exec
check "docker exec hangs: gives up" gave_up exec
check "...no call after it" last_call "^exec "
took n8n
check "a call in a lib's <(...) hangs: gives up, said once" gave_up inspect
check "...no call after it, the other apps are not asked" last_call "^inspect .*n8n"
took apps
check "the subshell that gave up does not wait again" gave_up inspect
check "...it asks for no other app" bash -c '! grep -q "^inspect .*open-webui" "$0"' "$WORK/docker.log"
took rc137
check "137 at once from the command in docker exec: not a hang" \
    bash -c '[ "$1" -eq 1 ] && grep -q "Summary:" "$2" && ! grep -q "does not answer" "$2"' _ "$rc" "$WORK/out"
took psfail
check "docker ps fails at once: not taken for a hang" \
    bash -c '[ "$1" -eq 0 ] && grep -q "Summary:" "$2" && ! grep -q "does not answer" "$2"' _ "$rc" "$WORK/out"
limit() { env DOCKER_CALL_TIMEOUT="$1" bash -c 'source "$0" 2>/dev/null; echo "$DOCKER_LIMIT"' "$HERE/../lib/docker-limit.sh"; }
check "the limit can be set" test "$(limit 7)" = 7
check "0 is not \"no limit\"" test "$(limit 0)" = 30
check "a word is not a limit" test "$(limit soon)" = 30
# lib_call LIMIT CODE: one docker call through the library, after CODE, which defines a
# stand-in `timeout` for how long the call takes and how it ends
lib_call() {
    DOCKER_CALL_TIMEOUT=$1 bash -c 'set -u; source "$0"
        docker_gave_up() { echo "gave up"; }
        eval "$1"
        docker exec x true
        echo "rc=$?"' "$HERE/../lib/docker-limit.sh" "$2" 2>&1
}
# A call of a few ms can span the turn of a second, so $SECONDS says nothing about how
# long it took. Here it moves on by the whole limit during a call that returns at once.
check "a quick 137 is not timed in whole seconds" \
    test "$(lib_call 1 'timeout() { SECONDS=$((SECONDS + 1)); return 137; }')" = "rc=137"
check "a 137 after a short while, under the limit: not a hang" \
    test "$(lib_call 10 'timeout() { sleep 0.1; return 137; }')" = "rc=137"
check "a little short of the limit, as after a step back of the clock: a hang" \
    test "$(lib_call 1 'timeout() { sleep 0.7; return 124; }')" = "gave up"
check "the time is read with a point or a comma" \
    test "$(bash -c 'source "$0"
        for t in 12.000345 12,000345; do docker_now "$t"; echo "$DOCKER_NOW"; done' \
        "$HERE/../lib/docker-limit.sh")" = $'12000345\n12000345'
# bash before 5.0 has no EPOCHREALTIME; unsetting it stands in for that
old_bash='unset EPOCHREALTIME; timeout() { SECONDS=$((SECONDS + STEP)); return 137; }'
check "no EPOCHREALTIME: a hang is still seen" test "$(lib_call 10 "STEP=10; $old_bash")" = "gave up"
check "no EPOCHREALTIME: an early 137 is not one" test "$(lib_call 10 "STEP=0; $old_bash")" = "rc=137"

# Ctrl-C while a docker call runs, on a terminal of its own.
echo "Ctrl-C while docker is busy"
cat > "$WORK/ctrlc.py" <<'PYEOF'
"""ctrlc.py MARK CMD...: run CMD on a new terminal, press Ctrl-C once MARK exists,
print what it said and its exit status (negative: ended by that signal)."""
import os, pty, select, signal, sys, time

mark, cmd = sys.argv[1], sys.argv[2:]
pid, fd = pty.fork()
if pid == 0:
    # a test suite in the background ignores SIGINT, and a child would keep that
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    os.execvp(cmd[0], cmd)
out, sent, deadline = b"", False, time.monotonic() + 60
while time.monotonic() < deadline:
    if not sent and os.path.exists(mark):
        time.sleep(0.3)
        os.write(fd, b"\x03")
        sent = True
    if select.select([fd], [], [], 0.1)[0]:
        try:
            data = os.read(fd, 4096)
        except OSError:
            break
        if not data:
            break
        out += data
else:
    os.kill(pid, signal.SIGKILL)
status = os.waitpid(pid, 0)[1]
code = -os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)
sys.stdout.write(out.decode(errors="replace"))
print(f"\nsent={int(sent)} exit={code}")
PYEOF
# ctrl_c VAR=val...: the health check, with a docker call that sleeps for 3 s
ctrl_c() {
    rm -f "$WORK/sleeping" "$WORK/sleeping.done"
    python3 "$WORK/ctrlc.py" "$WORK/sleeping" env PATH="$STUB:$PATH" DISABLED_SERVICES= DOCKER_CALL_TIMEOUT=20 \
        UPDATE_STATE_FILE="$NO_RECORD" CADDYFILE="$NO_CADDYFILE" STUB_RUNNING="$HUIHUI_RUN" \
        STUB_STATUS_JSON="$HUIHUI_JSON" STUB_SLEEP_MARK="$WORK/sleeping" "$@" bash "$SCRIPT" > "$WORK/out" 2>&1
}
# the call is cut off and the script ends there
stopped() { said "sent=1 exit=\(130\|-2\)\b" && ! said "Summary:" && [ ! -e "$WORK/sleeping.done" ]; }
for how in dies catches; do
    catch=""
    [ "$how" = dies ] || catch=1
    ctrl_c STUB_SLEEP_ON=ps STUB_CATCHES_INT="$catch"
    check "Ctrl-C in a plain docker call (docker $how): the check stops" stopped
    ctrl_c STUB_SLEEP_ON=dcgm-exporter STUB_CATCHES_INT="$catch"
    check "Ctrl-C in a call inside \$(...) (docker $how): the check stops" stopped
done

# The last update: scripts/.last-applied-commit and .running, as update.sh leaves
# them, in a scratch git checkout. scripts/tests/test-update-target.sh runs the advice.
echo "an update that did not finish"
U="$WORK/upd"
mkdir -p "$U/scripts" "$U/docker"
cp "$SCRIPT" "$U/scripts/"
cp -R "$HERE/../lib" "$U/scripts/"
g() {
    env GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
        git -C "$U" -c user.name=t -c user.email=t@test.invalid "$@"
}
# commit MESSAGE FILE...: change each file and commit; prints the commit
commit() {
    local message=$1 f
    shift
    for f in "$@"; do mkdir -p "$U/$(dirname "$f")"; echo "$message" > "$U/$f"; g add -f "$f"; done
    g commit -qm "$message" && g rev-parse HEAD
}
g init -q
g symbolic-ref HEAD refs/heads/main
C1=$(commit one docker/compose.webui.yml)
C2=$(commit two docker/compose.webui.yml)
# nothing for update.sh to do
C3=$(commit no-op docs/x.md README.md changelog.d/x.md .github/w.yml scripts/tool.sh \
    configs/authentik/a configs/kohya/a configs/axolotl/a ui/tests/a ui/tools/a loadout-manager/tests/a \
    overseer/tests/a docker/mcp/tests/a docker/mcp/srv/tests/a configs/prometheus/tests/a)
C4=$(commit unsorted some/new/file)
g branch -q side "$C1" && g switch -q side
S=$(commit other-line docker/compose.voice.yml)
g switch -q main
check "the scratch checkout has its commits" test -n "$C1" -a -n "$C2" -a -n "$C3" -a -n "$C4" -a -n "$S"
# at COMMIT: the branch main there
at() { g reset -q --hard "$1"; }
RECORD="$U/scripts/.last-applied-commit"
SCRIPT="$U/scripts/healthcheck.sh"
# upd [VAR=val...]: the record in its default place
upd() { healthy UPDATE_STATE_FILE= "$@"; }
short() { g rev-parse --short "$1"; }
# warned CAUSE: the summary names that cause instead of "all healthy", also at its end
warned() {
    [ "$rc" -eq 0 ] && said "No failed checks, but $1" && ! said "All services healthy" \
        && grep -qi "⚠.*$1: .*see Deployment above" <<<"$(tail -n 8 "$WORK/out")"
}
quiet() { said "All services healthy" && ! said "did not finish\|could not\|update\.sh"; }
# advised COMMIT: the command that applies it, there and at the end
advised() {
    said "fix: bash scripts/update.sh --to $(short "$1") (applies what is checked out, pulls nothing newer)" \
        && grep -q "bash scripts/update.sh --to $(short "$1"), see Deployment" <<<"$(tail -n 8 "$WORK/out")"
}
no_command() { ! said "bash scripts/update\.sh\|update\.sh --to"; }

at "$C3"
upd
check "no record: nothing said" quiet
base=$(warnings)
echo "$C3" > "$RECORD"
upd
check "record at HEAD (a finished update): nothing said" quiet
echo "${C3:0:12}" > "$RECORD"
upd
check "an abbreviated record of HEAD: nothing said" quiet
echo "$C2" > "$RECORD"
upd
check "only changes update.sh does nothing for: nothing said" quiet
at "$C2"; echo "$C3" > "$RECORD"
upd
check "the same, HEAD behind the record: nothing said" quiet
at "$C4"; echo "$C3" > "$RECORD"
upd
check "a path update.sh does not sort: when in doubt, warns" warned "the checkout is not all applied"

at "$C3"; echo "$C1" > "$RECORD"
upd
check "HEAD ahead: the summary names it" warned "the checkout is not all applied"
check "HEAD ahead: names both commits" \
    said "checkout ($(short "$C3")) is ahead of what update.sh last applied (${C1:0:7})"
check "HEAD ahead: advises --to HEAD" advised "$C3"
check "HEAD ahead: no claim that an update did not finish" bash -c '! grep -qi "did not finish" "$0"' "$WORK/out"
check "HEAD ahead: one more warning" test "$(warnings)" = "$(( ${base:-0} + 1 ))"
upd STUB_DOWN_PORTS=3000
check "with a failure too: still at the end" \
    bash -c '[ "$1" -ne 0 ] && tail -n 8 "$2" | grep -q "update.sh --to"' _ "$rc" "$WORK/out"

at "$C1"; echo "$C3" > "$RECORD"
upd
check "HEAD older: says so" warned "the checkout is older than what update.sh last applied"
check "HEAD older: no update command" no_command
check "HEAD older: says why there is none" said "first decide which commit this host should run"
at "$S"; echo "$C2" > "$RECORD"
upd
check "HEAD on another line: says so" warned "the checkout is on another line than what update.sh last applied"
check "HEAD on another line: no update command" no_command
at "$C3"; echo 0123456789012345678901234567890123456789 > "$RECORD"
upd
check "a record naming an unknown commit: could not compare" warned "the checkout could not be compared"
check "...says so" said "Could not compare the checkout.*the recorded commit cannot be compared"
check "...no update command" no_command
: > "$RECORD"
upd
check "an empty record: nothing said" quiet

echo "$C3" > "$RECORD"
: > "$RECORD.running"
upd
check "an empty .running: nothing said" quiet
printf 'compose.webui.yml open-webui\ncompose.webui.yml searxng off\n' > "$RECORD.running"
upd
check "stacks still to start: did not finish" warned "the last update did not finish"
check "stacks still to start: names them" said "still to start again: open-webui, searxng"
check "stacks still to start, HEAD at the record: advises --to HEAD" advised "$C3"
at "$C1"
upd
check "stacks to start and HEAD older: did not finish" warned "the last update did not finish"
check "...and says that it is older" said "did not finish (.*); the checkout ($(short "$C1")) is older"
check "...no update command" no_command
rm -f "$RECORD"; at "$C3"
upd
check "only .running, no record: advises --to HEAD" advised "$C3"
echo "$C1" > "$RECORD"

g switch -q --detach
upd
check "detached HEAD: update.sh refuses it, a branch comes first" \
    said "fix: update.sh refuses a detached HEAD: git switch -c <new-branch>, then bash scripts/update.sh --to $(short "$C3")"
check "detached HEAD: the end line gives no command to run at once" \
    bash -c '! tail -n 8 "$0" | grep -q "update.sh --to"' "$WORK/out"
g switch -q main

rm -f "$RECORD.running"
# update.sh holds $RECORD.running.lock while it runs
: > "$RECORD.running.lock"
upd
check "a lock file nobody holds: warns" warned "the checkout is not all applied"
exec 8>>"$RECORD.running.lock"
flock -n 8
upd
check "an update running now: exit 0, no warning" \
    bash -c '[ "$1" -eq 0 ] && grep -q "All services healthy" "$2" && ! grep -q "not all applied" "$2"' _ "$rc" "$WORK/out"
check "an update running now: says so" said "update.sh is running now"
check "an update running now: not counted" test "$(warnings)" = "$base"
exec 8>&-
rm -f "$RECORD.running.lock"

# update.sh's own override of the record's place
echo "$C1" > "$WORK/elsewhere-record"
echo "$C3" > "$RECORD"
upd UPDATE_STATE_FILE="$WORK/elsewhere-record"
check "UPDATE_STATE_FILE: that record is read" warned "the checkout is not all applied"

echo "$C1" > "$RECORD"
# another user's checkout: git refuses it
upd GIT_TEST_ASSUME_DIFFERENT_OWNER=1 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
check "git refuses the checkout: could not compare" warned "the checkout could not be compared"
check "...says why" said "git cannot read this checkout, see: git -C $U status"
check "...no update command" no_command
mv "$U/.git" "$WORK/upd-git"
upd
check "no .git: could not compare" warned "the checkout could not be compared"
check "...says why" said "there is no .git here"
echo 'compose.webui.yml open-webui' > "$RECORD.running"
upd
check "no .git, .running: did not finish" warned "the last update did not finish"
check "no .git, .running: no update command" no_command
rm -f "$RECORD" "$RECORD.running"
upd
check "no .git, no record: nothing said" quiet
SCRIPT="$(cd "$HERE/.." && pwd)/healthcheck.sh"

# The data-disk marker (lib/data-disk.sh has its own test), in a copy of its own.
echo "the data-disk marker"
D="$WORK/storage"
R="$WORK/disk-repo"
mkdir -p "$D" "$WORK/disk-bin" "$R/scripts" "$R/docker"
cp "$SCRIPT" "$R/scripts/"
cp -R "$HERE/../lib" "$R/scripts/"
SCRIPT="$R/scripts/healthcheck.sh"
# findmnt: the storage root has a disk of its own, mounted with STUB_OPTIONS;
# STUB_SYSDISK=1: it is a folder on the system disk. Reading the marker hangs with
# STUB_HANG_DISK=1.
cat > "$WORK/disk-bin/findmnt" <<'EOF'
#!/usr/bin/env bash
case "$*" in
    *--fstab*) exit 1 ;;
    *OPTIONS*) echo "${STUB_OPTIONS:-rw,relatime}" ;;
    *) if [ -n "${STUB_SYSDISK:-}" ]; then echo /; else echo "${!#}"; fi ;;
esac
EOF
# shellcheck disable=SC2016  # the stubs' own expansions
printf '#!/usr/bin/env bash\nif [ -n "${STUB_HANG_DISK:-}" ] && [[ "${!#}" == */ai-workstation-data-disk ]]; then exec sleep 30; fi\nexec %s "$@"\n' \
    "$(command -v cat)" > "$WORK/disk-bin/cat"
chmod +x "$WORK/disk-bin"/*
disk_hc() {
    run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" PATH="$WORK/disk-bin:$STUB:$PATH" "$@"
    rc=$?
}
lines_with() { [ "$(grep -c -- "$1" "$WORK/out")" -eq "$2" ]; }
summary() { grep -A1 'Summary:' "$WORK/out" | tail -n 1; }
disk_hc
check "never set: exit 0" test "$rc" -eq 0
check "never set: one line says how to set it" lines_with "Data disk: no marker is set for $D" 1
never=$(summary) warnings=$(grep -c 'warning(s)' "$WORK/out")
disk_hc DATA_DISK_HINTED="$D"
check "never set, said by start-all.sh already: not again" lines_with "Data disk" 0
check "never set: the hint counts as nothing" test "$(summary)" = "$never"
disk_hc STUB_SYSDISK=1
check "never set, a folder on the system disk: not a word" lines_with "Data disk" 0
check "never set, a folder on the system disk: the same result" test "$rc $(summary)" = "0 $never"

printf 'disk-id-1 %s\n' "$D" > "$R/scripts/.data-disk"
printf 'disk-id-1\n' > "$D/ai-workstation-data-disk"
disk_hc
check "set and present: exit 0" test "$rc" -eq 0
check "set and present: said as a passed check" said "Data disk: $D holds this machine's marker"
check "set and present: no warning for it" test "$(grep -c 'warning(s)' "$WORK/out")" = "$warnings"
rm "$D/ai-workstation-data-disk"
disk_hc
check "set and absent: exit 1" test "$rc" -ne 0
check "set and absent: a plain sentence, said again at the end" lines_with "does not hold this machine's data-disk marker" 2
check "set and absent: the other checks still run" probed "localhost:8004/health"
echo disk-id-2 > "$D/ai-workstation-data-disk"
disk_hc
check "another disk's marker: exit 1" test "$rc" -ne 0
check "another disk's marker: says so" said "holds the marker of another disk"
echo disk-id-1 > "$D/ai-workstation-data-disk"
disk_hc STUB_OPTIONS=ro,relatime
check "read-only: exit 1" test "$rc" -ne 0
check "read-only: says so" said "is mounted read-only"
disk_hc STUB_HANG_DISK=1 DATA_DISK_TIMEOUT=1
check "a disk that does not answer: exit 1" test "$rc" -ne 0
check "a disk that does not answer: says so" said "did not answer in time"
if [ "$(id -u)" -ne 0 ]; then
    chmod 000 "$D/ai-workstation-data-disk"
    disk_hc
    check "unreadable marker: exit 0" test "$rc" -eq 0
    check "unreadable marker: a warning with the fix" said "Data disk not checked: this user cannot read .*sudo chmod 644"
    chmod 644 "$D/ai-workstation-data-disk"
fi
rm -f "$D/ai-workstation-data-disk"
SCRIPT="$(cd "$HERE/.." && pwd)/healthcheck.sh"

# The paths the health check passes over are ones update.sh does nothing for: every
# tracked file under them goes through update.sh's own sorting of changed paths.
ROOT="$(cd "$HERE/../.." && pwd)"
excluded=()
while read -r p; do excluded+=("$p"); done < <(
    sed -n '/^UPDATE_NO_ACTION=(/,/)$/p' "$SCRIPT" | grep -o "':(exclude)[^']*'" | sed "s/^':(exclude)//; s/'\$//")
passed_over=$(git -C "$ROOT" ls-files -- "${excluded[@]}")
acted_on=$(CHANGED="$passed_over" bash -c '
    overseer_configured() { true; }
    add_compose() { echo "add_compose $1"; }
    MOUNT_CHANGED=()
    eval "$(sed -n "/^while IFS= read -r f; do\$/,/^done <<< \"\$CHANGED\"\$/p" "$0")"
    # every flag that loop can set
    for v in $(grep -o "[A-Z_]*_CHANGED=true" "$0" | cut -d= -f1 | sort -u); do
        [ "${!v:-}" != true ] || echo "$v"
    done
    [ ${#MOUNT_CHANGED[@]} -eq 0 ] || echo "${MOUNT_CHANGED[@]}"' "$ROOT/scripts/update.sh" 2>&1)
check "the passed-over list was read" test "${#excluded[@]}" -ge 10 -a "$(wc -l <<<"$passed_over")" -ge 50
check "update.sh does nothing for any of them" test -z "$acted_on"
[ -z "$acted_on" ] || echo "$acted_on" | sort | uniq -c
# the same run does see a path that update.sh acts on
check "...and the check can tell" test -n "$(CHANGED=ui/src/x bash -c '
    eval "$(sed -n "/^while IFS= read -r f; do\$/,/^done <<< \"\$CHANGED\"\$/p" "$0")"
    [ "${UI_CHANGED:-}" != true ] || echo yes' "$ROOT/scripts/update.sh")"

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
