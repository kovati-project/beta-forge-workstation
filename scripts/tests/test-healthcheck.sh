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

# curl stub. Knobs (env):
#   STUB_STATUS_JSON=...      body of GET :8800/status
#   STUB_STATUS_DOWN=1        :8800/status fails (connection refused)
#   STUB_DOWN_PORTS="a b"     every request to these localhost ports fails (000)
#   STUB_CURL_LOG=file        every requested URL is appended here
# Everything else answers 200.
cat > "$STUB/curl" <<'STUBEOF'
#!/usr/bin/env bash
url="" want_code=0
while [ $# -gt 0 ]; do
  case "$1" in
    -w) want_code=1; shift 2 ;;
    -o|-X|-H|--max-time) shift 2 ;;
    -*) shift ;;
    *) url=$1; shift ;;
  esac
done
echo "$url" >> "${STUB_CURL_LOG:-/dev/null}"
port=${url#*://}; port=${port#*:}; port=${port%%/*}
for p in ${STUB_DOWN_PORTS:-}; do
  if [ "$p" = "$port" ]; then [ "$want_code" = 1 ] && printf 000; exit 7; fi
done
case "$url" in
  */status)
    if [ -n "${STUB_STATUS_DOWN:-}" ]; then exit 7; fi
    printf '%s' "${STUB_STATUS_JSON:-}"; exit 0 ;;
esac
[ "$want_code" = 1 ] && printf 200
exit 0
STUBEOF

# docker stub. Knobs (env):
#   STUB_RUNNING="a b"   containers `docker inspect` reports as running
#   STUB_PG_DOWN=1       `docker exec postgres pg_isready` fails
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
case "$1" in
  info) echo "Server Version: stub" ;;
  compose) echo "Docker Compose version stub" ;;
  inspect)
    c=${!#}
    for r in ${STUB_RUNNING:-}; do [ "$r" = "$c" ] && { echo true; exit 0; }; done
    echo "Error: No such object: $c" >&2; exit 1 ;;
  exec)
    if [ "$2" = postgres ] && [ "$3" = pg_isready ]; then
      if [ -n "${STUB_PG_DOWN:-}" ]; then
        echo "/var/run/postgresql:5432 - no response"; exit 2
      fi
      echo "/var/run/postgresql:5432 - accepting connections"; exit 0
    fi
    echo "stub docker: unhandled: $*" >&2; exit 99 ;;
  *) echo "stub docker: unhandled: $*" >&2; exit 99 ;;
esac
STUBEOF
chmod +x "$STUB/curl" "$STUB/docker"

# Containers the always-on checks look at.
ALWAYS_ON="authentik-postgres authentik-redis dcgm-exporter mcp-filesystem mcp-fetch"
HUIHUI_RUN="$ALWAYS_ON vllm-huihui vllm-huihui-coder vllm-embed"
HUIHUI_JSON='{"active_profile":"huihui","switching":false,"running_services":["vllm-huihui","vllm-huihui-coder","vllm-embed"],"last_error":null}'

# run_hc VAR=val...: run the real script in a clean env; output in $WORK/out, URLs in $WORK/curl.log
run_hc() {
    : > "$WORK/curl.log"
    env PATH="$STUB:$PATH" STUB_CURL_LOG="$WORK/curl.log" WORKSTATION_HOST=test.invalid \
        "$@" bash "$SCRIPT" > "$WORK/out" 2>&1
    return $?
}
probed() { grep -q "$1" "$WORK/curl.log"; }
not_probed() { ! grep -q "$1" "$WORK/curl.log"; }
said() { grep -q -- "$1" "$WORK/out"; }

echo "healthcheck.sh"

# 1. Huihui loadout, everything healthy: passes, probes :8004/:8005/:8003, never :8002
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON"
rc=$?
check "huihui loadout healthy: exit 0" test "$rc" -eq 0
check "huihui: probes vllm-huihui :8004" probed "localhost:8004/health"
check "huihui: probes vllm-huihui-coder :8005" probed "localhost:8005/health"
check "huihui: probes vllm-embed :8003" probed "localhost:8003/health"
check "huihui: does not demand vllm-4gpu :8002" not_probed "localhost:8002"
check "huihui: reports the active profile" said "huihui"

# 2. A running vLLM service that stopped answering fails
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_DOWN_PORTS="8005"
rc=$?
check "huihui-coder down: exit non-zero" test "$rc" -ne 0
check "huihui-coder down: named in output" said "vllm-huihui-coder"

# 3. Postgres down fails (the old HTTP-000 check passed here)
run_hc STUB_RUNNING="$HUIHUI_RUN" STUB_STATUS_JSON="$HUIHUI_JSON" STUB_PG_DOWN=1 STUB_DOWN_PORTS="5432"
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

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
