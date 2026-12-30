#!/usr/bin/env bash
# validate-phase08.sh looks for the storage compose.agentic.yml really gives n8n:
# a bind mount of /data/n8n, not an `n8n-data` named volume. docker and curl are
# stubs; nothing touches Docker or the network.
#
# Usage: bash scripts/tests/test-phase08-mounts.sh      (exit 0 = all passed)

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
printf '#!/usr/bin/env bash\nexit 1\n' > "$WORK/bin/curl"
# docker: only the first question (`ps -q`) and the script's own inspect of n8n answer, with $STUB_MOUNTS written
# as "source destination" lines. The format string must match exactly: with the
# fields swapped or separated otherwise, real docker would print other lines.
cat > "$WORK/bin/docker" <<'STUB'
#!/usr/bin/env bash
format='{{range .Mounts}}{{.Source}} {{.Destination}}{{println}}{{end}}'
[[ "$*" != "ps -q" ]] || exit 0
[[ "$*" == "inspect --type container --format $format n8n" ]] || exit 1
printf '%b' "$STUB_MOUNTS"
STUB
chmod +x "$WORK/bin/curl" "$WORK/bin/docker"

mount_line() { # mount_line <mounts>: the script's line for the n8n data mount
    (cd "$ROOT" && PATH="$WORK/bin:$PATH" STUB_MOUNTS="$1" timeout 60 bash scripts/validate-phase08.sh 2>&1 </dev/null) \
        | grep -F 'n8n data directory'
}
expect() { # expect <mark> <description> <mounts>
    if [[ "$(mount_line "$3")" == *"$1"* ]]; then pass "$2"; else fail "$2"; fi
}

echo "validate-phase08.sh: n8n data mount"
if grep -qE '^ +- /data/n8n:/home/node/\.n8n$' "$ROOT/docker/compose.agentic.yml"; then
    pass "compose.agentic.yml bind-mounts /data/n8n"
else
    fail "compose.agentic.yml bind-mounts /data/n8n"
fi
expect '✓' "the bind mount passes" '/data/n8n-files /files\n/data/n8n /home/node/.n8n\n'
expect '✗' "an n8n-data named volume fails" '/var/lib/docker/volumes/n8n-data/_data /home/node/.n8n\n'
expect '✗' "another host directory fails" '/data/n8n-files /home/node/.n8n\n'
expect '✗' "no mounts fails" ''

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
