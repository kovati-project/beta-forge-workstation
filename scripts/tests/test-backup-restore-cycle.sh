#!/bin/bash
# End-to-end backup -> restore cycle against a REAL local docker daemon (#59).
#
# 1. creates a throwaway volume with marker data (nested dirs, symlinks, odd
#    permissions, a filename with spaces)
# 2. runs scripts/backup.sh on just that volume (BACKUP_ONLY_VOLUMES) into a
#    temp dir
# 3. executes the restore steps printed in that run's MANIFEST.txt, literally,
#    with <volume-name> swapped for a second throwaway volume, which is in use and
#    holds other data: that has to be copied aside and must not stay mixed in
# 4. diffs content and metadata of both volumes
# 5. stops (TERM, INT) and kills a backup of a volume with much random data half way:
#    a stop ends the container at once, and no half archive ever has the final name
#
# Scope: this proves that tar-volume archives and the MANIFEST restore commands
# round-trip content and metadata. It deliberately bypasses (BACKUP_ONLY_VOLUMES)
# compose-name volume resolution, service directories and their tar excludes,
# the Postgres dumps and the MinIO sync, so it says nothing about those and no
# database dump is restored here. scripts/tests/test-backup-restore-kinds.sh
# restores the other archive kinds (service dirs, volume copies, a dump, host
# directories, docker-env) with their MANIFEST steps.
#
# Only resources this script creates (brc-test-<random> volumes and container, the
# ai-backup-brc-test-<random> containers of backup.sh, one mktemp dir)
# are ever touched; everything is removed by an EXIT trap. Needs docker + alpine.
# Usage: bash scripts/tests/test-backup-restore-cycle.sh
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP_SH="$SCRIPT_DIR/../backup.sh"
IMAGE=alpine

command -v docker >/dev/null || { echo "ERROR: docker not installed" >&2; exit 2; }
docker info >/dev/null 2>&1 || { echo "ERROR: docker daemon not reachable" >&2; exit 2; }

RAND="$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
SRC_VOL="brc-test-src-$RAND"
DST_VOL="brc-test-dst-$RAND"
BIG_VOL="brc-test-big-$RAND"
USER_CTR="brc-test-user-$RAND"   # uses $DST_VOL when the restore starts
WORK=""
CREATED_VOLS=()
FAIL=0

cleanup() {
    local rc=$?
    trap - EXIT
    local v
    # Safety: only ever remove names this run generated
    if docker container inspect "$USER_CTR" >/dev/null 2>&1; then
        docker rm -f "$USER_CTR" >/dev/null 2>&1 || echo "WARN: could not remove $USER_CTR" >&2
    fi
    docker ps -aq --filter "name=^/ai-backup-$BIG_VOL-" | xargs -r docker rm -f >/dev/null 2>&1 || true
    for v in ${CREATED_VOLS[@]+"${CREATED_VOLS[@]}"}; do
        case "$v" in
            "$SRC_VOL"|"$DST_VOL"|"$BIG_VOL") docker volume rm -f "$v" >/dev/null 2>&1 || echo "WARN: could not remove $v" >&2 ;;
            *) echo "REFUSING to remove unexpected volume: $v" >&2 ;;
        esac
    done
    if [ -n "$WORK" ] && [ -f "$WORK/.brc-test-owned" ]; then
        # archives are chowned to us by backup.sh, so plain rm works
        rm -rf -- "$WORK"
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail() { echo "FAIL: $*" >&2; FAIL=1; }
die() { echo "ERROR: $*" >&2; exit 1; }

# Refuse to run if either name already exists (never adopt a pre-existing volume)
for v in "$SRC_VOL" "$DST_VOL" "$BIG_VOL"; do
    if docker volume inspect "$v" >/dev/null 2>&1; then
        die "volume $v already exists; refusing to touch it"
    fi
done

WORK="$(mktemp -d "${TMPDIR:-/tmp}/brc-test.XXXXXX")"
touch "$WORK/.brc-test-owned"
mkdir "$WORK/backups"

echo "== 1. create source volume $SRC_VOL"
CREATED_VOLS+=("$SRC_VOL")
docker volume create "$SRC_VOL" >/dev/null
docker run --rm -v "$SRC_VOL":/v "$IMAGE" sh -ec '
    cd /v
    mkdir -p a/b/c empty-dir "dir with spaces" locked
    echo "top marker"        > marker.txt
    echo "nested marker"     > a/b/c/deep.txt
    echo "spaces in name"    > "dir with spaces/file with  spaces.txt"
    echo "exec"              > run.sh;      chmod 755 run.sh
    echo "private"           > secret.key;  chmod 600 secret.key
    echo "odd"               > odd.txt;     chmod 640 odd.txt
    echo "readonly"          > locked/ro.txt; chmod 444 locked/ro.txt
    chmod 1777 a/b; chmod 700 locked; chmod 750 empty-dir
    chown 1234:5678 odd.txt; chown 99:99 a/b/c
    ln -s marker.txt link-rel
    ln -s /etc/passwd link-abs
    ln -s nowhere dangling
    head -c 100000 /dev/urandom > blob.bin
    touch -d "2020-01-02 03:04:05" marker.txt a/b/c/deep.txt blob.bin
'

echo "== 2. run backup.sh on only $SRC_VOL"
BACKUP_LOG="$WORK/backup.log"
# DATA_ROOT points at our empty temp dir as a second guard: nothing outside it
# can be a source even if BACKUP_ONLY_VOLUMES were ignored.
if ! DATA_ROOT="$WORK/data" BACKUP_ROOT="$WORK/backups" BACKUP_MIN_FREE_GB=0 \
     BACKUP_TEST_HOOK=brc-test BACKUP_ONLY_VOLUMES="$SRC_VOL" \
     bash "$BACKUP_SH" volumes >"$BACKUP_LOG" 2>&1; then
    cat "$BACKUP_LOG" >&2
    die "backup.sh failed"
fi
[ "$(find "$WORK/backups" -mindepth 1 -maxdepth 1 -type d | wc -l)" -eq 1 ] || die "expected exactly one run directory"
RUN_DIR="$(find "$WORK/backups" -mindepth 1 -maxdepth 1 -type d)"
ARCHIVE="$SRC_VOL.tar.gz"
[ -f "$RUN_DIR/$ARCHIVE" ] || { ls -l "$RUN_DIR" >&2; die "archive $ARCHIVE missing"; }
[ "$(find "$RUN_DIR" -maxdepth 1 -name '*.tar.gz' | wc -l)" -eq 1 ] || die "backup contained more than the one scratch volume"
if grep -q '^## FAILED' "$RUN_DIR/MANIFEST.txt"; then die "MANIFEST reports failures"; fi
if head_sha=$(git -C "$SCRIPT_DIR" rev-parse HEAD 2>/dev/null); then
    grep -qx "Commit: $head_sha" "$RUN_DIR/MANIFEST.txt" || die "MANIFEST does not record the commit of the checkout"
fi

echo "== 3. restore using the MANIFEST steps into $DST_VOL"
# The commands of the "restore a volume" block: the non-comment lines after the
# "To restore a volume" comment, up to the next blank line.
mapfile -t STEPS < <(awk '
    /^# To restore a volume/ {on=1; next}
    on && /^#/ {next}
    on && NF==0 {exit}
    on {print}
' "$RUN_DIR/MANIFEST.txt")
[ "${#STEPS[@]}" -eq 5 ] || { printf '%s\n' ${STEPS[@]+"${STEPS[@]}"} >&2; die "expected 5 restore commands in MANIFEST, got ${#STEPS[@]}"; }
for step in "${STEPS[@]}"; do
    case "$step" in
        "docker ps "*|"docker volume "*|"docker run "*) ;;
        *) die "unexpected MANIFEST restore command: $step" ;;
    esac
done
CREATED_VOLS+=("$DST_VOL")
docker volume create "$DST_VOL" >/dev/null
docker run --rm -v "$DST_VOL":/v "$IMAGE" sh -ec 'echo newer > /v/newer.txt; echo other > /v/marker.txt'
docker run -d --name "$USER_CTR" --stop-timeout 1 -v "$DST_VOL":/v "$IMAGE" sleep 600 >/dev/null
(
    # The steps mount "$(pwd)" as /source, so they run from the run directory.
    # This subshell is on the left of `||`, so errexit is OFF inside it: every
    # command that can fail is checked explicitly, otherwise a failed restore
    # step would only surface later as a misleading content diff.
    cd "$RUN_DIR" || die "cannot cd to $RUN_DIR"
    for step in "${STEPS[@]}"; do
        cmd="${step//<volume-name>/$DST_VOL}"
        cmd="${cmd//<file>/${ARCHIVE%.tar.gz}}"
        case "$cmd" in *"<"*">"*) die "unsubstituted placeholder left in: $cmd" ;; esac
        echo "  \$ $cmd"
        eval "$cmd" || die "MANIFEST restore step failed: $cmd"
    done
) || die "MANIFEST restore steps failed"
if docker container inspect "$USER_CTR" >/dev/null 2>&1; then fail "the container that used the volume is still there"; fi
# The data it held is beside the run directories, readable by its owner only
COPY=$(find "$WORK/backups" -maxdepth 1 -type f -name "before-restore-$DST_VOL-*.tar.gz")
[ -f "$COPY" ] || die "no copy of the data the volume held before the restore"
[ "$(stat -c %a "$COPY")" = 600 ] || fail "the copy is not mode 600"
[ "$(docker run --rm -v "$WORK/backups":/b:ro "$IMAGE" tar xzOf "/b/${COPY##*/}" ./newer.txt)" = newer ] \
    || fail "the copy does not hold what was in the volume"

echo "== 4. compare $SRC_VOL and $DST_VOL"
# One listing per volume: type, mode, uid:gid, size, mtime, link target, sha256
# of regular files. Same image for both volumes. mtime is compared for regular
# files only: the restore runs busybox tar (alpine), which does not reset a
# directory's mtime after extracting its children, and symlink mtimes are not
# restored. Neither affects data.
SNAP_SH='
cd /v
find . -exec sh -c '"'"'
    for p; do
        t=$(stat -c %F "$p")
        case "$t" in
            "symbolic link") printf "%s|%s|%s|%s|->%s\n" "$p" "$t" "$(stat -c %a:%u:%g "$p")" "-" "$(readlink "$p")" ;;
            "regular"*file) printf "%s|%s|%s|%s|%s\n" "$p" "$t" "$(stat -c %a:%u:%g:%s "$p")" "$(stat -c %Y "$p")" "$(sha256sum < "$p")" ;;
            *) printf "%s|%s|%s|%s|\n" "$p" "$t" "$(stat -c %a:%u:%g "$p")" "-" ;;
        esac
    done'"'"' sh {} +
'
snapshot() { docker run --rm -v "$1":/v:ro "$IMAGE" sh -ec "$SNAP_SH" | LC_ALL=C sort; }
snapshot "$SRC_VOL" > "$WORK/src.snap"
snapshot "$DST_VOL" > "$WORK/dst.snap"
n=$(wc -l < "$WORK/src.snap")
echo "  $n entries in source"
[ "$n" -ge 15 ] || die "source snapshot suspiciously small ($n entries)"
if diff -u "$WORK/src.snap" "$WORK/dst.snap"; then
    echo "  content and metadata identical"
else
    fail "restored volume differs from source (see diff above)"
fi
# Spot-check the interesting cases so a broken snapshot cannot pass vacuously
grep -q '^\./dir with spaces/file with  spaces.txt|' "$WORK/dst.snap" || fail "file with spaces missing after restore"
grep -q '^\./link-rel|symbolic link|.*->marker.txt$' "$WORK/dst.snap" || fail "relative symlink not restored"
grep -q '^\./link-abs|symbolic link|.*->/etc/passwd$' "$WORK/dst.snap" || fail "absolute symlink not restored"
grep -q '^\./dangling|symbolic link|.*->nowhere$' "$WORK/dst.snap" || fail "dangling symlink not restored"
grep -q '^\./odd.txt|regular[a-z ]*file|640:1234:5678:' "$WORK/dst.snap" || fail "mode/ownership of odd.txt not restored"
grep -q '^\./a/b|directory|1777:' "$WORK/dst.snap" || fail "sticky directory mode not restored"

echo "== 5. stop a backup of $BIG_VOL half way"
CREATED_VOLS+=("$BIG_VOL")
docker volume create "$BIG_VOL" >/dev/null
docker run --rm -v "$BIG_VOL":/v "$IMAGE" dd if=/dev/urandom of=/v/random bs=1M count=600 2>/dev/null
containers() { docker ps -aq --filter "name=^/ai-backup-$BIG_VOL-"; }
# python3: a background job of this script ignores INT, and Ctrl-C has to be tried too
AS_FOREGROUND='import os,signal,sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execvp("bash", ["bash"] + sys.argv[1:])'
for signal in TERM INT KILL; do
    mkdir "$WORK/stop-$signal"
    DATA_ROOT="$WORK/data" BACKUP_ROOT="$WORK/stop-$signal" BACKUP_MIN_FREE_GB=0 \
        BACKUP_TEST_HOOK=brc-test BACKUP_ONLY_VOLUMES="$BIG_VOL" \
        python3 -c "$AS_FOREGROUND" "$BACKUP_SH" volumes > "$WORK/stop-$signal.log" 2>&1 &
    pid=$!
    partial=""
    for _ in $(seq 300); do     # until the archive has some content
        partial=$(find "$WORK/stop-$signal" -name "$BIG_VOL.tar.gz*" -size +1000k)
        [ -z "$partial" ] && kill -0 "$pid" 2>/dev/null || break
        sleep 0.1
    done
    [ -n "$partial" ] || { cat "$WORK/stop-$signal.log" >&2; die "the backup never got half way"; }
    [ "${partial%.partial}" != "$partial" ] || fail "$signal: the half archive has the final name"
    run=$(dirname "$partial")
    began=$SECONDS
    kill "-$signal" "$pid"
    rc=0; wait "$pid" 2>/dev/null || rc=$?
    took=$((SECONDS - began))
    echo "  $signal: exit $rc after $took s"
    [ ! -e "$run/$BIG_VOL.tar.gz" ] || fail "$signal: there is an archive under its final name"
    if [ "$signal" = KILL ]; then
        # The container outlives the script. Whatever it writes stays a .partial
        while [ -n "$(docker ps -q --filter "name=^/ai-backup-$BIG_VOL-")" ]; do sleep 1; done
        [ ! -e "$run/$BIG_VOL.tar.gz" ] || fail "KILL: the archive got its final name afterwards"
        [ ! -e "$run/MANIFEST.txt" ] || fail "KILL: there is a manifest"
        continue
    fi
    [ "$rc" -eq "$([ "$signal" = INT ] && echo 130 || echo 143)" ] || fail "$signal: exit code $rc"
    [ "$took" -lt 15 ] || fail "$signal: it took $took s to stop"
    [ -z "$(containers)" ] || fail "$signal: the container is still there"
    [ ! -e "$partial" ] || fail "$signal: the half archive is still there"
    grep -qx "aborted" "$run/MANIFEST.txt" || fail "$signal: the manifest does not say that the run was aborted"
done

if [ "$FAIL" -ne 0 ]; then
    echo "RESULT: FAIL" >&2
    exit 1
fi
echo "RESULT: PASS (backup -> MANIFEST restore -> identical)"
