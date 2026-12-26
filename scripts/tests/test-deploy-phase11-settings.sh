#!/bin/bash
# deploy-phase11.sh writes the model and base URL the openhands container was
# started with into OpenHands' saved settings, so a choice made in docker/.env is
# synced, not reverted (#383). docker, curl and sudo are stubs: nothing on this
# machine is touched.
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

# `docker exec openhands printenv NAME` answers from CONTAINER_<NAME>
cat > "$WORK/bin/docker" <<'STUB'
#!/bin/bash
if [ "$1 $2 $3" = "exec openhands printenv" ]; then
    var="CONTAINER_$4"
    [ -n "${!var:-}" ] || exit 1
    echo "${!var}"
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
case "$url" in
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
chmod +x "$WORK/bin/"*

export POSTED="$WORK/posted.json"
export SAVED_SETTINGS='{"llm_model":"openai/kovati-chat","llm_base_url":"http://loadout-manager:8801/v1","llm_api_key_set":true,"agent":"CodeActAgent"}'

run_phase11() { # <container model> <container base url>
    rm -f "$POSTED" "$POSTED.limit"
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

export POST_RC=28
run_phase11 openai/qwen3-coder http://vllm-coder:8000/v1
if [ "$RC" = 0 ] && grep -q "WARNING: could not update OpenHands settings" <<< "$OUT" \
    && grep -q "Setup Complete" <<< "$OUT"; then
    pass "a POST that times out is reported and the script carries on"
else
    fail "POST timed out (rc=$RC): $OUT"
fi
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

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
