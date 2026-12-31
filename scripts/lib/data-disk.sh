#!/usr/bin/env bash
# Shared helper: is the storage root on the data disk that this machine expects?
#
# A data disk that is missing, or mounted late, leaves an empty folder in its place:
# containers start on it, and a backup of it looks like any other. start-all.sh,
# backup.sh and healthcheck.sh ask here first; mark-data-disk.sh sets it up.
#
# The marker, <root>/ai-workstation-data-disk, holds an id and lies on the disk.
# The record, scripts/.data-disk (not tracked), has a line "<id> <root>" and lies in
# the checkout, off the disk. Only the record says that this machine has a marker to
# look for, so without one nothing is checked and nothing stops. It is in no backup and
# in no new clone: a restore onto a new machine is never stopped by an old record. It
# stays when the checkout moves to an older commit. It lies in the checkout and not in
# /etc because a backup started from the UI runs backup.sh in a container that sees
# the checkout and the storage root, nothing else of the host.
#
# data_disk_check ROOT [rw]
#     Returns 1 when the caller must not go on, else 0. rw: a ROOT that is mounted
#     read-only counts as that too. Sets DATA_DISK_STATE:
#       ok      the marker is there and is the recorded one
#       bad     it is not (no marker, another one, no answer, read error, read-only)
#       unset   nothing is recorded for ROOT
#       unsure  this user cannot tell (permissions): a warning, not a stop
#     and DATA_DISK_SAYS, one sentence for the person. It is empty for ok, for an
#     unset where no disk could be missing (data_disk_expected), and for an unset
#     that a script above this one has said already (start-all.sh runs
#     healthcheck.sh).
#
# DATA_DISK_TIMEOUT: seconds the disk has to answer (default 10).

DATA_DISK_MARKER=ai-workstation-data-disk
DATA_DISK_RECORD="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.data-disk"
DATA_DISK_STATE="" DATA_DISK_SAYS=""   # set by data_disk_check

# data_disk_root DIR: DIR as it is recorded, without a slash at the end
data_disk_root() {
    local root=$1
    while [[ "$root" == ?*/ ]]; do root=${root%/}; done
    printf '%s\n' "$root"
}

# data_disk_limit: the seconds the disk has to answer
data_disk_limit() {
    local limit=${DATA_DISK_TIMEOUT:-10}
    [[ "$limit" =~ ^[1-9][0-9]*$ ]] || limit=10
    printf '%s\n' "$limit"
}

# data_disk_run CMD...: with a time limit, as a disk that hangs must not hold the caller
data_disk_run() {
    timeout --foreground -k 2 "$(data_disk_limit)" "$@"
}

# data_disk_expected ROOT: could a disk be missing here? No only when findmnt says that
# ROOT lies on the disk of / and /etc/fstab has no line for it.
data_disk_expected() {
    local on
    data_disk_run findmnt --fstab -n --mountpoint "$1" >/dev/null 2>&1 && return 0
    on=$(data_disk_run findmnt -n -o TARGET -T "$1" 2>/dev/null) || return 0
    [ "$on" != / ]
}

# data_disk_recorded ROOT: the id recorded for ROOT, nothing when there is none
data_disk_recorded() {
    local id root
    [ -f "$DATA_DISK_RECORD" ] && [ -r "$DATA_DISK_RECORD" ] || return 0
    while read -r id root; do
        if [ "$root" = "$1" ]; then printf '%s\n' "$id"; return 0; fi
    done < "$DATA_DISK_RECORD"
}

# data_disk_hint ROOT: the one line for a machine that has set no marker
data_disk_hint() {
    local arg=""
    [ "$1" = /data ] || arg=" $1"
    printf 'Data disk: no marker is set for %s, so a missing or unmounted disk would go unnoticed. Set one: bash scripts/mark-data-disk.sh%s\n' "$1" "$arg"
}

data_disk_check() {
    local root want got options rc=0 marker again
    root=$(data_disk_root "$1")
    marker=$root/$DATA_DISK_MARKER
    DATA_DISK_STATE=unsure DATA_DISK_SAYS=""

    if [ -e "$DATA_DISK_RECORD" ] && [ ! -r "$DATA_DISK_RECORD" ]; then
        DATA_DISK_SAYS="Data disk not checked: this user cannot read $DATA_DISK_RECORD (sudo chmod 644 $DATA_DISK_RECORD)."
        return 0
    fi
    want=$(data_disk_recorded "$root")
    if [ -z "$want" ]; then
        DATA_DISK_STATE="unset"
        if [ "${DATA_DISK_HINTED:-}" != "$root" ] && data_disk_expected "$root"; then
            export DATA_DISK_HINTED="$root"
            DATA_DISK_SAYS=$(data_disk_hint "$root")
        fi
        return 0
    fi

    again="If the disk was replaced on purpose: bash scripts/mark-data-disk.sh"
    [ "$root" = /data ] || again="$again $root"
    got=$(data_disk_run cat -- "$marker" 2>/dev/null) || rc=$?
    DATA_DISK_STATE=bad
    if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
        DATA_DISK_SAYS="$root did not answer in time: the data disk may be hanging (check: sudo dmesg)."
    elif [ "$rc" -ne 0 ] && [ -d "$root" ] && [ ! -x "$root" ]; then
        DATA_DISK_STATE=unsure
        DATA_DISK_SAYS="Data disk not checked: this user cannot open $root (sudo chmod 755 $root)."
    elif [ "$rc" -ne 0 ] && [ -e "$marker" ] && [ ! -r "$marker" ]; then
        DATA_DISK_STATE=unsure
        DATA_DISK_SAYS="Data disk not checked: this user cannot read $marker (sudo chmod 644 $marker)."
    elif [ "$rc" -ne 0 ] && [ -e "$marker" ]; then
        DATA_DISK_SAYS="The data-disk marker $marker cannot be read: check the data disk (sudo dmesg)."
    elif [ "$rc" -ne 0 ]; then
        DATA_DISK_SAYS="$root does not hold this machine's data-disk marker: the data disk is not mounted, or this is not it (check: findmnt $root). $again"
    elif [ "${got//[[:space:]]/}" != "$want" ]; then
        DATA_DISK_SAYS="$root holds the marker of another disk, not of this machine's data disk (check: findmnt $root). $again"
    else
        DATA_DISK_STATE=ok
        if [ "${2:-}" = rw ]; then
            options=$(data_disk_run findmnt -n -o OPTIONS -T "$root" 2>/dev/null) || options=""
            if [[ ",$options," == *,ro,* ]]; then
                DATA_DISK_STATE=bad
                DATA_DISK_SAYS="$root is mounted read-only, as a disk with errors often is, so nothing can be saved on it (check: sudo dmesg)."
            fi
        fi
    fi
    [ "$DATA_DISK_STATE" != bad ]
}
