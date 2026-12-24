#!/usr/bin/env bash
# Test harness for #278: the validate scripts report failures.
#   validate-phase03..08     `((PASS++))` under `set -e` killed the script at the
#                            first check (0++ has status 1): every check must run
#                            and the summary must print
#   validate-phase13,        always exited 0, even with failed checks
#   security-hardening-audit
#
# Every script runs against stubs (docker, curl, nvidia-smi, ...) that fail, so
# every automated check fails: the script must get to its summary and exit
# non-zero. Nothing touches Docker, the network, systemd or the firewall.
#
# Usage: bash scripts/tests/test-validate-scripts.sh      (exit 0 = all passed)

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
for c in docker curl nvidia-smi ss systemctl sudo ufw nc python3 jq getent; do
    printf '#!/usr/bin/env bash\nexit 1\n' > "$WORK/bin/$c"
    chmod +x "$WORK/bin/$c"
done

run() { # run <script>: sets OUT and RC
    OUT=$(PATH="$WORK/bin:$PATH" timeout 120 bash "$ROOT/scripts/$1" 2>&1 </dev/null)
    RC=$?
}

echo "validate scripts with every check failing"
for n in 03 04 05 06 07 08; do
    s="validate-phase$n.sh"
    run "$s"
    crosses=$(grep -c '✗' <<<"$OUT")
    if [[ "$RC" -ne 0 && "$OUT" == *"Result:"* && "$OUT" == *"NOT READY"* && "$crosses" -ge 2 ]]; then
        pass "$s runs every check ($crosses failed), prints the summary, exits $RC"
    else
        fail "$s: exit $RC, $crosses failed checks shown, summary $([[ "$OUT" == *"Result:"* ]] && echo present || echo missing)"
        echo "$OUT" | sed 's/^/       /' | tail -5
    fi
done

for s in validate-phase13.sh security-hardening-audit.sh; do
    run "$s"
    if [[ "$RC" -ne 0 && "$OUT" == *"issue(s)"* ]]; then
        pass "$s exits non-zero when checks fail (exit $RC)"
    else
        fail "$s: exit $RC with failing checks"
        echo "$OUT" | sed 's/^/       /' | tail -5
    fi
done

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
