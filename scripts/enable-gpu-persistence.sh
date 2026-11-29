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
# nothing. Environment (for tests): SYSTEMD_DIR (default /etc/systemd/system).

set -euo pipefail

APPLY=false
for arg in "$@"; do
    case "$arg" in
        --apply) APPLY=true ;;
        --help|-h) sed -n '3,19p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown argument: $arg (try --help)" >&2; exit 2 ;;
    esac
done

SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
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

WANT="# Installed by scripts/enable-gpu-persistence.sh. Re-run it to change; do not edit.
[Service]
ExecStart=
ExecStart=$EXEC"

if $APPLY; then echo "Applying GPU persistence mode fix"; else echo "DRY RUN (no changes). Re-run with --apply to make them."; fi

# 1. Legacy custom unit
if [[ -e "$SYSTEMD_DIR/$LEGACY_UNIT" ]]; then
    say "remove legacy $LEGACY_UNIT (disable, delete unit file)"
    if $APPLY; then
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
    say "write drop-in $DROPIN:"
    sed 's/^/        /' <<<"$WANT"
    if $APPLY; then
        $SUDO install -d -m 755 "$DROPIN_DIR"
        printf '%s\n' "$WANT" | $SUDO tee "$DROPIN" >/dev/null
    fi
fi

# 3. Enable and (re)start
if $CHANGED; then ACTION=restart; else ACTION=start; fi
say "systemctl daemon-reload; enable $SERVICE; $ACTION it"
if $APPLY; then
    $SUDO systemctl daemon-reload
    $SUDO systemctl enable "$SERVICE"
    $SUDO systemctl "$ACTION" "$SERVICE"
fi

# 4. Verify
if $APPLY; then
    STATES="$(nvidia-smi --query-gpu=persistence_mode --format=csv,noheader)"
    if [[ -n "$STATES" ]] && ! grep -qvi '^ *enabled *$' <<<"$STATES"; then
        echo "OK: persistence mode Enabled on $(wc -l <<<"$STATES") GPU(s); $SERVICE enabled at boot"
    else
        echo "FAILED: persistence mode is not Enabled on every GPU:" >&2
        echo "$STATES" >&2
        echo "Check: systemctl status $SERVICE; journalctl -u $SERVICE -b" >&2
        exit 1
    fi
else
    echo "Current persistence_mode: $(nvidia-smi --query-gpu=persistence_mode --format=csv,noheader | paste -sd, -)"
fi
