#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 11 validation: Verify code generation stack deployment
# Checks: OpenHands, vLLM (Qwen3.8-27B + embeddings), configuration

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase11.sh [-h|--help]

Checks Phase 11: the coding model (vllm-4gpu) and the embeddings (vllm-embed),
OpenHands, the OpenHands overseer when docker/.env has OVERSEER_API_TOKEN, the
compose and editor config files and the directories. Changes nothing.
When the server lists qwen3.8-27b, it is sent one completion request: no answer
in 60 s, an HTTP error or an answer that is not a completion is a failed check,
a completion without the expected "return" (an empty one too) a warning.
vllm-4gpu and vllm-embed are checked when the active loadout has them; also when
the Loadout Manager does not say what should run (vllm-4gpu then not while pair A
runs). During a loadout switch the check fails: run it again.

Environment:
  DISABLED_SERVICES  with openhands in it, the overseer is not checked, nor is
                     OpenHands unless its container is running (default: the
                     value in docker/.env)

Exit status: 0 no check failed (warnings and skipped checks do not fail), 1 a
check failed, 2 a bad argument.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$REPO_ROOT/scripts/lib/loadout-state.sh"     # container_running, loadout_read_scope
source "$REPO_ROOT/scripts/lib/optional-services.sh" # DISABLED_SERVICES (#385)
# The compose and config files below are the repo's, wherever this is run from.
cd "$REPO_ROOT"

echo "=== Phase 11 Validation ==="
echo ""

FAILED=0
PASSED=0

# Helper functions
check_pass() {
    echo "✓ $1"
    PASSED=$(( PASSED + 1 ))
}

check_fail() {
    echo "✗ $1"
    FAILED=$(( FAILED + 1 ))
}

check_warn() {
    echo "⊘ $1"
}

# ========== AUTOMATED CHECKS ==========
echo "Automated checks:"
echo ""

# Which of the two vLLM services to check: those the active loadout has, or both
# when no loadout says what should run (as validate-phase03.sh).
LOADOUT_RC=0
loadout_read_scope || LOADOUT_RC=$?
CHECK_4GPU=0
CHECK_EMBED=0
if (( LOADOUT_RC == 2 )); then
    check_fail "vLLM not checked: a loadout switch is in progress, run this again"
else
    (( LOADOUT_RC == 0 )) || echo "-  $LOADOUT_WHY: checking vllm-4gpu and vllm-embed"
    if (( LOADOUT_RC == 0 )) && ! loadout_expects vllm-4gpu; then
        echo "-  vllm-4gpu not checked: not expected by the active loadout '$LOADOUT_PROFILE'"
    elif (( LOADOUT_RC == 1 )) && container_running vllm-pair-a && ! container_running vllm-4gpu; then
        echo "-  vllm-4gpu not checked: vLLM pair A is using its GPUs"
    else
        CHECK_4GPU=1
    fi
    if (( LOADOUT_RC == 0 )) && ! loadout_expects vllm-embed; then
        echo "-  vllm-embed not checked: not expected by the active loadout '$LOADOUT_PROFILE'"
    else
        CHECK_EMBED=1
    fi
fi

# 1. Coding model (vllm-4gpu) serving qwen3.8-27b
CODER_LISTED=0
if (( CHECK_4GPU )); then
    if curl -sf --max-time 10 http://localhost:8002/v1/models 2>/dev/null | grep -q '"qwen3.8-27b"'; then
        check_pass "vllm-4gpu serving qwen3.8-27b on :8002"
        CODER_LISTED=1
    else
        check_fail "vllm-4gpu not serving qwen3.8-27b on :8002"
    fi
fi

# 2. Embeddings (vllm-embed) serving nomic-embed-text
if (( CHECK_EMBED )); then
    if curl -sf --max-time 10 http://localhost:8003/v1/models 2>/dev/null | grep -q '"nomic-embed-text"'; then
        check_pass "vllm-embed serving nomic-embed-text on :8003"
    else
        check_fail "vllm-embed not serving nomic-embed-text on :8003"
    fi
fi

# A docker that does not answer says nothing about a container: still a failed
# check, but not one that reports it down.
DOCKER_ANSWERS=1
docker ps -q >/dev/null 2>&1 || DOCKER_ANSWERS=0

# Opted out and not there: nothing to check (as healthcheck.sh).
OPENHANDS_SKIP=0
if service_disabled openhands && ! container_running openhands; then
    OPENHANDS_SKIP=1
    echo "-  OpenHands is in DISABLED_SERVICES; not checked"
fi

# 3. OpenHands responding
if (( ! OPENHANDS_SKIP )); then
    if curl -sf --max-time 10 http://localhost:3003 > /dev/null 2>&1; then
        check_pass "OpenHands responding on :3003"
    else
        check_fail "OpenHands not responding on :3003"
    fi
fi

# 4. Docker compose file valid
if ! docker compose version > /dev/null 2>&1; then
    check_fail "docker/compose.codegen.yml not checked: docker compose does not answer"
elif docker compose -f docker/compose.codegen.yml config > /dev/null 2>&1; then
    check_pass "docker/compose.codegen.yml is valid"
else
    check_fail "docker/compose.codegen.yml syntax error"
fi

# 5. OpenHands container running
if (( ! OPENHANDS_SKIP )); then
    if (( ! DOCKER_ANSWERS )); then
        check_fail "OpenHands container not checked: cannot query docker"
    elif container_running openhands; then
        check_pass "OpenHands container running"
    else
        check_fail "OpenHands container not running"
    fi
fi

# 6. Config files exist
for file in configs/continue/config.yaml configs/continue/config.json configs/vscode/chatLanguageModels.json; do
    if [ -f "$file" ]; then
        check_pass "File exists: $file"
    else
        check_fail "File missing: $file"
    fi
done

# 7. Storage directories exist
for dir in /data/openhands /data/code-cache; do
    if [ -d "$dir" ]; then
        check_pass "Directory exists: $dir"
    else
        check_fail "Directory missing: $dir"
    fi
done

# 8. Fill-in-the-middle completion (Continue tab autocomplete path). The name is
# the one compose serves and the editor configs ask for. Not asked when check 1
# did not find it listed: that has failed already, and a request would report the
# same fault again.
if (( CHECK_4GPU && ! CODER_LISTED )); then
    echo "-  vllm-4gpu completion not tried: qwen3.8-27b is not listed on :8002 (check: docker logs --tail 50 vllm-4gpu)"
elif (( CHECK_4GPU )); then
    FIM_BODY='{"model": "qwen3.8-27b", "prompt": "<|fim_prefix|>def add(a, b):\n    <|fim_suffix|>\n<|fim_middle|>", "max_tokens": 16, "temperature": 0}'
    # No -f: the HTTP code is read from the last line, after the answer.
    FIM_RC=0
    # The group's 2>/dev/null hides bash's own warning about a NUL byte in the answer.
    { FIM_OUT=$(curl -s --max-time 60 -w '\n%{http_code}' -X POST http://localhost:8002/v1/completions \
        -H "Content-Type: application/json" -d "$FIM_BODY") || FIM_RC=$?; } 2>/dev/null
    FIM_CODE=${FIM_OUT##*$'\n'}
    FIM_ANSWER=${FIM_OUT%$'\n'*}
    # "return" or "other" for a completion (an empty text is one: the model may
    # end at once), empty for anything else. The answer must be read as JSON: an
    # error page can contain "return" too.
    FIM_KIND=$(jq -r '.choices[0].text | strings
        | if contains("return") then "return" else "other" end' <<< "$FIM_ANSWER" 2>/dev/null) || FIM_KIND=""
    FIM_FAULT=""
    if (( FIM_RC == 28 )); then
        FIM_FAULT="no answer within 60 s"
    elif (( FIM_RC != 0 )); then
        FIM_FAULT="the request failed or the answer broke off (curl exit $FIM_RC, HTTP $FIM_CODE)"
    elif [[ "$FIM_CODE" != 200 ]]; then
        FIM_FAULT="HTTP $FIM_CODE"
    elif [[ -z "$FIM_ANSWER" ]]; then
        FIM_FAULT="an empty answer (HTTP 200)"
    fi
    if [[ -z "$FIM_FAULT" ]] && ! command -v jq > /dev/null; then
        check_fail "vllm-4gpu completion not checked: jq is not installed (sudo apt install jq)"
    elif [[ -z "$FIM_FAULT" && "$FIM_KIND" == return ]]; then
        check_pass "vllm-4gpu completes fill-in-the-middle requests"
    elif [[ -z "$FIM_FAULT" && "$FIM_KIND" == other ]]; then
        # The server works; what a model writes is not for this script to judge,
        # and the large slot can hold another one.
        check_warn "vllm-4gpu completes fill-in-the-middle requests, but without the expected \"return\": try tab autocomplete"
    else
        check_fail "vllm-4gpu fill-in-the-middle completion failed: ${FIM_FAULT:-the answer is not a completion (no text in choices[0])} (check: docker logs --tail 50 vllm-4gpu)"
    fi
fi

# 9. OpenHands overseer (opt-in, #291): checked only when docker/.env has its token,
#    which is when deploy-phase11.sh starts it (not with openhands in DISABLED_SERVICES).
OVERSEER_ENV="$REPO_ROOT/docker/.env"
# shellcheck source=lib/boot-services.sh
source "$REPO_ROOT/scripts/lib/boot-services.sh"   # overseer_configured
if service_disabled openhands; then
    check_warn "Overseer not checked: openhands is in DISABLED_SERVICES"
elif [ -f "$OVERSEER_ENV" ] && [ ! -r "$OVERSEER_ENV" ]; then
    check_warn "Overseer not checked: docker/.env is not readable by $(id -un)"
elif [ -n "$(env_file_value "$OVERSEER_ENV" OVERSEER_API_TOKEN 2>/dev/null)" ] \
        && ! overseer_configured; then
    check_warn "Overseer not started: OVERSEER_SUPERVISOR=bedrock needs both BEDROCK_AWS_* keys in docker/.env"
elif [ -n "$(env_file_value "$OVERSEER_ENV" OVERSEER_API_TOKEN 2>/dev/null)" ]; then
    if (( ! DOCKER_ANSWERS )); then
        check_fail "openhands-overseer container not checked: cannot query docker"
    elif [ "$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' openhands-overseer 2>/dev/null)" = healthy ]; then
        check_pass "openhands-overseer container healthy"
    else
        check_fail "openhands-overseer container not healthy (OVERSEER_API_TOKEN is set; run: bash scripts/deploy-phase11.sh)"
    fi
    if curl -sf --max-time 5 http://localhost:3004/health > /dev/null 2>&1; then
        check_pass "Overseer API answering on :3004 (/health)"
    else
        check_fail "Overseer API not answering on :3004 (/health)"
    fi
else
    check_warn "Overseer not configured (opt-in: bash scripts/init-secrets.sh --ensure-overseer-token)"
fi

echo ""
echo "Automated checks: $PASSED passed, $FAILED failed"
echo ""

# ========== MANUAL CHECKS ==========
echo "Manual verification checklist:"
echo ""
echo "[ ] Continue.dev installed in IDE:"
echo "    VS Code: code --list-extensions | grep -i continue"
echo "    OR verify in IDE Extensions marketplace"
echo ""
echo "[ ] Continue.dev config in place:"
echo "    ~/.continue/config.yaml matches configs/continue/config.yaml"
echo ""
echo "[ ] VS Code Copilot Chat model:"
echo "    Manage Models -> Custom Endpoint 'Workstation vLLM' (configs/vscode/chatLanguageModels.json)"
echo "    Agent mode with Qwen3.8 27B runs a tool (e.g. lists files) without raw <tool_call> text"
echo ""
echo "[ ] Tab autocomplete working:"
echo "    Type incomplete Python: 'def hello():'  (should suggest) <press Tab>"
echo "    Should trigger suggestions from Qwen3.8-27B (FIM)"
echo ""
echo "[ ] Code chat working:"
echo "    Ctrl+L (VS Code) → Select code → Ask: 'Explain this'"
echo "    Should generate explanation from primary model"
echo ""
echo "[ ] Slash commands available:"
echo "    Ctrl+L → Type: /security-review"
echo "    Should show command in autocomplete"
echo ""
echo "[ ] OpenHands autonomous tasks:"
echo "    Visit https://openhands.ai.local (port 3003 is bound to localhost only)"
echo "    Create workspace (or use /data/openhands)"
echo "    Run task: 'Write a Python function that adds two numbers'"
echo "    Should execute autonomously and show results"
echo ""
echo "[ ] Codebase indexing (large repo):"
echo "    Ctrl+Shift+P → 'Continue: Index Codebase'"
echo "    Should complete without errors (might take 1-2 min for large repos)"
echo ""
echo "[ ] Semantic code search:"
echo "    Index repo → Ctrl+L → Ask: 'Find functions that handle authentication'"
echo "    Should retrieve relevant code chunks"
echo ""
echo "[ ] CUDA review prompt:"
echo "    Test: /cuda-review on a CUDA kernel file"
echo ""

# ========== VLLM MODEL CHECK ==========
PORTS=""
(( ! CHECK_4GPU )) || PORTS="8002"
(( ! CHECK_EMBED )) || PORTS="$PORTS 8003"
if [ -n "$PORTS" ]; then
    echo ""
    echo "vLLM served models:"
    for port in $PORTS; do
        curl -s --max-time 10 "http://localhost:$port/v1/models" 2>/dev/null \
            | jq -er --arg p "$port" '.data[] | "  :\($p) \(.id) (max_model_len \(.max_model_len))"' 2>/dev/null \
            || check_warn "Could not query vLLM models on :$port"
    done
fi

# ========== RESULT ==========
echo ""
if [ $FAILED -eq 0 ]; then
    echo "Phase 11 READY ✓"
    exit 0
else
    echo "Phase 11 has $FAILED issue(s) — see above"
    exit 1
fi
