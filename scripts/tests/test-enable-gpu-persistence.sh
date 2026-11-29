#!/usr/bin/env bash
# Test harness for scripts/enable-gpu-persistence.sh with stub systemctl,
# nvidia-smi, nvidia-persistenced, sudo and getent. Writes only under a temp
# SYSTEMD_DIR; never touches systemd or a GPU.
#
# Usage: bash scripts/tests/test-enable-gpu-persistence.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "$HERE/.." && pwd)/enable-gpu-persistence.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
check() {
    local desc=$1
    shift
    if "$@"; then PASSES=$((PASSES + 1)); echo "  ok   $desc"
    else FAILS=$((FAILS + 1)); echo "  FAIL $desc"; fi
}

STUB="$WORK/bin"
mkdir -p "$STUB"
# systemctl records its calls; nvidia-smi reports Enabled once the stub
# "restart"/"start" has run (state file), or always with STUB_PM=Enabled.
cat > "$STUB/systemctl" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$1" in start|restart) touch "$STUB_STATE" ;; esac
exit 0
EOF
cat > "$STUB/nvidia-smi" <<'EOF'
#!/usr/bin/env bash
if [ "$*" = "--query-gpu=persistence_mode --format=csv,noheader" ]; then
  if [ -e "$STUB_STATE" ] && [ "${STUB_STUCK:-0}" != 1 ]; then s=Enabled; else s=Disabled; fi
  for i in 0 1 2 3; do echo "$s"; done
else echo "stub nvidia-smi: unhandled: $*" >&2; exit 99; fi
EOF
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/nvidia-persistenced"
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/getent"
printf '#!/usr/bin/env bash\n[ "$1" = "-n" ] && [ "$2" = "true" ] && exit "${STUB_SUDO_RC:-0}"\nexec "$@"\n' > "$STUB/sudo"
chmod +x "$STUB"/*

new_env() {
    rm -rf "$WORK/sd" "$WORK/log" "$WORK/state"
    mkdir -p "$WORK/sd"
    : > "$WORK/log"
}
run() {
    OUT=$(PATH="$STUB:$PATH" SYSTEMD_DIR="$WORK/sd" STUB_LOG="$WORK/log" STUB_STATE="$WORK/state" \
        bash "$SCRIPT" "$@" 2>&1)
    RC=$?
}
DROPIN="$WORK/sd/nvidia-persistenced.service.d/10-persistence-mode.conf"

echo "enable-gpu-persistence.sh: dry run (default)"
new_env
touch "$WORK/sd/nvidia-persistence.service"
run
check "exits 0" [ "$RC" -eq 0 ]
check "says dry run" grep -q "DRY RUN" <<<"$OUT"
check "writes no drop-in" [ ! -e "$DROPIN" ]
check "keeps the legacy unit" [ -e "$WORK/sd/nvidia-persistence.service" ]
check "calls no systemctl" [ ! -s "$WORK/log" ]

echo "enable-gpu-persistence.sh: --apply"
new_env
touch "$WORK/sd/nvidia-persistence.service"
run --apply
check "exits 0" [ "$RC" -eq 0 ]
check "drop-in has --persistence-mode" grep -q -- "--persistence-mode" "$DROPIN"
check "drop-in clears ExecStart first" [ "$(grep -n '^ExecStart=' "$DROPIN" | head -1 | cut -d: -f2)" = "ExecStart=" ]
check "legacy unit removed" [ ! -e "$WORK/sd/nvidia-persistence.service" ]
check "disables the legacy unit" grep -q "disable --now nvidia-persistence.service" "$WORK/log"
check "enables nvidia-persistenced" grep -q "enable nvidia-persistenced.service" "$WORK/log"
check "restarts nvidia-persistenced" grep -q "restart nvidia-persistenced.service" "$WORK/log"
check "reports OK" grep -q "^OK: persistence mode Enabled on 4 GPU" <<<"$OUT"

echo "enable-gpu-persistence.sh: --apply again (idempotent)"
: > "$WORK/log"
BEFORE=$(cat "$DROPIN")
run --apply
check "exits 0" [ "$RC" -eq 0 ]
check "drop-in unchanged" [ "$(cat "$DROPIN")" = "$BEFORE" ]
check "reports drop-in up to date" grep -q "up to date" <<<"$OUT"
check "does not restart" [ "$(grep -c "^restart" "$WORK/log")" -eq 0 ]
check "still enables and starts" grep -q "^start nvidia-persistenced.service" "$WORK/log"

echo "enable-gpu-persistence.sh: mode still disabled after apply"
new_env
STUB_STUCK=1 run --apply
check "exits 1" [ "$RC" -eq 1 ]
check "says FAILED" grep -q "FAILED" <<<"$OUT"

echo "enable-gpu-persistence.sh: no passwordless sudo"
new_env
STUB_SUDO_RC=1 run --apply
if [ "$EUID" -eq 0 ]; then
    echo "  skip (running as root, sudo check not reached)"
else
    check "exits 1" [ "$RC" -eq 1 ]
    check "names the sudo requirement" grep -q "passwordless sudo" <<<"$OUT"
    check "changes nothing" [ ! -e "$DROPIN" ]
fi

echo "enable-gpu-persistence.sh: unknown argument"
run --bogus
check "exits 2" [ "$RC" -eq 2 ]

echo ""
echo "enable-gpu-persistence.sh tests: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
