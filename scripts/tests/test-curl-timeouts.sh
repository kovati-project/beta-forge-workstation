#!/usr/bin/env bash
# A curl without --max-time waits for ever on a server that accepts the connection
# and never answers (a frozen container behind docker's port proxy does that).
#
#   1. static: no script has a curl without a bound. Bounds: --max-time / -m,
#      --speed-limit / --speed-time (downloads), or `timeout N curl`. The option
#      must be curl's own, not of a later command or in a comment.
#   2. behaviour: copies of the real scripts run against a listener on 127.0.0.1
#      that accepts and never answers. They must finish, with the right verdict.
#
# In 2, a `curl` stub sends the URLs matching CURL_HANG to that listener with the
# real curl and the script's own options, except that the time limit is cut to
# 0.2s (the script's value is logged and checked). A call without a limit keeps
# none, hangs, and is killed by the harness. Other URLs get a canned answer.
# docker, sudo, sleep, python3, pg_isready and nvidia-smi are stubs. Nothing
# touches Docker, /data or any service of this machine.
#
# Usage: bash scripts/tests/test-curl-timeouts.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
LISTENER=""
trap '[[ -z "$LISTENER" ]] || kill "$LISTENER" 2>/dev/null; rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }

# ── 1. static check ──────────────────────────────────────────────────────────
# Prints "<line>: <text>" for every unbounded curl call of the file $1. Comments
# and the text given to echo / warn / log_* are not calls; a "curl ..." string
# that is run later (check "..." "curl ...") is one.
cat > "$WORK/scan.py" <<'PY'
import re, sys

PRINTED = re.compile(
    r"""(?<![\w-])(echo|printf|warn|say|log_step|log_warn|log_error|log_info)((?:\s+-[a-zA-Z]+)*)\s+"""
    r"""(?:"(?:[^"\\$`]|\\.|\$(?!\())*"|'[^']*')""")   # not a string with $( ) in it
CALL = re.compile(r"""(?<![\w.-])curl(?=\s+(?:-|["'$]|https?:|localhost|127\.))""")
BOUND = re.compile(r"""(?<!\S)(?:--max-time|--speed-limit|--speed-time)\b|(?<!\S)-[a-zA-Z]*m\s*["']?[$0-9]""")
TIMEOUT = re.compile(r"""(?<![\w-])timeout(?:\s+-\S+(?:\s+[0-9]+[smhd]?)?)*\s+["']?[$0-9][^\s|;&]*\s+$""")

# Where the command that starts at code[begin] ends: an unquoted | ; & or comment,
# the ) of its $( ), or the quote of the string it is in.
def command_end(code, begin):
    stack, base, i = [], None, 0      # open quotes and brackets; their number at begin
    while i < len(code):
        if i == begin:
            base = len(stack)
        c, top = code[i], stack[-1] if stack else ""
        own = len(stack) == base      # not inside a quote or bracket of the command
        if c == "\\" and top != "'":
            i += 1
        elif c == top:
            stack.pop()
            if base is not None and len(stack) < base:
                return i
        elif top == "'" and not own:
            pass
        elif code.startswith("$(", i):
            stack.append(")")
            i += 1
        elif own and (c in "|;" or (c == "#" and code[i - 1].isspace())
                      or (c == "&" and code[i - 1] not in "<>" and code[i + 1:i + 2] != ">")):
            return i
        elif top == '"' and not own:
            pass
        elif c in "\"'":
            stack.append(c)
        elif c == "(":
            stack.append(")")
        i += 1
    return len(code)

start, logical = 0, ""
for number, line in enumerate(open(sys.argv[1], encoding="utf-8"), 1):
    line = line.rstrip("\n")
    if not logical:
        if line.lstrip().startswith("#"):
            continue
        start = number
    if line.endswith("\\"):
        logical += line[:-1] + " "
        continue
    logical += line
    code = PRINTED.sub(r'\1\2 ""', logical)
    calls = list(CALL.finditer(code))
    for i, call in enumerate(calls):
        end = command_end(code, call.start())
        if i + 1 < len(calls):
            end = min(end, calls[i + 1].start())
        if not BOUND.search(code[call.end():end]) and not TIMEOUT.search(code[:call.start()]):
            print(f"{start}: {logical.strip()}")
    logical = ""
PY

echo "static check: the checker itself"
cat > "$WORK/bad.sh" <<'EOF'
curl -sf http://localhost:1/a
if ! curl -sf http://localhost:1/b >/dev/null; then :; fi
check "text" "curl -sf http://localhost:1/c"
echo "loaded: $(curl -s http://localhost:1/d)"
x=$(printf '%s' "$cfg" | curl -sf -K - "$url")
curl -sf --max-time 5 "$a" && curl -sf "$b"
curl -sf http://localhost:1/g | python3 -m json.tool
curl --connect-timeout 5 -o file \
    https://example.invalid/big
curl -sf http://localhost:1/h # --max-time 5
curl -sf "$u" | wc -m 5
curl -sf "$u"; rm -m 0 x
curl -sf "$u" && sort -m 1
x=$(curl -sf "$u") || head -m 1 f
echo "got $(curl -s "$u")" -m 5
check "text" "curl -sf http://localhost:1/i" -m 5
check "text" "curl -sf http://localhost:1/j | wc -m 5"
EOF
cat > "$WORK/good.sh" <<'EOF'
# curl -sf http://localhost:1/comment
echo "  curl -X POST ${API}/activate/x"
    log_error "  Retry: curl -X POST $API/activate/$p"
warn "test: curl -s http://localhost:1 -d '{\"a\":1}'"
curl -sf --max-time 5 http://localhost:1/a
curl -sS --max-time "$max" -o "$f" "$url"
RT=$(curl -sf -m 600 -F "file=@x" \
    http://localhost:1/t)
curl -sfm5 "$url"
timeout 10 curl -sf "$url"
curl -fL --speed-limit 1000 --speed-time 60 -o f "$url"
apt-get install -y git curl wget htop
command -v curl >/dev/null
curl -sf "http://localhost:1/a?x=1&y=2;z|w #v" --max-time 5
curl -sf http://localhost:1/page#part --max-time 5
curl -sf -H 'X: a|b;c' -d "d # e \" | f" --max-time 5 "$url"
curl -sf "$(printf '%s|%s' a b)" $(date +%s; true) --max-time 5
curl -sf "$url" 2>&1 >&2 &>/dev/null --max-time 5
check "text" "curl -sf 'http://localhost:1/a?x&y' --max-time 5"
EOF
found=$(python3 "$WORK/scan.py" "$WORK/bad.sh" | cut -d: -f1 | paste -sd' ')
if [[ "$found" == "1 2 3 4 5 6 7 8 10 11 12 13 14 15 16 17" ]]; then pass "finds every unbounded call"; else fail "unbounded samples found on lines: $found"; fi
found=$(python3 "$WORK/scan.py" "$WORK/good.sh")
if [[ -z "$found" ]]; then pass "leaves bounded calls and printed text alone"; else fail "false alarms: $found"; fi

echo "static check: the scripts"
scanned=0
bad=0
for f in "$REAL_ROOT"/scripts/*.sh "$REAL_ROOT"/scripts/lib/*.sh "$REAL_ROOT"/configs/drivers/*.sh; do
    rel=${f#"$REAL_ROOT"/}
    scanned=$((scanned + 1))
    if ! hits=$(python3 "$WORK/scan.py" "$f"); then fail "could not scan $rel"; bad=1; continue; fi
    have=0
    [[ -z "$hits" ]] || have=$(wc -l <<<"$hits")
    if (( have )); then
        fail "$rel: $have curl call(s) without --max-time:"
        sed "s|^|       $rel:|" <<<"$hits"
        bad=1
    fi
done
if (( ! bad && scanned > 20 )); then pass "no unbounded curl in $scanned scripts"; fi

# ── 2. behaviour against a server that never answers ─────────────────────────
python3 - "$WORK/port" <<'PY' &
import os, socket, sys
server = socket.socket()
server.bind(("127.0.0.1", 0))
server.listen(256)
with open(sys.argv[1] + ".tmp", "w") as f:
    f.write(str(server.getsockname()[1]))
os.rename(sys.argv[1] + ".tmp", sys.argv[1])
held = []
while True:
    held.append(server.accept()[0])     # accepted, never answered
PY
LISTENER=$!
for _ in $(seq 1 100); do [[ -s "$WORK/port" ]] && break; sleep 0.1; done
PORT=$(cat "$WORK/port" 2>/dev/null)
REAL_CURL=$(command -v curl)
if [[ -z "$PORT" || -z "$REAL_CURL" ]] || ! command -v jq >/dev/null; then
    fail "needs curl, jq and a local listener"
    exit 1
fi

# ── a throwaway repo ─────────────────────────────────────────────────────────
REPO="$WORK/repo"
DATA="$WORK/data"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/loadout-manager/static" "$WORK/bin" "$WORK/home" "$DATA"
cp -R "$REAL_ROOT/configs" "$REPO/"
cp "$REAL_ROOT"/docker/compose.*.yml "$REPO/docker/"     # never docker/.env
cp "$REAL_ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
sed "s#/data/#$DATA/#g" "$REAL_ROOT/scripts/lib/databases.sh" > "$REPO/scripts/lib/databases.sh"
for f in "$REAL_ROOT"/scripts/{deploy,validate}-phase*.sh; do
    sed "s#/data/#$DATA/#g" "$f" > "$REPO/scripts/${f##*/}"
done
cp "$REAL_ROOT"/scripts/{start-all,security-hardening-audit}.sh "$REPO/scripts/"
cp "$REAL_ROOT/scripts/deploy-ui.sh" "$REPO/scripts/deploy-ui-real.sh"
for s in deploy-ui.sh init-secrets.sh setup-storage-phase04.sh setup-storage-phase07.sh \
    setup-minio-buckets.sh; do
    printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/$s"
done
: > "$REPO/scripts/setup-qdrant.py"
for f in main.py requirements.txt Dockerfile static/index.html; do
    touch "$REPO/loadout-manager/$f"
done
echo '<!doctype html>' > "$REPO/loadout-manager/static/index.html"   # deploy-ui.sh wants a page
cp "$REAL_ROOT/loadout-manager/profiles.yaml" "$REPO/loadout-manager/"
mkdir -p "$DATA/caddy"                                   # as deployed: phase 13 reads it
cp "$REPO/configs/caddy/Caddyfile.security" "$DATA/caddy/Caddyfile"
cat > "$REPO/docker/.env" <<'EOF'
WORKSTATION_HOST=test.host
MCP_AUTH_TOKEN=fake-mcp-token-for-test
LANGFUSE_SALT=fake-salt-for-test
WEBUI_ADMIN_PASSWORD=fake-password-for-test
ALERTMANAGER_WEBHOOK_TOKEN=fake-webhook-token-for-test
EOF

# ── stubs ────────────────────────────────────────────────────────────────────
CURL_LOG="$WORK/curl.log"
CALL_LOG="$WORK/calls.log"
cat > "$WORK/bin/curl" <<EOF
#!/usr/bin/env bash
REAL_CURL='$REAL_CURL' PORT='$PORT' WORK='$WORK'
EOF
cat >> "$WORK/bin/curl" <<'EOF'
args=() url="" max=none out="" prev="" status=""
for a in "$@"; do
    case "$prev" in
        --max-time|-m) max=$a; a=0.2 ;;
        -o) out=$a; [[ "$a" == /dev/null ]] || a="$WORK/curl.out" ;;
        -w) status=1 ;;
    esac
    case "$a" in
        http://localhost:*) url=$a ;;
        file=@*) a="file=@$WORK/port" ;;     # any file that is there
    esac
    prev=$a
    args+=("$a")
done
echo "$max $url" >> "$CURL_LOG"
if [[ "$url" =~ $CURL_HANG ]]; then
    hung=${url#http://localhost:}
    hung="http://127.0.0.1:$PORT/${hung#*/}"
    [[ "${url#http://localhost:}" == */* ]] || hung="http://127.0.0.1:$PORT/"
    for i in "${!args[@]}"; do [[ "${args[$i]}" != "$url" ]] || args[i]=$hung; done
    exec "$REAL_CURL" "${args[@]}"
fi
case "$url" in
    */v1/models) body='{"data":[{"id":"qwen3.8-27b"},{"id":"nomic-embed-text"}]}' ;;
    */health) body='{"status":"ok"}' ;;
    */audio/speech) body='RIFF0000WAVE, more than the 44 bytes of a WAV header' ;;
    */audio/transcriptions) body='the quick brown fox' ;;
    */loadouts) body='{}' ;;
    *) body='<div id="root"></div>' ;;
esac
case "$out" in
    "") echo "$body" ;;
    /dev/null) ;;
    *) echo "$body" > "$WORK/curl.out" ;;
esac
# validate-phase12.sh reads the file it names with -o, and asks for the status (-w)
case "$url" in
    http://localhost:5000/*|http://localhost:9099/*)
        [[ -z "$out" || "$out" == /dev/null ]] || echo "$body" > "$out"
        [[ -z "$status" ]] || printf 200 ;;
esac
EOF
# STUB_PS: the running containers. Before a compose `up` there is no container to
# inspect (nothing to remove as an orphan); after it, a healthy one.
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$CALL_LOG"
case "$1 ${2:-}" in
    "--version ") echo "Docker version 27.0.0, build stub" ;;
    "ps "*) printf '%s\n' ${STUB_PS:-} ;;
    "exec openhands") echo fake-value ;;     # printenv LLM_MODEL / LLM_BASE_URL
    "exec "*) [[ "$*" == *pg_isready* ]] || exit 1 ;;
    "compose "*)
        file="" prev=""
        for a in "$@"; do [[ "$prev" != -f ]] || file=$a; prev=$a; done
        [[ " $* " != *" config --services "* ]] \
            || awk '/^[a-z]/ { s = /^services:/ } s && /^  [a-z0-9_-]+:/ { sub(/:.*/, ""); print $1 }' "$file" ;;
    "inspect "*)
        # STUB_LANGFUSE: state and health of a Langfuse container (validate-phase09)
        if [[ "${!#}" == langfuse && -n "${STUB_LANGFUSE:-}" ]]; then echo "$STUB_LANGFUSE"; exit 0; fi
        grep -q '^docker compose .* up ' "$CALL_LOG" || exit 1
        case "$*" in
            "inspect authentik "*) echo "${STUB_AUTHENTIK:-healthy}" ;;
            *State.Restarting*) echo "healthy true false t0" ;;
            *State.Running*) echo true ;;
        esac ;;
esac
exit 0
EOF
for s in sudo sleep pg_isready python3; do
    printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/bin/$s"
done
printf '#!/usr/bin/env bash\nexit 1\n' > "$WORK/bin/nvidia-smi"
chmod +x "$WORK"/bin/*

# run <URL regex that hangs> <script> [--option ...] [VAR=value ...]: sets OUT and RC
run() {
    local hang=$1 script=$2 args=()
    shift 2
    while [[ "${1:-}" == --* ]]; do args+=("$1"); shift; done
    : > "$CURL_LOG"; : > "$CALL_LOG"
    (cd "$REPO" && env -i HOME="$WORK/home" PATH="$WORK/bin:/usr/bin:/bin" \
        CURL_HANG="$hang" CURL_LOG="$CURL_LOG" CALL_LOG="$CALL_LOG" \
        LOADOUT_STATE_FILE="$WORK/no-state.json" CADDYFILE="$DATA/caddy/Caddyfile" "$@" \
        timeout -k 2 30 bash "scripts/$script" "${args[@]}") > "$WORK/out" 2>&1 < /dev/null
    RC=$?
    OUT=$(sed 's/\x1b\[[0-9;]*m//g' "$WORK/out")
}

# expect <name> <exit: 0|fail> <text the output must have>...
# Also: the script ended by itself and every local call had a time limit.
expect() {
    local name=$1 want=$2 text why=""
    shift 2
    case "$RC" in
        124|137) why="hung: killed by the harness" ;;
        0) [[ "$want" == 0 ]] || why="exit 0, expected a failure" ;;
        *) [[ "$want" == fail ]] || why="exit $RC, expected 0" ;;
    esac
    if [[ -z "$why" ]] && grep -q '^none ' "$CURL_LOG"; then
        why="call without a time limit: $(grep -m1 '^none ' "$CURL_LOG")"
    fi
    if [[ -z "$why" ]]; then
        for text in "$@"; do
            [[ "$OUT" == *"$text"* ]] || { why="missing: $text"; break; }
        done
    fi
    if [[ -z "$why" ]]; then
        pass "$name"
    else
        fail "$name ($why)"
        tail -6 <<<"$OUT" | sed 's/^/       /'
    fi
}
limit_was() { # limit_was <seconds> <URL end>: every such call had exactly this limit
    local seen
    seen=$(grep -F -- "$2" "$CURL_LOG" | awk -v u="$2" 'substr($2, length($2) - length(u) + 1) == u { print $1 }' | sort -u | paste -sd' ')
    if [[ "$seen" == "$1" ]]; then pass "  limit ${1}s for $2"; else fail "  limit for $2: '${seen}', expected $1"; fi
}

echo "validate scripts, every HTTP service hung"
run . validate-phase03.sh STUB_PS="vllm-4gpu vllm-embed"
expect "phase 03" fail '✗ vllm-4gpu serving qwen3.8-27b' '✗ vllm-embed serving nomic-embed-text' 'Phase 03 NOT READY'
limit_was 10 :8002/v1/models
run . validate-phase04.sh STUB_PS="comfyui rembg"
expect "phase 04" fail '✗ ComfyUI API responding' '✗ Rembg API responding' 'Phase 04 NOT READY'
run . validate-phase05.sh
expect "phase 05" fail '✗ Open WebUI HTTP responding' '✗ SearXNG API responding' '✗ vllm-embed has nomic-embed-text' 'Phase 05 NOT READY'
limit_was 30 '/search?q=test&format=json'
run . validate-phase06.sh
expect "phase 06" fail '✗ API responding at :8800' '✗ GET /status returns GPU info' '✗ Web UI loads' \
    'the profile list could not be read from GET /loadouts' 'Phase 06 NOT READY'
run . validate-phase07.sh STUB_PS="label-studio jupyterlab" JUPYTER_TOKEN=fake-token-for-test
expect "phase 07" fail '✗ Label Studio HTTP responding' '✗ JupyterLab HTTP responding' 'Phase 07 NOT READY'
limit_was 10 :8081/
limit_was '10 5' :8888/jupyter/login    # the check, then the 404 question
run . validate-phase08.sh
expect "phase 08" fail '✗ n8n HTTP responding' 'Phase 08 NOT READY'
run . validate-phase09.sh STUB_LANGFUSE="running healthy"
expect "phase 09" fail '✗ MinIO API not responding' '✗ Qdrant REST API not responding' \
    '✗ Langfuse not responding on :3002 (no answer' 'Phase 09 has '
limit_was 10 :3002
run . validate-phase10.sh PHASE10_TIMEOUT=1
expect "phase 10" fail '✗ Prometheus not responding' '✗ Alertmanager not responding' \
    '✗ Node Exporter not responding' '✗ Prometheus targets could not be read' '⊘ No alert rules loaded' 'Phase 10 has '
run . validate-phase11.sh STUB_PS="openhands"
expect "phase 11" fail '✗ vllm-4gpu not serving' '✗ vllm-embed not serving' '✗ OpenHands not responding' \
    'vllm-4gpu completion not tried' '⊘ Could not query vLLM models on :8003' 'Phase 11 has '
run ':8002/v1/completions' validate-phase11.sh STUB_PS="openhands"
expect "phase 11, only the completion hangs" fail '✓ vllm-4gpu serving qwen3.8-27b' \
    '✗ vllm-4gpu fill-in-the-middle completion failed: no answer within 60 s' 'Phase 11 has '
limit_was 60 :8002/v1/completions
run . validate-phase12.sh STUB_PS="whisper piper piper-openai"
expect "phase 12" fail '✗ Piper API not responding' '✗ Whisper API not responding' \
    '✗ Piper TTS request failed: no answer in 120 s' '✗ Round trip mismatch: no response' 'Phase 12 has '
run ':9099/(v1|api)' validate-phase12.sh STUB_PS="whisper piper piper-openai"
expect "phase 12, only transcription hangs" fail '✓ Piper TTS API working' \
    '✗ Whisper transcription failed: no answer in 600 s' '⊘ Round trip skipped (the first transcription'
limit_was 600 :9099/v1/audio/transcriptions
limit_was 120 :5000/v1/audio/speech
run . validate-phase13.sh STUB_PS="authentik"
expect "phase 13" fail '✗ Authentik API not responding on :9080' \
    "✓ $DATA/caddy/Caddyfile is the same as" 'Phase 13 has '

echo "deploy scripts"
run . deploy-phase05.sh
expect "phase 05: vllm-4gpu hung" fail '✗ vllm-4gpu is not serving'
run ':8003/' deploy-phase05.sh
expect "phase 05: vllm-embed hung" fail '✓ vllm-4gpu serving' '✗ vllm-embed is not serving'
run . deploy-phase06.sh
expect "phase 06: /health hung, gives up" fail '✗ Not responding after 60s'
run ':8800/(loadouts)?$' deploy-phase06.sh
expect "phase 06: listing hangs after a healthy start, deploy succeeds" 0 \
    '⚠ /health answers but / does not serve the UI' '(could not list them' 'Monitor switching:'
run . deploy-phase07.sh
expect "phase 07: manager hung" fail '✗ Loadout Manager not answering on :8800'
limit_was 10 :8800/health
run . deploy-phase08.sh
expect "phase 08: manager hung" fail '✗ Loadout Manager not answering'
run . deploy-phase09.sh
expect "phase 09: manager hung" fail 'ERROR: Loadout Manager not answering'
run ':(9000|9001|6333|3002)' deploy-phase09.sh PHASE09_TIMEOUT=1
expect "phase 09: stores hung" fail '✗ MinIO not responding' '✗ Qdrant not responding' 'Some services failed to start'
run . deploy-phase10.sh PHASE10_TIMEOUT=1
expect "phase 10" fail 'WARNING: Loadout Manager not answering' '✗ Prometheus not responding' \
    '✗ Alertmanager not healthy' '✗ Node Exporter not responding' '✗ Grafana not healthy'
run . deploy-phase11.sh
expect "phase 11: everything hung" 0 'WARNING: Loadout Manager not running' 'WARNING: vllm-4gpu is not serving' \
    'WARNING: OpenHands still initializing' "could not read OpenHands' saved settings" 'Setup Complete'
run '/api/settings$' deploy-phase11.sh
expect "phase 11: only its settings hang" 0 '✓ OpenHands responding' "could not read OpenHands' saved settings"
run . deploy-phase12.sh PHASE12_TIMEOUT=1
expect "phase 12" fail 'WARNING: vllm-4gpu not answering' '⊘ Whisper STT not answering' 'Phase 12 FAILED'

# what a phase left for the user is noted for deploy-all.sh. init-secrets.sh fails
# for everything but the MCP token; nothing hangs in the phase 05 run.
noted() { # noted <file> <text>...
    local file=$1 n
    shift
    for n in "$@"; do
        if grep -qF -- "$n" "$file"; then pass "  noted: $n"; else fail "  not noted: $n"; fi
    done
}
cp "$REPO/scripts/init-secrets.sh" "$WORK/init-secrets.kept"
printf '#!/usr/bin/env bash\n[ "$1" = --ensure-mcp-token ]\n' > "$REPO/scripts/init-secrets.sh"
echo 'secret_key: "change-this-to-a-random-32-char-string"' > "$REPO/configs/searxng/settings.yml"
run nothing-hangs deploy-phase05.sh DEPLOY_WARNINGS_FILE="$WORK/warnings05"
expect "phase 05: warnings, deploy succeeds" 0 'Deploy complete'
noted "$WORK/warnings05" 'could not re-render' 'secret_key is still a placeholder' 'WEBUI_ADMIN_PASSWORD is not set'
run . deploy-phase10.sh PHASE10_TIMEOUT=1 DEPLOY_WARNINGS_FILE="$WORK/warnings10"
noted "$WORK/warnings10" 'Loadout Manager not answering' 'ALERTMANAGER_WEBHOOK_TOKEN not set' 'DCGM Exporter not responding'
cp "$WORK/init-secrets.kept" "$REPO/scripts/init-secrets.sh"

echo "start-all.sh and the security audit"
run ':8800/' start-all.sh
expect "start-all: manager hung" fail 'Authentik is ready' 'Loadout Manager failed to start'
limit_was 5 :8800/health
run ':9080/' start-all.sh STUB_AUTHENTIK=none AUTHENTIK_WAIT_TIMEOUT=10
expect "start-all: Authentik without a health check hung" fail 'Authentik did not become healthy within 10s'
limit_was 5 :9080/-/health/ready/
run . security-hardening-audit.sh STUB_PS="authentik"
expect "audit" fail 'Authentik API not responding on :9080'

echo "deploy-ui.sh"
run . deploy-ui-real.sh --docker-only
# /status hangs too (bounded in lib/loadout-state.sh); the manager is restarted
expect "hung /health gives up" fail '✗ Health check failed after 40s'
probes=$(grep -c '/health$' "$CURL_LOG")
if (( probes >= 2 && probes <= 21 )); then pass "  stops at its limit ($probes probes)"; else fail "  $probes probes of /health"; fi

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
