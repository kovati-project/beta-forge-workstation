#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 11 validation: Verify code generation stack deployment
# Checks: OpenHands, vLLM (Qwen3.8-27B + embeddings), the active chat model,
# configuration

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase11.sh [-h|--help]

Checks Phase 11: the coding model (vllm-4gpu) and the embeddings (vllm-embed),
the active loadout's chat models, OpenHands, the OpenHands overseer when
docker/.env has OVERSEER_API_TOKEN, the compose and editor config files and the
directories. Changes nothing.
vllm-4gpu and vllm-embed are checked when the active loadout has them; also when
the Loadout Manager does not say what should run (vllm-4gpu then not while
another chat model runs). During a loadout switch the check fails: run it again.

Completions: when vllm-4gpu lists qwen3.8-27b, it is sent one request. The
active loadout's chat model is sent one through the stable address (model
kovati-chat, docs/runbooks/stable-llm-endpoint.md), from inside the
loadout-manager container, with LLM_PROXY_API_KEY from docker/.env when set.
Each other chat server of the loadout then gets one of its own there, by a model
name its container was started with; one whose names all belong to other servers
too is asked directly, with a warning. The requests run one after the other,
each with a limit of 60 s: every server that hangs adds up to a minute.
No answer in that time, an HTTP error or an answer that is not a completion is
a failed check, a completion without the expected "return" (an empty one too) a
warning. It also fails when the model is not ready, when the stable address
cannot be asked (key refused, no container), when the Loadout Manager does not
answer and no chat model was checked directly, and when a chat server other
than vllm-4gpu runs outside any loadout. A refused key, a
loadout switch or a Docker that does not answer is reported once, and no further
request is made. Not asked: a loadout without a
chat model, or vllm-4gpu through the stable address after it has failed.

Environment:
  DISABLED_SERVICES  with openhands in it, the overseer is not checked, nor is
                     OpenHands unless its container is running. A vLLM chat
                     server in it is still asked while it runs, through the
                     stable address (default: the value in docker/.env)

Exit status: 0 no check failed (warnings and skipped checks do not fail), 1 a
check failed, 2 a bad argument.

Docker is asked first. When it cannot be asked (not allowed, not running, not
installed), that is a failed check with Docker's reason, what needs Docker is "not
checked", and the other checks still run. A Docker that does not answer within
DOCKER_CALL_TIMEOUT seconds (default 30) ends the run with exit status 1.
A tool that is not installed is a failed check too, and what needs it is "not
checked".
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(CDPATH="" cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$REPO_ROOT/scripts/lib/loadout-state.sh"     # container_running, loadout_read_scope
source "$REPO_ROOT/scripts/lib/optional-services.sh" # DISABLED_SERVICES (#385)
source "$REPO_ROOT/scripts/lib/validate-docker.sh"   # time limit, Ctrl-C, docker_ask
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

# A docker that does not answer says nothing about a container: still a failed
# check, but not one that reports it down.
docker_ask || check_fail "$DOCKER_WHY"
need_tools curl jq || check_fail "$TOOLS_WHY"

# Which of the two vLLM services to check: those the active loadout has, or both
# when no loadout says what should run (as validate-phase03.sh).
LOADOUT_RC=0
loadout_read_scope || LOADOUT_RC=$?
CHECK_4GPU=0
CHECK_EMBED=0
OTHER_CHAT=""   # a chat server that runs while nothing says what should
if (( LOADOUT_RC == 2 )); then
    check_fail "vLLM not checked: a loadout switch is in progress, run this again"
else
    (( LOADOUT_RC == 0 )) || echo "-  $LOADOUT_WHY: checking vllm-4gpu and vllm-embed"
    # Every other vLLM chat server takes GPUs that vllm-4gpu needs all of.
    if (( LOADOUT_RC == 1 && DOCKER_ANSWERS )) && ! container_running vllm-4gpu; then
        OTHER_CHAT=$(docker ps --format '{{.Names}}' 2>/dev/null \
            | grep '^vllm-' | grep -vx -e vllm-4gpu -e vllm-embed | head -n 1)
    fi
    if (( LOADOUT_RC == 0 )) && ! loadout_expects vllm-4gpu; then
        echo "-  vllm-4gpu not checked: not expected by the active loadout '$LOADOUT_PROFILE'"
    elif [[ -n "$OTHER_CHAT" ]]; then
        echo "-  vllm-4gpu not checked: $OTHER_CHAT is using its GPUs"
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
if (( CHECK_4GPU )) && ! lacks_tool "vllm-4gpu on :8002" curl; then
    if curl -sf --max-time 10 http://localhost:8002/v1/models 2>/dev/null | grep -q '"qwen3.8-27b"'; then
        check_pass "vllm-4gpu serving qwen3.8-27b on :8002"
        CODER_LISTED=1
    else
        check_fail "vllm-4gpu not serving qwen3.8-27b on :8002"
    fi
fi

# 2. Embeddings (vllm-embed) serving nomic-embed-text
if (( CHECK_EMBED )) && ! lacks_tool "vllm-embed on :8003" curl; then
    if curl -sf --max-time 10 http://localhost:8003/v1/models 2>/dev/null | grep -q '"nomic-embed-text"'; then
        check_pass "vllm-embed serving nomic-embed-text on :8003"
    else
        check_fail "vllm-embed not serving nomic-embed-text on :8003"
    fi
fi

# Opted out and not there: nothing to check (as healthcheck.sh).
OPENHANDS_SKIP=0
if service_disabled openhands && ! container_running openhands 2>/dev/null; then
    OPENHANDS_SKIP=1
    echo "-  OpenHands is in DISABLED_SERVICES; not checked"
fi

# 3. OpenHands responding
if (( ! OPENHANDS_SKIP )) && ! lacks_tool "OpenHands on :3003" curl; then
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

# 8. One small completion from vllm-4gpu itself, and one from each of the active
# loadout's chat servers through the stable address. All answers are read the same way.

# read_completion: ASK_RC (curl's exit status) and ASK_OUT (the answer, then a
# line with the HTTP code and, from the stable address, the server that answered)
# -> ASK_CODE, ASK_UPSTREAM, ASK_ANSWER, ASK_KIND and ASK_FAULT.
read_completion() {
    local last=${ASK_OUT##*$'\n'}
    ASK_CODE=${last%% *}
    ASK_UPSTREAM=""
    [[ "$last" != *" "* ]] || ASK_UPSTREAM=${last#* }
    [[ "$ASK_UPSTREAM" =~ ^[a-z0-9-]+$ ]] || ASK_UPSTREAM=""
    ASK_ANSWER=${ASK_OUT%$'\n'*}
    # "return" or "other" for a completion (an empty text is one: the model may
    # end at once), empty for anything else. The answer must be read as JSON: an
    # error page can contain "return" too.
    ASK_KIND=$(jq -r '.choices[0].text | strings
        | if contains("return") then "return" else "other" end' <<< "$ASK_ANSWER" 2>/dev/null) || ASK_KIND=""
    ASK_FAULT=""
    if (( ASK_RC == 28 )); then
        ASK_FAULT="no answer within 60 s"
    elif (( ASK_RC != 0 )); then
        ASK_FAULT="the request failed or the answer broke off (curl exit $ASK_RC, HTTP $ASK_CODE)"
    elif [[ "$ASK_CODE" != 200 ]]; then
        ASK_FAULT="HTTP $ASK_CODE"
    elif [[ -z "$ASK_ANSWER" ]]; then
        ASK_FAULT="an empty answer (HTTP 200)"
    fi
}

# completion_verdict <what works> <request> <what to try> <next step>: the check for
# the answer read_completion took apart. COMPLETED=1 when the server completed.
completion_verdict() {
    COMPLETED=0
    if [[ -z "$ASK_FAULT" ]] && ! command -v jq > /dev/null; then
        check_fail "$2 not checked: jq is not installed (sudo apt install jq)"
    elif [[ -z "$ASK_FAULT" && "$ASK_KIND" == return ]]; then
        check_pass "$1"
        COMPLETED=1
    elif [[ -z "$ASK_FAULT" && "$ASK_KIND" == other ]]; then
        # The server works; what a model writes is not for this script to judge,
        # and the large and pair slots can hold other ones.
        check_warn "$1, but without the expected \"return\": $3"
        COMPLETED=1
    else
        check_fail "$2 failed: ${ASK_FAULT:-the answer is not a completion (no text in choices[0])} (check: $4)"
    fi
}

# A hung Docker must not hold the script. A completion needs more than curl's 60 s,
# so not the limit of lib/docker-limit.sh.
CHAT_EXEC_LIMIT=75

# ask_chat <base url> <model> <curl config>: one short completion, asked from inside
# the loadout-manager container, then read_completion. ERROR_CODE is the stable
# address's own, which says which of its cases this is. --foreground: docker stays
# in the script's process group, so Ctrl-C ends it at once.
ask_chat() {
    local body="{\"model\": \"$2\", \"prompt\": \"def add(a, b):\\n    \", \"max_tokens\": 16, \"temperature\": 0}"
    ASK_RC=0
    began=$SECONDS
    { ASK_OUT=$(printf '%s\n' "$3" | timeout --foreground -k 5 "$CHAT_EXEC_LIMIT" \
        docker exec -i loadout-manager curl -s --max-time 60 --noproxy '*' -K - \
        -w '\n%{http_code} %header{x-kovati-upstream}' -X POST "$1/v1/completions" \
        -H "Content-Type: application/json" -d "$body") || ASK_RC=$?; } 2>/dev/null
    read_completion
    ERROR_CODE=$(jq -r '.error.code | strings' <<< "$ASK_ANSWER" 2>/dev/null) || ERROR_CODE=""
}

# ask_blocked <what was asked>: did the request fail for a reason that has nothing to
# do with the server asked? Then it is a failed check, and no other one is asked.
ask_blocked() {
    local hint
    # 124 and 137 can also come from inside the container: only after the limit.
    if (( (ASK_RC == 124 || ASK_RC == 137) && SECONDS - began >= CHAT_EXEC_LIMIT - 1 )); then
        check_fail "$1 not checked: Docker gave no answer in $CHAT_EXEC_LIMIT s (run: docker ps)"
    elif [[ ! "$ASK_CODE" =~ ^[0-9]{3}$ ]]; then
        if [[ "$(docker inspect -f '{{.State.Status}}' loadout-manager 2>/dev/null)" == restarting ]]; then
            check_fail "$1 not checked: the loadout-manager container is restarting (check: docker logs --tail 50 loadout-manager)"
        else
            check_fail "$1 not checked: curl could not be run in the loadout-manager container (exit $ASK_RC; run: docker exec loadout-manager sh -c 'command -v curl')"
        fi
    elif [[ "$ASK_CODE" == 401 || "$ASK_CODE" == 403 ]]; then
        hint="loadout-manager may read LLM_PROXY_API_KEY in docker/.env differently (use a key without \$ or \\), or still have an older one (recreate it: docker compose -f docker/compose.loadout.yml up -d --no-build --force-recreate loadout-manager)"
        [[ ! -f "$REPO_ROOT/docker/.env" || -r "$REPO_ROOT/docker/.env" ]] \
            || hint="docker/.env is not readable by $(id -un), so no key was sent"
        check_fail "$1 not checked: the stable address refused the request for want of its key (HTTP $ASK_CODE; $hint)"
    elif [[ "$ERROR_CODE" == access_settings_unavailable ]]; then
        check_fail "$1 not checked: loadout-manager cannot read docker/.env (HTTP $ASK_CODE; check: docker logs --tail 50 loadout-manager)"
    elif [[ "$ERROR_CODE" == loadout_switching ]]; then
        check_fail "$1 not checked: a loadout switch is in progress, run this again"
    else
        return 1
    fi
}

# served_names <server>: the model names its container was started with, on one
# line, from COMMANDS (`docker inspect`: name and command of each container).
served_names() {
    local line word take=0 names=""
    local -a words
    line=$(grep "^/$1 " <<< "$COMMANDS") || return 0
    read -ra words <<< "$line"
    for word in "${words[@]:1}"; do
        case "$word" in
            --served-model-name) take=1; continue ;;
            --served-model-name=*) take=1; word=${word#*=} ;;
            -*) take=0 ;;
        esac
        if (( take )) && [[ "$word" =~ ^[A-Za-z0-9._:/-]+$ ]]; then
            names="${names:+$names }$word"
        fi
    done
    printf '%s' "$names"
}

# Fill-in-the-middle (Continue tab autocomplete path). The name is the one compose
# serves and the editor configs ask for. Not asked when check 1 did not find it
# listed: that has failed already, and a request would report the same fault again.
COMPLETED=0
if (( CHECK_4GPU )) && tool_missing curl; then
    :   # said above
elif (( CHECK_4GPU && ! CODER_LISTED )); then
    echo "-  vllm-4gpu completion not tried: qwen3.8-27b is not listed on :8002 (check: docker logs --tail 50 vllm-4gpu)"
elif (( CHECK_4GPU )); then
    FIM_BODY='{"model": "qwen3.8-27b", "prompt": "<|fim_prefix|>def add(a, b):\n    <|fim_suffix|>\n<|fim_middle|>", "max_tokens": 16, "temperature": 0}'
    # No -f: the HTTP code is read from the last line, after the answer.
    ASK_RC=0
    # The group's 2>/dev/null hides bash's own warning about a NUL byte in the answer.
    { ASK_OUT=$(curl -s --max-time 60 -w '\n%{http_code}' -X POST http://localhost:8002/v1/completions \
        -H "Content-Type: application/json" -d "$FIM_BODY") || ASK_RC=$?; } 2>/dev/null
    read_completion
    completion_verdict "vllm-4gpu completes fill-in-the-middle requests" \
        "vllm-4gpu fill-in-the-middle completion" "try tab autocomplete" "docker logs --tail 50 vllm-4gpu"
fi

# The stable address (#290) is what OpenHands, n8n, Dify and, behind Caddy, the
# editors use. It sends kovati-chat to the first vLLM service of the loadout
# besides the embedder (api/llm_proxy.py).
CHAT_EXPECTED=""
CHAT_SERVERS=""   # all of them, in the loadout's order
if (( LOADOUT_RC == 0 )); then
    CHAT_SERVERS=$(sed -n 's/^loadout_service_expected{.*service="\(vllm-[^"]*\)".*/\1/p' <<< "$LOADOUT_METRICS" \
        | grep -vx vllm-embed) || true
    CHAT_EXPECTED=${CHAT_SERVERS%%$'\n'*}
fi
# A chat server in DISABLED_SERVICES is not among the expected ones, but while it
# runs the stable address can still go to it. Without the loadout's list, those
# that run are the ones to ask.
RUNNING_CHAT=$(docker ps --format '{{.Names}}' 2>/dev/null | grep '^vllm-' | grep -vx vllm-embed) || true
(( LOADOUT_RC == 0 )) || CHAT_SERVERS=$RUNNING_CHAT
DISABLED_CHAT=""
for name in $RUNNING_CHAT; do
    if service_disabled "$name"; then
        DISABLED_CHAT="${DISABLED_CHAT:+$DISABLED_CHAT }$name"
        [[ " ${CHAT_SERVERS//$'\n'/ } " == *" $name "* ]] || CHAT_SERVERS="$CHAT_SERVERS $name"
    fi
done
ASK_EACH=0   # kovati-chat's answer was about one server: ask the others too
if (( LOADOUT_RC == 2 )); then
    :   # said above
elif lacks_tool "kovati-chat" curl; then
    :
elif ! grep -q '^loadout_switching ' <<< "$LOADOUT_METRICS"; then
    MANAGER_DOWN="the Loadout Manager did not answer, so the stable address is down too (check: docker logs --tail 50 loadout-manager)"
    if (( CHECK_4GPU )); then
        check_warn "kovati-chat not asked: $MANAGER_DOWN"
    else
        check_fail "Chat model not checked: $MANAGER_DOWN"
    fi
elif [[ -z "$LOADOUT_PROFILE" ]]; then
    if [[ -n "$OTHER_CHAT" ]]; then
        check_fail "Chat model not checked: $OTHER_CHAT runs, but no loadout is active, so the stable address has no model (activate a loadout in the Loadout Manager, or run: docker stop $OTHER_CHAT)"
    else
        echo "-  kovati-chat not asked: no loadout is active, so it has no model"
    fi
elif (( LOADOUT_RC == 0 )) && [[ -z "$CHAT_EXPECTED$DISABLED_CHAT" ]]; then
    echo "-  kovati-chat not asked: the active loadout '$LOADOUT_PROFILE' has no chat model"
elif (( CHECK_4GPU && ! COMPLETED )) && [[ "${CHAT_EXPECTED:-vllm-4gpu}" == vllm-4gpu ]]; then
    echo "-  kovati-chat not asked: it goes to vllm-4gpu, which has failed above"
elif (( ! DOCKER_ANSWERS )); then
    check_fail "kovati-chat not checked: cannot query docker (run: docker ps)"
elif ! container_running loadout-manager; then
    check_fail "kovati-chat not checked: the loadout-manager container is not running (check: docker ps -a)"
else
    # Port 8801 is not published: the request is made in the manager's container.
    # The key goes to curl as a config line on stdin (-K -), never on a command
    # line, where `ps` would show it (as healthcheck.sh does).
    LLM_KEY=$(env_file_value "$REPO_ROOT/docker/.env" LLM_PROXY_API_KEY 2>/dev/null) || LLM_KEY=""
    AUTH_CFG=""
    if [[ -n "$LLM_KEY" ]]; then
        AUTH_CFG=${LLM_KEY//\\/\\\\}
        AUTH_CFG=${AUTH_CFG//\"/\\\"}
        AUTH_CFG="header = \"Authorization: Bearer $AUTH_CFG\""
    fi
    ask_chat http://127.0.0.1:8801 kovati-chat "$AUTH_CFG"
    NAMED=$ASK_UPSTREAM   # the server the answer is about, if known
    # Without the proxy's header (no answer, its own errors) and with a switched-off
    # server running beside another, it is not known which was asked.
    [[ -n "$NAMED" || ( -n "$CHAT_EXPECTED" && -n "$DISABLED_CHAT" ) || "$DISABLED_CHAT" == *" "* ]] \
        || NAMED=${CHAT_EXPECTED:-$DISABLED_CHAT}
    COVERED=$NAMED        # it needs no request of its own
    LOGS="docker logs --tail 50 ${NAMED:-loadout-manager}"
    (( ASK_RC != 7 )) || LOGS="docker logs --tail 50 loadout-manager"   # nothing listens
    if ask_blocked kovati-chat; then
        :
    elif [[ "$ERROR_CODE" == no_active_model && -z "$CHAT_EXPECTED" && -n "$OTHER_CHAT" ]]; then
        check_fail "Chat model not checked: $OTHER_CHAT runs, but the stable address serves no chat model for loadout '$LOADOUT_PROFILE' (activate a loadout in the Loadout Manager, or run: docker stop $OTHER_CHAT)"
    elif [[ "$ERROR_CODE" == no_active_model && -z "$CHAT_EXPECTED" ]]; then
        check_warn "Chat model not checked: the stable address serves no chat model for loadout '$LOADOUT_PROFILE'"
    elif [[ "$ERROR_CODE" == no_active_model ]]; then
        check_fail "kovati-chat has no model, although loadout '$LOADOUT_PROFILE' has $CHAT_EXPECTED (HTTP $ASK_CODE no_active_model; check: docker ps -a, $LOGS)"
    elif [[ "$ERROR_CODE" == model_not_ready ]]; then
        ASK_EACH=1
        check_fail "kovati-chat: ${NAMED:-the model server} is not answering (HTTP $ASK_CODE model_not_ready). A model takes minutes to load after a switch: run this again later (check: $LOGS)"
    elif [[ -n "$CHAT_EXPECTED" && -n "$ASK_UPSTREAM" && "$ASK_UPSTREAM" != "$CHAT_EXPECTED" ]] \
            && ! service_disabled "$ASK_UPSTREAM"; then
        ASK_EACH=1
        COVERED=$CHAT_EXPECTED
        check_fail "kovati-chat went to $ASK_UPSTREAM, not to $CHAT_EXPECTED, the chat server of loadout '$LOADOUT_PROFILE' (check: docker ps -a, docker logs --tail 50 $CHAT_EXPECTED)"
    else
        (( ASK_RC == 7 )) || ASK_EACH=1   # 7: nothing listens, whichever is asked
        VIA="the stable address${NAMED:+ ($NAMED)}"
        completion_verdict "kovati-chat completes through $VIA" \
            "kovati-chat completion through $VIA" "try a chat request" "$LOGS"
    fi
fi

# Every other chat server of the loadout gets a completion of its own, by a name the
# stable address sends to it: it gives a name to the first server of the loadout that
# serves it. The names are those each container was started with.
OTHERS=""
if (( ASK_EACH )) && command -v jq > /dev/null; then   # without it, said once above
    for server in $CHAT_SERVERS; do
        [[ "$server" == "$COVERED" ]] || OTHERS="${OTHERS:+$OTHERS }$server"
    done
fi
if [[ -n "$OTHERS" ]]; then
    NAMES_LIMIT=30
    INSPECT_RC=0
    began=$SECONDS
    # shellcheck disable=SC2086  # one container per word
    COMMANDS=$(timeout --foreground -k 5 "$NAMES_LIMIT" docker inspect \
        -f '{{.Name}}{{range .Config.Cmd}} {{.}}{{end}}' $CHAT_SERVERS 2>/dev/null) || INSPECT_RC=$?
    if (( (INSPECT_RC == 124 || INSPECT_RC == 137) && SECONDS - began >= NAMES_LIMIT - 1 )); then
        check_fail "Not checked: $OTHERS (Docker gave no answer in $NAMES_LIMIT s; run: docker ps)"
        OTHERS=""
    elif [[ -z "$COMMANDS" ]] && ! docker ps -q > /dev/null 2>&1; then
        check_fail "Not checked: $OTHERS (cannot query docker; run: docker ps)"
        OTHERS=""
    fi
fi
for server in $OTHERS; do
    if ! grep -q "^/$server " <<< "$COMMANDS"; then
        check_fail "$server not asked: it has no container (check: docker ps -a, docker logs --tail 50 loadout-manager)"
        continue
    fi
    names=$(served_names "$server")
    if [[ -z "$names" ]]; then
        check_fail "$server not asked: its container names no model (--served-model-name; check: docker inspect $server)"
        continue
    fi
    # The names a server before it has go there. So do those of a switched-off one:
    # its place in the loadout's order is not known here.
    TAKEN=kovati-chat
    BEFORE=1
    for other in $CHAT_SERVERS; do
        if [[ "$other" == "$server" ]]; then
            BEFORE=0
        elif (( BEFORE )) || service_disabled "$other"; then
            TAKEN="$TAKEN $(served_names "$other")"
        fi
    done
    MODEL=""
    for name in $names; do
        [[ " $TAKEN " == *" $name "* ]] || { MODEL=$name; break; }
    done
    URL=http://127.0.0.1:8801
    CFG=$AUTH_CFG
    HOW="through the stable address"
    if [[ -z "$MODEL" ]]; then
        # vLLM's own port and no key, as the stable address itself asks it.
        MODEL=${names%% *}
        URL=http://$server:8000
        CFG=""
        HOW="asked directly"
        check_warn "$server: every model name it serves is also another server's, so the stable address may send it nothing; asking it directly"
    fi
    ask_chat "$URL" "$MODEL" "$CFG"
    if ask_blocked "$server"; then
        break
    elif [[ "$URL" == *:8801 ]] && (( ASK_RC == 7 )); then
        check_fail "$server not checked: nothing listens on the stable address any more (check: docker logs --tail 50 loadout-manager)"
        break
    elif [[ "$ERROR_CODE" == no_active_model ]]; then
        check_fail "$server not checked: the stable address has no chat model any more (HTTP $ASK_CODE no_active_model; check: docker ps -a)"
        break
    elif [[ "$ERROR_CODE" == model_not_ready ]]; then
        check_fail "$server is not answering (HTTP $ASK_CODE model_not_ready, model $MODEL). A model takes minutes to load after a switch: run this again later (check: docker logs --tail 50 $server)"
    elif [[ "$ERROR_CODE" == model_not_found ]] && service_disabled "$server"; then
        check_warn "$server not checked: it is in DISABLED_SERVICES and the stable address does not serve it"
    elif [[ "$ERROR_CODE" == model_not_found ]]; then
        check_fail "$server: the stable address does not serve its model $MODEL (HTTP $ASK_CODE model_not_found; activate the loadout again in the Loadout Manager)"
    elif [[ -n "$ASK_UPSTREAM" && "$ASK_UPSTREAM" != "$server" ]]; then
        check_fail "$server did not get the request for its model $MODEL: the stable address sent it to $ASK_UPSTREAM (check: docker logs --tail 50 $server)"
    else
        completion_verdict "$server completes $HOW (model $MODEL)" \
            "$server completion $HOW (model $MODEL)" "try a chat request" "docker logs --tail 50 $server"
    fi
done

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
    if lacks_tool "Overseer API on :3004" curl; then
        :
    elif curl -sf --max-time 5 http://localhost:3004/health > /dev/null 2>&1; then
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
if [ -n "$PORTS" ] && tool_missing curl jq; then
    check_warn "vLLM served models not listed: $NO_TOOL"
elif [ -n "$PORTS" ]; then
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
