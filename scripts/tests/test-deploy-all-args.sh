#!/usr/bin/env bash
# Test harness for #277: deploy-all.sh phase arguments.
#   --from 08 / --phase 09   leading zeros are decimal, not octal (08/09 used to
#                            make the range check fail, so every phase ran)
#   bad values               non-numeric, missing, out of range, from > to: exit 1
#                            with a message, before anything runs
#   --dry-run                needs no Docker daemon
#
# Runs the real script in --dry-run mode with a `docker` stub on PATH that fails
# if called. Nothing is deployed.
#
# Usage: bash scripts/tests/test-deploy-all-args.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }

mkdir -p "$WORK/bin"
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker stub called: $*" >&2
exit 99
EOF
chmod +x "$WORK/bin/docker"

run() { # run <args...>: sets OUT and RC
    OUT=$(PATH="$WORK/bin:$PATH" bash "$ROOT/scripts/deploy-all.sh" --dry-run "$@" 2>&1 </dev/null)
    RC=$?
}

# phases_in_out: the phase numbers the last dry run would execute, space-separated
phases_in_out() {
    grep -o 'Phase [0-9]* —' <<<"$OUT" | grep -o '[0-9]*' | tr '\n' ' ' | sed 's/ $//'
}

expect_phases() { # expect_phases <expected> <args...>
    local want=$1
    shift
    local got
    run "$@"
    got=$(phases_in_out)
    if [[ "$RC" -eq 0 && "$got" == "$want" ]]; then
        pass "$* -> $want"
    else
        fail "$* -> expected '$want' (exit 0), got '$got' (exit $RC)"
        echo "$OUT" | sed 's/^/       /' | tail -5
    fi
}

expect_error() { # expect_error <message fragment> <args...>
    local frag=$1
    shift
    run "$@"
    if [[ "$RC" -ne 0 && "$OUT" == *"$frag"* && "$OUT" != *"Would run"* ]]; then
        pass "$* -> refused ($frag)"
    else
        fail "$* -> expected a refusal containing '$frag', got exit $RC"
        echo "$OUT" | sed 's/^/       /' | tail -5
    fi
}

echo "deploy-all.sh phase arguments"
expect_phases "3 4 5 6 7 8 9 10 11 12 13 14"
expect_phases "8 9 10 11 12 13 14" --from 08
expect_phases "9 10 11 12 13 14"   --from 09
expect_phases "8 9 10"             --from 08 --to 010
expect_phases "9"                  --phase 09
expect_phases "8"                  --phase 8
expect_phases "13"                 --phase 13

expect_error "not a phase number"  --from abc
expect_error "not a phase number"  --phase 1e
expect_error "needs a phase number" --from
expect_error "does not exist"      --phase 2
expect_error "does not exist"      --to 15
expect_error "is after"            --from 10 --to 9

run
if grep -q "docker stub called" <<<"$OUT"; then
    fail "--dry-run called docker"
else
    pass "--dry-run does not call docker"
fi

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
