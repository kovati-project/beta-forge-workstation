#!/usr/bin/env bash
# Tests for the data-disk marker: scripts/lib/data-disk.sh, mark-data-disk.sh and the
# marking that setup-storage.sh does on a new disk. What start-all.sh, backup.sh and
# healthcheck.sh do with it is in their own tests.
#
# The scripts run from a copy, so their record (scripts/.data-disk) is in a temp
# directory, and the storage root is one too. sudo, findmnt, df and chown are stubs:
# no root, no mount and no /data needed. What it can NOT prove: how findmnt answers
# for a real disk, or what a disk that really hangs does.
#
# Usage: bash scripts/tests/test-data-disk.sh   (exit 0 = all passed)
# The eval'd checks expand when they run:
# shellcheck disable=SC2016,SC2001

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
trap 'chmod -R u+rwx "$WORK" 2>/dev/null; rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then PASSES=$((PASSES + 1)); echo "  ok   $desc"
    else FAILS=$((FAILS + 1)); echo "  FAIL $desc"; sed 's/^/       /' <<<"${OUT:-}" | tail -8; fi
}

STUB="$WORK/bin"
COPY="$WORK/repo"
DATA="$WORK/data"
RECORD="$COPY/scripts/.data-disk"
MARKER="$DATA/ai-workstation-data-disk"
LOG="$WORK/log"
mkdir -p "$STUB" "$COPY/scripts/lib"
cp "$REPO"/scripts/lib/{args,data-disk,storage-owner}.sh "$COPY/scripts/lib/"
cp "$REPO/scripts/mark-data-disk.sh" "$COPY/scripts/"
sed "s#/data\([/ \"']\|\$\)#$DATA\1#g" "$REPO/scripts/setup-storage.sh" > "$COPY/scripts/setup-storage.sh"
if grep -Eq '(^|[ "=])/data([/ "]|$)' <(grep -v '^ *#' "$COPY/scripts/setup-storage.sh"); then
    echo "FAIL could not point setup-storage.sh away from /data; not running it" >&2
    exit 1
fi

# Runs what mark-data-disk.sh and setup-storage.sh need as root, inside the temp
# directory only. STUB_TEE_FAIL=1: the disk cannot be written. STUB_SUDO_SLOW=N: N
# seconds before the command runs, as while a password is typed.
cat > "$STUB/sudo" <<'EOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$LOG"
for a in "${@:2}"; do
    case "$a" in "$WORK"/*) ;; /*) echo "sudo stub: outside the temp directory: $a" >&2; exit 97 ;; esac
done
[ -z "${STUB_SUDO_SLOW:-}" ] || sleep "$STUB_SUDO_SLOW"
limit=()
if [ "$1" = timeout ]; then limit=("${@:1:5}"); shift 5; fi   # timeout --foreground -k 2 N
# STUB_RACE: another run writes this to the marker before the chmod
if [ "$1" = chmod ] && [ -n "${STUB_RACE:-}" ]; then printf '%s\n' "$STUB_RACE" > "${!#}"; fi
case "$1" in
    mkdir|cat|chmod|ls) exec ${limit[@]+"${limit[@]}"} "$@" ;;
    tee) [ -z "${STUB_TEE_FAIL:-}" ] || { echo "tee: Read-only file system" >&2; exit 1; }
         exec ${limit[@]+"${limit[@]}"} "$@" ;;
    find) case " $* " in *" -execdir "*) exit 0 ;; esac; exec ${limit[@]+"${limit[@]}"} "$@" ;;
    *) echo "sudo stub: $1" >&2; exit 97 ;;
esac
EOF
# STUB_MOUNTS: the folders that are mount points. STUB_OPTIONS: their mount options.
# STUB_FSTAB: the folders that /etc/fstab names. STUB_TARGET: the disk that any other
# folder lies on (default /, the system disk). STUB_FINDMNT_EXIT: findmnt is missing
# (127) or does not know what it is asked.
cat > "$STUB/findmnt" <<'EOF'
#!/usr/bin/env bash
[ -z "${STUB_FINDMNT_EXIT:-}" ] || exit "$STUB_FINDMNT_EXIT"
path=${!#}
mounted() { [[ " ${STUB_MOUNTS:-} " == *" $path "* ]]; }
case "$*" in
    *--fstab*) [[ " ${STUB_FSTAB:-} " == *" $path "* ]] || exit 1; echo "$path /dev/stub ext4 defaults" ;;
    *--mountpoint*) mounted || exit 1; echo /dev/stub ;;
    *OPTIONS*) echo "${STUB_OPTIONS:-rw,relatime}" ;;
    *TARGET*) if mounted; then echo "$path"; else echo "${STUB_TARGET:-/}"; fi ;;
    *) exit 97 ;;
esac
EOF
printf '#!/usr/bin/env bash\necho "Filesystem Size Used Avail Use%% Mounted"\necho "/dev/stub 9T 1T 8T 12%% /x"\n' > "$STUB/df"
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/chown"
# STUB_HANG=1: reading the marker gets no answer
cat > "$STUB/cat" <<EOF
#!/usr/bin/env bash
if [ -n "\${STUB_HANG:-}" ] && [[ "\${!#}" == */ai-workstation-data-disk ]]; then exec sleep 30; fi
exec "$(command -v cat)" "\$@"
EOF
chmod +x "$STUB"/*

fresh() { chmod -R u+rwx "$DATA" 2>/dev/null; rm -rf "$DATA"; rm -f "$RECORD" "$RECORD".*; mkdir -p "$DATA"; : > "$LOG"; }
run_env() { env PATH="$STUB:$PATH" WORK="$WORK" LOG="$LOG" STORAGE_ROOT= "$@"; }
# mark <answer> [VAR=value...] [-- ARGS...]: mark-data-disk.sh with that line on stdin;
# default argument: the temp storage root. Sets OUT and RC.
mark() {
    local answer=$1 vars=() args=("$DATA")
    shift
    while [ $# -gt 0 ] && [ "$1" != -- ]; do vars+=("$1"); shift; done
    if [ $# -gt 0 ]; then shift; args=("$@"); fi
    OUT=$(run_env ${vars[@]+"${vars[@]}"} bash "$COPY/scripts/mark-data-disk.sh" "${args[@]}" <<<"$answer" 2>&1)
    RC=$?
}
# ask [ROOT] [VAR=value...]: what data_disk_check says, as "rc state sentence"
ask() {
    local root=$DATA
    if [ $# -gt 0 ] && [[ "$1" != *=* ]]; then root=$1; shift; fi
    OUT=$(run_env "$@" bash -c 'set -eu; . "$0"; rc=0; data_disk_check "$1" ${MODE:-} || rc=$?
        printf "%s %s %s\n" "$rc" "$DATA_DISK_STATE" "$DATA_DISK_SAYS"' "$COPY/scripts/lib/data-disk.sh" "$root" 2>&1)
}
answers() { [[ "$OUT" == "$1 $2 "* ]] || return 1; [ -z "${3:-}" ] || grep -qF -- "$3" <<<"$OUT"; }
said() { grep -qF -- "$1" <<<"$OUT"; }
lacks() { ! said "$1"; }
record_of() { awk -v r="$1" '$2 == r { print $1 }' "$RECORD" 2>/dev/null; }
nothing_marked() { [ ! -e "$MARKER" ] && [ ! -e "$RECORD" ]; }
no_sudo() { ! grep -q . "$LOG"; }

echo "a machine that has set no marker"
fresh
ask STUB_MOUNTS="$DATA"
check "goes on, unset" answers 0 unset "Data disk: no marker is set for $DATA"
check "...in one line that says how" answers 0 unset "Set one: bash scripts/mark-data-disk.sh $DATA"
check "...one line" [ "$(wc -l <<<"$OUT")" -eq 1 ]
ask STUB_MOUNTS="$DATA" DATA_DISK_HINTED="$DATA"
check "already said by the script above: not again" [ "$OUT" = "0 unset " ]
OUT=$(run_env STUB_MOUNTS="$DATA" bash -c 'set -eu; . "$0"; data_disk_check "$1"; bash -c "echo \$DATA_DISK_HINTED"' "$COPY/scripts/lib/data-disk.sh" "$DATA")
check "...which it tells the scripts it runs" [ "$OUT" = "$DATA" ]
printf 'x\n' > "$MARKER"
ask
check "a marker on the disk that this machine did not record is not looked at" answers 0 unset

echo "the line only where a disk could be missing"
fresh
ask
check "a folder on the system disk: nothing said" [ "$OUT" = "0 unset " ]
ask STUB_TARGET=/mnt/big
check "a folder on a disk mounted higher up: said" answers 0 unset "no marker is set"
ask STUB_FSTAB="$DATA"
check "a disk named in fstab that is not mounted: said" answers 0 unset "no marker is set"
ask STUB_FINDMNT_EXIT=127
check "no findmnt: said" answers 0 unset "no marker is set"
ask STUB_FINDMNT_EXIT=1
check "a findmnt that does not know the question: said" answers 0 unset "no marker is set"
mark n
check "the setting command on a folder: says that it gains almost nothing" said "is a folder on the system disk: it cannot go missing"
check "...and still asks" eval '[ "$RC" -eq 1 ] && said "Nothing changed."'
mark n STUB_MOUNTS="$DATA"
check "...not for a disk of its own" lacks "folder on the system disk"
mark n STUB_FSTAB="$DATA"
check "...not for a disk that is only not mounted" eval '! said "folder on the system disk" && said "it is NOT mounted now"'
mark y
check "a folder can still be marked" [ "$RC" -eq 0 -a -s "$MARKER" -a -s "$RECORD" ]

echo "two runs at once, and a marker that is a link"
fresh
mark y STUB_MOUNTS="$DATA" STUB_RACE=written-by-the-other-run
check "what the disk holds is recorded" [ "$RC" -eq 0 -a "$(record_of "$DATA")" = written-by-the-other-run ]
fresh
mark y STUB_MOUNTS="$DATA" STUB_RACE=' '
check "a marker emptied meanwhile: exit 1, nothing recorded" [ "$RC" -eq 1 -a ! -e "$RECORD" ]
fresh
ln -s "$WORK/elsewhere" "$MARKER"
mark y STUB_MOUNTS="$DATA"
check "a marker that is a link: exit 1, says so" eval '[ "$RC" -eq 1 ] && said "is a link: remove it"'
check "...nothing written through it, nothing recorded" [ ! -e "$WORK/elsewhere" -a ! -e "$RECORD" ]

echo "the setting command asks first"
fresh
mkdir "$DATA/models"
: > "$DATA/notes"
mark n STUB_MOUNTS="$DATA"
check "answer no: exit 1" [ "$RC" -eq 1 ]
check "...nothing written" nothing_marked
check "...no sudo" no_sudo
check "...shows the disk" said "Disk:       /dev/stub, mounted at $DATA"
check "...and what is on it" said "Holds:      models notes"
check "...and that there is no marker" said "Marker:     none"
check "...no warning about a missing mount" lacks "NOT mounted"
mark "" STUB_MOUNTS="$DATA"
check "just Enter: no" [ "$RC" -eq 1 ]
check "...nothing written" nothing_marked
OUT=$(run_env bash "$COPY/scripts/mark-data-disk.sh" "$DATA" </dev/null 2>&1); RC=$?
check "no input at all: no" [ "$RC" -eq 1 ]
check "...nothing written" nothing_marked
mark n
check "not a mount: says so before it asks" said "it is NOT mounted now"

old=$(umask); umask 077
mark y STUB_MOUNTS="$DATA"
umask "$old"
check "answer yes: exit 0" [ "$RC" -eq 0 ]
ID=$(cat "$MARKER" 2>/dev/null)
check "the marker holds an id" grep -Eqx '[0-9a-f-]{36}' <<<"$ID"
check "...recorded for this root" [ "$(record_of "$DATA")" = "$ID" ]
check "...both readable by all, under umask 077" [ "$(stat -c %a "$MARKER" "$RECORD" | tr '\n' ' ')" = "644 644 " ]
check "...and nothing else left beside the record" [ "$(find "$COPY/scripts" -name '.data-disk*' | wc -l)" -eq 1 ]
ask STUB_MOUNTS="$DATA"
check "the check finds it" [ "$OUT" = "0 ok " ]
ask "$DATA/"
check "...also with a slash at the end" [ "$OUT" = "0 ok " ]

echo "a second run"
: > "$LOG"
before=$(stat -c '%y %i' "$MARKER" "$RECORD")
mark "" STUB_MOUNTS="$DATA"
check "exit 0 without asking" [ "$RC" -eq 0 ]
check "...says nothing changed" said "Already set"
check "...shows the marker" said "Marker:     $ID"
check "...neither file written" [ "$(stat -c '%y %i' "$MARKER" "$RECORD")" = "$before" ]
check "...no sudo" no_sudo

echo "set, and the disk is not there"
mv "$MARKER" "$WORK/marker.aside"
ask
check "no marker: stop" answers 1 bad "does not hold this machine's data-disk marker"
check "...says where to look and what to do on a new disk" said "check: findmnt $DATA). If the disk was replaced on purpose: bash scripts/mark-data-disk.sh $DATA"
rmdir "$DATA/models"; rm "$DATA/notes"; rmdir "$DATA"
ask
check "no storage root at all: stop" answers 1 bad "does not hold"
mkdir -p "$DATA"
printf 'another-id\n' > "$MARKER"
ask
check "another disk's marker: stop" answers 1 bad "holds the marker of another disk"
: > "$MARKER"
ask
check "an empty marker: stop" answers 1 bad "another disk"
rm "$MARKER"; mkdir "$MARKER"
ask
check "a marker that cannot be read: stop" answers 1 bad "cannot be read: check the data disk"
rmdir "$MARKER"; mv "$WORK/marker.aside" "$MARKER"
ask STUB_HANG=1 DATA_DISK_TIMEOUT=1
check "a disk that does not answer: stop, after the time limit" answers 1 bad "did not answer in time"
ask STUB_OPTIONS=ro,relatime
check "read-only, for a caller that only reads: ok" answers 0 ok
ask MODE=rw STUB_OPTIONS=ro,relatime
check "read-only, for a caller that writes: stop" answers 1 bad "is mounted read-only"
ask MODE=rw STUB_OPTIONS=rw,errors=remount-ro
check "errors=remount-ro on a writable disk: ok" answers 0 ok

if [ "$(id -u)" -ne 0 ]; then
    echo "this user cannot tell: a warning, not a stop"
    chmod 000 "$MARKER"
    ask
    check "unreadable marker: goes on" answers 0 unsure "this user cannot read $MARKER (sudo chmod 644 $MARKER)"
    chmod 644 "$MARKER"
    chmod 600 "$DATA"
    ask
    check "a storage root that cannot be opened: goes on" answers 0 unsure "cannot open $DATA (sudo chmod 755 $DATA)"
    chmod 755 "$DATA"
    chmod 000 "$RECORD"
    ask
    check "unreadable record: goes on" answers 0 unsure "cannot read $RECORD"
    mark y
    check "...and the setting command does not write over it" [ "$RC" -eq 1 ]
    chmod 644 "$RECORD"
    check "...it is as it was" [ "$(record_of "$DATA")" = "$ID" ]
fi

echo "a new checkout, a replaced disk, two storage roots"
rm "$RECORD"
ask
check "a new checkout has no record: not stopped" answers 0 unset
mark y STUB_MOUNTS="$DATA"
check "...marking again takes the id that is on the disk" [ "$(cat "$MARKER") $(record_of "$DATA")" = "$ID $ID" ]
OTHER="$WORK/other root"
mkdir -p "$OTHER"
mark y -- "$OTHER"
OID=$(cat "$OTHER/ai-workstation-data-disk" 2>/dev/null)
check "a second root: its own id" eval '[ -n "$OID" -a "$OID" != "$ID" ] && grep -qxF -- "$OID $OTHER" "$RECORD"'
check "...the first line stays" [ "$(record_of "$DATA")" = "$ID" ]
ask "$OTHER"
check "...each root is checked against its own" answers 0 ok
rm "$OTHER/ai-workstation-data-disk"
ask
check "...the other one missing does not stop this one" answers 0 ok
ask "$OTHER"
check "...and is seen" answers 1 bad
rm "$MARKER"
mark n STUB_MOUNTS="$DATA"
check "a disk without the marker: warned that another is expected" said "this machine expects another marker"
check "...no: the record is as it was" [ "$RC $(record_of "$DATA")" = "1 $ID" ]
mark y STUB_MOUNTS="$DATA"
NEW=$(cat "$MARKER" 2>/dev/null)
check "...yes: a new id, recorded" [ -n "$NEW" -a "$NEW" != "$ID" -a "$(record_of "$DATA")" = "$NEW" ]
check "...one line for the root, the other kept" [ "$(wc -l < "$RECORD")" -eq 2 ]
printf '11111111-aaaa\n' > "$MARKER"
mark y STUB_MOUNTS="$DATA"
check "another disk's marker, yes: that id is recorded, the disk keeps it" \
    [ "$(cat "$MARKER") $(record_of "$DATA")" = "11111111-aaaa 11111111-aaaa" ]

echo "what stops the setting command"
fresh
mark y STUB_TEE_FAIL=1
check "a disk that cannot be written: exit 1" [ "$RC" -eq 1 ]
check "...says so, nothing recorded" eval 'said "cannot write" && [ ! -e "$RECORD" ]'
if [ "$(id -u)" -ne 0 ]; then
    printf 'kept-id\n' > "$MARKER"; chmod 600 "$DATA"
    mark y
    chmod 755 "$DATA"
    check "a storage root this user cannot open: exit 1, its marker is not written over" \
        eval '[ "$RC" -eq 1 ] && said "cannot open" && [ "$(cat "$MARKER")" = kept-id ] && [ ! -e "$RECORD" ]'
    rm "$MARKER"
fi
fresh
mark y STUB_SUDO_SLOW=3 DATA_DISK_TIMEOUT=2
check "a password typed slowly at sudo: not cut off by the time limit" [ "$RC" -eq 0 -a -s "$MARKER" ]
fresh
mark y -- "$WORK/nowhere"
check "no such folder: exit 1" eval '[ "$RC" -eq 1 ] && said "mount the data disk first"'
mark y -- relative/dir
check "a relative folder: exit 2" [ "$RC" -eq 2 ]
mark y -- "$DATA" extra
check "two folders: exit 2" [ "$RC" -eq 2 ]
mark y -- --force
check "an unknown option: exit 2" [ "$RC" -eq 2 ]
check "...nothing written by any of them" nothing_marked
mark "" -- --yes "$DATA"
check "--yes does not ask" [ "$RC" -eq 0 -a -s "$MARKER" ]

echo "--new-disk (setup-storage.sh): only a disk of its own that holds no file"
fresh
mkdir -p "$DATA/lost+found" "$DATA/models/vllm"
chmod 000 "$DATA/lost+found"
mark "" STUB_MOUNTS="$DATA" -- --new-disk "$DATA"
check "new disk: marked without asking" [ "$RC" -eq 0 -a -s "$MARKER" -a "$(record_of "$DATA")" = "$(cat "$MARKER")" ]
chmod 755 "$DATA/lost+found"
mark "" STUB_MOUNTS="$DATA" -- --new-disk "$DATA"
check "a second time: silent, exit 0" [ "$RC" -eq 0 -a -z "$OUT" ]
rm "$MARKER"
mark "" STUB_MOUNTS="$DATA" -- --new-disk "$DATA"
check "recorded and now missing: not marked again" [ "$RC" -eq 0 -a ! -e "$MARKER" ]
fresh
mark "" -- --new-disk "$DATA"
check "not a mount (a disk that may be missing): not marked" nothing_marked
check "...exit 0, the one line" eval '[ "$RC" -eq 0 ] && said "no marker is set" && [ "$(wc -l <<<"$OUT")" -eq 1 ]'
mkdir -p "$DATA/models" && : > "$DATA/models/weights"
mark "" STUB_MOUNTS="$DATA" -- --new-disk "$DATA"
check "a disk that holds a file: not marked" nothing_marked
rm "$DATA/models/weights"; ln -s /nonexistent "$DATA/models/link"
mark "" STUB_MOUNTS="$DATA" -- --new-disk "$DATA"
check "a disk that holds a link: not marked" nothing_marked
rm "$DATA/models/link"
printf 'kept-disk\n' > "$MARKER"
mark "" STUB_MOUNTS="$DATA" -- --new-disk "$DATA"
check "a disk that has a marker already: not recorded without asking" [ ! -e "$RECORD" ]

echo "setup-storage.sh"
fresh
OUT=$(run_env STUB_MOUNTS="$DATA" bash "$COPY/scripts/setup-storage.sh" 2>&1); RC=$?
check "a new data disk: exit 0, marked and recorded" [ "$RC" -eq 0 -a -s "$MARKER" -a "$(record_of "$DATA")" = "$(cat "$MARKER" 2>/dev/null)" ]
before=$(cat "$MARKER")
OUT=$(run_env STUB_MOUNTS="$DATA" bash "$COPY/scripts/setup-storage.sh" 2>&1); RC=$?
check "a second run: the same marker" [ "$RC" -eq 0 -a "$(cat "$MARKER")" = "$before" ]
check "...nothing said about it" lacks "Data disk:"
fresh
OUT=$(run_env bash "$COPY/scripts/setup-storage.sh" 2>&1); RC=$?
check "no disk of its own: exit 0, nothing marked" eval '[ "$RC" -eq 0 ] && nothing_marked'
check "...says once how to" [ "$(grep -c 'no marker is set' <<<"$OUT")" -eq 1 ]

echo "the record stays out of git"
if git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
    check "git ignores scripts/.data-disk" git -C "$REPO" check-ignore -q --no-index scripts/.data-disk
    check "...and a half-written one" git -C "$REPO" check-ignore -q --no-index scripts/.data-disk.Ab12Cd
else
    echo "  skip not a git checkout"
fi

echo
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
