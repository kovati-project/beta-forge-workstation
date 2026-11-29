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

# new_env: fresh systemd dir, and a udev dir holding the driver package's rule
# that starts nvidia-persistenced at boot (copy of the real 71-nvidia.rules line)
new_env() {
    rm -rf "$WORK/sd" "$WORK/log" "$WORK/state" "$WORK/udev"
    mkdir -p "$WORK/sd" "$WORK/udev"
    : > "$WORK/log"
    echo 'ACTION=="add", DEVPATH=="/bus/pci/drivers/nvidia", TAG+="systemd", ENV{SYSTEMD_WANTS}="nvidia-persistenced.service"' \
        > "$WORK/udev/71-nvidia.rules"
}
run() {
    OUT=$(PATH="$STUB:$PATH" SYSTEMD_DIR="$WORK/sd" UDEV_RULES_DIRS="$WORK/udev" STUB_LOG="$WORK/log" STUB_STATE="$WORK/state" \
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
check "does not call the no-op systemctl enable (udev rule starts it)" bash -c '! grep -q "^enable" "$1"' _ "$WORK/log"
check "drop-in has no [Install] section when udev starts it" bash -c '! grep -q "^\[Install\]" "$1"' _ "$DROPIN"
check "says the udev rule starts it at boot" grep -q "started by udev rule" <<<"$OUT"
check "final message names the udev rule, not 'enabled'" grep -q "started at boot by .*71-nvidia.rules" <<<"$OUT"
check "saved the legacy unit before deleting it" [ -n "$(ls "$WORK"/sd/nvidia-persistence.service.bak-* 2>/dev/null)" ]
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
check "starts (no restart needed)" grep -q "^start nvidia-persistenced.service" "$WORK/log"
check "no backup when nothing is replaced" [ -z "$(ls "$WORK"/sd/nvidia-persistenced.service.d/*.bak-* 2>/dev/null)" ]

echo "enable-gpu-persistence.sh: drop-in current but daemon still the old process -> restart"
rm -f "$WORK/state"   # GPUs report Disabled again (old daemon still running)
: > "$WORK/log"
run --apply
check "exits 0" [ "$RC" -eq 0 ]
check "drop-in reported up to date" grep -q "up to date" <<<"$OUT"
check "restarts the daemon" grep -q "^restart nvidia-persistenced.service" "$WORK/log"
check "reports OK" grep -q "^OK: persistence mode Enabled" <<<"$OUT"

echo "enable-gpu-persistence.sh: a different existing drop-in is saved before being replaced"
new_env
mkdir -p "$(dirname "$DROPIN")"
echo "# hand edited" > "$DROPIN"
run --apply
check "exits 0" [ "$RC" -eq 0 ]
check "backup holds the old content" bash -c 'grep -q "hand edited" "$1"/*.bak-*' _ "$(dirname "$DROPIN")"
check "drop-in now ours" grep -q -- "--persistence-mode" "$DROPIN"
new_env
mkdir -p "$(dirname "$DROPIN")"
echo "# hand edited" > "$DROPIN"
run
check "dry run says it would save the old drop-in" grep -q "old one saved as" <<<"$OUT"
check "dry run writes no backup" [ -z "$(ls "$(dirname "$DROPIN")"/*.bak-* 2>/dev/null)" ]

echo "enable-gpu-persistence.sh: an override.conf that sets ExecStart is flagged"
new_env
mkdir -p "$(dirname "$DROPIN")"
printf '[Service]\nExecStart=\nExecStart=/usr/bin/nvidia-persistenced --no-persistence-mode\n' > "$(dirname "$DROPIN")/override.conf"
run --apply
check "warns about override.conf" grep -q "override.conf sets ExecStart" <<<"$OUT"
check "does not warn about our own drop-in" bash -c '! grep -q "10-persistence-mode.conf sets ExecStart" <<<"$1"' _ "$OUT"

echo "enable-gpu-persistence.sh: no udev rule -> [Install] in the drop-in and systemctl enable"
new_env
rm -f "$WORK/udev/71-nvidia.rules"
run --apply
check "exits 0" [ "$RC" -eq 0 ]
check "drop-in has [Install] WantedBy" grep -q "^WantedBy=multi-user.target" "$DROPIN"
check "calls systemctl enable" grep -q "^enable nvidia-persistenced.service" "$WORK/log"
check "final message says enabled at boot" grep -q "enabled at boot" <<<"$OUT"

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
