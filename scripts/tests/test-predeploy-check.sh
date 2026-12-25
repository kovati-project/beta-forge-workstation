#!/usr/bin/env bash
# Test harness for scripts/predeploy-check.sh. Runs the real script from a scratch
# copy of the repo layout against a stub `docker` on PATH, so it needs no daemon.
# What it can NOT prove: that the real `docker compose config --hash` and
# `docker ps --format` print what the stub prints.
#
# Covers #68: an exited vllm-*-init-permissions one-shot whose config hash changed
# is listed but does not fail the check; a vLLM server whose hash changed does.
#
# Usage: bash scripts/tests/test-predeploy-check.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "$HERE/.." && pwd)/predeploy-check.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }

# Scratch repo: scripts/predeploy-check.sh + docker/{compose.inference.yml,.env,.env.example}
mkdir -p "$WORK/repo/scripts" "$WORK/repo/docker" "$WORK/bin" "$WORK/wd"
cp "$SCRIPT" "$WORK/repo/scripts/predeploy-check.sh"
: > "$WORK/repo/docker/compose.inference.yml"
echo "A=1" > "$WORK/repo/docker/.env"
echo "A=1" > "$WORK/repo/docker/.env.example"

# Stub docker. STUB_PS: the `docker ps -a` lines. $WORK/hashes: "<service> <hash>"
# lines, the hash `compose config --hash <service>` reports for the checkout.
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
args=" $* "
if [[ "$1" == ps ]]; then printf '%s\n' "$STUB_PS"; exit 0; fi
if [[ "$1" == compose ]]; then
    if [[ "$args" == *" --services "* ]]; then awk '{print $1}' "$STUB_HASHES"; exit 0; fi
    if [[ "$args" == *" --format json "* ]]; then echo '{"name": "ai-inference"}'; exit 0; fi
    if [[ "$args" == *" --hash "* ]]; then
        svc="${*: -1}"
        awk -v s="$svc" '$1 == s {print $1, $2}' "$STUB_HASHES"; exit 0
    fi
fi
echo "stub docker: unexpected call: $*" >&2
exit 1
EOF
chmod +x "$WORK/bin/docker"
export PATH="$WORK/bin:$PATH"
export STUB_HASHES="$WORK/hashes"

# ps_line NAME SERVICE HASH STATE
ps_line() { printf '%s|ai-inference|%s|%s|%s|%s' "$1" "$2" "$WORK/wd" "$3" "$4"; }

run() { # run -> sets OUT and RC
    OUT="$(bash "$WORK/repo/scripts/predeploy-check.sh" 2>&1)"; RC=$?
}

printf '%s\n' "vllm-4gpu h-new" "vllm-4gpu-init-permissions i-new" > "$WORK/hashes"

echo "an init one-shot changed, its vLLM server did not"
STUB_PS="$(ps_line vllm-4gpu vllm-4gpu h-new running)
$(ps_line vllm-4gpu-init-permissions vllm-4gpu-init-permissions i-old exited)"
export STUB_PS
run
[[ $RC == 0 ]] && pass "exit 0" || fail "exit $RC, want 0: $OUT"
grep -q "^RECREATE *vllm-4gpu-init-permissions .*one-shot" <<<"$OUT" \
    && pass "the init is listed as a one-shot recreate" || fail "init not listed: $OUT"
grep -q "vLLM would restart" <<<"$OUT" && fail "warned about a vLLM restart: $OUT" \
    || pass "no vLLM restart warning"

echo "the vLLM server changed"
STUB_PS="$(ps_line vllm-4gpu vllm-4gpu h-old running)
$(ps_line vllm-4gpu-init-permissions vllm-4gpu-init-permissions i-new exited)"
export STUB_PS
run
[[ $RC == 1 ]] && pass "exit 1" || fail "exit $RC, want 1: $OUT"
grep -q "^RECREATE *vllm-4gpu .*vLLM would restart" <<<"$OUT" \
    && pass "vllm-4gpu warns" || fail "no warning for vllm-4gpu: $OUT"
grep -q "vllm-4gpu-init-permissions" <<<"$OUT" && fail "unchanged init listed: $OUT" \
    || pass "the unchanged init is not listed"

echo "nothing changed"
STUB_PS="$(ps_line vllm-4gpu vllm-4gpu h-new running)
$(ps_line vllm-4gpu-init-permissions vllm-4gpu-init-permissions i-new exited)"
export STUB_PS
run
[[ $RC == 0 ]] && pass "exit 0" || fail "exit $RC, want 0: $OUT"

echo "an init whose working dir is gone does not fail the check; a server's does"
STUB_PS="vllm-4gpu-init-permissions|ai-inference|vllm-4gpu-init-permissions|$WORK/gone|i-new|exited"
export STUB_PS
run
[[ $RC == 0 ]] && pass "init: exit 0" || fail "init: exit $RC, want 0: $OUT"
STUB_PS="vllm-4gpu|ai-inference|vllm-4gpu|$WORK/gone|h-new|running"
export STUB_PS
run
[[ $RC == 1 ]] && pass "server: exit 1" || fail "server: exit $RC, want 1: $OUT"

echo
echo "predeploy-check: $PASSES passed, $FAILS failed"
[[ $FAILS == 0 ]]
