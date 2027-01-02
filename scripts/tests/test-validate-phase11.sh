#!/usr/bin/env bash
# Test harness for the vLLM checks of scripts/validate-phase11.sh: vllm-4gpu and
# vllm-embed are checked when the active loadout has them, or when nothing says
# what should run; the completion requests to vllm-4gpu and, through the stable
# address, to the active loadout's chat servers, and what their answers count as.
# The overseer checks: test-deploy-phase11-overseer.sh.
#
# The script runs as a copy in a throwaway repo with /data/ rewritten to a
# scratch directory, against stub `docker` and `curl` first on PATH. Nothing
# touches Docker, the network or the GPUs.
#
# Usage: bash scripts/tests/test-validate-phase11.sh      (exit 0 = all passed)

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
    if "$@"; then pass "$desc"; else fail "$desc"; sed 's/^/       /' <<<"${OUT:-}" | grep -E '[✓✗⊘]|-  |Phase 11 '; fi
}
says()    { grep -qF -- "$1" <<<"$OUT"; }
lacks()   { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()   { [[ "$RC" -eq "$1" ]]; }
crosses() { [[ "$(grep -c '✗' <<<"$OUT")" -eq "$1" ]]; }
asked()   { grep -qF -- "$1" "$LOG"; }
never_asked() { ! asked "$1"; }

# ── throwaway repo ────────────────────────────────────────────────────────────
REPO="$WORK/repo"
DATA="$WORK/data"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/configs/continue" "$REPO/configs/vscode" \
    "$DATA/openhands" "$DATA/code-cache"
sed "s#/data/#$DATA/#g" "$ROOT/scripts/validate-phase11.sh" > "$REPO/scripts/validate-phase11.sh"
grep -q "$DATA/openhands" "$REPO/scripts/validate-phase11.sh" || { echo "FAIL: /data/ was not rewritten"; exit 1; }
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
touch "$REPO/configs/continue/config.yaml" "$REPO/configs/continue/config.json" \
    "$REPO/configs/vscode/chatLanguageModels.json"

# ── stubs ─────────────────────────────────────────────────────────────────────
# Knobs:
#   STUB_RUNNING    space-separated running container names
#   STUB_CURL_DOWN  space-separated ports that refuse connections
#   STUB_METRICS    loadout-manager's /metrics; unset: it answers 401
#   STUB_CODER      the model :8002 lists (default qwen3.8-27b)
#   STUB_FIM_BODY, STUB_FIM_CODE, STUB_FIM_RC
#                   the answer to the completion: body, HTTP code, curl's exit status
#   STUB_FIM_NUL    a NUL byte after that body
#   STUB_CHAT_BODY, STUB_CHAT_CODE, STUB_CHAT_RC, STUB_CHAT_UPSTREAM
#                   the same for the completion through the stable address (curl in
#                   the loadout-manager container), and the server that answered
#   STUB_BAD        servers whose own request (by a model name, or direct) gets
#   STUB_BAD_BODY, STUB_BAD_CODE, STUB_BAD_RC, STUB_BAD_UPSTREAM
#                   this instead of a completion (default: HTTP 500)
#   STUB_HANG_OTHERS  docker does not answer those requests
#   STUB_NO_NAMES   containers whose command names no model
#   STUB_NAMES_EQ   commands written as --served-model-name=<name>
#   STUB_INSPECT_HANG, STUB_INSPECT_FAILS
#                   `docker inspect` of those commands hangs, or docker is gone
#   STUB_EXEC_RC    docker cannot run curl in that container
#   STUB_EXEC_HANG  docker does not answer that call
#   STUB_MANAGER_STATE  what `docker inspect` says of loadout-manager
#   STUB_TIMEOUT_RC `timeout` gives this for that call (only with PATH=$TIMED)
#   STUB_NO_MANAGER no loadout-manager container
#   STUB_DOCKER_DOWN the daemon does not answer
BIN="$WORK/bin"
LOG="$WORK/calls.log"
STDIN_LOG="$WORK/stdin.log"     # the curl config lines sent into the container
export LOG STDIN_LOG
mkdir -p "$BIN"
# What `docker inspect` prints of each vllm container: its command, as compose has it.
CMDS="$WORK/commands"
export CMDS
awk '/^  [a-z0-9-]+:$/ { svc = $1; sub(":", "", svc) }
     cmd && !/^      [^ ]/ { print ""; cmd = 0 }
     cmd { sub(/^ +/, ""); printf " %s", $0; next }
     svc ~ /^vllm-/ && /^    command: >$/ { cmd = 1; printf "/%s", svc }' \
    "$ROOT/docker/compose.inference.yml" > "$CMDS"
grep -q '^/vllm-huihui-fp8 .* --served-model-name ' "$CMDS" || { echo "FAIL: no commands read from compose"; exit 1; }
cat > "$BIN/docker" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  "ps --format {{.Names}}")
    [[ -z "${STUB_DOCKER_DOWN:-}" ]] || exit 1
    for n in ${STUB_RUNNING:-} ${STUB_NO_MANAGER-loadout-manager}; do echo "$n"; done ;;
  "ps -q") [[ -z "${STUB_DOCKER_DOWN:-}" && ! -e "$HANG.gone" ]] || exit 1; echo 0123456789ab ;;
  "inspect -f {{.Name}}{{range .Config.Cmd}} {{.}}{{end}} "*)
    printf 'docker %s\n' "$*" >> "$LOG"
    [[ -z "${STUB_INSPECT_HANG:-}" ]] || exec sleep 30
    [[ -z "${STUB_INSPECT_FAILS:-}" ]] || { : > "$HANG.gone"; exit 1; }
    shift 3
    rc=0
    for n in "$@"; do
        if [[ " ${STUB_RUNNING:-} " != *" $n "* ]]; then rc=1
        elif [[ " ${STUB_NO_NAMES:-} " == *" $n "* ]]; then echo "/$n /models/x --tensor-parallel-size 2"
        elif [[ -n "${STUB_NAMES_EQ:-}" ]]; then grep "^/$n " "$CMDS" | sed 's/--served-model-name /--served-model-name=/'
        else grep "^/$n " "$CMDS"; fi
    done
    exit $rc ;;
  "exec -i loadout-manager curl "*)
    cat > "$STDIN_LOG"
    printf 'docker %s\n' "${*//$'\n'/ }" >> "$LOG"
    [[ -z "${STUB_EXEC_RC:-}" ]] || exit "$STUB_EXEC_RC"
    all=$*
    [[ "$all" =~ \"model\":\ \"([^\"]*)\" ]]
    model=${BASH_REMATCH[1]}
    if [[ -n "${STUB_EXEC_HANG:-}" || ( -n "${STUB_HANG_OTHERS:-}" && "$model" != kovati-chat ) ]]; then
        # The sleep holds the script's pipe: end it with the stub.
        sleep 30 &
        child=$!
        trap 'echo INT > "$HANG.int"; kill "$child"; exit 1' INT
        trap 'kill "$child"; exit 143' TERM
        echo $$ > "$HANG.pid"
        wait "$child"
        exit 0
    fi
    ok='{"choices":[{"text":"return a + b"}]}'
    if [[ "$model" == kovati-chat ]]; then
        printf '%s\n%s %s' "${STUB_CHAT_BODY-$ok}" "${STUB_CHAT_CODE:-200}" "${STUB_CHAT_UPSTREAM:-}"
        exit "${STUB_CHAT_RC:-0}"
    fi
    # Asked directly: the address names the server. By name: the first running one
    # that serves it, as the stable address does.
    server="" upstream=""
    if [[ "$all" == *http://vllm-* ]]; then
        server=${all#*http://}
        server=${server%%:8000*}
    else
        while read -r line; do
            s=${line%% *}
            s=${s#/}
            [[ " ${STUB_RUNNING:-} " == *" $s "* && " $line " == *" $model "* ]] || continue
            server=$s upstream=$s
            break
        done < "$CMDS"
    fi
    if [[ " ${STUB_BAD:-} " == *" $server "* ]]; then
        boom='{"error":{"message":"boom","code":500}}'
        printf '%s\n%s %s' "${STUB_BAD_BODY-$boom}" "${STUB_BAD_CODE:-500}" "${STUB_BAD_UPSTREAM-$upstream}"
        exit "${STUB_BAD_RC:-0}"
    fi
    printf '%s\n200 %s' "$ok" "$upstream" ;;
  "compose version" | "compose -f docker/compose.codegen.yml config") ;;
  "inspect -f {{.State.Status}} loadout-manager") echo "${STUB_MANAGER_STATE:-running}" ;;
  *) echo "stub docker: unhandled: $*" >&2; exit 99 ;;
esac
EOF
cat > "$BIN/curl" <<'EOF'
#!/usr/bin/env bash
url=""
for a in "$@"; do case "$a" in http*) url=$a ;; esac; done
echo "curl $url" >> "$LOG"
port=${url#http://localhost:}; port=${port%%/*}
[[ " ${STUB_CURL_DOWN:-} " != *" $port "* ]] || exit 7
case "$url" in
  *:8002/v1/completions)
    code=${STUB_FIM_CODE:-200}
    # as curl: -f drops an error answer (exit 22), -w adds the HTTP code
    [[ " $* " != *" -sf "* ]] || (( code < 400 )) || exit 22
    ok='{"choices":[{"text":"return a + b"}]}'
    printf '%s' "${STUB_FIM_BODY-$ok}"
    [[ -z "${STUB_FIM_NUL:-}" ]] || printf '\0'
    [[ " $* " != *" -w "* ]] || printf '\n%s' "$code"
    exit "${STUB_FIM_RC:-0}" ;;
  *:8002/v1/models) echo "{\"data\":[{\"id\":\"${STUB_CODER:-qwen3.8-27b}\",\"max_model_len\":1000}]}" ;;
  *:8003/v1/models) echo '{"data":[{"id":"nomic-embed-text","max_model_len":2048}]}' ;;
  *:8800/metrics) [ -n "${STUB_METRICS:-}" ] || exit 22; echo "$STUB_METRICS" ;;
  *:3003) echo '<html>OpenHands</html>' ;;
  *) exit 7 ;;
esac
EOF
chmod +x "$BIN"/*
HANG="$WORK/hang"
export HANG
# A PATH with a `timeout` that logs its arguments, for the call into the container.
TBIN="$WORK/tbin"
mkdir -p "$TBIN"
cat > "$TBIN/timeout" <<EOF
#!/usr/bin/env bash
if [[ "\$*" == *"docker exec"* ]]; then
    echo "timeout \$*" >> "\$LOG"
    [[ -z "\${STUB_TIMEOUT_RC:-}" ]] || exit "\$STUB_TIMEOUT_RC"
fi
exec "$(command -v timeout)" "\$@"
EOF
chmod +x "$TBIN/timeout"
TIMED="$TBIN:$BIN:$PATH"
# The same script with a limit of 1 s on that call.
sed -e 's/CHAT_EXEC_LIMIT=75$/CHAT_EXEC_LIMIT=1/' -e 's/NAMES_LIMIT=30$/NAMES_LIMIT=1/' \
    "$REPO/scripts/validate-phase11.sh" > "$REPO/scripts/quick.sh"

run() { # run [VAR=value ...]: sets OUT and RC
    : > "$LOG"
    : > "$STDIN_LOG"
    rm -f "$HANG.gone"
    OUT=$(env -u DISABLED_SERVICES -u LOADOUT_API PATH="$BIN:$PATH" \
        STUB_RUNNING="openhands vllm-4gpu vllm-embed" "$@" \
        timeout 60 bash "$REPO/scripts/${SCRIPT:-validate-phase11.sh}" 2>&1 </dev/null)
    RC=$?
}
metrics() { # metrics <loadout or ""> [service...]: /metrics, as the manager writes it
    local p=$1 s
    shift
    echo 'loadout_switching 0'
    [[ -z "$p" ]] || echo "loadout_active_profile_info{profile=\"$p\"} 1"
    for s in "$@"; do echo "loadout_service_expected{profile=\"$p\",service=\"$s\"} 1"; done
}
VLLM_DOWN=(STUB_RUNNING=openhands STUB_CURL_DOWN="8002 8003")
DEFAULT="$(metrics inference-4gpu vllm-4gpu vllm-embed)"

echo "validate-phase11.sh: a loadout with vllm-4gpu and vllm-embed"
run STUB_METRICS="$DEFAULT"
check "both serving: exits 0"                  rc_is 0
check "  READY"                                says "Phase 11 READY"
check "  vllm-4gpu checked"                    says "✓ vllm-4gpu serving qwen3.8-27b on :8002"
check "  vllm-embed checked"                   says "✓ vllm-embed serving nomic-embed-text on :8003"
check "  completion checked"                   says "✓ vllm-4gpu completes fill-in-the-middle requests"
check "  both models listed"                   says ":8003 nomic-embed-text (max_model_len 2048)"
run "${VLLM_DOWN[@]}" STUB_METRICS="$DEFAULT"
check "both down: exits 1"                     rc_is 1
check "  vllm-4gpu fails"                      says "✗ vllm-4gpu not serving qwen3.8-27b on :8002"
check "  vllm-embed fails"                     says "✗ vllm-embed not serving nomic-embed-text on :8003"
check "  only these two"                       crosses 2
check "  the model list says so"               says "Could not query vLLM models on :8002"

run STUB_RUNNING="openhands vllm-pair-a vllm-embed" STUB_CURL_DOWN=8002 STUB_METRICS="$DEFAULT"
check "vllm-4gpu down, a leftover pair A runs" says "✗ vllm-4gpu not serving qwen3.8-27b on :8002"
check "  exits 1"                              rc_is 1

echo "validate-phase11.sh: a loadout without one of them, or both"
run STUB_RUNNING="openhands vllm-huihui vllm-embed" STUB_CURL_DOWN=8002 \
    STUB_METRICS="$(metrics inference-huihui-4gpu vllm-huihui vllm-embed)"
check "no vllm-4gpu in the loadout: exits 0"   rc_is 0
check "  says it is not checked"               says "vllm-4gpu not checked: not expected by the active loadout 'inference-huihui-4gpu'"
check "  vllm-embed still is"                  says "✓ vllm-embed serving nomic-embed-text"
check "  no warning about :8002"               lacks "vLLM models on :8002"
check "  nor about a completion"               lacks "FIM completion"
check "  :8002 is not asked at all"            never_asked ":8002/"
check "  :8003 is listed"                      says ":8003 nomic-embed-text"
run STUB_RUNNING="openhands vllm-huihui" STUB_CURL_DOWN="8002 8003" \
    STUB_METRICS="$(metrics inference-huihui-4gpu vllm-huihui vllm-embed)"
check "  vllm-embed down: exits 1"             rc_is 1
check "  only that"                            crosses 1
run STUB_RUNNING="openhands vllm-4gpu" STUB_CURL_DOWN=8003 STUB_METRICS="$(metrics my-custom vllm-4gpu)"
check "no vllm-embed in the loadout: exits 0"  rc_is 0
check "  says it is not checked"               says "vllm-embed not checked: not expected by the active loadout 'my-custom'"
check "  vllm-4gpu still is"                   says "✓ vllm-4gpu serving"
check "  no warning about :8003"               lacks ":8003"
run "${VLLM_DOWN[@]}" STUB_METRICS="$(metrics idle)"
check "idle, nothing up: exits 0"              rc_is 0
check "  no model list"                        lacks "vLLM served models"

echo "validate-phase11.sh: nothing says what should run"
run "${VLLM_DOWN[@]}" STUB_METRICS="$(metrics "")"
check "no loadout active: both checked"        crosses 2
check "  says why"                             says "no loadout is active: checking vllm-4gpu and vllm-embed"
check "  exits 1"                              rc_is 1
run "${VLLM_DOWN[@]}" STUB_METRICS="$(metrics gone-loadout)"
check "unknown loadout: both checked"          crosses 2
check "  says why"                             says "lists no service for loadout 'gone-loadout': checking vllm-4gpu and vllm-embed"
run "${VLLM_DOWN[@]}"
check "manager does not answer: both checked"  crosses 2
check "  says why"                             says "the Loadout Manager did not answer: checking vllm-4gpu and vllm-embed"
check "  exits 1"                              rc_is 1
run
check "manager does not answer, both serving: exits 0" rc_is 0
run STUB_RUNNING="openhands vllm-pair-a vllm-embed" STUB_CURL_DOWN=8002
check "  with pair A running: vllm-4gpu skipped, with the reason" \
    says "vllm-4gpu not checked: vllm-pair-a is using its GPUs"
check "  its model cannot be asked: exits 1"   rc_is 1
run STUB_RUNNING="openhands vllm-pair-a vllm-4gpu vllm-embed" STUB_CURL_DOWN=8002
check "  pair A and vllm-4gpu both running: checked" says "✗ vllm-4gpu not serving qwen3.8-27b on :8002"

echo "validate-phase11.sh: a loadout switch in progress"
run STUB_METRICS="loadout_switching 1"
check "fails"                                  says "✗ vLLM not checked: a loadout switch is in progress, run this again"
check "  only that"                            crosses 1
check "  exits 1"                              rc_is 1
check "  :8002 is not asked"                   never_asked ":8002/"
check "  nor :8003"                            never_asked ":8003/"
check "  the other checks still run"           says "✓ OpenHands responding on :3003"

echo "validate-phase11.sh: the completion request"
FAILED_LINE="✗ vllm-4gpu fill-in-the-middle completion failed:"
NOT_A_COMPLETION="$FAILED_LINE the answer is not a completion (no text in choices[0])"
# fim_fails <case> <what it must say> [VAR=value ...]
fim_fails() {
    local desc=$1 want=$2
    shift 2
    run STUB_METRICS="$DEFAULT" "$@"
    check "$desc: exits 1"                     rc_is 1
    check "  says what came back"              says "$want"
    check "  only that fails"                  crosses 1
}
fim_fails "HTTP 500" "$FAILED_LINE HTTP 500 (check: docker logs --tail 50 vllm-4gpu)" \
    STUB_FIM_CODE=500 STUB_FIM_BODY='{"error":"cannot return a result"}'
fim_fails "no answer" "$FAILED_LINE no answer within 60 s" \
    STUB_FIM_RC=28 STUB_FIM_CODE=000 STUB_FIM_BODY=
fim_fails "the connection is dropped" "(curl exit 52, HTTP 000)" \
    STUB_FIM_RC=52 STUB_FIM_CODE=000 STUB_FIM_BODY=
fim_fails "the answer breaks off" "(curl exit 18, HTTP 200)" \
    STUB_FIM_RC=18 STUB_FIM_BODY='{"choices":[{"text":"return a'
fim_fails "an empty answer" "$FAILED_LINE an empty answer (HTTP 200)" STUB_FIM_BODY=
fim_fails "a web page with 'return' in it" "$NOT_A_COMPLETION" \
    STUB_FIM_BODY='<html><body>return to the start page</body></html>'
check "  the page is not printed"              lacks "<html>"
fim_fails "JSON that is not a completion" "$NOT_A_COMPLETION" STUB_FIM_BODY='{"detail":"return"}'
fim_fails "junk after a completion" "$NOT_A_COMPLETION" \
    STUB_FIM_BODY='{"choices":[{"text":"return"}]} junk'
fim_fails "a null text" "$NOT_A_COMPLETION" STUB_FIM_BODY='{"choices":[{"text":null}]}'
fim_fails "no text at all" "$NOT_A_COMPLETION" STUB_FIM_BODY='{"choices":[{"finish_reason":"stop"}]}'
fim_fails "no choice" "$NOT_A_COMPLETION" STUB_FIM_BODY='{"choices":[]}'

# fim_warns <case> <body>: a completion, but not the expected one
fim_warns() {
    run STUB_METRICS="$DEFAULT" STUB_FIM_BODY="$2"
    check "$1: exits 0"                        rc_is 0
    check "  a warning that says so"           says '⊘ vllm-4gpu completes fill-in-the-middle requests, but without the expected "return"'
    check "  not a failure"                    crosses 0
    check "  nor a pass"                       lacks "✓ vllm-4gpu completes"
}
fim_warns "a completion without 'return'" '{"choices":[{"text":"    pass"}]}'
fim_warns "an empty completion" '{"choices":[{"text":"","finish_reason":"stop"}]}'

fim_fails "a NUL byte in the answer" "$NOT_A_COMPLETION" STUB_FIM_BODY=junk STUB_FIM_NUL=1
check "  bash's warning is not printed"        lacks "null byte"
fim_fails "a NUL byte in an answer that breaks off" "(curl exit 18, HTTP 200)" \
    STUB_FIM_BODY=junk STUB_FIM_NUL=1 STUB_FIM_RC=18
check "  bash's warning is not printed"        lacks "null byte"

NOT_TRIED="-  vllm-4gpu completion not tried: qwen3.8-27b is not listed on :8002"
run STUB_METRICS="$DEFAULT" STUB_CURL_DOWN=8002
check ":8002 down: the completion is not tried" says "$NOT_TRIED"
check "  :8002 is not asked for one"           never_asked ":8002/v1/completions"
check "  one failure for the one fault"        crosses 1
run STUB_METRICS="$DEFAULT" STUB_CODER=another-model STUB_FIM_CODE=404
check "another model listed: not tried either" says "$NOT_TRIED"
check "  :8002 is not asked for one"           never_asked ":8002/v1/completions"
check "  one failure for the one fault"        crosses 1
check "  exits 1"                              rc_is 1

# A PATH with the stubs and the tools the script needs, but no jq.
NOJQ="$WORK/nojq"
mkdir -p "$NOJQ"
for t in bash timeout dirname grep head sed cat id awk tr; do ln -s "$(command -v "$t")" "$NOJQ/$t"; done
cp "$BIN/docker" "$BIN/curl" "$NOJQ/"
run STUB_METRICS="$DEFAULT" PATH="$NOJQ"
check "no jq: the completion cannot be checked" says "✗ vllm-4gpu fill-in-the-middle completion not checked: jq is not installed (sudo apt install jq)"
check "  the answer is not blamed"             lacks "$FAILED_LINE"
check "  exits 1"                              rc_is 1

echo "validate-phase11.sh: the active chat model, through the stable address"
DUAL_UP="openhands vllm-huihui-coder-fp8 vllm-huihui-fp8 vllm-embed"
DUAL="$(metrics inference-huihui-fp8-dual vllm-huihui-coder-fp8 vllm-huihui-fp8 vllm-embed)"
CODER=vllm-huihui-coder-fp8
dual() { run STUB_METRICS="$DUAL" STUB_RUNNING="$DUAL_UP" "$@"; }
CHAT_FAILED="✗ kovati-chat completion through the stable address ($CODER) failed:"
CHAT_PASSED="✓ kovati-chat completes through the stable address ($CODER)"
proxy_error() { # proxy_error <code>: the body of an error of the proxy's own
    printf '{"error":{"message":"x","type":"service_unavailable","param":null,"code":"%s"}}' "$1"
}

dual
check "a loadout without vllm-4gpu: asked, exits 0" rc_is 0
check "  passes"                               says "$CHAT_PASSED"
check "  as kovati-chat, in the manager's container" \
    asked 'docker exec -i loadout-manager curl -s --max-time 60'
check "  at its port 8801"                     asked 'http://127.0.0.1:8801/v1/completions'
check "  past any proxy set in the container"  asked "--noproxy *"
check "  for the stable name"                  asked '"model": "kovati-chat"'
check "  without a key, none is sent"          bash -c '! grep -q . "$1"' _ "$STDIN_LOG"

# chat_fails <case> <what it must say> [VAR=value ...]
chat_fails() {
    local desc=$1 want=$2
    shift 2
    dual "$@"
    check "$desc: exits 1"                     rc_is 1
    check "  says what was seen"               says "$want"
    check "  only that fails"                  crosses 1
}
chat_fails "the model fails the completion (500)" \
    "$CHAT_FAILED HTTP 500 (check: docker logs --tail 50 $CODER)" \
    STUB_CHAT_CODE=500 STUB_CHAT_BODY='{"error":{"message":"return later","code":500}}'
chat_fails "no answer" "$CHAT_FAILED no answer within 60 s" \
    STUB_CHAT_RC=28 STUB_CHAT_CODE=000 STUB_CHAT_BODY=
chat_fails "junk with 'return' in it" "$CHAT_FAILED the answer is not a completion" \
    STUB_CHAT_BODY='<html>return</html>'
chat_fails "a model not loaded yet" \
    "✗ kovati-chat: $CODER is not answering (HTTP 503 model_not_ready)" \
    STUB_CHAT_CODE=503 STUB_CHAT_BODY="$(proxy_error model_not_ready)"
chat_fails "no chat model served although the loadout has one" \
    "✗ kovati-chat has no model, although loadout 'inference-huihui-fp8-dual' has $CODER (HTTP 503 no_active_model" \
    STUB_CHAT_CODE=503 STUB_CHAT_BODY="$(proxy_error no_active_model)"
chat_fails "answered by the loadout's other server" \
    "✗ kovati-chat went to vllm-huihui-fp8, not to $CODER" STUB_CHAT_UPSTREAM=vllm-huihui-fp8
check "  no pass for it"                       lacks "✓ kovati-chat"
chat_fails "a switch that began meanwhile" \
    "✗ kovati-chat not checked: a loadout switch is in progress, run this again" \
    STUB_CHAT_CODE=503 STUB_CHAT_BODY="$(proxy_error loadout_switching)"
chat_fails "the key is refused (401)" \
    "✗ kovati-chat not checked: the stable address refused the request for want of its key (HTTP 401; loadout-manager may read LLM_PROXY_API_KEY in docker/.env differently (use a key without" \
    STUB_CHAT_CODE=401 STUB_CHAT_BODY="$(proxy_error invalid_api_key)"
check "  the model is not blamed"              lacks "completion through the stable address"
check "  says it may have an older key"        says "or still have an older one (recreate it: docker compose -f docker/compose.loadout.yml up -d --no-build --force-recreate loadout-manager))"
chat_fails "forbidden (403)" "refused the request for want of its key (HTTP 403" STUB_CHAT_CODE=403
chat_fails "the manager cannot read docker/.env" \
    "✗ kovati-chat not checked: loadout-manager cannot read docker/.env (HTTP 503" \
    STUB_CHAT_CODE=503 STUB_CHAT_BODY="$(proxy_error access_settings_unavailable)"
chat_fails "a name it does not know (404)" "$CHAT_FAILED HTTP 404" \
    STUB_CHAT_CODE=404 STUB_CHAT_BODY="$(proxy_error model_not_found)"
chat_fails "the server took too long for the proxy (504)" "$CHAT_FAILED HTTP 504" \
    STUB_CHAT_CODE=504 STUB_CHAT_BODY="$(proxy_error upstream_timeout)"
chat_fails "nothing listens on 8801" "(curl exit 7, HTTP 000) (check: docker logs --tail 50 loadout-manager)" \
    STUB_CHAT_RC=7 STUB_CHAT_CODE=000 STUB_CHAT_BODY=
chat_fails "curl cannot be run in the container" \
    "✗ kovati-chat not checked: curl could not be run in the loadout-manager container (exit 126; run: docker exec loadout-manager sh -c 'command -v curl')" \
    STUB_EXEC_RC=126
chat_fails "loadout-manager is restarting" \
    "✗ kovati-chat not checked: the loadout-manager container is restarting (check: docker logs --tail 50 loadout-manager)" \
    STUB_EXEC_RC=1 STUB_MANAGER_STATE=restarting
chat_fails "137 at once, from inside the container" \
    "curl could not be run in the loadout-manager container (exit 137" STUB_EXEC_RC=137
chat_fails "no loadout-manager container" \
    "✗ kovati-chat not checked: the loadout-manager container is not running" STUB_NO_MANAGER=
dual STUB_DOCKER_DOWN=1
check "docker does not answer: not checked"    says "✗ kovati-chat not checked: cannot query docker (run: docker ps)"
check "  exits 1"                              rc_is 1

echo "validate-phase11.sh: a docker that hangs on the call into the container"
dual PATH="$TIMED"
check "the call has a limit above curl's"      asked 'timeout --foreground -k 5 75 docker exec -i loadout-manager curl -s --max-time 60'
SCRIPT=quick.sh
GAVE_UP="✗ kovati-chat not checked: Docker gave no answer in 1 s (run: docker ps)"
chat_fails "no answer to docker exec" "$GAVE_UP" STUB_EXEC_HANG=1
chat_fails "it had to be killed" "$GAVE_UP" PATH="$TIMED" STUB_TIMEOUT_RC=137
SCRIPT=validate-phase11.sh
# Ctrl-C: `set -m` gives the script a group of its own, as in a terminal.
rm -f "$HANG.pid" "$HANG.int"
(
    set -m
    env -u DISABLED_SERVICES -u LOADOUT_API PATH="$BIN:$PATH" STUB_METRICS="$DUAL" \
        STUB_RUNNING="$DUAL_UP" STUB_EXEC_HANG=1 \
        bash "$REPO/scripts/validate-phase11.sh" > "$WORK/int.out" 2>&1 < /dev/null &
    pid=$!
    for _ in $(seq 300); do [[ -s "$HANG.pid" ]] && break; sleep 0.1; done
    kill -INT -- "-$pid"
    rc=0
    wait "$pid" || rc=$?
    echo "$rc" > "$WORK/int.rc"
) 2> /dev/null
OUT=$(cat "$WORK/int.out")
check "Ctrl-C during the call: exits 130"      test "$(cat "$WORK/int.rc")" = 130
check "  it reaches docker"                    test -f "$HANG.int"
check "  the script does not go on"            lacks "kovati-chat"

echo "validate-phase11.sh: a chat server in DISABLED_SERVICES that still runs"
NO_CODER="$(metrics inference-huihui-fp8-dual vllm-huihui-fp8 vllm-embed)"
off() { dual STUB_METRICS="$NO_CODER" DISABLED_SERVICES="$CODER" "$@"; }
off STUB_CHAT_UPSTREAM="$CODER"
check "it answers for the loadout: exits 0"    rc_is 0
check "  passes"                               says "$CHAT_PASSED"
check "  no complaint about the server"        lacks "went to"
off STUB_CHAT_RC=28 STUB_CHAT_CODE=000 STUB_CHAT_BODY=
check "no answer: exits 1"                     rc_is 1
check "  neither server is guessed"            says "✗ kovati-chat completion through the stable address failed: no answer within 60 s (check: docker logs --tail 50 loadout-manager)"
off STUB_CHAT_UPSTREAM=vllm-huihui
check "a third server answers: still a failure" says "✗ kovati-chat went to vllm-huihui, not to vllm-huihui-fp8"

SINGLE="$(metrics inference-huihui-4gpu vllm-embed)"
single() {
    run STUB_METRICS="$SINGLE" STUB_RUNNING="openhands vllm-huihui vllm-embed" \
        DISABLED_SERVICES=vllm-huihui "$@"
}
single STUB_CHAT_CODE=500 STUB_CHAT_UPSTREAM=vllm-huihui
check "the only one, broken: exits 1"          rc_is 1
check "  it is asked"                          says "✗ kovati-chat completion through the stable address (vllm-huihui) failed: HTTP 500"
single STUB_CHAT_RC=28 STUB_CHAT_CODE=000 STUB_CHAT_BODY=
check "  no answer: it is named"               says "(check: docker logs --tail 50 vllm-huihui)"
single
check "the only one, working: exits 0"         rc_is 0
run STUB_METRICS="$SINGLE" STUB_RUNNING="openhands vllm-embed" DISABLED_SERVICES=vllm-huihui
check "switched off and stopped: exits 0"      rc_is 0
check "  not asked"                            never_asked ":8801/"

# The embedder is never the chat server, wherever a custom loadout lists it.
run STUB_METRICS="$(metrics embed-first vllm-embed vllm-huihui)" \
    STUB_RUNNING="openhands vllm-embed vllm-huihui" STUB_CHAT_UPSTREAM=vllm-huihui
check "embedder listed first: exits 0"         rc_is 0
check "  the chat server is the other one"     says "✓ kovati-chat completes through the stable address (vllm-huihui)"

dual STUB_CHAT_BODY='{"choices":[{"text":""}]}'
check "an empty completion: exits 0"           rc_is 0
check "  a warning"                            says "⊘ kovati-chat completes through the stable address ($CODER), but without the expected \"return\""
dual STUB_CHAT_UPSTREAM="$CODER"
check "answered by the chat server: passes"    says "$CHAT_PASSED"

run STUB_METRICS="$(metrics image-studio comfyui rembg vllm-pair-b)" \
    STUB_RUNNING="openhands comfyui rembg vllm-pair-b" STUB_CHAT_CODE=500
check "image-studio: its pair B model is asked" says "✗ kovati-chat completion through the stable address (vllm-pair-b) failed: HTTP 500"

echo "validate-phase11.sh: every chat server of the loadout"
FP8=vllm-huihui-fp8
FP8_NAME=huihui-qwen3.8-27b-abliterated
FP8_PASSED="✓ $FP8 completes through the stable address (model $FP8_NAME)"
FP8_FAILED="✗ $FP8 completion through the stable address (model $FP8_NAME) failed:"
requests() { [[ "$(grep -c '^docker exec -i ' "$LOG")" -eq "$1" ]]; }

dual STUB_CHAT_UPSTREAM="$CODER"
check "dual, both working: exits 0"            rc_is 0
check "  kovati-chat passes"                   says "$CHAT_PASSED"
check "  the second server passes too"         says "$FP8_PASSED"
check "  asked for by its model name"          asked "\"model\": \"$FP8_NAME\""
check "  one request each"                     requests 2

# second_fails <case> <what it must say> [VAR=value ...]
second_fails() {
    local desc=$1 want=$2
    shift 2
    dual STUB_CHAT_UPSTREAM="$CODER" STUB_BAD="$FP8" "$@"
    check "$desc: exits 1"                     rc_is 1
    check "  says what was seen"               says "$want"
    check "  only that fails"                  crosses 1
}
second_fails "the second server fails the completion" "$FP8_FAILED HTTP 500 (check: docker logs --tail 50 $FP8)"
check "  kovati-chat still passes"             says "$CHAT_PASSED"
second_fails "it gives no answer" "$FP8_FAILED no answer within 60 s" \
    STUB_BAD_RC=28 STUB_BAD_CODE=000 STUB_BAD_BODY=
second_fails "it is not ready" \
    "✗ $FP8 is not answering (HTTP 503 model_not_ready, model $FP8_NAME)" \
    STUB_BAD_CODE=503 STUB_BAD_BODY="$(proxy_error model_not_ready)" STUB_BAD_UPSTREAM=
second_fails "the manager does not count it as running" \
    "✗ $FP8: the stable address does not serve its model $FP8_NAME (HTTP 404 model_not_found" \
    STUB_BAD_CODE=404 STUB_BAD_BODY="$(proxy_error model_not_found)" STUB_BAD_UPSTREAM=
second_fails "another server gets its request" \
    "✗ $FP8 did not get the request for its model $FP8_NAME: the stable address sent it to $CODER" \
    STUB_BAD_CODE=200 STUB_BAD_BODY='{"choices":[{"text":"return"}]}' STUB_BAD_UPSTREAM="$CODER"
dual STUB_CHAT_UPSTREAM="$CODER" STUB_RUNNING="openhands $CODER vllm-embed"
check "no container for it: exits 1"           rc_is 1
check "  named"                                says "✗ $FP8 not asked: it has no container (check: docker ps -a"
check "  only that"                            crosses 1
dual STUB_CHAT_UPSTREAM="$CODER" STUB_NO_NAMES="$FP8"
check "no model name for it: exits 1"          rc_is 1
check "  named"                                says "✗ $FP8 not asked: its container names no model (--served-model-name; check: docker inspect $FP8)"
dual STUB_CHAT_CODE=500 STUB_BAD="$FP8"
check "both fail: two failures"                crosses 2
dual STUB_CHAT_CODE=503 STUB_CHAT_BODY="$(proxy_error model_not_ready)" STUB_BAD="$FP8"
check "the first not ready: the second is asked" says "$FP8_FAILED HTTP 500"
dual STUB_CHAT_UPSTREAM="$FP8" STUB_BAD="$FP8"
check "kovati-chat went to the second: that one is asked too" says "$FP8_FAILED HTTP 500"
check "  the first is not reported twice"      crosses 2
dual STUB_CHAT_UPSTREAM="$CODER" STUB_NAMES_EQ=1
check "names written with '=': read too"       says "$FP8_PASSED"
# Both switched off, both running: which one answered is not known.
run STUB_METRICS="$(metrics inference-huihui-fp8-dual vllm-embed)" STUB_RUNNING="$DUAL_UP" \
    DISABLED_SERVICES="$CODER $FP8" STUB_CHAT_RC=28 STUB_CHAT_CODE=000 STUB_CHAT_BODY= STUB_BAD="$FP8"
check "both switched off: none is guessed"     says "✗ kovati-chat completion through the stable address failed: no answer within 60 s (check: docker logs --tail 50 loadout-manager)"
check "  each is asked"                        requests 3

# The first switched off in DISABLED_SERVICES, still running and healthy.
off STUB_CHAT_UPSTREAM="$CODER" STUB_BAD="$FP8"
check "first switched off, second broken: exits 1" rc_is 1
check "  the second is named"                  says "$FP8_FAILED HTTP 500"
check "  only that"                            crosses 1
off STUB_CHAT_RC=28 STUB_CHAT_CODE=000 STUB_CHAT_BODY= STUB_BAD="$FP8"
check "which answered unknown: both asked"     requests 3
check "  the broken one named"                 says "$FP8_FAILED HTTP 500"
run STUB_METRICS="$(metrics inference-huihui-fp8-dual "$CODER" vllm-embed)" STUB_RUNNING="$DUAL_UP" \
    DISABLED_SERVICES="$FP8" STUB_CHAT_UPSTREAM="$CODER" STUB_BAD="$FP8" \
    STUB_BAD_CODE=404 STUB_BAD_BODY="$(proxy_error model_not_found)" STUB_BAD_UPSTREAM=
check "switched off and not served: exits 0"   rc_is 0
check "  a warning"                            says "⊘ $FP8 not checked: it is in DISABLED_SERVICES and the stable address does not serve it"

# One chat server: one request, and its container is not looked into.
# one_request <case> [VAR=value ...]
one_request() {
    local desc=$1
    shift
    run "$@"
    check "$desc: exits 0"                     rc_is 0
    check "  one request"                      requests 1
    check "  no names read"                    never_asked "{{.Config.Cmd}}"
}
one_request "vllm-4gpu" STUB_METRICS="$DEFAULT" STUB_CHAT_UPSTREAM=vllm-4gpu
one_request "huihui" STUB_METRICS="$(metrics inference-huihui-4gpu vllm-huihui vllm-embed)" \
    STUB_RUNNING="openhands vllm-huihui vllm-embed" STUB_CHAT_UPSTREAM=vllm-huihui
one_request "pair A" STUB_METRICS="$(metrics inference-pair-a vllm-pair-a vllm-embed)" \
    STUB_RUNNING="openhands vllm-pair-a vllm-embed" STUB_CHAT_UPSTREAM=vllm-pair-a

# Custom loadouts. pair-a and huihui both serve huihui-qwen3.8-27b-abliterated;
# pair-a also has its own current-model.
SHARED=(STUB_METRICS="$(metrics my-shared vllm-pair-a "$FP8" vllm-embed)"
    STUB_RUNNING="openhands vllm-pair-a $FP8 vllm-embed" STUB_CHAT_UPSTREAM=vllm-pair-a)
printf 'LLM_PROXY_API_KEY=%s\n' fake-key > "$REPO/docker/.env"
run "${SHARED[@]}"
check "no name of its own: exits 0"            rc_is 0
check "  says so"                              says "⊘ $FP8: every model name it serves is also another server's"
check "  asked directly"                       says "✓ $FP8 completes asked directly (model $FP8_NAME)"
check "  at its own address"                   asked "http://$FP8:8000/v1/completions"
check "  without the stable address's key"     bash -c '! grep -q . "$1"' _ "$STDIN_LOG"
dual STUB_CHAT_UPSTREAM="$CODER"
check "by name through the stable address: with the key" grep -qF "Bearer fake-key" "$STDIN_LOG"
rm -f "$REPO/docker/.env"
# A switched-off server's place in the order is not known: its names are not used.
run STUB_METRICS="$(metrics my-shared "$FP8" vllm-embed)" DISABLED_SERVICES=vllm-pair-a \
    STUB_RUNNING="openhands vllm-pair-a $FP8 vllm-embed" STUB_CHAT_UPSTREAM=vllm-pair-a
check "a switched-off server has the name: asked directly" says "✓ $FP8 completes asked directly (model $FP8_NAME)"
run "${SHARED[@]}" STUB_BAD="$FP8"
check "  broken: exits 1"                      rc_is 1
check "  says so"                              says "✗ $FP8 completion asked directly (model $FP8_NAME) failed: HTTP 500 (check: docker logs --tail 50 $FP8)"
run STUB_METRICS="$(metrics my-shared "$FP8" vllm-pair-a vllm-embed)" \
    STUB_RUNNING="openhands vllm-pair-a $FP8 vllm-embed" STUB_CHAT_UPSTREAM="$FP8"
check "the other order: by its own name"       says "✓ vllm-pair-a completes through the stable address (model current-model)"
check "  no warning"                           lacks "every model name"

# A loadout the manager lists no service of: those that run are asked.
run STUB_METRICS="$(metrics gone-loadout)" STUB_RUNNING="openhands $CODER $FP8 vllm-embed" \
    STUB_CURL_DOWN=8002 STUB_CHAT_UPSTREAM="$CODER" STUB_BAD="$FP8"
check "unknown loadout: the second one too"    says "$FP8_FAILED HTTP 500"
check "  exits 1"                              rc_is 1

echo "validate-phase11.sh: one failure for one cause, however many servers"
# blocked <case> <what it must say> <requests> [VAR=value ...]
blocked() {
    local desc=$1 want=$2 n=$3
    shift 3
    run STUB_METRICS="$THREE" STUB_RUNNING="openhands vllm-pair-a vllm-huihui vllm-pair-b vllm-embed" \
        STUB_CHAT_UPSTREAM=vllm-pair-a "$@"
    check "$desc: exits 1"                     rc_is 1
    check "  says it"                          says "$want"
    check "  once"                             crosses 1
    check "  and no further request"           requests "$n"
}
THREE="$(metrics my-three vllm-pair-a vllm-pair-b vllm-huihui vllm-embed)"
blocked "key refused" "✗ kovati-chat not checked: the stable address refused" 1 STUB_CHAT_CODE=401
blocked "a switch" "✗ kovati-chat not checked: a loadout switch is in progress" 1 \
    STUB_CHAT_CODE=503 STUB_CHAT_BODY="$(proxy_error loadout_switching)"
blocked "nothing listens" "(curl exit 7, HTTP 000)" 1 STUB_CHAT_RC=7 STUB_CHAT_CODE=000 STUB_CHAT_BODY=
blocked "curl not run" "✗ kovati-chat not checked: curl could not be run" 1 STUB_EXEC_RC=126
blocked "a switch after kovati-chat" "✗ vllm-pair-b not checked: a loadout switch is in progress, run this again" 2 \
    STUB_BAD=vllm-pair-b STUB_BAD_CODE=503 STUB_BAD_BODY="$(proxy_error loadout_switching)"
blocked "the loadout stopped meanwhile" "✗ vllm-pair-b not checked: the stable address has no chat model any more" 2 \
    STUB_BAD=vllm-pair-b STUB_BAD_CODE=503 STUB_BAD_BODY="$(proxy_error no_active_model)"
blocked "the listener gone meanwhile" "✗ vllm-pair-b not checked: nothing listens on the stable address any more" 2 \
    STUB_BAD=vllm-pair-b STUB_BAD_RC=7 STUB_BAD_CODE=000 STUB_BAD_BODY=
SCRIPT=quick.sh
blocked "docker hangs at the next request" "✗ vllm-pair-b not checked: Docker gave no answer in 1 s" 2 \
    STUB_HANG_OTHERS=1
blocked "docker hangs reading the names" "✗ Not checked: vllm-pair-b vllm-huihui (Docker gave no answer in 1 s; run: docker ps)" 1 \
    STUB_INSPECT_HANG=1
SCRIPT=validate-phase11.sh
blocked "docker gone meanwhile" "✗ Not checked: vllm-pair-b vllm-huihui (cannot query docker; run: docker ps)" 1 \
    STUB_INSPECT_FAILS=1
# A server asked directly that is down is one server's fault: the next is still asked.
run STUB_METRICS="$(metrics my-three vllm-pair-a vllm-huihui vllm-pair-b vllm-embed)" \
    STUB_RUNNING="openhands vllm-pair-a vllm-huihui vllm-pair-b vllm-embed" STUB_CHAT_UPSTREAM=vllm-pair-a \
    STUB_BAD=vllm-huihui STUB_BAD_RC=7 STUB_BAD_CODE=000 STUB_BAD_BODY=
check "no direct answer: that server fails"    says "✗ vllm-huihui completion asked directly (model $FP8_NAME) failed:"
check "  the next is still asked"              says "✓ vllm-pair-b completes through the stable address (model huihui-qwen3.8-27b-coder390-abliterated)"

# The key: to curl on stdin, never in docker's arguments or the output.
KEY='fake "key" \ for test'
printf "LLM_PROXY_API_KEY='%s'\n" "$KEY" > "$REPO/docker/.env"
dual
check "with LLM_PROXY_API_KEY: passes"         says "$CHAT_PASSED"
check "  sent to curl on stdin, quoted"        grep -qxF 'header = "Authorization: Bearer fake \"key\" \\ for test"' "$STDIN_LOG"
check "  not in docker's arguments"            never_asked "for test"
check "  nor in the output"                    lacks "for test"
if [[ "$(id -u)" -ne 0 ]]; then
    chmod 000 "$REPO/docker/.env"
    dual STUB_CHAT_CODE=401
    check "docker/.env not readable: says so"  says "docker/.env is not readable by $(id -un), so no key was sent"
    chmod 600 "$REPO/docker/.env"
fi
rm -f "$REPO/docker/.env"

run STUB_METRICS="$DUAL" STUB_RUNNING="$DUAL_UP" PATH="$NOJQ"
check "no jq: cannot be checked"               says "✗ kovati-chat completion through the stable address ($CODER) not checked: jq is not installed"
check "  said once, not for each server, and at the start" crosses 2

echo "validate-phase11.sh: the vllm-4gpu loadout through the stable address"
run STUB_METRICS="$DEFAULT"
check "asked too, after the direct check"      says "✓ kovati-chat completes through the stable address (vllm-4gpu)"
check "  which still runs"                     says "✓ vllm-4gpu completes fill-in-the-middle requests"
run STUB_METRICS="$DEFAULT" STUB_CHAT_CODE=500
check "only the stable address fails: exits 1" rc_is 1
check "  says so"                              says "✗ kovati-chat completion through the stable address (vllm-4gpu) failed: HTTP 500"
check "  only that"                            crosses 1
run STUB_METRICS="$DEFAULT" STUB_FIM_CODE=500 STUB_CHAT_CODE=500
check "vllm-4gpu fails itself: not asked again" never_asked ":8801/"
check "  says why"                             says "-  kovati-chat not asked: it goes to vllm-4gpu, which has failed above"
check "  one failure for the one fault"        crosses 1

echo "validate-phase11.sh: nothing to ask, or nobody to ask"
run STUB_METRICS="$(metrics training-lora-text axolotl)" STUB_RUNNING="openhands axolotl"
check "training: exits 0"                      rc_is 0
check "  says there is no chat model"          says "-  kovati-chat not asked: the active loadout 'training-lora-text' has no chat model"
check "  and does not ask"                     never_asked ":8801/"
run STUB_METRICS="$(metrics idle)" STUB_RUNNING=openhands
check "idle: not asked"                        says "the active loadout 'idle' has no chat model"
check "  exits 0"                              rc_is 0

run STUB_RUNNING="$DUAL_UP" STUB_CURL_DOWN=8002
check "manager down beside another model: exits 1" rc_is 1
check "  vllm-4gpu is not blamed"              says "-  vllm-4gpu not checked: $CODER is using its GPUs"
check "  one clear failure"                    says "✗ Chat model not checked: the Loadout Manager did not answer, so the stable address is down too"
check "  only that"                            crosses 1
check "  and nothing is asked"                 never_asked ":8801/"
run
check "manager down, vllm-4gpu serving: a warning" says "⊘ kovati-chat not asked: the Loadout Manager did not answer"
check "  exits 0"                              rc_is 0
run "${VLLM_DOWN[@]}"
check "manager down, nothing up: no third failure" crosses 2

run STUB_METRICS="$(metrics "")" STUB_RUNNING="openhands vllm-pair-a vllm-embed" STUB_CURL_DOWN=8002
check "no loadout, pair A by hand: exits 1"    rc_is 1
check "  says what was seen and what to do"    says "✗ Chat model not checked: vllm-pair-a runs, but no loadout is active, so the stable address has no model (activate a loadout in the Loadout Manager, or run: docker stop vllm-pair-a)"
check "  and does not ask"                     never_asked ":8801/"
run STUB_METRICS="$(metrics "")" STUB_RUNNING="openhands vllm-huihui vllm-embed" STUB_CURL_DOWN=8002
check "no loadout, huihui by hand: exits 1"    rc_is 1
check "  one failure"                          crosses 1
run STUB_METRICS="$(metrics "")"
check "no loadout, vllm-4gpu by hand: not asked" says "-  kovati-chat not asked: no loadout is active"
check "  exits 0"                              rc_is 0

run STUB_METRICS="$(metrics gone-loadout)" STUB_RUNNING="openhands vllm-huihui vllm-embed" \
    STUB_CHAT_CODE=503 STUB_CHAT_BODY="$(proxy_error no_active_model)"
check "unknown loadout, no model, huihui by hand: exits 1" rc_is 1
check "  says what was seen"                   says "✗ Chat model not checked: vllm-huihui runs, but the stable address serves no chat model for loadout 'gone-loadout'"
run STUB_METRICS="$(metrics gone-loadout)" \
    STUB_CHAT_CODE=503 STUB_CHAT_BODY="$(proxy_error no_active_model)"
check "unknown loadout, no model, vllm-4gpu checked: exits 0" rc_is 0
check "  a warning"                            says "⊘ Chat model not checked: the stable address serves no chat model for loadout 'gone-loadout'"

run STUB_METRICS="loadout_switching 1"
check "a switch in progress: not asked"        never_asked ":8801/"
check "  and nothing more is said of the chat model" lacks "Chat model not checked"

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
