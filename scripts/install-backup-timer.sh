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
night. No backup is run now. The service waits for /data to be mounted.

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

# Print every value of KEY in an installed unit, one per line, without the spaces
# around it (systemd ignores them) or a Windows line end.
unit_values() { # FILE KEY
    local line key value
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ "$line" == *=* ]] || continue
        key="${line%%=*}"; value="${line#*=}"
        key="${key#"${key%%[![:space:]]*}"}"; key="${key%"${key##*[![:space:]]}"}"
        value="${value#"${value%%[![:space:]]*}"}"; value="${value%"${value##*[![:space:]]}"}"
        if [[ "$key" == "$2" ]]; then printf '%s\n' "$value"; fi
    done < "$1"
}
installed() { [[ -e "$1" || -L "$1" ]]; } # also a link that leads nowhere

# A setting that is not given keeps what is installed. If that cannot be read, stop:
# the default could move the backup or change what it saves without anyone noticing.
DEFAULT_ONCALENDAR="*-*-* 03:30:00"
# setup-systemd-service.sh wrote these two lines (and no mode) until 2026-11-26.
OLD_ONCALENDAR=$'daily\n*-*-* 02:00:00'
TIMER="$UNIT_DIR/$UNIT.timer"
SERVICE="$UNIT_DIR/$UNIT.service"
NOTES=()
UNREADABLE=()
if [[ -z "$ONCALENDAR" ]]; then
    if installed "$TIMER"; then
        ONCALENDAR="$(unit_values "$TIMER" OnCalendar)" || ONCALENDAR=""
        if [[ "$ONCALENDAR" == "$OLD_ONCALENDAR" ]]; then
            ONCALENDAR="$DEFAULT_ONCALENDAR"
            NOTES+=("replaced: the old setup's two backup times (00:00 and 02:00), now $ONCALENDAR")
        elif [[ -z "$ONCALENDAR" || "$ONCALENDAR" == *$'\n'* ]] \
            || ! systemd-analyze calendar "$ONCALENDAR" >/dev/null; then
            UNREADABLE+=("the backup time in $TIMER: give it with BACKUP_ONCALENDAR (default: $DEFAULT_ONCALENDAR)")
        else
            NOTES+=("kept as installed: time $ONCALENDAR (change it with BACKUP_ONCALENDAR)")
        fi
    else
        ONCALENDAR="$DEFAULT_ONCALENDAR"
        if installed "$SERVICE"; then NOTES+=("no $UNIT.timer was installed: default time $ONCALENDAR"); fi
    fi
fi
if [[ -z "$MODE" ]]; then
    if installed "$SERVICE"; then
        COMMAND="$(unit_values "$SERVICE" ExecStart)" || COMMAND=""
        if [[ "$COMMAND" != *$'\n'* && "$COMMAND" =~ /scripts/backup\.sh\"?([[:space:]]+(all|volumes|configs))?$ ]]; then
            MODE="${BASH_REMATCH[2]:-all}" # backup.sh without an argument backs up all
            NOTES+=("kept as installed: mode $MODE (change it with BACKUP_MODE)")
        else
            UNREADABLE+=("the backup mode in $SERVICE: give it with BACKUP_MODE (default: all)")
        fi
    else
        MODE=all
        if installed "$TIMER"; then NOTES+=("no $UNIT.service was installed: default mode $MODE"); fi
    fi
fi
if [[ ${#UNREADABLE[@]} -gt 0 ]]; then
    echo "nothing was changed. Cannot read:" >&2
    printf '  %s\n' "${UNREADABLE[@]}" >&2
    exit 1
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
# Not before the data disk is mounted: a backup of the empty folder looks like any other
RequiresMountsFor=/data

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

for note in ${NOTES[@]+"${NOTES[@]}"}; do echo "$note"; done
for d in "$TIMER.d" "$SERVICE.d"; do
    if [[ -d "$d" ]]; then echo "note: $d is not changed, and settings in it override these"; fi
done
echo "installed: $UNIT.timer ($ONCALENDAR) -> backup.sh $MODE in $PROJECT_DIR"
systemctl list-timers "$UNIT.timer" --no-pager
echo
echo "Run one now:   sudo systemctl start $UNIT.service   (follow: journalctl -fu $UNIT)"
echo "Last result:   systemctl status $UNIT.service"
