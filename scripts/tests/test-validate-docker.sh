#!/usr/bin/env bash
# Test harness for scripts/lib/validate-docker.sh in all validate-phase*.sh: a Docker
# that hangs, Ctrl-C while the docker CLI catches it, and a Docker that cannot be
# asked (not allowed, stopped, not installed).
#
# The scripts run in a throwaway repo with /data and /etc rewritten, against stubs.
# PATH holds the stubs and links to the system's tools without docker. Nothing
# touches Docker or the network. Ctrl-C is a real SIGINT to the process group of a
# script that runs in a session of its own.
#
# Usage: bash scripts/tests/test-validate-docker.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc (rc=${RC:-})"; sed 's/^/       /' <<<"${OUT:-}" | head -30; fi
}
says()    { grep -qF -- "$1" <<<"$OUT"; }
lacks()   { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()   { [[ "$RC" == "$1" ]]; }
times()   { [[ "$(grep -cF -- "$1" <<<"$OUT")" -eq "$2" ]]; }

PHASES="03 04 05 06 07 08 09 10 11 12 13"

# ── throwaway repo ────────────────────────────────────────────────────────────
REPO="$WORK/repo"
DATA="$WORK/data"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$WORK/etc" "$WORK/tmp" "$DATA"
cp -R "$ROOT/configs" "$ROOT/loadout-manager" "$REPO/" 2>/dev/null
cp "$ROOT"/docker/compose.*.yml "$REPO/docker/"
for f in "$ROOT"/scripts/validate-phase*.sh "$ROOT"/scripts/lib/*.sh; do
    sed -e "s#/data/#$DATA/#g" -e "s#/etc/docker#$WORK/etc#g" -e "s#/etc/ssh#$WORK/etc#g" \
        "$f" > "$REPO/${f#"$ROOT/"}"
done

# every script gets its limit, its Ctrl-C trap and docker_ask from this one
[[ -s "$REPO/scripts/lib/validate-docker.sh" ]] || { echo "FAIL: scripts/lib/validate-docker.sh is missing"; exit 1; }

# ── stubs ─────────────────────────────────────────────────────────────────────
STUB="$WORK/bin"
TOOLS="$WORK/tools"      # the system's tools, without docker
MARK="$WORK/mark"        # there once a docker call that catches Ctrl-C waits
mkdir -p "$STUB" "$TOOLS"
for d in /usr/bin /bin; do
    for f in "$d"/*; do
        [[ "${f##*/}" == docker* || -e "$TOOLS/${f##*/}" ]] || ln -s "$f" "$TOOLS/${f##*/}"
    done
done
# docker: STUB_STATE = denied | stopped (not `compose`, which needs no daemon).
# A call whose arguments match the regex STUB_HANG never answers; STUB_CATCH: nor
# does it, and on Ctrl-C it exits by itself, as the docker CLI can; STUB_SLOW: it
# answers after 5 s.
cat > "$STUB/docker" <<'STUB'
#!/bin/bash
[[ -z "${STUB_HANG:-}" || ! "$*" =~ $STUB_HANG ]] || exec sleep 300
if [[ -n "${STUB_CATCH:-}" && "$*" =~ $STUB_CATCH ]]; then
    sleep 300 & pid=$!
    trap 'kill "$pid"; exit 130' INT
    : > "$MARK"
    wait "$pid"
    exit 1
fi
[[ -z "${STUB_SLOW:-}" || ! "$*" =~ $STUB_SLOW ]] || sleep 5
if [[ $1 != compose ]]; then
    case "${STUB_STATE:-}" in
        denied) echo "permission denied while trying to connect to the Docker daemon socket" >&2; exit 1 ;;
        stopped) echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?" >&2; exit 1 ;;
    esac
fi
case "$1" in
    ps) printf '%s\n' vllm-4gpu vllm-embed comfyui rembg open-webui searxng loadout-manager label-studio \
            jupyterlab n8n mcp-filesystem postgres prometheus openhands whisper piper piper-openai \
            authentik authentik-worker authentik-postgres authentik-redis caddy ;;
    compose)
        services="kohya axolotl n8n mcp-filesystem minio qdrant postgres langfuse prometheus alertmanager grafana dcgm-exporter node-exporter cadvisor"
        if [[ " $* " == *" --services "* ]]; then printf '%s\n' $services; else printf '%s:\n' $services; fi ;;
esac
exit 0
STUB
# curl: every port answers, except those in STUB_DOWN
cat > "$STUB/curl" <<'STUB'
#!/bin/bash
[[ "$*" != */metrics* ]] || printf '%s\n' "${STUB_METRICS:-}"
for port in ${STUB_DOWN:-}; do [[ "$*" != *":$port/"* ]] || exit 7; done
[[ "$*" != *'%{http_code}'* ]] || printf 200
exit 0
STUB
for c in sudo ufw ss sshd nvidia-smi systemctl getent; do
    printf '#!/bin/bash\nexit 1\n' > "$STUB/$c"
done
chmod +x "$STUB"/*

# int.py <script>: runs it in a session of its own behind a shell that would go on
# (as deploy-all.sh --validate does), sends SIGINT to the group once docker waits.
cat > "$WORK/int.py" <<'PY'
import os, signal, subprocess, sys, time
signal.signal(signal.SIGINT, signal.SIG_DFL)   # a suite in the background ignores it
mark = os.environ["MARK"]
p = subprocess.Popen(["bash", "-c", 'bash "$1"; echo "CALLER WENT ON after $?"', "caller", sys.argv[1]],
                     stdin=subprocess.DEVNULL, start_new_session=True)
for _ in range(1200):
    if os.path.exists(mark) or p.poll() is not None:
        break
    time.sleep(0.05)
if not os.path.exists(mark):
    print("NO DOCKER CALL WAITED", flush=True)
else:
    os.killpg(p.pid, signal.SIGINT)
try:
    rc = p.wait(30)
except subprocess.TimeoutExpired:
    print("STILL RUNNING", flush=True)
    rc = 99
try:
    os.killpg(p.pid, signal.SIGKILL)   # what the script left, if anything
except ProcessLookupError:
    pass
sys.exit(130 if rc == -signal.SIGINT else rc if rc >= 0 else 100)
PY

plain() { sed 's/\x1b\[[0-9;]*m//g'; }
# run <phase> [VAR=value]...: sets OUT, RC and TOOK
run() {
    local n=$1 started=$SECONDS
    shift
    OUT=$(cd "$REPO" && env -i HOME="$WORK" PATH="${RUN_PATH:-$STUB:$TOOLS}" TMPDIR="$WORK/tmp" \
        PHASE09_TIMEOUT=0 PHASE10_TIMEOUT=0 "$@" \
        timeout 120 bash "scripts/validate-phase$n.sh" 2>&1 </dev/null)
    RC=$?
    TOOK=$(( SECONDS - started ))
    OUT=$(plain <<<"$OUT")
}
interrupt() { # interrupt <phase> [VAR=value]...: sets OUT and RC
    local n=$1
    shift
    rm -f "$MARK"
    OUT=$(cd "$REPO" && env -i HOME="$WORK" PATH="$STUB:$TOOLS" TMPDIR="$WORK/tmp" MARK="$MARK" \
        DOCKER_CALL_TIMEOUT=300 PHASE09_TIMEOUT=0 PHASE10_TIMEOUT=0 "$@" \
        python3 "$WORK/int.py" "scripts/validate-phase$n.sh" 2>&1 </dev/null)
    RC=$?
}
# What must not be said of containers and compose files when nothing could be asked
CLAIMS='✗ .*(yml is valid|services? defined)$|not running|NOT running \(correct|container running$|container is missing|state: (missing|stopped)|not accepting|syntax error|Service not defined'
claims_nothing() {
    local claimed
    claimed=$(grep -E -- "$CLAIMS" <<<"$OUT" | grep -v 'not checked')
    [[ -z "$claimed" ]]
}
said_first() { # the reason comes before the first verdict of a check
    [[ "$(grep -m1 -E '✓|✗|⊘' <<<"$OUT")" == *"Docker cannot be asked:"* ]]
}
summed_up() { grep -qE '(Result:|Automated checks: [0-9]+ passed|Phase 13 .*(PASSED|issue))' <<<"$OUT"; }

echo "Docker answers"
for n in $PHASES; do
    run "$n"
    check "phase $n: says nothing about Docker itself" lacks 'Docker cannot be asked'
    check "phase $n: ...nor that it does not answer" lacks 'Docker does not answer'
done

# ── cannot be asked ───────────────────────────────────────────────────────────
NODOCKER="$WORK/nodocker-bin"
cp -R "$STUB" "$NODOCKER"
rm "$NODOCKER/docker"
for case in denied stopped missing; do
    echo "Docker cannot be asked: $case"
    for n in $PHASES; do
        case $case in
            denied)  run "$n" STUB_STATE=denied
                     reason="permission denied while trying to connect"; step="sudo usermod -aG docker " ;;
            stopped) run "$n" STUB_STATE=stopped
                     reason="Cannot connect to the Docker daemon at"; step="sudo systemctl start docker" ;;
            missing) RUN_PATH="$NODOCKER:$TOOLS" run "$n"
                     reason="docker is not installed"; step="bash scripts/deploy-phase02.sh" ;;
        esac
        check "phase $n: says why, once, before any check" said_first
        check "phase $n: ...Docker's reason, on that line only" times "$reason" 1
        check "phase $n: ...with a next step" says "$step"
        check "phase $n: ...exits non-zero" test "$RC" -ne 0
        check "phase $n: ...claims nothing about containers" claims_nothing
        check "phase $n: ...the other checks still run, up to the summary" summed_up
    done
done

echo "what would be skipped as \"not running\""
metrics='loadout_switching 0
loadout_active_profile_info{profile="inference-pair-b"} 1
loadout_service_expected{loadout="inference-pair-b",service="vllm-pair-b"} 1
loadout_service_expected{loadout="inference-pair-b",service="whisper"} 1'
for n in 03 05 11 12; do
    run "$n" STUB_STATE=denied STUB_METRICS="$metrics"
    check "phase $n, with a loadout: no container is called missing" claims_nothing
done
run 03 STUB_STATE=denied STUB_METRICS="$metrics"
check "phase 03: ...the loadout's chat server is not checked" says '✗ vllm-pair-b container healthy: not checked'
printf '{"active_profile": "inference-4gpu"}\n' > "$WORK/state.json"
run 07 STUB_STATE=denied STUB_DOWN=8800 JUPYTER_TOKEN=not-a-real-token LOADOUT_STATE_FILE="$WORK/state.json"
check "phase 07: JupyterLab is not called stopped for GPU0" claims_nothing
check "phase 07: ...its page is still asked" says '✓ JupyterLab HTTP responding'
run 07 STUB_STATE=denied DISABLED_SERVICES=label-studio JUPYTER_TOKEN=changeme STUB_DOWN=8888
check "phase 07, all switched off: still not READY" says 'Phase 07 NOT READY'

# ── hangs ─────────────────────────────────────────────────────────────────────
echo "Docker hangs"
for n in $PHASES; do
    run "$n" STUB_HANG=. DOCKER_CALL_TIMEOUT=1
    check "phase $n: ends, exit 1" rc_is 1
    check "phase $n: ...says so once" times "Docker does not answer (no reply to 'docker ps' within 1s)" 1
    check "phase $n: ...and nothing about containers" claims_nothing
    check "phase $n: ...at the limit (${TOOK}s)" test "$TOOK" -lt 60
done

run 03 STUB_HANG=. DOCKER_CALL_TIMEOUT=1 DOCKER_SOFT=1
check "a DOCKER_SOFT from the environment changes nothing: exit 1" rc_is 1
check "...and Docker is not asked again" times "Docker does not answer (no reply to 'docker ps' within 1s)" 1

# Docker answers at first: the later calls are inside check(), $(...) and pipes.
hangs_at() { # hangs_at <phase> <regex of the call> <command named> [VAR=value]...
    local n=$1 at=$2 named=$3
    shift 3
    run "$n" STUB_HANG="$at" DOCKER_CALL_TIMEOUT=2 "$@"
    check "phase $n, docker $named hangs: exit 1" rc_is 1
    check "phase $n: ...says so once" times "Docker does not answer (no reply to 'docker $named' within 2s)" 1
    check "phase $n: ...and stops there" lacks 'Manual'
    check "phase $n: ...claiming no syntax error" lacks 'syntax error'
}
hangs_at 05 '^inspect open-webui' inspect
hangs_at 08 '^compose .* config' compose
hangs_at 09 '^compose ' compose
hangs_at 11 '^compose version' compose
hangs_at 13 '^network ls' network

echo "a docker exec that hangs fails its check only"
exec_hangs() { # exec_hangs <phase> <regex> <seconds> <line>
    run "$1" STUB_HANG="$2" DOCKER_CALL_TIMEOUT=2
    check "phase $1: says how long it waited" says "docker exec gave no answer in $3 s"
    check "phase $1: ...fails that check" says "$4"
    check "phase $1: ...and goes on to the end" summed_up
    check "phase $1: ...without blaming Docker" lacks 'Docker does not answer'
}
exec_hangs 04 '^exec comfyui' 8 '✗ ComfyUI Manager installed'
exec_hangs 08 '^exec -i mcp-filesystem' 4 '✗ MCP filesystem: initialize'
check "phase 08: ...the next server is asked" says '✓ MCP fetch: initialize'
exec_hangs 09 '^exec postgres' 2 '✗ PostgreSQL not checked'
exec_hangs 10 '^exec prometheus' 4 '✗ Prometheus configuration not checked'

echo "a docker exec may take longer than the limit of a docker call"
slow_exec() { # slow_exec <phase> <regex> <line>: 5 s, the limit is 4 s
    run "$1" STUB_SLOW="$2" DOCKER_CALL_TIMEOUT=4
    check "phase $1: passes" says "$3"
}
slow_exec 04 '^exec comfyui' '✓ ComfyUI Manager installed'
slow_exec 08 '^exec -i mcp-filesystem' '✓ MCP filesystem: initialize'
slow_exec 10 '^exec prometheus' '✓ Prometheus configuration valid'

# ── Ctrl-C ────────────────────────────────────────────────────────────────────
echo "Ctrl-C while the docker CLI catches it"
interrupted() {
    check "$1: ends by the signal" rc_is 130
    check "$1: ...its caller does not go on" lacks 'CALLER WENT ON'
    check "$1: ...no check is reported as failed" lacks '✗'
}
for n in $PHASES; do
    interrupt "$n" STUB_CATCH=.
    interrupted "phase $n"
done
check "no temporary folder is left (phase 12's test audio)" test -z "$(ls -A "$WORK/tmp")"
for n in 07 09 10 13; do
    interrupt "$n" STUB_CATCH='^compose .* config'
    check "phase $n, at a later call: ends by the signal" rc_is 130
    check "phase $n: ...its caller does not go on" lacks 'CALLER WENT ON'
    check "phase $n: ...no syntax error is claimed" lacks 'syntax error'
done

echo ""
echo "$PASSES passed, $FAILS failed"
[[ $FAILS -eq 0 ]]
