#!/usr/bin/env bash
# Test harness for the vLLM checks of scripts/validate-phase11.sh: vllm-4gpu and
# vllm-embed are checked when the active loadout has them, or when nothing says
# what should run; the completion request to vllm-4gpu, and what its answer counts
# as. The overseer checks: test-deploy-phase11-overseer.sh.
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
BIN="$WORK/bin"
LOG="$WORK/calls.log"
export LOG
mkdir -p "$BIN"
cat > "$BIN/docker" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  "ps --format {{.Names}}") for n in ${STUB_RUNNING:-}; do echo "$n"; done ;;
  "ps -q") echo 0123456789ab ;;
  "compose version" | "compose -f docker/compose.codegen.yml config") ;;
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
  *:3003) ;;
  *) exit 7 ;;
esac
EOF
chmod +x "$BIN"/*

run() { # run [VAR=value ...]: sets OUT and RC
    : > "$LOG"
    OUT=$(env -u DISABLED_SERVICES -u LOADOUT_API PATH="$BIN:$PATH" \
        STUB_RUNNING="openhands vllm-4gpu vllm-embed" "$@" \
        timeout 60 bash "$REPO/scripts/validate-phase11.sh" 2>&1 </dev/null)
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
check "  with pair A running: exits 0"         rc_is 0
check "  vllm-4gpu skipped, with the reason"   says "vllm-4gpu not checked: vLLM pair A is using its GPUs"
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
for t in bash timeout dirname grep sed cat id awk tr; do ln -s "$(command -v "$t")" "$NOJQ/$t"; done
cp "$BIN/docker" "$BIN/curl" "$NOJQ/"
run STUB_METRICS="$DEFAULT" PATH="$NOJQ"
check "no jq: the completion cannot be checked" says "✗ vllm-4gpu completion not checked: jq is not installed (sudo apt install jq)"
check "  the answer is not blamed"             lacks "$FAILED_LINE"
check "  exits 1"                              rc_is 1

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
