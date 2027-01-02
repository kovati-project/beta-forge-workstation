#!/bin/bash
# deploy-phase11.sh writes the model and base URL the openhands container was
# started with into OpenHands' saved settings, so a choice made in docker/.env is
# synced, not reverted (#383). What is left for the user is noted for deploy-all.sh's
# summary. docker, curl, sudo and sleep are stubs: nothing on this machine is touched.
set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PASS=0
FAIL=0
pass() { echo "PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL: $1"; FAIL=$((FAIL + 1)); }

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/bin"

cat > "$WORK/bin/sudo" <<'STUB'
#!/bin/bash
exit 0
STUB

# `docker exec openhands printenv NAME` answers from CONTAINER_<NAME>. The state of
# the openhands container: OH_STATE at the first look, OH_STATE_LATER after it
# (default: the same); neither set, Docker does not say. OH_HANG: no answer.
cat > "$WORK/bin/docker" <<'STUB'
#!/bin/bash
if [ "$1 $2 $3" = "exec openhands printenv" ]; then
    var="CONTAINER_$4"
    [ -n "${!var:-}" ] || exit 1
    echo "${!var}"
fi
if [ "$1" = inspect ] && [[ "$*" == *RestartCount* && "${!#}" == openhands ]]; then
    [ -z "${OH_HANG:-}" ] || exec /usr/bin/sleep 20
    state=${OH_STATE:-}
    [ ! -e "$OH_LOOKS" ] || state=${OH_STATE_LATER:-$state}
    : > "$OH_LOOKS"
    [ -n "$state" ] || exit 1
    echo "$state"
fi
exit 0
STUB

# GET /api/settings returns SAVED_SETTINGS and the status asked for with -w. With
# GET_STATUS / GET_RC it fails as `curl -f` does (no body). A POST body is kept in
# $POSTED, its time limit in $POSTED.limit; POST_RC makes it fail.
cat > "$WORK/bin/curl" <<'STUB'
#!/bin/bash
post=0; body=""; url=""; limit=none; show=""
while [ $# -gt 0 ]; do
    case "$1" in
        -X) [ "$2" = POST ] && post=1; shift ;;
        -d) body="$2"; shift ;;
        -H) shift ;;
        -w) show="$2"; shift ;;
        --max-time) limit="$2"; shift ;;
        http*) url="$1" ;;
    esac
    shift
done
# MODELS_DOWN=1: neither vLLM answers. UI_RC: the exit status for the OpenHands page.
case "$url" in
    */v1/models)
        [ -n "${MODELS_DOWN:-}" ] || echo '{"data":[{"id":"qwen3.8-27b"},{"id":"nomic-embed-text"}]}' ;;
    *:3003) exit "${UI_RC:-0}" ;;
    */api/settings)
        if [ "$post" = 1 ]; then
            printf '%s' "$body" > "$POSTED"; echo "$limit" > "$POSTED.limit"
            exit "${POST_RC:-0}"
        fi
        [ "${GET_RC:-0}" != 0 ] || printf '%s' "$SAVED_SETTINGS"
        [ -z "$show" ] || printf '\n%s' "${GET_STATUS:-200}"
        exit "${GET_RC:-0}" ;;
esac
exit 0
STUB
printf '#!/bin/bash\nexit 0\n' > "$WORK/bin/sleep"
chmod +x "$WORK/bin/"*
export DEPLOY_WARNINGS_FILE="$WORK/warnings"
export OH_LOOKS="$WORK/oh-looks"
noted() { grep -qF -- "$1" "$DEPLOY_WARNINGS_FILE"; }
nothing_noted() { [ ! -s "$DEPLOY_WARNINGS_FILE" ]; }
expect() { # expect <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc: $(cat "$DEPLOY_WARNINGS_FILE" 2>/dev/null)"; fi
}

export POSTED="$WORK/posted.json"
export SAVED_SETTINGS='{"llm_model":"openai/kovati-chat","llm_base_url":"http://loadout-manager:8801/v1","llm_api_key_set":true,"agent":"CodeActAgent"}'

run_phase11() { # <container model> <container base url>
    rm -f "$POSTED" "$POSTED.limit" "$DEPLOY_WARNINGS_FILE" "$OH_LOOKS"
    OUT=$(CONTAINER_LLM_MODEL="$1" CONTAINER_LLM_BASE_URL="$2" WORKSTATION_HOST=host.test \
        PATH="$WORK/bin:$PATH" bash "$REPO_ROOT/scripts/deploy-phase11.sh" 2>&1)
    RC=$?
}

posted() { # <key>
    python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))' "$POSTED" "$1"
}

run_phase11 openai/qwen3-coder http://vllm-coder:8000/v1
if [ "$RC" = 0 ] && [ -f "$POSTED" ] && [ "$(posted llm_model)" = openai/qwen3-coder ] \
    && [ "$(posted llm_base_url)" = http://vllm-coder:8000/v1 ]; then
    pass "a model and base URL set for the container are synced into the saved settings"
else
    fail "custom model not synced (rc=$RC): $OUT"
fi
if [ -f "$POSTED" ] && [ "$(posted agent)" = CodeActAgent ] && [ -z "$(posted llm_api_key_set)" ] \
    && [ -z "$(posted llm_api_key)" ]; then
    pass "other saved settings are kept and no API key is posted"
else
    fail "posted settings: $(cat "$POSTED" 2>/dev/null)"
fi

if [ "$(cat "$POSTED.limit" 2>/dev/null)" = 30 ]; then
    pass "saving the settings has a time limit of 30s"
else
    fail "limit of the POST: $(cat "$POSTED.limit" 2>/dev/null)"
fi

expect "a clean sync: nothing is noted for deploy-all.sh" nothing_noted

export POST_RC=28
run_phase11 openai/qwen3-coder http://vllm-coder:8000/v1
if [ "$RC" = 0 ] && grep -q "WARNING: could not update OpenHands settings" <<< "$OUT" \
    && grep -q "Setup Complete" <<< "$OUT"; then
    pass "a POST that times out is reported and the script carries on"
else
    fail "POST timed out (rc=$RC): $OUT"
fi
expect "...and noted for deploy-all.sh" noted "could not update OpenHands settings"
unset POST_RC

# OpenHands answers 404 until settings are saved for the first time.
export GET_RC=22 GET_STATUS=404
run_phase11 openai/qwen3-coder http://vllm-coder:8000/v1
if [ "$RC" = 0 ] && [ ! -f "$POSTED" ] && grep -q "has no saved settings yet.*save them once with model openai/qwen3-coder" <<< "$OUT" \
    && grep -q "base URL http://vllm-coder:8000/v1" <<< "$OUT" \
    && ! grep -q "could not read OpenHands" <<< "$OUT"; then
    pass "a fresh install without saved settings gives no warning"
else
    fail "no saved settings (rc=$RC): $OUT"
fi
expect "...but saving them is noted as left to do" noted "OpenHands has no saved settings yet"
# a refused or cut-off answer (000 or 200, but curl failed) and a server error are warnings
for case in "7 000" "28 200" "22 500"; do
    export GET_RC=${case% *} GET_STATUS=${case#* }
    run_phase11 openai/qwen3-coder http://vllm-coder:8000/v1
    if [ "$RC" = 0 ] && [ ! -f "$POSTED" ] && grep -q "could not read OpenHands' saved settings" <<< "$OUT" \
        && grep -q "Setup Complete" <<< "$OUT"; then
        pass "settings not readable (curl $GET_RC, status $GET_STATUS): a warning"
    else
        fail "settings not readable, curl $GET_RC (rc=$RC): $OUT"
    fi
    expect "...noted for deploy-all.sh" noted "could not read OpenHands' saved settings"
done
unset GET_RC GET_STATUS

run_phase11 openai/kovati-chat http://loadout-manager:8801/v1
if [ "$RC" = 0 ] && [ ! -f "$POSTED" ] && grep -q "already use openai/kovati-chat" <<< "$OUT"; then
    pass "nothing is posted when the saved settings already match"
else
    fail "unchanged settings (rc=$RC): $OUT"
fi

run_phase11 "" ""
if [ "$RC" = 0 ] && [ ! -f "$POSTED" ] && grep -q "saved settings were not synced" <<< "$OUT" \
    && grep -q "Setup Complete" <<< "$OUT"; then
    pass "an unreadable container leaves the saved settings alone and the script carries on"
else
    fail "unreadable container (rc=$RC): $OUT"
fi
expect "...noted for deploy-all.sh" noted "could not read LLM_MODEL"

export MODELS_DOWN=1 UI_RC=7
run_phase11 openai/kovati-chat http://loadout-manager:8801/v1
expect "no coding model: noted" noted "vllm-4gpu is not serving"
expect "...it points to the loadout" grep -qF "curl -X POST http://localhost:8800/activate/inference-4gpu" <<< "$OUT"
if grep -qF "docker compose -f docker/compose.inference.yml" <<< "$OUT"; then
    fail "raw compose for vLLM is still suggested: $OUT"
else
    pass "no raw compose command for vLLM"
fi
if grep -qF "started, but not answering on :3003 yet" <<< "$OUT" && ! grep -qF "https://openhands.ai.local (http" <<< "$OUT"; then
    pass "OpenHands not answering: the closing text does not list it as ready"
else
    fail "closing text with OpenHands not answering: $OUT"
fi
expect "no embedding model: noted" noted "vllm-embed is not serving"
expect "OpenHands not answering: noted" noted "OpenHands initializing"
expect "...once each, not for every wait" test "$(wc -l < "$DEPLOY_WARNINGS_FILE")" = 3
unset MODELS_DOWN UI_RC

# OpenHands does not answer: still starting is a warning, a container that does not
# stay up fails the phase.
export UI_RC=7
for case in "running 0|running 0|slow first start" "running 2|running 2|restarted before this run"; do
    IFS='|' read -r OH_STATE OH_STATE_LATER what <<< "$case"
    export OH_STATE OH_STATE_LATER
    run_phase11 openai/kovati-chat http://loadout-manager:8801/v1
    if [ "$RC" = 0 ] && grep -q "Setup Complete" <<< "$OUT"; then
        pass "$what: the phase goes on"
    else
        fail "$what (rc=$RC): $OUT"
    fi
    expect "...noted for deploy-all.sh" noted "OpenHands initializing"
done
for case in "restarting 4|restarting 4|restarting" "exited 0|exited 0|exited" "running 1|running 3|running between two crashes"; do
    IFS='|' read -r OH_STATE OH_STATE_LATER what <<< "$case"
    export OH_STATE OH_STATE_LATER
    run_phase11 openai/kovati-chat http://loadout-manager:8801/v1
    if [ "$RC" = 1 ] && grep -q "ERROR: OpenHands does not answer on :3003" <<< "$OUT" \
        && grep -q "docker logs --tail 50 openhands\$" <<< "$OUT" && ! grep -q "Setup Complete" <<< "$OUT"; then
        pass "a container that is $what: the phase fails and names its log"
    else
        fail "$what (rc=$RC): $OUT"
    fi
done
unset OH_STATE OH_STATE_LATER

export OH_HANG=1 DOCKER_CALL_TIMEOUT=1
started=$SECONDS
run_phase11 openai/kovati-chat http://loadout-manager:8801/v1
if [ "$RC" = 0 ] && grep -q "Setup Complete" <<< "$OUT" && (( SECONDS - started < 15 )); then
    pass "Docker does not say the state in time: not waited for, a warning"
else
    fail "hung docker inspect (rc=$RC, $((SECONDS - started))s): $OUT"
fi
unset OH_HANG DOCKER_CALL_TIMEOUT UI_RC

# set -u: every way through the settings step with nothing but PATH and what the stubs
# read (no DEPLOY_WARNINGS_FILE, WORKSTATION_HOST, HOME or USER).
bare_phase11() { # bare_phase11 <text> [VAR=value...]
    local text=$1
    shift
    rm -f "$POSTED" "$POSTED.limit"
    OUT=$(env -i PATH="$WORK/bin:/usr/bin:/bin" POSTED="$POSTED" SAVED_SETTINGS="$SAVED_SETTINGS" "$@" \
        bash "$REPO_ROOT/scripts/deploy-phase11.sh" 2>&1)
    RC=$?
    if [ "$RC" = 0 ] && grep -qF -- "$text" <<< "$OUT" && grep -q "Setup Complete" <<< "$OUT" \
        && ! grep -q "unbound variable" <<< "$OUT"; then
        pass "bare environment: $text"
    else
        fail "bare environment, $text (rc=$RC): $(tail -5 <<< "$OUT")"
    fi
}
MODEL=(CONTAINER_LLM_MODEL=openai/a CONTAINER_LLM_BASE_URL=http://a:8000/v1)
bare_phase11 "saved settings now use openai/a" "${MODEL[@]}"
bare_phase11 "already use openai/kovati-chat" CONTAINER_LLM_MODEL=openai/kovati-chat \
    CONTAINER_LLM_BASE_URL=http://loadout-manager:8801/v1
bare_phase11 "could not update OpenHands settings" "${MODEL[@]}" POST_RC=28
bare_phase11 "has no saved settings yet" "${MODEL[@]}" GET_RC=22 GET_STATUS=404
bare_phase11 "could not read OpenHands' saved settings" "${MODEL[@]}" GET_RC=7 GET_STATUS=000
bare_phase11 "saved settings were not synced"
bare_phase11 "vllm-4gpu is not serving" MODELS_DOWN=1 UI_RC=7

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
