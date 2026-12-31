#!/usr/bin/env bash
# Stub tests for scripts/install-backup-timer.sh. A copy of the script runs with
# /etc/systemd/system replaced by a temp directory and the root check reading
# TEST_EUID. systemctl, systemd-analyze and sudo are stubs, and PATH holds only
# them and links to the few tools used. No root and no systemd needed.
#
# `known_gap` asserts what the script should do and does not yet: it passes while
# the gap is there and fails once it is closed (then make it a `check`).
#
# What this can NOT prove: that systemd accepts the units (only the stubs see them).
#
# Usage: bash scripts/tests/test-install-backup-timer.sh   (exit 0 = all passed)

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; sed 's/^/       /' <<<"${OUT:-}" | tail -12; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
known_gap() { # known_gap <description> <command...>
    local desc=$1
    shift
    if "$@"; then fail "known gap now passes, make it a check: $desc"; else pass "known gap: $desc"; fi
}
says()  { grep -qF -- "$1" <<<"$OUT"; }
lacks() { ! says "$1"; }
called() { grep -qxF -- "$1" "$WORK/log"; }
not_called() { ! grep -qF -- "$1" "$WORK/log"; }
line_in() { grep -qxF -- "$2" "$1"; } # FILE LINE
no_units() { [ -z "$(ls -A "$UNITS")" ]; }
untouched() { no_units && [ ! -s "$WORK/log" ]; }

STUB="$WORK/bin"
TOOLS="$WORK/tools"
UNITS="$WORK/units"
PROJ="$WORK/checkout"
mkdir -p "$STUB" "$TOOLS" "$UNITS" "$PROJ/scripts/lib" "$WORK/home"
for t in bash env cat chmod rm dirname printf; do
    ln -s "$(command -v "$t")" "$TOOLS/$t"
done

# The script as shipped, but for the unit directory and the source of the user id.
SCRIPT="$PROJ/scripts/install-backup-timer.sh"
sed -e "s|^UNIT_DIR=/etc/systemd/system\$|UNIT_DIR=\"$UNITS\"|" -e "s|/etc/systemd/system|the unit directory|g" \
    -e 's|\$EUID -ne 0|${TEST_EUID:-0} -ne 0|' "$REPO/scripts/install-backup-timer.sh" > "$SCRIPT"
if grep -qF /etc/systemd "$SCRIPT" || ! grep -qF "UNIT_DIR=\"$UNITS\"" "$SCRIPT" || ! grep -qF 'TEST_EUID' "$SCRIPT"; then
    echo "FAIL could not redirect the script away from /etc; not running it" >&2
    exit 1
fi
cp "$REPO/scripts/lib/args.sh" "$PROJ/scripts/lib/"
echo "exit 0" > "$PROJ/scripts/backup.sh"

# STUB_FAIL="<verb>": that systemctl or systemd-analyze verb exits 1.
cat > "$STUB/systemctl" <<'EOF'
#!/usr/bin/env bash
echo "systemctl $*" >> "$STUB_LOG"
case "$*" in
    "disable --now ai-workstation-backup.timer" | daemon-reload | \
    "enable --now ai-workstation-backup.timer" | \
    "list-timers ai-workstation-backup.timer --no-pager") ;;
    *) echo "stub systemctl: unexpected: $*" >&2; exit 99 ;;
esac
if [ "${STUB_FAIL:-}" = "$1" ]; then echo "stub systemctl: $1 failed" >&2; exit 1; fi
EOF
# A calendar time containing "nonsense" is invalid.
cat > "$STUB/systemd-analyze" <<'EOF'
#!/usr/bin/env bash
echo "systemd-analyze $*" >> "$STUB_LOG"
case "$1" in
    calendar) [ $# -eq 2 ] || exit 99; [[ "$2" != *nonsense* ]] || exit 1 ;;
    verify) { [ $# -eq 3 ] && [ -f "$2" ] && [ -f "$3" ]; } || { echo "stub verify: no such unit" >&2; exit 99; } ;;
    *) echo "stub systemd-analyze: unexpected: $*" >&2; exit 99 ;;
esac
if [ "${STUB_FAIL:-}" = "$1" ]; then echo "stub systemd-analyze: $1 failed" >&2; exit 1; fi
EOF
printf '#!/usr/bin/env bash\necho "stub sudo: unexpected: $*" >&2\nexit 99\n' > "$STUB/sudo"
chmod +x "$STUB/systemctl" "$STUB/systemd-analyze" "$STUB/sudo"

run() { # [VAR=value...] [-- ARGS...]; SCRIPT chooses the copy
    local vars=()
    while [ $# -gt 0 ] && [ "$1" != -- ]; do vars+=("$1"); shift; done
    [ $# -eq 0 ] || shift
    : > "$WORK/log"
    OUT=$(umask 077; env -i PATH="$STUB:$TOOLS" HOME="$WORK/home" STUB_LOG="$WORK/log" \
        "${vars[@]}" bash "$SCRIPT" "$@" 2>&1)
    RC=$?
}
clear_units() { rm -rf "$UNITS"; mkdir -p "$UNITS"; }

SVC="$UNITS/ai-workstation-backup.service"
TMR="$UNITS/ai-workstation-backup.timer"

echo "install"
run
check "exit 0" [ "$RC" -eq 0 ]
check "the service runs backup.sh of this checkout, all" \
    line_in "$SVC" "ExecStart=/usr/bin/bash \"$PROJ/scripts/backup.sh\" all"
check "...in the checkout" line_in "$SVC" "WorkingDirectory=$PROJ"
check "...once per start" line_in "$SVC" "Type=oneshot"
check "...after Docker" line_in "$SVC" "After=docker.service"
check "...and with it" line_in "$SVC" "Requires=docker.service"
# shellcheck disable=SC2016  # expanded when the check runs
check "...not before the data disk is mounted" \
    eval 'sed -n "/^\[Unit\]/,/^\[Service\]/p" "$SVC" | grep -qx "RequiresMountsFor=/data"'
check "nightly at 03:30 by default" line_in "$TMR" "OnCalendar=*-*-* 03:30:00"
check "a missed run is caught up" line_in "$TMR" "Persistent=true"
check "the timer starts that service" line_in "$TMR" "Unit=ai-workstation-backup.service"
check "...and is wanted by timers.target" line_in "$TMR" "WantedBy=timers.target"
check "the timer does not require the service (that would run a backup now)" \
    eval '! grep -qE "^(Requires|Wants|BindsTo)=" "$TMR"'
check "units are mode 644 whatever the umask" [ "$(stat -c %a "$SVC" "$TMR" | tr '\n' ' ')" = "644 644 " ]
check "verified, reloaded, then enabled" [ "$(grep -vE 'calendar|list-timers' "$WORK/log")" = \
    "systemd-analyze verify $SVC $TMR
systemctl daemon-reload
systemctl enable --now ai-workstation-backup.timer" ]
check "no backup is started" not_called "systemctl start"
check "says what was installed" says "installed: ai-workstation-backup.timer (*-*-* 03:30:00) -> backup.sh all"

run BACKUP_MODE=configs "BACKUP_ONCALENDAR=Sun *-*-* 01:00:00"
check "update: exit 0" [ "$RC" -eq 0 ]
check "...new mode" line_in "$SVC" "ExecStart=/usr/bin/bash \"$PROJ/scripts/backup.sh\" configs"
check "...new time" line_in "$TMR" "OnCalendar=Sun *-*-* 01:00:00"
check "...the time was checked as one argument" called "systemd-analyze calendar Sun *-*-* 01:00:00"
run BACKUP_MODE=volumes
check "volumes is accepted" line_in "$SVC" "ExecStart=/usr/bin/bash \"$PROJ/scripts/backup.sh\" volumes"

echo "a run without the settings keeps what is installed"
MODE_LINE="ExecStart=/usr/bin/bash \"$PROJ/scripts/backup.sh\""
clear_units
run
check "first install: nothing is reported as kept" lacks "kept as installed"
run BACKUP_MODE=configs "BACKUP_ONCALENDAR=Sun *-*-* 01:00:00"
check "both given: nothing is reported as kept" lacks "kept as installed"
run
check "exit 0" [ "$RC" -eq 0 ]
check "the time stays" line_in "$TMR" "OnCalendar=Sun *-*-* 01:00:00"
check "...and is reported" says "kept as installed: time Sun *-*-* 01:00:00 (change it with BACKUP_ONCALENDAR)"
check "the mode stays" line_in "$SVC" "$MODE_LINE configs"
check "...and is reported" says "kept as installed: mode configs (change it with BACKUP_MODE)"
run "BACKUP_ONCALENDAR=*-*-* 04:00:00"
check "a new time only: the time changes" line_in "$TMR" "OnCalendar=*-*-* 04:00:00"
check "...the mode stays" line_in "$SVC" "$MODE_LINE configs"
check "...only the mode is reported" eval 'says "kept as installed: mode configs" && lacks "installed: time"'
run BACKUP_MODE=all
check "a new mode only: the mode changes" line_in "$SVC" "$MODE_LINE all"
check "...the time stays" line_in "$TMR" "OnCalendar=*-*-* 04:00:00"
run BACKUP_ONCALENDAR= BACKUP_MODE=
check "empty settings count as not given" line_in "$TMR" "OnCalendar=*-*-* 04:00:00"
run -- --remove
run
check "after --remove: the default time" line_in "$TMR" "OnCalendar=*-*-* 03:30:00"
check "...and mode" line_in "$SVC" "$MODE_LINE all"

echo "an installed value that cannot be read"
TWO=$'[Timer]\nOnCalendar=*-*-* 01:00:00\nOnCalendar=*-*-* 13:00:00'
for timer in "" "[Timer]" "OnCalendar=" "OnCalendar=nonsense" "$TWO"; do
    clear_units
    printf '%s\n' "$timer" > "$TMR"
    run
    check "timer '${timer//$'\n'/ | }': exit 1" [ "$RC" -eq 1 ]
    check "...says what to give" says "give it with BACKUP_ONCALENDAR"
    check "...the timer is unchanged" [ "$(cat "$TMR")" = "$timer" ]
    check "...no service written, systemd not touched" eval '[ ! -e "$SVC" ] && not_called systemctl'
done
run "BACKUP_ONCALENDAR=*-*-* 05:00:00"
check "with the time given it installs" eval '[ "$RC" -eq 0 ] && line_in "$TMR" "OnCalendar=*-*-* 05:00:00"'
for command in "/usr/bin/bash /opt/mine.sh" "/opt/mine.sh --dest /x all" "/repo/scripts/backup.sh models"; do
    echo "ExecStart=$command" > "$SVC"
    run
    check "a service that runs '$command': exit 1" [ "$RC" -eq 1 ]
    check "...says what to give" says "give it with BACKUP_MODE"
    check "...the service is unchanged" [ "$(cat "$SVC")" = "ExecStart=$command" ]
    check "...systemd not touched" not_called systemctl
done
echo "OnCalendar=nonsense" > "$TMR"
run
check "both unreadable: one message names both" eval 'says "with BACKUP_ONCALENDAR" && says "with BACKUP_MODE"'
echo "OnCalendar=*-*-* 05:00:00" > "$TMR"
run BACKUP_MODE=volumes
check "with the mode given it installs" eval '[ "$RC" -eq 0 ] && line_in "$SVC" "$MODE_LINE volumes"'

echo "units that this version did not write"
clear_units
printf '[Timer]\nOnCalendar=daily\nOnCalendar=*-*-* 02:00:00\n' > "$TMR"
printf '[Service]\nExecStart=/repo/scripts/backup.sh\n' > "$SVC"
run
check "the old setup's units: exit 0" [ "$RC" -eq 0 ]
check "...get the default time" line_in "$TMR" "OnCalendar=*-*-* 03:30:00"
check "...and say so" says "replaced: the old setup's two backup times (00:00 and 02:00), now *-*-* 03:30:00"
check "...no mode means all" line_in "$SVC" "$MODE_LINE all"
printf '[Timer]\r\nOnCalendar = *-*-* 01:00:00 \r\n' > "$TMR"
printf ' ExecStart = /usr/bin/bash /repo/scripts/backup.sh configs \r\n' > "$SVC"
run
check "spaces and Windows line ends: the time is kept" line_in "$TMR" "OnCalendar=*-*-* 01:00:00"
check "...and the mode" line_in "$SVC" "$MODE_LINE configs"
rm "$SVC"
run
check "no service: the default mode is reported" says "no ai-workstation-backup.service was installed: default mode all"
rm "$TMR"
run
check "no timer: the default time is reported" says "no ai-workstation-backup.timer was installed: default time *-*-* 03:30:00"
check "no drop-in: not mentioned" lacks "override these"
mkdir "$TMR.d"
run
check "a drop-in folder is mentioned" says "$TMR.d is not changed, and settings in it override these"
rmdir "$TMR.d"
rm "$TMR"; ln -s "$WORK/nowhere" "$TMR"
run
check "a timer link that leads nowhere: exit 1" [ "$RC" -eq 1 ]
check "...says what to give" says "give it with BACKUP_ONCALENDAR"

echo "refused before anything is written"
clear_units
for mode in models ALL "all --x"; do
    run "BACKUP_MODE=$mode"
    check "BACKUP_MODE '$mode': exit 1" [ "$RC" -eq 1 ]
    check "...nothing written or called" untouched
done
run BACKUP_ONCALENDAR=nonsense
check "an invalid calendar time: exit 1" [ "$RC" -eq 1 ]
check "...says which" says "invalid BACKUP_ONCALENDAR: nonsense"
check "...nothing written" no_units
check "...systemd not touched" not_called systemctl
mv "$PROJ/scripts/backup.sh" "$WORK/backup.sh.away"
run
check "no backup.sh in the checkout: exit 1" [ "$RC" -eq 1 ]
check "...nothing written or called" untouched
mv "$WORK/backup.sh.away" "$PROJ/scripts/backup.sh"
run TEST_EUID=1000
check "not root: exit 1" [ "$RC" -eq 1 ]
check "...says to use sudo" says "run as root: sudo bash"
check "...nothing written or called" untouched
for args in "--remvoe" "--remove extra" "extra"; do
    # shellcheck disable=SC2086
    run -- $args
    check "arguments '$args': exit 2" [ "$RC" -eq 2 ]
    check "...nothing written or called" untouched
done
run -- --help
check "--help: exit 0" [ "$RC" -eq 0 ]
check "...prints the usage" says "Usage:"
check "...nothing written or called" untouched

echo "partial failures"
run STUB_FAIL=verify
check "units that do not verify: exit is not 0" [ "$RC" -ne 0 ]
check "...not loaded, not enabled" not_called systemctl
check "...no success message" lacks "installed:"
run STUB_FAIL=daemon-reload
check "daemon-reload fails: exit is not 0" [ "$RC" -ne 0 ]
check "...not enabled" not_called "enable --now"
check "...no success message" lacks "installed:"
run STUB_FAIL=enable
check "enable fails: exit is not 0" [ "$RC" -ne 0 ]
check "...no success message" lacks "installed:"

clear_units
run
before=$(cat "$TMR")
run STUB_FAIL=verify "BACKUP_ONCALENDAR=*-*-* 12:00:00"
known_gap "a failed update leaves the units that were installed" [ "$(cat "$TMR")" = "$before" ]

echo "--remove"
run
echo other > "$UNITS/other.service"
run BACKUP_MODE=junk -- --remove
check "exit 0 (the install settings are not looked at)" [ "$RC" -eq 0 ]
check "the service is deleted" [ ! -e "$SVC" ]
check "the timer is deleted" [ ! -e "$TMR" ]
check "...and no other unit" [ -e "$UNITS/other.service" ]
check "disabled first, then reloaded" [ "$(cat "$WORK/log")" = \
    "systemctl disable --now ai-workstation-backup.timer
systemctl daemon-reload" ]
check "says so" says "removed ai-workstation-backup.timer"
run STUB_FAIL=disable -- --remove
check "nothing installed (disable fails): still exit 0" [ "$RC" -eq 0 ]
run STUB_FAIL=daemon-reload -- --remove
check "daemon-reload fails: exit is not 0" [ "$RC" -ne 0 ]
check "...no success message" lacks "removed "
run
run TEST_EUID=1000 -- --remove
check "not root: exit 1" [ "$RC" -eq 1 ]
check "...the units stay" eval '[ -e "$SVC" ] && [ -e "$TMR" ] && [ ! -s "$WORK/log" ]'

echo "a checkout path with a space"
SPACED="$WORK/my checkout"
cp -R "$PROJ" "$SPACED"
clear_units
SCRIPT="$SPACED/scripts/install-backup-timer.sh"
run
check "exit 0" [ "$RC" -eq 0 ]
check "WorkingDirectory is the whole path" line_in "$SVC" "WorkingDirectory=$SPACED"
# systemd splits ExecStart= into words; quotes and backslashes keep one together, as for xargs.
second_word() { sed -n 's/^ExecStart=//p' "$SVC" | xargs printf '%s\n' | sed -n 2p; }
check "the ExecStart line was read" [ -n "$(second_word)" ]
check "ExecStart passes backup.sh to bash as one argument" [ "$(second_word)" = "$SPACED/scripts/backup.sh" ]
run BACKUP_MODE=volumes
run
check "the mode is kept there too" line_in "$SVC" "ExecStart=/usr/bin/bash \"$SPACED/scripts/backup.sh\" volumes"

echo
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
