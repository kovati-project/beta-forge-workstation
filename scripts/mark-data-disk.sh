#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Marks the data disk and records in this checkout that the machine has a marker to
# look for (scripts/lib/data-disk.sh says what checks it, and why the two places).
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/mark-data-disk.sh [--yes] [--new-disk] [DIR] [-h|--help]

Shows what is in DIR (default: $STORAGE_ROOT, else /data) and asks, then writes
the data-disk marker DIR/ai-workstation-data-disk (with sudo) and records it in
scripts/.data-disk. From then on start-all.sh starts nothing, backup.sh makes no
backup and healthcheck.sh fails when DIR does not hold that marker, as when the
disk is not mounted. Safe to run again: a marker that is on the disk is kept.

Run it while the data disk is mounted, and again after you replace the disk.

  --yes       do not ask
  --new-disk  never asks: marks DIR only when it is a disk of its own, holds no
              file, has no marker and none is recorded for it; else it changes
              nothing and exits 0. setup-storage.sh uses this.

To stop checking, delete scripts/.data-disk (the marker file may stay).

Exit: 0 marked, or nothing to do; 1 not marked; 2 bad usage.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
help_arg "$@"
YES=false
NEW_DISK=false
if [[ "${1-}" == --yes ]]; then YES=true; shift; fi
if [[ "${1-}" == --new-disk ]]; then NEW_DISK=true; shift; fi
[[ "${1-}" != -* ]] || usage_error "unknown argument: $1"
[ $# -le 1 ] || usage_error "unknown argument: $2"
SCRIPTS="$(dirname "${BASH_SOURCE[0]}")"
# shellcheck source=lib/data-disk.sh
source "$SCRIPTS/lib/data-disk.sh"

ROOT=$(data_disk_root "${1:-${STORAGE_ROOT:-/data}}")
[[ "$ROOT" == /* ]] || usage_error "DIR must be a full path, got '$ROOT'"
MARKER=$ROOT/$DATA_DISK_MARKER

die() { echo "ERROR: $*" >&2; exit 1; }
# the time limit inside sudo: typing a password must not count against it
as_root() { sudo timeout --foreground -k 2 "$(data_disk_limit)" "$@"; }

RECORDED=$(data_disk_recorded "$ROOT")
# --new-disk runs inside a setup script: silent for a machine that has set one
if $NEW_DISK && [ -n "$RECORDED" ]; then exit 0; fi

[ -d "$ROOT" ] || die "$ROOT is not a folder: mount the data disk first"
# else a marker that is there would look absent and be written over
[ -x "$ROOT" ] || die "this user cannot open $ROOT (sudo chmod 755 $ROOT)"
# else the marker would be written, as root, to wherever the link points
[ ! -L "$MARKER" ] || die "$MARKER is a link: remove it, then run this again"
if [ -e "$DATA_DISK_RECORD" ] && [ ! -r "$DATA_DISK_RECORD" ]; then
    die "cannot read $DATA_DISK_RECORD (sudo chmod 644 $DATA_DISK_RECORD)"
fi

# Is ROOT itself a mount point (a disk of its own)?
MOUNTED=$(data_disk_run findmnt -n -o SOURCE --mountpoint "$ROOT" 2>/dev/null) || MOUNTED=""

# The id on the disk, "" when there is no marker. As root only if it must be.
FOUND=""
if [ -e "$MARKER" ]; then
    FOUND=$(data_disk_run cat -- "$MARKER" 2>/dev/null) \
        || FOUND=$(as_root cat -- "$MARKER") \
        || die "cannot read $MARKER: check the data disk (sudo dmesg)"
    FOUND=${FOUND//[[:space:]]/}
    [[ "$FOUND" =~ ^[A-Za-z0-9-]*$ ]] || FOUND=""    # not an id: written anew
fi

if $NEW_DISK; then
    # Empty folders and lost+found are all that a disk may hold to count as new
    files=""
    if [ -n "$MOUNTED" ] && [ ! -e "$MARKER" ]; then
        files=$(as_root find "$ROOT" -mindepth 1 -name lost+found -prune -o ! -type d -print -quit) \
            || files=unknown
    fi
    if [ -z "$MOUNTED" ] || [ -e "$MARKER" ] || [ -n "$files" ]; then
        data_disk_hint "$ROOT"
        exit 0
    fi
    YES=true
fi

echo "Storage root: $ROOT"
if [ -n "$MOUNTED" ]; then
    echo "  Disk:       $MOUNTED, mounted at $ROOT"
else
    on=$(data_disk_run findmnt -n -o TARGET -T "$ROOT" 2>/dev/null) || on=""
    echo "  Disk:       none of its own: it lies on the disk mounted at ${on:-?}"
fi
size=$(data_disk_run df -Ph "$ROOT" 2>/dev/null | awk 'NR==2 {print $3 " used of " $2}') || size=""
echo "  Size:       ${size:-unknown}"
entries=$(data_disk_run ls -A "$ROOT" 2>/dev/null) || entries="(cannot list)"
count=$(printf '%s' "$entries" | grep -c '' || true)
names=$(printf '%s\n' "$entries" | head -n 20 | tr '\n' ' ')
if [ "$count" -eq 0 ]; then names="nothing"; fi
if [ "$count" -gt 20 ]; then names="$names... ($count in all)"; fi
echo "  Holds:      $names"
if [ -n "$FOUND" ]; then echo "  Marker:     $FOUND"; else echo "  Marker:     none"; fi
if [ -n "$RECORDED" ]; then echo "  Expected:   $RECORDED"; else echo "  Expected:   none recorded yet"; fi

if [ -n "$RECORDED" ] && [ "$RECORDED" = "$FOUND" ]; then
    echo "Already set: this is the data disk this machine expects. Nothing changed."
    exit 0
fi
if [ -n "$RECORDED" ]; then
    echo "WARNING: this machine expects another marker. Go on only if this is the new data disk."
fi
if [ -z "$MOUNTED" ] && ! data_disk_expected "$ROOT"; then
    echo "Note: $ROOT is a folder on the system disk: it cannot go missing, and gains almost nothing from a marker."
fi
if [ -z "$MOUNTED" ]; then
    echo "WARNING: if $ROOT should be a disk of its own, it is NOT mounted now: answer no, mount it, run this again."
fi
if ! $YES; then
    reply=""
    read -r -p "Mark this as the data disk of this machine? [y/N] " reply || echo ""
    [[ "$reply" == [yY] || "$reply" == [yY][eE][sS] ]] || { echo "Nothing changed."; exit 1; }
fi

ID=$FOUND
if [ -z "$ID" ]; then
    ID=$(cat /proc/sys/kernel/random/uuid)
    printf '%s\n' "$ID" | as_root tee "$MARKER" >/dev/null \
        || die "cannot write $MARKER (is $ROOT mounted read-only?)"
fi
# readable without sudo, whatever the umask
as_root chmod 644 "$MARKER" || die "cannot make $MARKER readable"
# record what the disk holds now: a second run at the same time may have written it
ID=$(as_root cat -- "$MARKER") || die "cannot read $MARKER"
ID=${ID//[[:space:]]/}
[ -n "$ID" ] || die "$MARKER is empty: run this again"

# The record: one line per storage root. Replaced by a rename, so never half written.
tmp=$(mktemp "$DATA_DISK_RECORD.XXXXXX") || die "cannot write next to $DATA_DISK_RECORD: not recorded"
{
    if [ -f "$DATA_DISK_RECORD" ]; then
        while read -r id root; do
            [ "$root" = "$ROOT" ] || printf '%s %s\n' "$id" "$root"
        done < "$DATA_DISK_RECORD"
    fi
    printf '%s %s\n' "$ID" "$ROOT"
} > "$tmp"
chmod 644 "$tmp"
# run with sudo: the file stays the checkout owner's
if [ "$(id -u)" = 0 ]; then chown --reference="$SCRIPTS" "$tmp" || true; fi
mv -f "$tmp" "$DATA_DISK_RECORD" || die "cannot write $DATA_DISK_RECORD: not recorded"

echo "Data disk marked. start-all.sh, backup.sh and healthcheck.sh now check $ROOT for it."
