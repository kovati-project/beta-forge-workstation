#!/usr/bin/env bash
# Test harness for scripts/validate-phase03.sh: a passing default stack, the
# opt-in vLLM pair A, and each failure (container down, wrong model, API down,
# Ollama left over, docker missing or failing, model directories missing). The
# exit code is the number of failed checks.
#
# The script runs as a copy in a throwaway repo with /data/ rewritten to a
# scratch directory (as test-validate-phases.sh does), against stub `docker`
# and `curl` first on PATH. Nothing touches Docker, the network or the GPUs.
#
# Usage: bash scripts/tests/test-validate-phase03.sh      (exit 0 = all passed)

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
    if "$@"; then pass "$desc"; else fail "$desc"; sed 's/^/       /' <<<"${OUT:-}" | tail -15; fi
}
says()    { grep -qF -- "$1" <<<"$OUT"; }
lacks()   { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()   { [[ "$RC" -eq "$1" ]]; }
crosses() { [[ "$(grep -c '✗' <<<"$OUT")" -eq "$1" ]]; }
log_lacks() { ! grep -Eq -- "$1" "$LOG"; }
plain()   { sed 's/\x1b\[[0-9;]*m//g'; }   # drop the colour codes

# ── throwaway repo ────────────────────────────────────────────────────────────
REPO="$WORK/repo"
DATA="$WORK/data"
mkdir -p "$REPO/scripts/lib" "$WORK/home"
sed "s#/data/#$DATA/#g" "$ROOT/scripts/validate-phase03.sh" > "$REPO/scripts/validate-phase03.sh"
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
grep -q "$DATA/models/vllm" "$REPO/scripts/validate-phase03.sh" || { echo "FAIL: /data/ was not rewritten"; exit 1; }

# ── stubs ─────────────────────────────────────────────────────────────────────
# Knobs:
#   STUB_RUNNING     space-separated running container names
#   STUB_DOCKER_DOWN=1  every docker call fails (daemon not running)
#   STUB_OLLAMA=1    an ollama container exists (running or not)
#   STUB_OLLAMA_OTHER=1  "ollama" names an image/volume only: a bare inspect finds it
#   STUB_PAIR_GPUS   host GPUs reserved for vllm-pair-a (default 0,3; "none" = no reservation)
#   STUB_MODEL_8002 / STUB_MODEL_8003   model id each port serves
#   STUB_CURL_DOWN   space-separated ports that refuse connections
#   STUB_METRICS     loadout-manager's /metrics; unset: it answers 401
#   STUB_HEALTH      healthcheck of a running vllm-* container (default healthy)
#   STUB_SICK        space-separated vllm-* containers whose healthcheck says unhealthy
#   STUB_STOPPED     space-separated containers that exist and do not run
BIN="$WORK/bin"
LOG="$WORK/calls.log"
mkdir -p "$BIN"
cat > "$BIN/docker" <<EOF
#!/usr/bin/env bash
echo "docker \$*" >> "$LOG"
[ "\${STUB_DOCKER_DOWN:-0}" = 1 ] && { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
case "\$*" in
  "ps --format {{.Names}}") for n in \${STUB_RUNNING:-}; do echo "\$n"; done ;;
  "ps -aq") [ "\${STUB_OLLAMA:-0}" = 1 ] && echo 0123456789ab; exit 0 ;;
  "ps -q") ;;   # the script asks Docker first
  "inspect --type container ollama") [ "\${STUB_OLLAMA:-0}" = 1 ] && { echo '[{}]'; exit 0; }; echo '[]'; exit 1 ;;
  "inspect ollama") { [ "\${STUB_OLLAMA:-0}" = 1 ] || [ "\${STUB_OLLAMA_OTHER:-0}" = 1 ]; } && { echo '[{}]'; exit 0; }; exit 1 ;;
  # As the real container: compose sets no CUDA_VISIBLE_DEVICES for pair A.
  "exec vllm-pair-a env") echo PATH=/usr/bin; echo NCCL_P2P_LEVEL=NVL ;;
  "inspect --type container -f {{range .HostConfig.DeviceRequests}}{{join .DeviceIDs \",\"}}{{end}} vllm-pair-a")
    g=\${STUB_PAIR_GPUS:-0,3}; [ "\$g" = none ] && g=; echo "\$g" ;;
  "inspect -f {{if .State.Health}}"*" vllm-"*)
    [[ " \${STUB_SICK:-} " == *" \${!#} "* ]] && echo unhealthy || echo "\${STUB_HEALTH:-healthy}" ;;
  "inspect --type container vllm-"*) [[ " \${STUB_STOPPED:-} " == *" \${!#} "* ]] ;;
  *) echo "stub docker: unhandled: \$*" >&2; exit 99 ;;
esac
EOF
cat > "$BIN/curl" <<EOF
#!/usr/bin/env bash
echo "curl \$*" >> "$LOG"
url=\${!#}
port=\${url#http://localhost:}; port=\${port%%/*}
for p in \${STUB_CURL_DOWN:-}; do [ "\$p" = "\$port" ] && exit 7; done
case "\$port" in
  8002) echo "{\"object\":\"list\",\"data\":[{\"id\":\"\${STUB_MODEL_8002:-qwen3.8-27b}\",\"object\":\"model\"}]}" ;;
  8003) echo "{\"object\":\"list\",\"data\":[{\"id\":\"\${STUB_MODEL_8003:-nomic-embed-text}\",\"object\":\"model\"}]}" ;;
  8000) echo "\${STUB_BODY_8000-{\"object\":\"list\",\"data\":[]\}}" ;;
  8800) [ "\${url##*/}" = metrics ] && [ -n "\${STUB_METRICS:-}" ] || exit 22; echo "\$STUB_METRICS" ;;
  *) exit 7 ;;
esac
EOF
# Anything that would change the host records its call and fails.
for c in sudo systemctl nvidia-smi; do
    printf '#!/usr/bin/env bash\necho "%s $*" >> "%s"\nexit 1\n' "$c" "$LOG" > "$BIN/$c"
done
chmod +x "$BIN"/*

DEFAULT_RUNNING="vllm-4gpu vllm-embed loadout-manager"
run() { # run [VAR=value ...]: sets OUT and RC
    : > "$LOG"
    OUT=$(env HOME="$WORK/home" PATH="$BIN:$PATH" STUB_RUNNING="$DEFAULT_RUNNING" \
        LOADOUT_STATE_FILE="$WORK/state.json" "$@" \
        timeout 60 bash "$REPO/scripts/validate-phase03.sh" 2>&1 </dev/null)
    RC=$?
    OUT=$(plain <<<"$OUT")
}
mkdir -p "$DATA/models/vllm" "$DATA/models/hf-cache"

echo "validate-phase03.sh: default stack healthy"
run
check "exits 0"                                rc_is 0
check "every automated check passes (7)"       says "Result: 7 passed, 0 failed, 0 manual checks"
check "says READY"                             says "Phase 03 READY"
check "no check fails"                         crosses 0
check "vllm-4gpu serving qwen3.8-27b"          says "✓ vllm-4gpu serving qwen3.8-27b"
check "Ollama container removed"               says "✓ Ollama container removed"
check "pair A reported as not running"         says "vLLM pair A not running (opt-in profile: inference-pair-a)"
check "model directories found"                says "✓ $DATA/models/hf-cache exists"
check "asks the APIs with a time limit"        grep -q -- "curl -sf --max-time 10 http://localhost:8002/v1/models" "$LOG"
check "  the embed API too"                    grep -q -- "curl -sf --max-time 10 http://localhost:8003/v1/models" "$LOG"
check "only reads: no sudo, systemctl or nvidia-smi" log_lacks '^(sudo|systemctl|nvidia-smi) '
check "only reads: no docker start/stop/rm/run" log_lacks '^docker (start|stop|rm|run|compose|kill|restart)'

echo "validate-phase03.sh: failures"
run STUB_RUNNING="vllm-embed"
check "vllm-4gpu down: exit 1"                 rc_is 1
check "vllm-4gpu down: reported"               says "✗ vllm-4gpu container running"
check "vllm-4gpu down: says NOT READY"         says "Phase 03 NOT READY"

run STUB_MODEL_8002=qwen3.8-27b-fp8
check "another model on 8002 is not qwen3.8-27b (exact id)" says "✗ vllm-4gpu serving qwen3.8-27b"
check "  exit 1"                               rc_is 1

run STUB_CURL_DOWN="8002 8003"
check "both APIs down: exit 2"                 rc_is 2
check "  embed API reported"                   says "✗ vllm-embed serving nomic-embed-text"

run STUB_MODEL_8003=bge-m3
check "embed serving another model fails"      says "✗ vllm-embed serving nomic-embed-text"

run STUB_OLLAMA=1
check "a leftover ollama container fails"      says "✗ Ollama container removed"
check "  exit 1"                               rc_is 1

run STUB_OLLAMA_OTHER=1
check "an ollama image or volume is not an ollama container" says "✓ Ollama container removed"
check "  exit 0"                               rc_is 0

run STUB_DOCKER_DOWN=1
check "docker daemon down: the 3 docker checks fail, and the line that says why" crosses 4
check "  Ollama is not counted as removed"     says "✗ Ollama container removed"
check "  exit 4"                               rc_is 4

# docker missing: a PATH without any docker (bash runs by its full path).
NODOCKER="$WORK/nodocker"
mkdir -p "$NODOCKER"
cp "$BIN/curl" "$NODOCKER/"
for t in bash grep sed tr cat env dirname; do   # wrappers: no docker among them
    p=$(command -v "$t") && printf '#!%s\nexec %q "$@"\n' "$(command -v sh)" "$p" > "$NODOCKER/$t"
done
chmod +x "$NODOCKER"/*
BASH_BIN=$(command -v bash)
: > "$LOG"
OUT=$(env -i HOME="$WORK/home" PATH="$NODOCKER" LOADOUT_STATE_FILE="$WORK/state.json" \
    "$BASH_BIN" "$REPO/scripts/validate-phase03.sh" 2>&1 </dev/null)
RC=$?
OUT=$(plain <<<"$OUT")
check "docker missing: the 3 docker checks fail, and the line that says why" crosses 4
check "  Ollama is not counted as removed"     says "✗ Ollama container removed"
check "  still prints the summary"             says "Result: 4 passed, 4 failed"
check "  exit 4"                               rc_is 4

rm -rf "${DATA:?}/models/hf-cache"
run
check "hf-cache missing: reported"             says "✗ $DATA/models/hf-cache exists"
check "  exit 1"                               rc_is 1
rm -rf "${DATA:?}/models"
run
check "both model directories missing: exit 2" rc_is 2
mkdir -p "$DATA/models/vllm" "$DATA/models/hf-cache"

echo "validate-phase03.sh: vLLM pair A"
# The loadout inference-pair-a: pair A and embeddings, no vllm-4gpu.
PAIR_RUNNING="vllm-pair-a vllm-embed loadout-manager"
run STUB_RUNNING="$PAIR_RUNNING" STUB_CURL_DOWN=8002
check "pair A loadout healthy: exits 0"        rc_is 0
check "  says READY"                           says "Phase 03 READY"
check "  vllm-4gpu skipped, with the reason"   says "vllm-4gpu not checked: vllm-pair-a is using its GPUs"
check "  and pair A has a healthy container"   says "✓ vllm-pair-a container healthy (state: healthy)"
check "  5 default checks and 4 for pair A"    says "Result: 9 passed, 0 failed, 4 manual checks"
run STUB_RUNNING="$PAIR_RUNNING" STUB_CURL_DOWN="8000 8002"
check "pair A loadout, API down: exit 1"       rc_is 1
check "compose reserves the GPUs the script expects" grep -qF "device_ids: ['0', '3']" \
    <(sed -n '/^  vllm-pair-a:/,/^  vllm-pair-b:/p' "$ROOT/docker/compose.inference.yml")

run STUB_RUNNING="$DEFAULT_RUNNING vllm-pair-a"
check "pair A healthy: exits 0"                rc_is 0
check "  API checked on :8000"                 says "✓ vLLM pair A API responding"
check "  on GPU 0+3"                           says "✓ vLLM pair A using GPU 0+3"
check "  4 manual checks listed"               says "Result: 11 passed, 0 failed, 4 manual checks"
check "  NCCL manual check named"              says "No NCCL errors"
check "  nvidia-smi is only suggested, not run" log_lacks '^nvidia-smi'

run STUB_RUNNING="$DEFAULT_RUNNING vllm-pair-a" STUB_PAIR_GPUS=1,2
check "pair A on the wrong GPUs fails"         says "✗ vLLM pair A using GPU 0+3"
check "  exit 1"                               rc_is 1
for g in 0 0,3,1 10,3 none; do
    run STUB_RUNNING="$DEFAULT_RUNNING vllm-pair-a" STUB_PAIR_GPUS=$g
    check "pair A with GPUs '$g' fails"        says "✗ vLLM pair A using GPU 0+3"
done

run STUB_RUNNING="$DEFAULT_RUNNING vllm-pair-a" STUB_CURL_DOWN=8000
check "pair A API down fails"                  says "✗ vLLM pair A API responding"
run STUB_RUNNING="$DEFAULT_RUNNING vllm-pair-a" STUB_BODY_8000='<html>another program</html>'
check "a web page on :8000 fails"              says "✗ vLLM pair A API responding"

echo "validate-phase03.sh: the active loadout"
metrics() { # metrics <loadout or ""> [service...]: /metrics, as the manager writes it
    local p=$1 s
    shift
    echo 'loadout_switching 0'
    [[ -z "$p" ]] || echo "loadout_active_profile_info{profile=\"$p\"} 1"
    for s in "$@"; do echo "loadout_service_expected{profile=\"$p\",service=\"$s\"} 1"; done
}
NONE_UP=(STUB_RUNNING=loadout-manager STUB_CURL_DOWN="8000 8002 8003")

run STUB_METRICS="$(metrics inference-4gpu vllm-4gpu vllm-embed whisper)"
check "default loadout healthy: 7 checks"      says "Result: 7 passed, 0 failed, 0 manual checks"
check "  needs no API key: only /metrics"      log_lacks ':8800/status'
run "${NONE_UP[@]}" STUB_METRICS="$(metrics inference-4gpu vllm-4gpu vllm-embed)"
check "default loadout, both down: exit 4"     rc_is 4

run STUB_RUNNING="vllm-huihui vllm-embed" STUB_CURL_DOWN=8002 STUB_METRICS="$(metrics inference-huihui-4gpu vllm-huihui vllm-embed)"
check "a loadout without vllm-4gpu: exits 0"   rc_is 0
check "  says it is not checked"               says "vllm-4gpu not checked: not expected by the active loadout 'inference-huihui-4gpu'"
check "  vllm-embed still checked"             says "✓ vllm-embed serving nomic-embed-text"

run "${NONE_UP[@]}" STUB_METRICS="$(metrics my-custom vllm-4gpu)"
check "a custom loadout with vllm-4gpu down"   says "✗ vllm-4gpu container running"
check "  vllm-embed is not in it"              says "vllm-embed not checked: not expected by the active loadout 'my-custom'"
check "  exit 2"                               rc_is 2

run "${NONE_UP[@]}" STUB_METRICS="$(metrics idle)"
check "idle, nothing up: exits 0"              rc_is 0
check "  both skipped"                         says "vllm-embed not checked: not expected by the active loadout 'idle'"

run STUB_METRICS="$(metrics "")"
check "no loadout active: default checked"     says "no loadout is active: checking the default stack"
check "  7 checks"                             says "Result: 7 passed, 0 failed"
run "${NONE_UP[@]}" STUB_METRICS="$(metrics "")"
check "no loadout active, nothing up: exit 4"  rc_is 4

run "${NONE_UP[@]}" STUB_METRICS="$(metrics gone-loadout)"
check "unknown loadout: default checked"       says "lists no service for loadout 'gone-loadout': checking the default stack"
check "  nothing up: exit 4"                   rc_is 4

run "${NONE_UP[@]}"
check "manager refuses /metrics, nothing up: exit 4" rc_is 4
check "  says why the default is checked"      says "the Loadout Manager did not answer: checking the default stack"
run "${NONE_UP[@]}" STUB_METRICS="404 page not found"
check "not the manager's metrics: exit 4"      rc_is 4

run STUB_METRICS="loadout_switching 1" STUB_RUNNING="$DEFAULT_RUNNING vllm-pair-a" STUB_CURL_DOWN=8000
check "switch in progress: fails"              says "✗ vLLM not checked: a loadout switch is in progress, run this again"
check "  only that"                            rc_is 1
check "  no vllm-4gpu verdict"                 lacks "vllm-4gpu"
check "  pair A not judged either"             lacks "pair A"

HUIHUI=(STUB_METRICS="$(metrics inference-huihui-4gpu vllm-huihui vllm-embed)")
UP=(STUB_RUNNING="vllm-huihui vllm-embed" STUB_CURL_DOWN=8002)
run "${UP[@]}" "${HUIHUI[@]}"
check "huihui healthy: reported"               says "✓ vllm-huihui container healthy (state: healthy)"
check "  6 checks, vllm-embed not twice"       says "Result: 6 passed, 0 failed"
for state in starting unhealthy; do
    run "${UP[@]}" "${HUIHUI[@]}" STUB_HEALTH=$state
    check "huihui $state: fails"               says "✗ vllm-huihui container healthy (state: $state)"
    check "  only that"                        rc_is 1
done
run STUB_RUNNING=vllm-embed "${HUIHUI[@]}" STUB_STOPPED=vllm-huihui
check "huihui stopped: fails"                  says "✗ vllm-huihui container healthy (state: stopped)"
check "  only that"                            rc_is 1
run STUB_RUNNING=vllm-embed "${HUIHUI[@]}"
check "huihui missing: fails"                  says "✗ vllm-huihui container healthy (state: missing)"
check "  only that"                            rc_is 1
run STUB_RUNNING="vllm-embed vllm-a" STUB_HEALTH=unhealthy STUB_METRICS="$(metrics my-custom vllm-a vllm-b vllm-embed)"
check "custom loadout: each vllm service"      says "✗ vllm-a container healthy (state: unhealthy)"
check "  the second too"                       says "✗ vllm-b container healthy (state: missing)"
check "  two failures"                         rc_is 2

run STUB_METRICS="$(metrics idle)"
check "no vllm service in the loadout: said"   says "the active loadout 'idle' has no vllm service"
run STUB_METRICS="$(metrics inference-4gpu vllm-4gpu vllm-embed)"
check "  not said when it has one"             lacks "has no vllm service"
check "  vllm-4gpu not checked twice"          says "Result: 7 passed, 0 failed"

PAIR_METRICS="$(metrics inference-pair-a vllm-pair-a vllm-embed)"
run STUB_RUNNING="vllm-pair-a vllm-embed" STUB_CURL_DOWN=8002 STUB_METRICS="$PAIR_METRICS"
check "pair A loadout healthy: exits 0"        rc_is 0
check "  pair A not reported twice"            lacks "vllm-pair-a container healthy"
run STUB_RUNNING=vllm-embed STUB_CURL_DOWN="8000 8002" STUB_PAIR_GPUS=none STUB_METRICS="$PAIR_METRICS"
check "pair A loadout, pair A down: reported"  says "✗ vLLM pair A container running"
check "  API too"                              says "✗ vLLM pair A API responding"
check "  and the GPUs: exit 3"                 rc_is 3

echo "validate-phase03.sh: the manager does not say what should run, another chat server does"
# every chat server besides vllm-4gpu takes GPUs that it needs all of
OTHERS=$(sed -n 's/^  \(vllm-[a-z0-9-]*\):$/\1/p' "$ROOT/docker/compose.inference.yml" \
    | grep -vx -e vllm-4gpu -e vllm-embed)
check "compose has the other chat servers"     test "$(wc -w <<<"$OTHERS")" -ge 6
for svc in $OTHERS; do
    run STUB_RUNNING="$svc vllm-embed" STUB_CURL_DOWN=8002
    check "$svc healthy: exits 0"              rc_is 0
    check "  vllm-4gpu skipped, naming it"     says "vllm-4gpu not checked: $svc is using its GPUs"
    check "  its container health is checked"  says "✓ $svc container healthy (state: healthy)"
    run STUB_RUNNING="$svc vllm-embed" STUB_CURL_DOWN=8002 STUB_SICK="$svc"
    check "$svc unhealthy: fails"              says "✗ $svc container healthy (state: unhealthy)"
    check "  only that"                        rc_is 1
done
ALONE=(STUB_RUNNING="vllm-huihui vllm-embed" STUB_CURL_DOWN=8002)
run "${ALONE[@]}" STUB_HEALTH=starting
check "still loading: fails"                   says "✗ vllm-huihui container healthy (state: starting)"
check "  not READY"                            says "Phase 03 NOT READY"
run "${ALONE[@]}" STUB_HEALTH=none
check "a container without a health check: fails" says "✗ vllm-huihui container healthy (state: none)"
run STUB_RUNNING="my-vllm-huihui vllm-embed" STUB_CURL_DOWN=8002
check "only names that begin with vllm- count" says "✗ vllm-4gpu container running"
run "${ALONE[@]}"
check "the manager's silence is said"          says "the Loadout Manager did not answer: checking the default stack"
run "${ALONE[@]}" STUB_METRICS="$(metrics "")"
check "no loadout active: the same rule"       says "vllm-4gpu not checked: vllm-huihui is using its GPUs"
check "  exits 0"                              rc_is 0
run "${ALONE[@]}" STUB_METRICS="$(metrics gone-loadout)"
check "unknown loadout: the same rule"         says "vllm-4gpu not checked: vllm-huihui is using its GPUs"
check "  exits 0"                              rc_is 0
DUAL=(STUB_RUNNING="vllm-huihui-coder-fp8 vllm-huihui-fp8 vllm-embed" STUB_CURL_DOWN=8002)
run "${DUAL[@]}"
check "two servers: one line names the first"  grep -qE 'vllm-4gpu not checked: vllm-huihui-coder-fp8 is using its GPUs$' <<<"$OUT"
check "two servers: both checked"              says "✓ vllm-huihui-fp8 container healthy"
check "  7 checks and no failure"              says "Result: 7 passed, 0 failed"
run "${DUAL[@]}" STUB_SICK=vllm-huihui-fp8
check "  the second one unhealthy: fails"      says "✗ vllm-huihui-fp8 container healthy (state: unhealthy)"
check "  only that"                            rc_is 1
run STUB_RUNNING="vllm-4gpu vllm-pair-b vllm-embed" STUB_SICK=vllm-pair-b
check "vllm-4gpu runs beside a sick one: fails" says "✗ vllm-pair-b container healthy (state: unhealthy)"
check "  vllm-4gpu is still checked"           says "✓ vllm-4gpu serving qwen3.8-27b"
check "  only that"                            rc_is 1
run STUB_RUNNING="vllm-4gpu vllm-huihui vllm-embed" STUB_CURL_DOWN=8002
check "vllm-4gpu runs and does not answer: fails" says "✗ vllm-4gpu serving qwen3.8-27b"
check "  only that"                            rc_is 1
run STUB_RUNNING=vllm-embed STUB_CURL_DOWN=8002
check "no chat server at all: fails"           says "✗ vllm-4gpu container running"
check "  exit 2"                               rc_is 2
run STUB_RUNNING="vllm-huihui" STUB_CURL_DOWN="8002 8003"
check "vllm-embed is still checked"            says "✗ vllm-embed container running"
check "  exit 2"                               rc_is 2
run STUB_RUNNING="$DEFAULT_RUNNING vllm-huihui" STUB_SICK=vllm-huihui \
    STUB_METRICS="$(metrics inference-4gpu vllm-4gpu vllm-embed)"
check "manager up: only the loadout's servers" says "Result: 7 passed, 0 failed, 0 manual checks"

echo "validate-phase03.sh: the manager does not say what should run, pair B runs"
# The script leaves vllm-embed out beside vllm-pair-b only. It holds while pair B
# asks for so much of GPU 1 that both do not fit, and no other chat server does.
# shellcheck disable=SC2016  # awk program, not shell expansions
NO_ROOM=$(awk '
    /^ *#/ { next }
    /^  [a-z0-9-]+:( *#.*)?$/ { svc = $1; sub(/:$/, "", svc); next }
    $1 == "--gpu-memory-utilization" { util[svc] = $2 }
    $1 == "device_ids:" && /[^0-9]1[^0-9]/ { gpu1[svc] = 1 }
    END { for (s in util)
              if (s != "vllm-embed" && s in gpu1 && util[s] + util["vllm-embed"] > 0.999) print s }
' "$ROOT/docker/compose.inference.yml")
check "compose: only pair B leaves no room on GPU 1" test "$NO_ROOM" = vllm-pair-b
# shellcheck disable=SC2016  # awk program, not shell expansions
check "profiles.yaml: no loadout has pair B and vllm-embed" awk '
    /^  [a-z0-9-]+:( *#.*)?$/ { p = $1 }
    /^ +- vllm-pair-b( *#.*)?$/ { b[p] = 1 }
    /^ +- vllm-embed( *#.*)?$/  { e[p] = 1 }
    END { for (p in b) { n++; if (p in e) exit 1 }; exit !n }' "$ROOT/loadout-manager/profiles.yaml"

NO_ROOM_SAID="vllm-embed not checked: vllm-pair-b leaves no room for it on GPU 1"
PAIR_B=(STUB_RUNNING=vllm-pair-b STUB_CURL_DOWN="8002 8003")
run "${PAIR_B[@]}"
check "pair B alone: exits 0"                  rc_is 0
check "  says READY"                           says "Phase 03 READY"
check "  says why vllm-embed is left out"      says "$NO_ROOM_SAID"
check "  pair B's container health is checked" says "✓ vllm-pair-b container healthy (state: healthy)"
check "  4 checks"                             says "Result: 4 passed, 0 failed"
run STUB_RUNNING="comfyui rembg vllm-pair-b" STUB_CURL_DOWN="8002 8003"
check "what image-studio runs: exits 0"        rc_is 0
run "${PAIR_B[@]}" STUB_SICK=vllm-pair-b
check "pair B unhealthy: fails"                says "✗ vllm-pair-b container healthy (state: unhealthy)"
check "  only that"                            rc_is 1
for loadout in "" gone-loadout; do
    run "${PAIR_B[@]}" STUB_METRICS="$(metrics "$loadout")"
    check "loadout '$loadout': the same rule"  says "$NO_ROOM_SAID"
    check "  exits 0"                          rc_is 0
done
run STUB_RUNNING="vllm-pair-b vllm-embed" STUB_CURL_DOWN="8002 8003"
check "vllm-embed runs beside pair B: checked" says "✗ vllm-embed serving nomic-embed-text"
check "  only that"                            rc_is 1
run STUB_RUNNING="vllm-4gpu vllm-pair-b"
check "vllm-4gpu runs too: vllm-embed is wanted" says "✗ vllm-embed container running"
check "  not left out"                         lacks "vllm-embed not checked"
run STUB_RUNNING=vllm-4gpu STUB_CURL_DOWN=8003
check "vllm-4gpu without vllm-embed: fails"    says "✗ vllm-embed container running"
check "  exit 2"                               rc_is 2
run STUB_RUNNING=vllm-huihui-fp8 STUB_CURL_DOWN="8002 8003"
check "another server on GPU 1: vllm-embed is wanted" says "✗ vllm-embed container running"
check "  exit 2"                               rc_is 2
run STUB_RUNNING=vllm-pair-a STUB_CURL_DOWN="8002 8003"
check "pair A without vllm-embed: fails"       says "✗ vllm-embed container running"
check "  exit 2"                               rc_is 2
run "${PAIR_B[@]}" STUB_METRICS="$(metrics my-custom vllm-pair-b vllm-embed)"
check "manager up: the loadout decides"        says "✗ vllm-embed container running"
check "  exit 2"                               rc_is 2

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
