#!/usr/bin/env bash
# Contract tests for sourced helpers:
#   lib/jupyter-gpu.sh      jupyter_gpu0_free (#455)
#   lib/loadout-state.sh    _json_string
#   lib/loadout-network.sh  check_loadout_network (#161)
# test-gpu-safe-start.sh reaches jupyter_gpu0_free through deploy-phase07.sh;
# here the return status, JUPYTER_GPU0_REASON and the state-file fallback are
# checked directly. check_loadout_network had no test.
#
# Stub `docker` and `curl`; nothing touches Docker or the network.
#
# Usage: bash scripts/tests/test-lib-gpu0-network.sh      (exit 0 = all passed)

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
    if "$@"; then pass "$desc"; else fail "$desc"; printf '       rc=%s out=%s err=%s\n' "${RC:-}" "${OUT:-}" "${ERR:-}"; fi
}
rc_is()     { [[ "$RC" -eq "$1" ]]; }
out_is()    { [[ "$OUT" == "$1" ]]; }
err_has()   { grep -qF -- "$1" <<<"$ERR"; }
silent()    { [[ -z "$OUT" && -z "$ERR" ]]; }

REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/loadout-manager"
cp "$ROOT"/scripts/lib/{env-file,loadout-state,jupyter-gpu,loadout-network}.sh "$REPO/scripts/lib/"
cp "$ROOT/loadout-manager/profiles.yaml" "$REPO/loadout-manager/"

STUB="$WORK/bin"
LOG="$WORK/calls.log"
mkdir -p "$STUB"
# curl: STUB_STATUS = body of GET /status; unset = the manager does not answer
cat > "$STUB/curl" <<'STUBEOF'
#!/usr/bin/env bash
[[ -n "${STUB_STATUS+x}" ]] || exit 7
printf '%s' "$STUB_STATUS"
STUBEOF
# docker: STUB_SUBNETS = what `network inspect` prints; unset = it fails
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
[[ -n "${STUB_SUBNETS+x}" ]] || { echo "Error: No such network: ai-loadout" >&2; exit 1; }
printf '%s\n' "$STUB_SUBNETS"
STUBEOF
chmod +x "$STUB"/*
export LOG
unset LOADOUT_API LOADOUT_STATE_FILE LOADOUT_PROFILES_FILE LOADOUT_NET_SUBNET STUB_STATUS STUB_SUBNETS

run() { # run <bash snippet> [VAR=value ...]: sets OUT, ERR, RC
    local snippet=$1
    shift
    : > "$LOG"
    OUT=$(env PATH="$STUB:$PATH" REPO_ROOT="$REPO" LOADOUT_STATE_FILE="$WORK/state.json" "$@" \
          bash -c "set -euo pipefail; $snippet" 2>"$WORK/err")
    RC=$?
    ERR=$(cat "$WORK/err")
}

# ── jupyter_gpu0_free ─────────────────────────────────────────────────────────
echo "jupyter_gpu0_free"
GPU='source "$REPO_ROOT/scripts/lib/loadout-state.sh"; source "$REPO_ROOT/scripts/lib/jupyter-gpu.sh"
rc=0; jupyter_gpu0_free || rc=$?; printf "%s" "$JUPYTER_GPU0_REASON"; exit $rc'
api() { printf 'STUB_STATUS={"active_profile":%s,"switching":%s}' "$1" "${2:-false}"; }

run "$GPU" "$(api null)"
check "no active loadout: free"                    rc_is 0
check "no active loadout: no reason, no noise"     silent
run "$GPU" "$(api '"idle"')"
check "idle: free"                                 rc_is 0
run "$GPU" "$(api '"training-lora-image"')"
check "a loadout off GPU0: free"                   rc_is 0
check "...with an empty reason"                    out_is ""
run "$GPU" "$(api '"inference-4gpu"')"
check "a loadout on GPU0: refused"                 rc_is 1
check "...and names it"                            out_is "loadout 'inference-4gpu' holds GPU0"
run "$GPU" "$(api '"no-such-profile"')"
check "unknown loadout: refused"                   rc_is 1
run "$GPU" "$(api '"training-lora-image"')" LOADOUT_PROFILES_FILE="$WORK/none.yaml"
check "profiles.yaml unreadable: refused"          rc_is 1
run "$GPU" "$(api null true)"
check "a switch in progress: refused"              rc_is 1
check "...and says so"                             out_is "a loadout switch is in progress"
rm -f "$WORK/state.json"
run "$GPU"
check "no /status and no state file: refused"      rc_is 1
check "...and says it cannot tell"                 out_is "cannot tell which loadout holds GPU0 (no /status, no state file)"
echo '{"active_profile": "inference-4gpu", "switching": false}' > "$WORK/state.json"
run "$GPU"
check "manager down: the state file is used"       out_is "loadout 'inference-4gpu' holds GPU0"
echo '{"active_profile": "idle", "switching": false}' > "$WORK/state.json"
run "$GPU"
check "manager down, state file idle: free"        rc_is 0
run "JUPYTER_GPU0_REASON=stale; $GPU" "$(api '"idle"')"
check "an earlier reason is cleared"               out_is ""

# ── _json_string ──────────────────────────────────────────────────────────────
echo "_json_string"
js() { # js <key> <json> [VAR=value ...]
    run 'source "$REPO_ROOT/scripts/lib/loadout-state.sh"; printf "%s" "$BODY" | _json_string "$KEY"' \
        KEY="$1" BODY="$2" "${@:3}"
}
is() { rc_is 0 && out_is "$1"; }
for loc in C C.UTF-8; do
    js last_error '{"last_error":"Switch to \"x\" failed: compose up exited 1","b":"c"}' LC_ALL=$loc
    check "$loc: an escaped quote does not end the value"  is 'Switch to "x" failed: compose up exited 1'
    js last_error '{"last_error":"C:\\tmp\\new a\/b \\\"q\" end\\","b":"c"}' LC_ALL=$loc
    check "$loc: \\\\ and \\/ are decoded, once"           is 'C:\tmp\new a/b \"q" end\'
    js last_error '{"last_error":"a\nb\tc\rd\be\ff"}' LC_ALL=$loc
    check "$loc: \\n, \\t and the like become spaces"      is 'a b c d e f'
    js last_error '{"last_error":"\u0041\u0022\u005C|\u001b[2J\u0000\u007F\u009B|\u00e9 \ud83d\ude00"}' LC_ALL=$loc
    check "$loc: \\u: ASCII decoded, controls blanked"     is 'A"\| [2J   |\u00e9 \ud83d\ude00'
    js last_error $'{"last_error":"a\x1b[31mb\x7fc\xc2\x9bd\x01e \xc3\xa9 \xe2\x9c\x93"}' LC_ALL=$loc
    check "$loc: no raw control character comes out"       is $'a [31mb c d e \xc3\xa9 \xe2\x9c\x93'
done
js last_error '{"last_error":"\n"}'
check "a value of control characters only is not empty"    is ' '
js last_error '{"last_error":""}'
check "an empty value: nothing"                            is ''
js last_error '{"last_error":null,"b":"c"}'
check "null: nothing"                                      is ''
js last_error '{"active_profile":"idle"}'
check "no such key: nothing"                               is ''
js active_profile '{"active_profile":"inference-huihui-4gpu","last_error":"x"}'
check "a plain value is as it was"                         is 'inference-huihui-4gpu'
js active_profile '{"active_profile":"real","last_error":"\"active_profile\": \"fake\""}'
check "a key quoted inside a later value is not taken"     is 'real'
js last_error '{"last_error":"\"last_error\": \"inner\" \\"}'
check "...nor the key of that very value"                  is '"last_error": "inner" \'
js last_error '{"schedule":[{"last_error":"old"}],"last_error":"new \"one\""}'
check "the last of two is taken, as before"                is 'new "one"'
js active_profile $'{\n  "active_profile": "idle",\n  "switching": false\n}'
check "an indented state file is read"                     is 'idle'
long=$(printf 'say \\"no\\" %.0s' {1..2000})
js last_error "{\"last_error\":\"$long\"}"
check "a long value comes out whole"                       is "$(printf 'say "no" %.0s' {1..2000})"
js last_error '{"last_error":"cut off \"here'
check "a value without its closing quote: nothing"         is ''
run 'source "$REPO_ROOT/scripts/lib/loadout-state.sh"; loadout_wait_switched y' \
    STUB_STATUS='{"switching":false,"active_profile":null,"last_error":"Switch to \"y\" failed:\nsee the log"}'
check "a failed switch is reported in full"                err_has 'did not succeed: Switch to "y" failed: see the log'

# ── check_loadout_network ─────────────────────────────────────────────────────
echo "check_loadout_network"
NET='source "$REPO_ROOT/scripts/lib/loadout-network.sh"; check_loadout_network'
DEF=172.29.250.0/24
run "$NET"
check "no network yet (or docker down): passes"    rc_is 0
check "...silently"                                silent
run "$NET" STUB_SUBNETS=""
check "a network without a subnet: passes"         rc_is 0
run "$NET" STUB_SUBNETS="$DEF "
check "the default subnet: passes"                 rc_is 0
check "...silently"                                silent
check "it only inspects the network"               bash -c '[ "$(wc -l < "$0")" = 1 ] && grep -q "^docker network inspect ai-loadout " "$0"' "$LOG"
run "$NET" STUB_SUBNETS="fd00::/64 $DEF "
check "one of several subnets matches: passes"     rc_is 0
run "$NET" STUB_SUBNETS="172.18.0.0/16 "
check "another subnet: fails"                      rc_is 1
check "...nothing on stdout"                       out_is ""
check "...names both subnets"                      err_has "has subnet 172.18.0.0/16 but docker/compose.loadout.yml now pins $DEF."
check "...gives the recreate steps"                err_has 'docker compose -f docker/compose.loadout.yml down'
check "...and changes nothing itself"              bash -c '! grep -Ev "^docker network inspect " "$0"' "$LOG"
run "$NET" STUB_SUBNETS="172.29.250.0/2 "
check "a partial match is not a match"             rc_is 1
printf 'LOADOUT_NET_SUBNET="10.99.0.0/24" # mine\r\n' > "$REPO/docker/.env"
run "$NET" STUB_SUBNETS="10.99.0.0/24 "
check "the subnet in docker/.env is wanted"        rc_is 0
run "$NET" STUB_SUBNETS="$DEF "
check "...instead of the default"                  rc_is 1
run "$NET" STUB_SUBNETS="10.55.0.0/24 " LOADOUT_NET_SUBNET=10.55.0.0/24
check "an exported value wins over docker/.env"    rc_is 0
run "$NET" STUB_SUBNETS="10.99.0.0/24 " LOADOUT_NET_SUBNET=
check "an empty exported value falls back to it"   rc_is 0
run "cd /; $NET" STUB_SUBNETS="10.99.0.0/24 "
check "found from any directory"                   rc_is 0
echo 'LOADOUT_NET_SUBNET=' > "$REPO/docker/.env"
run "$NET" STUB_SUBNETS="$DEF "
check "an empty docker/.env value: the default"    rc_is 0
rm "$REPO/docker/.env"
# no docker at all
mkdir -p "$WORK/nodocker"
ln -s "$(command -v dirname)" "$(command -v printenv)" "$(command -v cat)" "$WORK/nodocker/"
OUT=$(PATH="$WORK/nodocker" REPO_ROOT="$REPO" "$(command -v bash)" -c 'set -euo pipefail; source "$REPO_ROOT/scripts/lib/loadout-network.sh"; check_loadout_network' 2>&1); RC=$?
ERR=""
check "docker not installed: passes"               rc_is 0
check "...silently"                                silent

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
