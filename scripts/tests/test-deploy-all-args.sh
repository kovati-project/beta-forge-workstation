#!/usr/bin/env bash
# Test harness for #277: deploy-all.sh phase arguments, and its exit status.
#   --from 08 / --phase 09   leading zeros are decimal, not octal (08/09 used to
#                            make the range check fail, so every phase ran)
#   bad values               non-numeric, missing, out of range, from > to: exit 1
#                            with a message, before anything runs
#   --dry-run                needs no Docker daemon
#   a missing phase script   the other phases run, then exit 1
#   --validate               a missing validate script, or a failing one: exit 1
#   phase warnings           a phase that carried on after a failed step is listed
#                            in the summary (lib/phase-warnings.sh), still exit 0
#
# The argument checks run the real script in --dry-run mode with a `docker` stub
# on PATH that fails if called. The exit status checks run a copy in a temporary
# repo whose phase scripts only record that they ran; docker and sudo are stubs.
# Nothing is deployed.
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

# ── exit status of a real run, on a copy with stand-in phase scripts ─────────
echo "deploy-all.sh exit status"
REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$WORK/data/models/vllm" "$WORK/run-bin"
sed "s#/data/models/vllm#$WORK/data/models/vllm#g" "$ROOT/scripts/deploy-all.sh" > "$REPO/scripts/deploy-all.sh"
cp "$ROOT"/scripts/lib/{workstation-host,env-file,phase-warnings,optional-services}.sh "$REPO/scripts/lib/"
: > "$REPO/docker/.env"
# docker: the daemon answers, the network is there, nothing is on docker_default
printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/run-bin/docker"
printf '#!/usr/bin/env bash\n[ "$1" = -n ] && exit 0\nexec "$@"\n' > "$WORK/run-bin/sudo"
chmod +x "$WORK/run-bin"/*

phase_script() { # phase_script <phase number>: its path in the copy
    if [[ $1 -eq 14 ]]; then
        echo "$REPO/scripts/setup-systemd-service.sh"
    else
        printf '%s/scripts/deploy-phase%02d.sh\n' "$REPO" "$1"
    fi
}
# fresh: every phase script is there and succeeds
fresh() {
    local n
    for n in {3..14}; do
        printf '#!/usr/bin/env bash\necho %s >> "%s/ran"\n' "$n" "$WORK" > "$(phase_script "$n")"
    done
}
deploy() { # deploy <args...>: sets OUT, RC and RAN
    : > "$WORK/ran"
    OUT=$(PATH="$WORK/run-bin:$PATH" bash "$REPO/scripts/deploy-all.sh" "$@" 2>&1 </dev/null)
    RC=$?
    RAN=$(tr '\n' ' ' < "$WORK/ran" | sed 's/ $//')
}
expect_run() { # expect_run <name> <exit status> <phases run> <output regex>
    if [[ "$RC" -eq "$2" && "$RAN" == "$3" ]] && grep -Eq -- "$4" <<<"$OUT"; then
        pass "$1"
    else
        fail "$1: expected exit $2, phases '$3' and '$4'; got exit $RC, phases '$RAN'"
        echo "$OUT" | sed 's/^/       /' | tail -12
    fi
}

fresh
deploy
expect_run "all scripts there: exit 0" 0 "3 4 5 6 7 8 9 10 11 12 13 14" 'All phases completed successfully'
rm "$(phase_script 4)"
deploy --from 3 --to 6
expect_run "a missing script: the rest run, exit 1" 1 "3 5 6" 'Not deployed, deploy script missing: phase 4\.'
deploy --phase 4
expect_run "...also when it is the only phase asked for" 1 "" 'Not deployed, deploy script missing: phase 4\.'
deploy --from 5 --to 6
expect_run "...but not when the range leaves it out" 0 "5 6" 'All phases completed successfully'
deploy --phase 4 --dry-run
expect_run "...nor for --dry-run, which skips nothing" 0 "" 'Would run: bash scripts/deploy-phase04\.sh'
rm "$(phase_script 14)"
deploy --from 13
expect_run "a missing last script: exit 1" 1 "13" 'Not deployed, deploy script missing: phase 14\.'
fresh
rm "$(phase_script 4)"
printf '#!/usr/bin/env bash\nexit 7\n' > "$(phase_script 5)"
deploy --from 3 --to 6 --keep-going
expect_run "a missing script and a failed phase: exit 1" 1 "3 6" 'Failed: Phase 5'
expect_run "...and both are reported" 1 "3 6" 'Not deployed, deploy script missing: phase 4\.'

# --validate: each validate script records v<phase>
fresh
validate_script() { printf '%s/scripts/validate-phase%02d.sh\n' "$REPO" "$1"; }
for n in {3..13}; do
    printf '#!/usr/bin/env bash\necho v%s >> "%s/ran"\n' "$n" "$WORK" > "$(validate_script "$n")"
done
deploy --validate --from 12
expect_run "--validate: each phase is validated, phase 14 has nothing to run: exit 0" 0 "12 v12 13 v13 14" 'Phase 14 has no validation script'
expect_run "...and that is a success" 0 "12 v12 13 v13 14" 'All phases completed successfully'
rm "$(validate_script 5)"
deploy --validate --from 4 --to 6
expect_run "--validate: a missing validate script: the rest run, exit 1" 1 "4 v4 5 6 v6" 'Deployed but not validated, validation script missing: phase 5\.'
if grep -Eq 'All phases completed|Phase 5 validation passed' <<<"$OUT"; then fail "...and no success is claimed"; else pass "...and no success is claimed"; fi
deploy --from 4 --to 6
expect_run "...without --validate it does not matter" 0 "4 5 6" 'All phases completed successfully'
printf '#!/usr/bin/env bash\nexit 1\n' > "$(validate_script 6)"
deploy --validate --from 5 --to 6
expect_run "...and a failed validation next to it is reported too" 1 "5 6" 'Validation failed: phase 6'
deploy --validate --dry-run --from 13
expect_run "--validate --dry-run: names the script, or that there is none" 0 "" 'No validation script for this phase'

# the addresses in the summary: only of what is meant to run
listed() { sed -n 's/^  \([A-Za-z0-9 ]*\):  *http.*/\1/p' <<<"$OUT" | tr '\n' ',' | sed 's/,$//'; }
expect_urls() { # expect_urls <name> <names listed>
    if [[ "$(listed)" == "$2" ]]; then pass "$1"; else fail "$1: expected '$2', listed '$(listed)'"; fi
}
ALL_URLS="Open WebUI,Grafana,n8n,Authentik,Loadout Status,OpenHands"
NO_OPENHANDS="Open WebUI,Grafana,n8n,Authentik,Loadout Status"
fresh
deploy
expect_urls "nothing disabled or skipped: every address" "$ALL_URLS"
printf 'DISABLED_SERVICES="langfuse, openhands"\n' > "$REPO/docker/.env"
deploy
expect_urls "openhands in DISABLED_SERVICES (docker/.env): its address is left out" "$NO_OPENHANDS"
DISABLED_SERVICES='' deploy
expect_urls "...an exported value wins over the file" "$ALL_URLS"
: > "$REPO/docker/.env"
DISABLED_SERVICES=openhands deploy --phase 3
expect_urls "...also when it is only exported" "$NO_OPENHANDS"
for n in 5 6 8 10 11 13; do rm "$(phase_script "$n")"; done
deploy
expect_urls "skipped phases: none of their addresses" ""
fresh
rm "$(phase_script 11)"
deploy
expect_urls "phase 11 skipped: no OpenHands address" "$NO_OPENHANDS"
fresh

# a phase that carried on after a failed step says so through lib/phase-warnings.sh
fresh
warning_phase() { # warning_phase <phase number> <exit status> <warning>...
    local n=$1 rc=$2 w
    shift 2
    {
        echo '#!/usr/bin/env bash'
        echo "echo $n >> \"$WORK/ran\""
        echo "echo \"\${DEPLOY_WARNINGS_FILE:-}\" > \"$WORK/warnings-path\""
        echo "source \"$REPO/scripts/lib/phase-warnings.sh\""
        for w in "$@"; do echo "phase_warning '$w'"; done
        echo "exit $rc"
    } > "$(phase_script "$n")"
}
lacks() { ! grep -Eq -- "$1" <<<"$OUT"; }
check_lacks() { if lacks "$2"; then pass "$1"; else fail "$1: the output has '$2'"; fi; }

warning_phase 4 0 '  ⚠ WARNING: one thing did not start' '⚠ and another'
deploy --from 3 --to 6
expect_run "a phase that warned: exit 0, listed" 0 "3 4 5 6" '^  Phase 4: ⚠ WARNING: one thing did not start$'
expect_run "...every warning" 0 "3 4 5 6" '^  Phase 4: ⚠ and another$'
expect_run "...the summary says so" 0 "3 4 5 6" 'All phases completed, some with warnings'
check_lacks "...and does not claim success" 'All phases completed successfully'
check_lacks "...the phases after it are not listed" '^  Phase [356]:'
path=$(cat "$WORK/warnings-path")
if [[ -n "$path" && ! -e "$path" ]]; then
    pass "...the temporary file is removed"
else
    fail "...the temporary file is removed: '$(cat "$WORK/warnings-path")'"
fi
warning_phase 6 7 '⚠ said before it failed'
deploy --from 4 --to 6 --keep-going
expect_run "...next to a failed phase: both are reported" 1 "4 5 6" 'Failed: Phase 6'
expect_run "...the warning too" 1 "4 5 6" '^  Phase 4: ⚠ and another$'
expect_run "...and that of the phase that failed" 1 "4 5 6" '^  Phase 6: ⚠ said before it failed$'
# no temporary file for the warnings: the phases run all the same, and the summary
# does not claim there were none
printf '#!/usr/bin/env bash\nexit 1\n' > "$WORK/run-bin/mktemp"
chmod +x "$WORK/run-bin/mktemp"
warning_phase 6 0
deploy --from 4 --to 6
expect_run "mktemp fails: the phases still run, exit 0" 0 "4 5 6" 'their warnings were not collected'
expect_run "...the warning is still in the output" 0 "4 5 6" '^⚠ and another$'
check_lacks "...and no success is claimed" 'All phases completed successfully'
rm "$WORK/run-bin/mktemp"
# run on its own, a phase script prints the warning and keeps its exit status
if OUT=$(env -u DEPLOY_WARNINGS_FILE bash "$(phase_script 4)" 2>&1) && grep -q 'did not start' <<<"$OUT"; then
    pass "a phase run directly prints its warning and exits 0"
else
    fail "a phase run directly: '$OUT'"
fi

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
