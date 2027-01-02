#!/usr/bin/env bash
# Test harness for scripts/lib/validate-docker.sh in all validate-phase*.sh: a Docker
# that hangs, Ctrl-C while the docker CLI catches it, a Docker that cannot be asked
# (not allowed, stopped, not installed), no compose plugin and missing tools. Also:
# runs from another folder, validate-phase07.sh without docker/.env, and the reasons
# validate-phase08.sh gives for an MCP server.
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
cp "$ROOT"/scripts/*.py "$ROOT"/scripts/sync-checkpoints.sh "$REPO/scripts/"
for f in "$ROOT"/scripts/validate-phase*.sh "$ROOT"/scripts/lib/*.sh; do
    sed -e "s#/data/#$DATA/#g" -e "s#/etc/docker#$WORK/etc#g" -e "s#/etc/ssh#$WORK/etc#g" \
        "$f" > "$REPO/${f#"$ROOT/"}"
done

# every script gets its limit, its Ctrl-C trap and docker_ask from this one
[[ -s "$REPO/scripts/lib/validate-docker.sh" ]] || { echo "FAIL: scripts/lib/validate-docker.sh is missing"; exit 1; }

# ── stubs ─────────────────────────────────────────────────────────────────────
STUB="$WORK/bin"
TOOLS="$WORK/tools"      # the system's tools, without docker, curl, jq and python3
JQ_DIR="$WORK/jq"        # the real jq and python3, on their own to be left out
PY_DIR="$WORK/python"
MARK="$WORK/mark"        # there once a docker call that catches Ctrl-C waits
mkdir -p "$STUB" "$TOOLS" "$JQ_DIR" "$PY_DIR"
for d in /usr/bin /bin; do
    for f in "$d"/*; do
        case "${f##*/}" in docker*|curl|jq|python3) continue ;; esac
        [[ -e "$TOOLS/${f##*/}" ]] || ln -s "$f" "$TOOLS/${f##*/}"
    done
done
ln -s "$(command -v jq)" "$JQ_DIR/jq"
ln -s "$(command -v python3)" "$PY_DIR/python3"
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
if [[ -n "${STUB_NO_COMPOSE:-}" && $1 == compose ]]; then
    echo "docker: 'compose' is not a docker command." >&2
    exit 1
fi
if [[ $1 != compose ]]; then
    case "${STUB_STATE:-}" in
        denied) echo "permission denied while trying to connect to the Docker daemon socket" >&2; exit 1 ;;
        stopped) echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?" >&2; exit 1 ;;
    esac
fi
name=${!#}
case "$1" in
    exec)
        [[ " ${STUB_GONE:-} " != *" ${3:-} "* ]] || { echo "Error: No such container" >&2; exit 1; }
        # STUB_MCP_PORT: the request of validate-phase08.sh runs here, against that port
        if [[ "$2" == -i && "$3" == mcp-* && -n "${STUB_MCP_PORT:-}" ]]; then
            [[ -z "${STUB_NO_INTERPRETER:-}" ]] || exit 126
            MCP_AUTH_TOKEN=${STUB_MCP_TOKEN-not-a-real-token} exec "$4" - "$STUB_MCP_PORT" "$7"
        fi ;;
    inspect)
        [[ " ${STUB_GONE:-} " != *" $name "* ]] || exit 1
        case "$*" in
            *'{{.State.Status}} {{if'*) echo "running healthy" ;;
            *'{{.State.Status}}'*) if [[ " ${STUB_EXITED:-} " == *" $name "* ]]; then echo exited; else echo running; fi ;;
            *'{{.State.Health.Status}}'*) echo "${STUB_HEALTH:-healthy}" ;;
        esac ;;
    ps) for c in vllm-4gpu vllm-embed comfyui rembg open-webui searxng loadout-manager label-studio \
            jupyterlab n8n mcp-filesystem postgres prometheus openhands whisper piper piper-openai \
            authentik authentik-worker authentik-postgres authentik-redis caddy mcp-fetch mcp-browser; do
            [[ " ${STUB_NOT_RUNNING:-} " == *" $c "* ]] || echo "$c"
        done ;;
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
out="" fmt="" prev=""
for a in "$@"; do
    case "$prev" in -o) out=$a ;; -w) fmt=$a ;; esac
    prev=$a
done
# STUB_ANSWER: what every service sends instead, with HTTP 200
body() {
if [[ -n "${STUB_ANSWER+set}" ]]; then printf '%s' "$STUB_ANSWER"; return; fi
# what a healthy service sends
case "$*" in
    *:8800/health*) echo '{"status":"ok"}' ;;
    *:8800/status*) echo '{"gpus":[{"index":0}]}' ;;
    *:8800/loadouts*) echo '{"inference-4gpu":{},"training-lora-text":{}}' ;;
    *:3000/api/config*) echo '{"status":true}' ;;
    *'/search?'*) echo '{"results": [{"url": "https://example.org"}], "unresponsive_engines": []}' ;;
    */v1/models*) echo '{"object":"list","data":[{"id":"qwen3.8-27b"},{"id":"nomic-embed-text"}]}' ;;
    *:6333/collections*) echo '{"result":{"collections":[]},"status":"ok"}' ;;
    *:3002/api/public/health*) echo '{"status":"OK"}' ;;
    *:3001/api/health*) echo '{"database": "ok"}' ;;
    *:9091/metrics*|*:9100/metrics*|*:9400/metrics*) echo '# TYPE up gauge' ;;
    *:3004/health*) echo '{"ok":true}' ;;
    *:9099/health*) echo OK ;;
    *:5000/health*) echo '{"status": "ok"}' ;;
    *) echo '<html>page</html>' ;;
esac
}
if [[ -z "$out" ]]; then body "$@"; elif [[ "$out" != /dev/null ]]; then body "$@" > "$out"; fi
case "$fmt" in
    '') ;;
    '\n'*) printf '\n%s' "${STUB_CODE:-200}" ;;
    *) printf 200 ;;
esac
exit 0
STUB
for c in sudo ufw ss sshd nvidia-smi systemctl getent; do
    printf '#!/bin/bash\nexit 1\n' > "$STUB/$c"
done
chmod +x "$STUB"/*
BASE_PATH="$STUB:$TOOLS:$JQ_DIR:$PY_DIR"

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
    OUT=$(cd "${RUN_DIR:-$REPO}" && env -i HOME="$WORK" PATH="${RUN_PATH:-$BASE_PATH}" TMPDIR="$WORK/tmp" \
        PHASE09_TIMEOUT=0 PHASE10_TIMEOUT=0 "$@" \
        timeout 120 bash "${RUN_REPO:-$REPO}/scripts/validate-phase$n.sh" 2>&1 </dev/null)
    RC=$?
    TOOK=$(( SECONDS - started ))
    OUT=$(plain <<<"$OUT")
}
interrupt() { # interrupt <phase> [VAR=value]...: sets OUT and RC
    local n=$1
    shift
    rm -f "$MARK"
    OUT=$(cd "$REPO" && env -i HOME="$WORK" PATH="$BASE_PATH" TMPDIR="$WORK/tmp" MARK="$MARK" \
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
            missing) RUN_PATH="$NODOCKER:$TOOLS:$JQ_DIR:$PY_DIR" run "$n"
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

# ── answers of another kind ───────────────────────────────────────────────────
# fails <phase> <line>...: each line is a ✗ now and was a ✓ with healthy services
fails() {
    local n=$1 line healthy
    shift
    run "$n"
    healthy=$OUT
    run "$n" STUB_ANSWER="$answer"
    for line in "$@"; do
        check "phase $n, $kind: $line: passes when healthy" grep -qF "✓ $line" <<<"$healthy"
        check "phase $n, $kind: $line: not with this answer" lacks "✓ $line"
    done
}
echo "services answer 200 with an empty body"
kind="empty body" answer=""
fails 03 "vllm-4gpu serving qwen3.8-27b"
fails 04 "ComfyUI API responding" "Rembg API responding"
fails 05 "Open WebUI HTTP responding" "SearXNG API responding" "vllm-4gpu reachable at :8002"
fails 06 "API responding at :8800" "GET /status returns GPU info" "inference-4gpu profile exists"
fails 07 "Label Studio HTTP responding" "JupyterLab HTTP responding"
fails 08 "n8n HTTP responding"
fails 09 "MinIO Console responding on :9001" "Qdrant REST API responding" "Qdrant health check passing" "Langfuse responding"
check "...and says what was wrong" says 'http://localhost:6333/collections answers HTTP 200 with an empty body'
check "MinIO's health route sends nothing: still a pass" says '✓ MinIO API responding on :9000'
fails 10 "Prometheus health check passing" "Prometheus /metrics endpoint available" "Alertmanager health check passing" \
    "Grafana API responding" "DCGM Exporter metrics" "Node Exporter metrics"
fails 11 "OpenHands responding on :3003"
fails 12 "Whisper API responding" "Piper API responding"

echo "another program's web page on the ports"
kind="foreign page" answer='<html><body>body-not-for-output</body></html>'
for case in "03|vllm-4gpu serving qwen3.8-27b" "05|Open WebUI HTTP responding" "05|SearXNG API responding" \
    "05|vllm-4gpu reachable at :8002" "06|API responding at :8800" "09|Qdrant REST API responding" "09|Langfuse responding" \
    "10|Prometheus /metrics endpoint available" "10|Grafana API responding" "10|DCGM Exporter metrics" \
    "10|Node Exporter metrics" "12|Piper API responding"; do
    fails "${case%%|*}" "${case#*|}"
    check "...nothing of it is printed" lacks 'body-not-for-output'
done
run 09 STUB_ANSWER="$answer"
check "a foreign page on :6333 is named as such" says 'http://localhost:6333/collections answers HTTP 200, but not as this service does'

echo "SearXNG's search finds nothing"
run 05 STUB_ANSWER='{"query": "test", "results": [], "unresponsive_engines": [["bing", "timeout"]]}'
check "engines silent: not passed" lacks '✓ SearXNG API responding'
check "engines silent: a warning" says '? SearXNG answers, but its test search found nothing: the search engines did not answer or refused (rate limit, CAPTCHA, no internet'
check "engines silent: ...and no failure" lacks '✗ SearXNG API responding'
run 05 STUB_ANSWER='{"query": "test", "results": [], "unresponsive_engines": []}'
check "no engine fails: not passed" says '✗ SearXNG API responding'
check "no engine fails: the settings are named" says 'reports no failing search engine'
run 05 STUB_ANSWER='{"query": "test", "results": [{"url": "x", "content": "[]"}], "unresponsive_engines": [["bing", "timeout"]]}'
check "results, though one engine fails: passed" says '✓ SearXNG API responding'

echo "redirects and blank answers"
run 07 STUB_ANSWER= STUB_CODE=302
check "a page that redirects is an answer" says '✓ Label Studio HTTP responding'
run 06 STUB_ANSWER= STUB_CODE=302
check "...an API that does is not" says '✗ API responding at :8800'
run 07 STUB_ANSWER=$' \n\t \n'
check "a body of blanks only is empty" says 'http://localhost:8081/ answers HTTP 200 with an empty body'

# ── no compose plugin ─────────────────────────────────────────────────────────
echo "docker compose does not answer"
for n in 07 08 09 10 12; do
    run "$n" STUB_NO_COMPOSE=1
    check "phase $n: names the plugin" says 'sudo apt install docker-compose-plugin'
    check "phase $n: ...no syntax error is claimed" lacks 'syntax error'
    check "phase $n: ...nor a missing service" lacks 'Service not defined'
    check "phase $n: ...exits non-zero" test "$RC" -ne 0
done

# ── missing tools ─────────────────────────────────────────────────────────────
NOCURL="$WORK/nocurl-bin"
cp -R "$STUB" "$NOCURL"
rm "$NOCURL/curl"
marked() { grep -E '✗|⊘' <<<"$1" | sort; }
# Every failure or warning that a healthy run does not have says "not checked"
only_not_checked() { # only_not_checked <healthy output>
    local new
    new=$(comm -13 <(marked "$1") <(marked "$OUT") | grep -vE 'not checked|Not installed:|not listed:|Round trip skipped')
    [[ -z "$new" ]] || { echo "       new: $new"; return 1; }
}
without() { # without <tool> <phase>...
    local tool=$1 n healthy path
    shift
    echo "$tool is not installed"
    case $tool in
        curl) path="$NOCURL:$TOOLS:$JQ_DIR:$PY_DIR" ;;
        jq) path="$STUB:$TOOLS:$PY_DIR" ;;
        python3) path="$STUB:$TOOLS:$JQ_DIR" ;;
    esac
    for n in "$@"; do
        run "$n"
        healthy=$OUT
        RUN_PATH=$path run "$n"
        check "phase $n: says so at the start" grep -q "Not installed: $tool\. " <<<"$(grep -m1 -E '✓|✗|⊘' <<<"$OUT")"
        check "phase $n: ...with a next step" says "sudo apt install $tool"
        check "phase $n: ...exits non-zero" test "$RC" -ne 0
        check "phase $n: ...calls nothing broken for it" only_not_checked "$healthy"
        check "phase $n: ...no shell error" lacks 'command not found'
    done
}
without curl $PHASES
without jq 06 10 11
without python3 12 13

# ── from another folder ───────────────────────────────────────────────────────
echo "started from another folder"
mkdir -p "$WORK/elsewhere/reltmp"
for n in 07 08 09 10 12; do
    run "$n"
    here=$(marked "$OUT") here_rc=$RC
    RUN_DIR="$WORK/elsewhere" RUN_REPO=../repo run "$n" TMPDIR=reltmp
    check "phase $n: the same verdicts" test "$(marked "$OUT")" = "$here"
    check "phase $n: ...and exit status" test "$RC" = "$here_rc"
    RUN_REPO=. run "$n" CDPATH=.:/usr
    check "phase $n: the same verdicts with CDPATH set" test "$(marked "$OUT")" = "$here"
done
check "phase 12: nothing left in a relative TMPDIR" test -z "$(ls -A "$WORK/elsewhere/reltmp")"
printf '{"active_profile": "inference-4gpu"}\n' > "$WORK/elsewhere/state.json"
RUN_DIR="$WORK/elsewhere" run 07 STUB_DOWN=8800 JUPYTER_TOKEN=not-a-real-token \
    LOADOUT_STATE_FILE=state.json STUB_NOT_RUNNING=jupyterlab
check "phase 07: a relative LOADOUT_STATE_FILE is still read" says "loadout 'inference-4gpu' holds GPU0"

# ── phase 07 without docker/.env ──────────────────────────────────────────────
echo "validate-phase07.sh without docker/.env"
run 07 STUB_DOWN=8888
check "says the file is missing" says '✗ JupyterLab not checked: there is no docker/.env (run: bash scripts/init-secrets.sh)'
check "...not that the token is bad" lacks 'JUPYTER_TOKEN is empty'
check "...not READY" says 'Phase 07 NOT READY'
run 07
check "a JupyterLab that answers is checked all the same" says '✓ JupyterLab HTTP responding'
run 07 STUB_DOWN=8888 JUPYTER_TOKEN=changeme
check "an exported token needs no file: skipped, no failure for it" says "-  JupyterLab not checked: JUPYTER_TOKEN is empty"
echo 'JUPYTER_TOKEN=changeme' > "$REPO/docker/.env"
run 07 STUB_DOWN=8888
check "a token nobody set: skipped as before" says "-  JupyterLab not checked: JUPYTER_TOKEN is empty"
if (( EUID != 0 )); then
    chmod 000 "$REPO/docker/.env"
    run 07 STUB_DOWN=8888
    check "an unreadable docker/.env: named" says "✗ JupyterLab not checked: docker/.env is not readable by"
fi
rm -f "$REPO/docker/.env"

# ── phase 08: why an MCP server fails ─────────────────────────────────────────
echo "validate-phase08.sh: MCP servers"
cat > "$WORK/mcp.py" <<'PY'
import http.server, sys
mode_file, port_file = sys.argv[1], sys.argv[2]
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        mode = open(mode_file).read().strip()
        sent = self.headers.get("Authorization")
        code, body = 200, '{"result": {"serverInfo": {}}, "echo": "body-not-for-output"}'
        if mode == "refuses" or (mode == "ok" and not sent): code = 401
        elif mode == "500": code = 500
        elif mode == "junk": body = "body-not-for-output"
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body.encode())
    def log_message(self, *a): pass
s = http.server.HTTPServer(("127.0.0.1", 0), H)
open(port_file, "w").write(str(s.server_port))
s.serve_forever()
PY
echo ok > "$WORK/mcp.mode"
python3 "$WORK/mcp.py" "$WORK/mcp.mode" "$WORK/mcp.port" &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null; rm -rf "$WORK"' EXIT
for _ in $(seq 200); do [[ -s "$WORK/mcp.port" ]] && break; sleep 0.05; done
PORT=$(cat "$WORK/mcp.port")
mcp() { # mcp <server mode> [VAR=value]...
    echo "$1" > "$WORK/mcp.mode"
    shift
    run 08 STUB_MCP_PORT="$PORT" no_proxy='*' "$@"
    check "...no token or answer in the output" lacks 'not-a-real-token'
    check "...nor a body" lacks 'body-not-for-output'
}
NODE=$(command -v node)
[[ -z "$NODE" ]] || ln -s "$NODE" "$TOOLS/node" 2>/dev/null
mcp ok
check "healthy: initialize passes" says '✓ MCP filesystem: initialize'
[[ -z "$NODE" ]] || check "healthy: ...also the browser's, in node" says '✓ MCP browser: initialize'
mcp refuses
check "token refused: both codes and the next step" says 'the server refuses its own token; with the token HTTP 401, without it HTTP 401 (recreate it: docker compose -f docker/compose.agentic.yml up -d --force-recreate mcp-filesystem)'
[[ -z "$NODE" ]] || check "token refused: ...in node too" says '--force-recreate mcp-browser)'
mcp open
check "open without a token: said" says 'a request without the token is not refused with 401; with the token HTTP 200, without it HTTP 200'
mcp 500
check "HTTP 500: said" says 'with the token HTTP 500, without it HTTP 500 (check: docker logs --tail 50 mcp-filesystem)'
mcp junk
check "200 but no MCP answer: said" says 'HTTP 200 with the token, but the answer is no MCP initialize result'
mcp ok STUB_MCP_PORT=1
check "nothing listening: no answer" says 'no answer on :3100 inside the container; with the token no answer, without it no answer'
[[ -z "$NODE" ]] || check "nothing listening: ...in node too" says 'no answer on :3101 inside the container'
mcp ok STUB_MCP_TOKEN=
check "no token in the container: said" says 'the container has no MCP_AUTH_TOKEN'
mcp ok STUB_MCP_TOKEN=$'not-a-real\ntoken'
check "a token that cannot be sent: said" says 'no answer to the request with the token, without it HTTP 401: is MCP_AUTH_TOKEN one line'
check "a token that cannot be sent: ...and not shown" lacks 'not-a-real'
mcp ok STUB_NO_INTERPRETER=1
check "the request cannot run: said, with the exit status" says 'the request could not be made inside the container (docker exec exit 126'
mcp ok STUB_GONE=mcp-filesystem
check "container missing: said, with the deploy script" says 'there is no mcp-filesystem container (deploy it: bash scripts/deploy-phase08.sh)'
mcp ok STUB_GONE=mcp-fetch STUB_EXITED=mcp-filesystem STUB_MCP_PORT=1
check "container stopped: said" says 'the mcp-filesystem container is exited, not running'
mcp ok STUB_HEALTH=starting
check "relay not healthy: its health and the log" says 'its health is starting (check: docker logs --tail 50 mcp-relay)'

echo ""
echo "$PASSES passed, $FAILS failed"
[[ $FAILS -eq 0 ]]
