#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# enable-gpu-persistence.sh: turn NVIDIA GPU persistence mode on and keep it on.
#
# Uses the distro's nvidia-persistenced.service (shipped in nvidia-utils-NNN)
# with a systemd drop-in that forces --persistence-mode. A drop-in lives in
# /etc, so a driver upgrade that rewrites the packaged unit does not undo it.
# The packaged unit may start the daemon with --no-persistence-mode, which
# leaves every GPU at "Persistence Mode: Disabled" even though the service
# is active.
#
# It also removes the old custom nvidia-persistence.service (a oneshot with
# After=multi-user.target and WantedBy=multi-user.target, an ordering cycle
# that systemd resolves by dropping the job, so it did not run at boot).
#
#   bash scripts/enable-gpu-persistence.sh            # dry run: show what would change
#   bash scripts/enable-gpu-persistence.sh --apply    # make the changes (needs sudo)
#
# Idempotent: re-running with --apply when everything is already set changes
# nothing (the daemon is restarted only if a GPU is still not in persistence
# mode, e.g. it is still the old process). Anything it replaces (a different
# drop-in, the legacy unit) is first saved next to it as <file>.bak-<time>.
#
# Boot: the packaged unit has no [Install] section, so `systemctl enable` does
# nothing. The daemon is started at boot by the driver package's udev rule
# (SYSTEMD_WANTS=nvidia-persistenced.service when the nvidia driver binds). The
# script checks for that rule; only if it is missing does it add an [Install]
# section to the drop-in and enable the unit.
#
# Environment (for tests): SYSTEMD_DIR (default /etc/systemd/system) and
# UDEV_RULES_DIRS (default: /etc/udev/rules.d /usr/lib/udev/rules.d /lib/udev/rules.d).

set -euo pipefail

APPLY=false
for arg in "$@"; do
    case "$arg" in
        --apply) APPLY=true ;;
        --help|-h) sed -n '3,/^set /{/^#/p}' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown argument: $arg (try --help)" >&2; exit 2 ;;
    esac
done

SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
UDEV_RULES_DIRS="${UDEV_RULES_DIRS:-/etc/udev/rules.d /usr/lib/udev/rules.d /lib/udev/rules.d}"
STAMP="$(date +%Y%m%d-%H%M%S)"
SERVICE=nvidia-persistenced.service
DROPIN_DIR="$SYSTEMD_DIR/$SERVICE.d"
DROPIN="$DROPIN_DIR/10-persistence-mode.conf"
LEGACY_UNIT=nvidia-persistence.service

say() { echo "  $*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

SUDO=""
if $APPLY && [[ $EUID -ne 0 ]]; then
    command -v sudo >/dev/null 2>&1 || die "--apply needs root or sudo"
    sudo -n true 2>/dev/null || die "--apply needs root or passwordless sudo"
    SUDO="sudo"
fi

command -v nvidia-smi >/dev/null 2>&1 || die "nvidia-smi not found: driver not installed or not loaded"
PERSISTENCED="$(command -v nvidia-persistenced || true)"
[[ -n "$PERSISTENCED" ]] || die "nvidia-persistenced not found: install nvidia-utils-<driver version>"

# Run as the packaged nvidia-persistenced user when it exists, else as root.
EXEC="$PERSISTENCED"
if getent passwd nvidia-persistenced >/dev/null 2>&1; then
    EXEC="$EXEC --user nvidia-persistenced"
fi
EXEC="$EXEC --persistence-mode --verbose"

# Does the driver package start the daemon at boot (udev rule -> systemd)?
UDEV_RULE=""
for d in $UDEV_RULES_DIRS; do
    for f in "$d"/*.rules; do
        [[ -f "$f" ]] || continue
        if grep -Eq 'SYSTEMD_WANTS.*nvidia-persistenced' "$f" 2>/dev/null; then UDEV_RULE=$f; break 2; fi
    done
done

WANT="# Installed by scripts/enable-gpu-persistence.sh. Re-run it to change; do not edit.
[Service]
ExecStart=
ExecStart=$EXEC"
if [[ -z "$UDEV_RULE" ]]; then
    # No udev rule to start it: make `systemctl enable` meaningful.
    WANT="$WANT

[Install]
WantedBy=multi-user.target"
fi

# Keep what is about to be replaced
backup_file() { # backup_file PATH: save PATH as PATH.bak-<time>
    $SUDO cp -p "$1" "$1.bak-$STAMP"
}

if $APPLY; then echo "Applying GPU persistence mode fix"; else echo "DRY RUN (no changes). Re-run with --apply to make them."; fi

# 1. Legacy custom unit
if [[ -e "$SYSTEMD_DIR/$LEGACY_UNIT" ]]; then
    say "remove legacy $LEGACY_UNIT (disable, delete unit file; saved as $SYSTEMD_DIR/$LEGACY_UNIT.bak-$STAMP)"
    if $APPLY; then
        backup_file "$SYSTEMD_DIR/$LEGACY_UNIT"
        $SUDO systemctl disable --now "$LEGACY_UNIT" 2>/dev/null || true
        $SUDO rm -f "$SYSTEMD_DIR/$LEGACY_UNIT"
    fi
else
    say "legacy $LEGACY_UNIT: not present"
fi

# 2. Drop-in
CHANGED=false
if [[ -f "$DROPIN" ]] && [[ "$(cat "$DROPIN")" == "$WANT" ]]; then
    say "drop-in $DROPIN: up to date"
else
    CHANGED=true
    if [[ -f "$DROPIN" ]]; then
        say "replace existing drop-in $DROPIN (old one saved as $DROPIN.bak-$STAMP):"
    else
        say "write drop-in $DROPIN:"
    fi
    sed 's/^/        /' <<<"$WANT"
    if $APPLY; then
        $SUDO install -d -m 755 "$DROPIN_DIR"
        if [[ -f "$DROPIN" ]]; then backup_file "$DROPIN"; fi
        printf '%s\n' "$WANT" | $SUDO tee "$DROPIN" >/dev/null
    fi
fi

# Anything else that sets ExecStart for the unit can silently beat our drop-in
# (drop-ins apply in file-name order, so e.g. override.conf sorts after 10-).
OVERRIDES=()
if [[ -f "$SYSTEMD_DIR/$SERVICE" ]]; then OVERRIDES+=("$SYSTEMD_DIR/$SERVICE"); fi
for f in "$DROPIN_DIR"/*.conf; do
    [[ -f "$f" && "$f" != "$DROPIN" ]] || continue
    if grep -Eq '^ExecStart=' "$f"; then OVERRIDES+=("$f"); fi
done
for f in ${OVERRIDES[@]+"${OVERRIDES[@]}"}; do
    echo "WARNING: $f sets ExecStart for $SERVICE and may override this fix; review or remove it." >&2
done

# 3. Boot start and (re)start now
# Restart (not just start) whenever the unit changed OR a GPU is still not in
# persistence mode: a daemon left over from the old unit keeps running with
# --no-persistence-mode until it is restarted.
gpu_states() { nvidia-smi --query-gpu=persistence_mode --format=csv,noheader; }
all_enabled() { [[ -n "$1" ]] && ! grep -qvi '^ *enabled *$' <<<"$1"; }
STATES="$(gpu_states)"
if $CHANGED || ! all_enabled "$STATES"; then ACTION=restart; else ACTION=start; fi
if [[ -n "$UDEV_RULE" ]]; then
    say "boot: $SERVICE is started by udev rule $UDEV_RULE (the packaged unit has no [Install]; nothing to enable)"
    ENABLE=false
else
    say "boot: no udev rule starts $SERVICE; the drop-in adds [Install] WantedBy=multi-user.target and the unit is enabled"
    ENABLE=true
fi
say "systemctl daemon-reload; $($ENABLE && echo "enable $SERVICE; ")$ACTION $SERVICE"
if $APPLY; then
    $SUDO systemctl daemon-reload
    if $ENABLE; then $SUDO systemctl enable "$SERVICE"; fi
    $SUDO systemctl "$ACTION" "$SERVICE"
fi

# 4. Verify
if $APPLY; then
    STATES="$(gpu_states)"
    if all_enabled "$STATES"; then
        if [[ -n "$UDEV_RULE" ]]; then BOOT="started at boot by $UDEV_RULE"; else BOOT="enabled at boot"; fi
        echo "OK: persistence mode Enabled on $(wc -l <<<"$STATES") GPU(s); $SERVICE $BOOT"
    else
        echo "FAILED: persistence mode is not Enabled on every GPU:" >&2
        echo "$STATES" >&2
        echo "Check: systemctl status $SERVICE; journalctl -u $SERVICE -b; systemctl cat $SERVICE" >&2
        exit 1
    fi
else
    echo "Current persistence_mode: $(gpu_states | paste -sd, -)"
fi
