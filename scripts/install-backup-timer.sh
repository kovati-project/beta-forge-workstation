#!/usr/bin/env bash
# install-backup-timer.sh: run scripts/backup.sh every night via systemd.
#
# Installs ai-workstation-backup.service + .timer and enables the timer. It
# does not run a backup now: the first run is at the next scheduled time
# (or right after boot if that time was missed while the host was off).
#
#   sudo bash scripts/install-backup-timer.sh            # install / update
#   sudo bash scripts/install-backup-timer.sh --remove   # disable and delete
#
# Environment:
#   BACKUP_ONCALENDAR  systemd calendar spec      (default *-*-* 03:30:00)
#   BACKUP_MODE        backup.sh argument          (default all; never models)
# A setting that is not given keeps its installed value; the defaults are for the
# first install.
#
# Runs as root: /data/backups is root-owned, earlier manual runs left root-owned
# run directories that retention must be able to prune, and some volumes are
# root-only. backup.sh does not stop or restart any container, so a run does
# not touch vLLM.

set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: sudo bash scripts/install-backup-timer.sh [--remove] [-h|--help]

Installs or updates ai-workstation-backup.service and .timer in
/etc/systemd/system and enables the timer, which runs scripts/backup.sh every
night. No backup is run now.

  --remove  disable the timer and delete both units

Environment (with sudo, write them after it: sudo BACKUP_MODE=configs bash ...):
  BACKUP_ONCALENDAR  systemd calendar time (first install: *-*-* 03:30:00)
  BACKUP_MODE        all, volumes or configs (first install: all)
A setting that is not given keeps its installed value.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
help_arg "$@"
REMOVE=false
if [[ "${1-}" == --remove ]]; then REMOVE=true; shift; fi
[ $# -eq 0 ] || usage_error "unknown argument: $1"

if [[ $EUID -ne 0 ]]; then
    echo "run as root: sudo bash $0" >&2
    exit 1
fi

UNIT=ai-workstation-backup
UNIT_DIR=/etc/systemd/system
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ONCALENDAR="${BACKUP_ONCALENDAR:-}"
MODE="${BACKUP_MODE:-}"

if [[ "$REMOVE" == true ]]; then
    systemctl disable --now "$UNIT.timer" 2>/dev/null || true
    rm -f "$UNIT_DIR/$UNIT.service" "$UNIT_DIR/$UNIT.timer"
    systemctl daemon-reload
    echo "removed $UNIT.timer and $UNIT.service"
    exit 0
fi

# Print the value of KEY= in an installed unit. Fails unless there is exactly one.
unit_value() { # FILE KEY
    local line value="" count=0
    while IFS= read -r line || [[ -n "$line" ]]; do
        if [[ "$line" == "$2="* ]]; then value="${line#*=}"; count=$((count + 1)); fi
    done < "$1"
    [[ $count -eq 1 && -n "$value" ]] || return 1
    printf '%s\n' "$value"
}

# A setting that is not given keeps what is installed. If that cannot be read, stop:
# the default could move the backup or change what it saves without anyone noticing.
KEPT=()
if [[ -z "$ONCALENDAR" ]]; then
    if [[ -e "$UNIT_DIR/$UNIT.timer" ]]; then
        if ! ONCALENDAR="$(unit_value "$UNIT_DIR/$UNIT.timer" OnCalendar)" \
            || ! systemd-analyze calendar "$ONCALENDAR" >/dev/null; then
            echo "cannot read the backup time from $UNIT_DIR/$UNIT.timer; give it with BACKUP_ONCALENDAR (default: *-*-* 03:30:00)" >&2
            exit 1
        fi
        KEPT+=("time $ONCALENDAR (change it with BACKUP_ONCALENDAR)")
    else
        ONCALENDAR="*-*-* 03:30:00"
    fi
fi
if [[ -z "$MODE" ]]; then
    if [[ -e "$UNIT_DIR/$UNIT.service" ]]; then
        MODE="$(unit_value "$UNIT_DIR/$UNIT.service" ExecStart)" || MODE=""
        MODE="${MODE##* }"
        case "$MODE" in
            all|volumes|configs) ;;
            *)
                echo "cannot read the backup mode from $UNIT_DIR/$UNIT.service; give it with BACKUP_MODE (default: all)" >&2
                exit 1 ;;
        esac
        KEPT+=("mode $MODE (change it with BACKUP_MODE)")
    else
        MODE=all
    fi
fi

case "$MODE" in
    all|volumes|configs) ;;
    *) echo "BACKUP_MODE must be all, volumes or configs (got '$MODE')" >&2; exit 1 ;;
esac
[[ -f "$PROJECT_DIR/scripts/backup.sh" ]] || { echo "no scripts/backup.sh under $PROJECT_DIR" >&2; exit 1; }
systemd-analyze calendar "$ONCALENDAR" >/dev/null || { echo "invalid BACKUP_ONCALENDAR: $ONCALENDAR" >&2; exit 1; }

cat > "$UNIT_DIR/$UNIT.service" <<EOF
# Installed by scripts/install-backup-timer.sh. Re-run it to change; do not edit.
[Unit]
Description=AI Workstation nightly backup (scripts/backup.sh $MODE)
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=$PROJECT_DIR
ExecStart=/usr/bin/bash "$PROJECT_DIR/scripts/backup.sh" $MODE
Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=7
TimeoutStartSec=6h
StandardOutput=journal
StandardError=journal
StandardInput=null
EOF

# No Requires=/Wants= on the service here: a timer that requires its service
# starts it as soon as the timer itself starts (on enable and on every boot).
cat > "$UNIT_DIR/$UNIT.timer" <<EOF
# Installed by scripts/install-backup-timer.sh. Re-run it to change; do not edit.
[Unit]
Description=Run the AI Workstation backup nightly

[Timer]
OnCalendar=$ONCALENDAR
RandomizedDelaySec=10min
Persistent=true
Unit=$UNIT.service

[Install]
WantedBy=timers.target
EOF

chmod 644 "$UNIT_DIR/$UNIT.service" "$UNIT_DIR/$UNIT.timer"
systemd-analyze verify "$UNIT_DIR/$UNIT.service" "$UNIT_DIR/$UNIT.timer"
systemctl daemon-reload
systemctl enable --now "$UNIT.timer"

for kept in ${KEPT[@]+"${KEPT[@]}"}; do echo "kept as installed: $kept"; done
echo "installed: $UNIT.timer ($ONCALENDAR) -> backup.sh $MODE in $PROJECT_DIR"
systemctl list-timers "$UNIT.timer" --no-pager
echo
echo "Run one now:   sudo systemctl start $UNIT.service   (follow: journalctl -fu $UNIT)"
echo "Last result:   systemctl status $UNIT.service"
