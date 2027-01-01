#!/usr/bin/env bash
# scripts/authentik-tiles.sh (#1149, #1153): it hands DISABLED_SERVICES to
# configs/authentik/tiles.py in authentik-worker, runs access.py there after it,
# shows the two scripts' lines only, and fails when the call does, one of them
# answers nothing or docker/.env cannot be trusted.
#
# The script runs in a throwaway repo against a stub `docker`. What tiles.py does
# is tested in loadout-manager/tests/test_authentik_tiles.py, what access.py does
# in test_authentik_access.py there, and both on a real Authentik by
# .github/workflows/authentik.yml.
#
# Usage: bash scripts/tests/test-authentik-tiles.sh   (exit 0 = all passed)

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
    if "$@"; then pass "$desc"; else fail "$desc"; tail -8 <<<"${OUT:-}" | sed 's/^/       /'; fi
}
says()  { grep -qF -- "$1" <<<"$OUT"; }
lacks() { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is() { [[ "$RC" -eq "$1" ]]; }

REPO="$WORK/repo"
STUB="$WORK/bin"
LOG="$WORK/calls"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/configs/authentik" "$STUB"
cp "$ROOT/scripts/authentik-tiles.sh" "$REPO/scripts/"
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$ROOT/configs/authentik/tiles.py" "$ROOT/configs/authentik/access.py" "$REPO/configs/authentik/"

# docker: notes each argument on a line of its own. STUB_MODE: fail, silent, hang,
# no-access (tiles.py answers, access.py does not).
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
printf '%s\n' "$@" >> "$LOG"
echo '{"event": "Loaded app settings", "logger": "authentik.lib.config"}'
case "${STUB_MODE:-}" in
    fail) echo "Error: No such container: authentik-worker" >&2; exit 1 ;;
    silent) exit 0 ;;
    hang) exec sleep 30 ;;
esac
echo "tiles: up to date"
[[ "${STUB_MODE:-}" == no-access ]] || echo "access: up to date"
STUBEOF
chmod +x "$STUB/docker"
export LOG

run() { # run [VAR=value ...] [-- argument]: sets OUT and RC
    local -a vars=()
    while [[ $# -gt 0 && "$1" != -- ]]; do vars+=("$1"); shift; done
    [[ $# -eq 0 ]] || shift
    : > "$LOG"
    OUT=$(env -u DISABLED_SERVICES PATH="$STUB:$PATH" ${vars[@]+"${vars[@]}"} timeout 60 \
          bash "$REPO/scripts/authentik-tiles.sh" "$@" 2>&1 </dev/null)
    RC=$?
}
sent() { grep -qxF -- "KOVATI_DISABLED=$1" "$LOG"; }
no_docker() { [[ ! -s "$LOG" ]]; }

echo "the call"
printf 'DISABLED_SERVICES="langfuse, openhands"  # not here\n' > "$REPO/docker/.env"
run
check "succeeds"                                  rc_is 0
check "with docker/.env's list, spaces only"      sent " langfuse  openhands "
check "in authentik-worker, through ak shell"     grep -qz $'authentik-worker\nak\nshell\n-c\n' "$LOG"
check "with tiles.py"                             grep -qF 'def hide_disabled(disabled):' "$LOG"
check "and the list passed to it"                 grep -qxF "main(__import__('os').environ['KOVATI_DISABLED'].split())" "$LOG"
check "with access.py"                            grep -qF 'def set_up_access():' "$LOG"
check "which is run"                              grep -qxF "set_up_access()" "$LOG"
check "shows the script's lines"                  says "tiles: up to date"
check "and those of the access rules"             says "access: up to date"
check "and not Authentik's log lines"             lacks "Loaded app settings"
run DISABLED_SERVICES=label-studio
check "an exported list wins over the file"       sent " label-studio "
rm "$REPO/docker/.env"
run
check "without docker/.env: nothing is disabled"  sent "  "

echo "failures"
run STUB_MODE=fail
check "a failed call fails"                       rc_is 1
check "shows what docker said"                    says "No such container: authentik-worker"
check "and what to look at"                       says "Is authentik-worker running"
run STUB_MODE=silent
check "no answer from tiles.py fails"             rc_is 1
check "and says so"                               says "no answer from the tiles script"
run STUB_MODE=no-access
check "no answer from access.py fails"            rc_is 1
check "and says so"                               says "no answer from the tiles script"
SECONDS=0
run STUB_MODE=hang AUTHENTIK_TILES_TIMEOUT=1
check "a call that hangs is ended"                test "$RC" -eq 1 -a "$SECONDS" -lt 20

echo "an env file that cannot be trusted"
printf 'DISABLED_SERVICES=langfuse\n' > "$REPO/docker/.env"
printf 'DISABLED_SERVICES=langfuse\nOTHER=1\n' > "$REPO/docker/.env.bak-write-1"
run
check "an unfinished write: fails"                rc_is 1
check "before docker is called"                   no_docker
rm "$REPO/docker/.env.bak-write-1"
if [[ "$(id -u)" -ne 0 ]]; then
    chmod 000 "$REPO/docker/.env"
    run
    check "an unreadable file: fails"             rc_is 1
    check "before docker is called"               no_docker
    chmod 600 "$REPO/docker/.env"
fi

echo "arguments"
run -- --help
check "--help prints the usage"                   says "Usage: bash scripts/authentik-tiles.sh"
check "and calls nothing"                         no_docker
run -- --dry-run
check "an unknown argument is refused"            rc_is 2
check "and calls nothing"                         no_docker

echo
echo "passed: $PASSES  failed: $FAILS"
[[ "$FAILS" -eq 0 ]]
