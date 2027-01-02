#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Sync training checkpoints to MinIO after each training run; optionally keep the newest copies
# Usage: ./sync-checkpoints.sh [--keep N] [--dry-run] [--prune-only] [--prune-unmarked]

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/sync-checkpoints.sh [--keep N] [--dry-run] [--prune-only]
                                        [--prune-unmarked] [-h|--help]

Uploads /data/checkpoints/{axolotl,unsloth,kohya} and /data/models/comfyui/loras
with mc to new timestamped (UTC) folders in the MinIO bucket local/models. Sets
up the mc alias `local` when it is missing or has no keys (as in a new mc).

Nothing is deleted unless you ask: retention is off until --keep N or
SYNC_CHECKPOINTS_KEEP names a number of 1 or more.

BEFORE TURNING IT ON: each copy is a snapshot of the local directories. A file
deleted locally is eventually deleted in MinIO too, once N newer copies exist.
Leave retention off if MinIO is your archive.

  --keep N          marked copies to keep of each source; 0 = delete nothing
                    (default: SYNC_CHECKPOINTS_KEEP, else 0)
  --dry-run         print what would be uploaded and deleted; upload and delete
                    nothing, and do not set up the mc alias
  --prune-only      upload nothing, only apply --keep to the copies already there
  --prune-unmarked  also delete unmarked folders older than the N copies kept
Any other argument is refused before anything is uploaded or deleted.

Each new copy is checked against the local files (names and sizes) and marked
with an object <timestamp>.complete. Only marked copies count towards N, and
the folders older than the newest N of a source are deleted. Nothing is deleted
after a failed upload, or before N marked copies exist. A source that fails (its
upload, or a file rewritten while it ran, as by a training still writing there)
does not stop the others; the run names it at the end and exits 1. As long as one
source fails, no run deletes anything of any source; --prune-only still does.
A copy gets no mark, and nothing of its source is deleted, when
  - the source holds links to directories (what is behind them is not checked)
  - it has less than half the files, or half the bytes, of an older marked copy.
    If the smaller set is right, remove that copy's mark: mc rm
    local/models/<source>/<timestamp>.complete (its folder then stays)
Nothing of a source is deleted either while a marked copy is dated later than
this run (a clock was or is wrong).
Folders without a mark (made before the marks, interrupted runs) are named by
every run that gets through its uploads, and left alone.

MinIO full? Uploads fail, so a normal run never gets to delete anything. Look
first, then prune what is there:
  bash scripts/sync-checkpoints.sh --keep 1 --prune-only --dry-run
  bash scripts/sync-checkpoints.sh --keep 1 --prune-only
or remove one copy by hand, the mark first (<source>: axolotl, loras, unsloth,
kohya-outputs):
  mc rm local/models/<source>/<timestamp>.complete
  mc rm --recursive --force local/models/<source>/<timestamp>/

A MinIO that gives no answer stops the run before anything is sent. The upload
itself (mc mirror) has no time limit: a long one is not cut off. A run that
uploads nothing and cannot list the bucket exits 1.

Environment:
  SYNC_CHECKPOINTS_KEEP  as --keep; wins over the line in docker/.env
  MINIO_ROOT_PASSWORD    used when docker/.env has none
  MC_CALL_TIMEOUT        seconds to wait for a login or a listing (default 120)
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
help_arg "$@"

is_count() { [[ "$1" =~ ^[0-9]{1,6}$ ]]; }

DRY_RUN=false
PRUNE_ONLY=false
PRUNE_UNMARKED=false
KEEP=""
while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --dry-run) DRY_RUN=true ;;
        --prune-only) PRUNE_ONLY=true ;;
        --prune-unmarked) PRUNE_UNMARKED=true ;;
        --keep|--keep=*)
            if [ "$1" = --keep ]; then
                [ $# -ge 2 ] || usage_error "--keep needs a number"
                shift
            fi
            KEEP=${1#--keep=}
            is_count "$KEEP" || usage_error "--keep needs a whole number, not '$KEEP'" ;;
        # a bare word too: "dry-run" must not start a real run
        *) usage_error "unknown argument: $1" ;;
    esac
    shift
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$REPO_ROOT/docker/.env"
CHECKPOINT_DIR="/data/checkpoints"
MINIO_BUCKET="local/models"
# UTC: a clock set back for winter time must not misorder the copies
TIMESTAMP=$(date -u +%Y%m%d-%H%M%S)

WARNINGS=0
warn() {
    echo "  WARNING: $*" >&2
    WARNINGS=$((WARNINGS + 1))
}

echo "=== Checkpoint Sync to MinIO ==="
echo "Timestamp: $TIMESTAMP (UTC)"
[ "$DRY_RUN" = false ] || echo "DRY RUN: nothing is uploaded or deleted"

# Check if mc (MinIO client) is installed
if ! command -v mc &> /dev/null; then
    echo "ERROR: mc (MinIO client) not found. The MinIO image this repo builds has it:"
    echo "  sudo docker cp minio:/usr/bin/mc /usr/local/bin/mc"
    echo "  (no minio container yet: bash scripts/deploy-phase09.sh)"
    exit 1
fi
if ! command -v python3 &> /dev/null; then
    echo "ERROR: python3 not found: it checks each copy before older ones are deleted" >&2
    exit 1
fi

# Load the real MinIO credential generated by scripts/init-secrets.sh — never hardcode it here.
# The file is read, not sourced: it is not shell (values may hold unquoted spaces).
# shellcheck source=lib/env-file.sh
source "$REPO_ROOT/scripts/lib/env-file.sh"   # env_file_value
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"   # wait_seconds
MC_LIMIT=$(wait_seconds "${MC_CALL_TIMEOUT:-120}" 120 MC_CALL_TIMEOUT)
(( MC_LIMIT > 0 )) || MC_LIMIT=120
env_password=$(env_file_value "$ENV_FILE" MINIO_ROOT_PASSWORD)
MINIO_ROOT_PASSWORD="${env_password:-${MINIO_ROOT_PASSWORD:-}}"

# How many copies to keep: --keep, else the environment, else docker/.env, else 0.
# No readable setting must never mean "delete".
[ -n "$KEEP" ] || KEEP=${SYNC_CHECKPOINTS_KEEP:-}
if [ -z "$KEEP" ]; then
    if [ -e "$ENV_FILE" ] && [ ! -r "$ENV_FILE" ]; then
        warn "cannot read $ENV_FILE: retention is off, nothing is deleted"
    else
        KEEP=$(env_file_value "$ENV_FILE" SYNC_CHECKPOINTS_KEEP) \
            || { KEEP=""; warn "retention is off, nothing is deleted"; }
    fi
    KEEP=${KEEP:-0}
fi
is_count "$KEEP" || usage_error "SYNC_CHECKPOINTS_KEEP must be a whole number (0 = delete nothing), not '$KEEP'"
KEEP=$((10#$KEEP))   # "08" is eight, not a bad octal number
if [ "$KEEP" -eq 0 ]; then
    [ "$PRUNE_ONLY" = false ] || usage_error "--prune-only needs a number of copies to keep: add --keep N"
    [ "$PRUNE_UNMARKED" = false ] || usage_error "--prune-unmarked needs a number of copies to keep: add --keep N"
fi

# Two runs at once could delete the folder the other is still uploading. The lock
# is on the data directory, so two checkouts share it and a `git pull` does not
# replace it. Where that is an NFS mount, flock cannot lock it: warn and go on.
if [ "$DRY_RUN" = false ]; then
    lock_dir=$(dirname "$CHECKPOINT_DIR")
    no_lock="do not start a second sync-checkpoints.sh while this one runs"
    if ! command -v flock &> /dev/null; then
        warn "flock is not installed: $no_lock"
    elif ! { exec 9< "$lock_dir"; } 2> /dev/null; then
        warn "cannot open $lock_dir to lock it: $no_lock"
    else
        lock_rc=0
        flock -n 9 || lock_rc=$?
        case "$lock_rc" in
            0) ;;
            1) echo "ERROR: another sync-checkpoints.sh is running. Nothing was changed." >&2; exit 1 ;;
            *) warn "cannot lock $lock_dir (flock exit $lock_rc): $no_lock" ;;
        esac
    fi
fi

alias_ready() {
    # mc writes its default config where there is none, so --dry-run only asks it
    # when a config (or the alias in the environment) is already there
    if [ "$DRY_RUN" = true ] && [ -z "${MC_HOST_local:-}" ] && [ ! -f "${HOME:-}/.mc/config.json" ]; then
        return 1
    fi
    local shown with_key='"accessKey": *"[^"]'
    shown=$(mc alias ls local --json 2> /dev/null) || return 1
    # A new mc lists a `local` of its own, without keys: that one still needs the
    # login. MC_HOST_local is left as the caller set it.
    [ -n "${MC_HOST_local:-}" ] || [[ $shown =~ $with_key ]]
}

# mc with a time limit, for the login and the listings. Not for the upload, which may
# rightly take hours. --foreground: Ctrl-C reaches mc.
mc_timed() {
    local rc=0
    timeout --foreground -k 5 "$MC_LIMIT" mc "$@" || rc=$?
    if (( rc == 124 || rc == 137 )); then
        echo "MinIO gave no answer in ${MC_LIMIT}s (mc $1). Look at: docker logs minio" >&2
    fi
    return "$rc"
}

# mc takes Ctrl-C and exits like any failure: without this the run would go on.
# HUP (a closed terminal): without its trap the temporary file can stay behind.
trap 'exit 130' INT
trap 'exit 129' HUP

# Verify MinIO is configured, auto-configuring the alias from docker/.env if needed
if ! alias_ready; then
    if [ "$DRY_RUN" = true ]; then
        echo "ERROR: MinIO alias 'local' not configured, and --dry-run does not set it up."
        echo "  A real run does, or: mc alias set local http://localhost:9000"
        exit 1
    fi
    if [ -z "$MINIO_ROOT_PASSWORD" ]; then
        echo "ERROR: MinIO alias 'local' not configured, and MINIO_ROOT_PASSWORD is not set in docker/.env."
        echo "  Run scripts/init-secrets.sh first, or configure manually:"
        echo "  mc alias set local http://localhost:9000    (it asks for the key \"admin\" and the password)"
        exit 1
    fi
    echo "Configuring MinIO alias 'local' from docker/.env..."
    # Keys on stdin, not as arguments: those show in `ps` (#407)
    if ! said=$(printf '%s\n' admin "$MINIO_ROOT_PASSWORD" | mc_timed alias set local http://localhost:9000 2>&1); then
        # own message instead of mc's
        case $said in
            *"Invalid secret key"*) said="mc refuses MINIO_ROOT_PASSWORD as too short" ;;
        esac
        echo "ERROR: cannot set up the mc alias 'local': $said" >&2
        exit 1
    fi
    echo "$said"
fi

# A MinIO that takes connections and answers nothing would hold the upload, and with it
# the lock, for a very long time: ask once before anything is sent. Any other failure is
# left to the uploads, which say what mc says.
answer_rc=0
mc_timed ls local/ > /dev/null 2>&1 || answer_rc=$?
if (( answer_rc == 124 || answer_rc == 137 )); then
    echo "ERROR: MinIO gave no answer in ${MC_LIMIT}s. Nothing was uploaded or deleted. Look at: docker logs minio" >&2
    exit 1
fi

# manifest.py DIR OUT: write {path: [size, mtime]} of the files mc mirror uploads and print
# their number, their bytes, the number of links to directories (not followed, so
# not checked) and one of those. A directory that cannot be read is an error: its
# files would be missed by the check.
read -r -d '' MANIFEST_PY <<'PY' || true
import json, os, stat, sys

def stop(error):
    raise error

root, out = sys.argv[1:]
files, links = {}, []
for base, dirs, names in os.walk(root, onerror=stop):
    links += [os.path.relpath(os.path.join(base, d), root) for d in dirs
              if os.path.islink(os.path.join(base, d))]
    for name in names:
        path = os.path.join(base, name)
        try:
            info = os.stat(path)
        except FileNotFoundError:   # a broken link, or gone since the listing
            continue
        if stat.S_ISREG(info.st_mode):
            files[os.path.relpath(path, root)] = info.st_size, info.st_mtime_ns
try:
    with open(out, "w") as handle:
        json.dump(files, handle)
except OSError as e:   # exit 3: the list cannot be written, the files are fine
    print("%s: %s" % (out, e.strerror), file=sys.stderr)
    sys.exit(3)
print(len(files), sum(size for size, _ in files.values()), len(links),
      repr(sorted(links)[0]) if links else "")
PY

# absent.py DIR: fails, with the reason, unless DIR is really not there. [ -d ] is false
# too for a folder below one this user may not enter, and when it or a folder above it
# is a link to nowhere (a disk that is not mounted).
read -r -d '' ABSENT_PY <<'PY' || true
import os, sys

try:
    os.stat(sys.argv[1])
    sys.exit("%s is not a folder" % sys.argv[1])
except FileNotFoundError:
    path = sys.argv[1]
    while path != os.path.dirname(path):
        if os.path.islink(path) and not os.path.exists(path):
            sys.exit("%s is a link to a folder that is not there" % path)
        path = os.path.dirname(path)
except OSError as e:
    sys.exit("%s: %s" % (sys.argv[1], e.strerror))
PY

# verify.py MANIFEST DIR < `mc ls --recursive --json` of the new folder: fails if a
# file of the manifest was rewritten meanwhile, or is not there with the same size
read -r -d '' VERIFY_PY <<'PY' || true
import json, os, sys

with open(sys.argv[1]) as handle:
    files = json.load(handle)
# A rewrite of the same size would pass the size check with mixed content in the
# copy. A file that is gone was read whole or fails the check below.
changed = []
for name, was in sorted(files.items()):
    try:
        info = os.stat(os.path.join(sys.argv[2], name))
    except FileNotFoundError:
        continue
    if [info.st_size, info.st_mtime_ns] != was:
        changed.append(name)
if changed:
    sys.exit("%d of %d files changed during the upload, e.g. %r" % (len(changed), len(files), changed[0]))
remote = {}
for line in sys.stdin:
    if line.strip():
        entry = json.loads(line)
        if entry.get("status") != "success":
            sys.exit("mc ls reported an error")
        if entry.get("type") == "file":
            remote[entry["key"]] = entry["size"]
bad = sorted(name for name, (size, _) in files.items() if remote.get(name) != size)
if bad:
    sys.exit("%d of %d files are missing or differ in size, e.g. %r" % (len(bad), len(files), bad[0]))
PY

# copies.py < `mc ls --recursive --json` of one source
#   fuller THIS_RUN FILES BYTES DRY_RUN: print "stamp files bytes" of a marked copy
#     that holds more than twice this run's files or bytes, if there is one
#   plan KEEP PRUNE_UNMARKED DRY_RUN THIS_RUN [FILES BYTES]: print what to do, a
#     line per folder: "delete stamp marked|unmarked", "left stamp" (no mark), or
#     once "refuse stamp files bytes" (too full to lose) or "later stamp" (marked
#     after THIS_RUN); then nothing is deleted. FILES BYTES: of this run's new copy
read -r -d '' COPIES_PY <<'PY' || true
import json, re, sys

stamp = re.compile(r"[0-9]{8}-[0-9]{6}")
folders, marks = {}, set()   # folder -> [files, bytes]
for line in sys.stdin:
    if not line.strip():
        continue
    entry = json.loads(line)
    if entry.get("status") != "success":
        sys.exit("mc ls reported an error")
    if entry["type"] != "file":
        continue
    top, slash, _ = entry["key"].partition("/")
    if slash and stamp.fullmatch(top):
        held = folders.setdefault(top, [0, 0])
        held[0] += 1
        held[1] += entry["size"]
    elif not slash and top.endswith(".complete") and stamp.fullmatch(top[:-9]):
        marks.add(top[:-9])
marked = marks & set(folders)   # a mark without its folder is not a copy

def fuller(files, size, among):
    larger = [s for s in among if folders[s][0] > 2 * files or folders[s][1] > 2 * size]
    return max(larger, key=lambda s: (folders[s][1], folders[s][0])) if larger else None

if sys.argv[1] == "fuller":
    current, files, size = sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    # a listing without what was just uploaded may be missing older copies too
    if sys.argv[5] != "true" and current not in folders:
        sys.exit("the copy of this run is not in the listing")
    found = fuller(files, size, marked - {current})
    if found:
        print(found, *folders[found])
    sys.exit(0)

keep, prune_unmarked, dry_run = int(sys.argv[2]), sys.argv[3] == "true", sys.argv[4] == "true"
now, new = sys.argv[5], sys.argv[6:]
current = now if new else None
if current and not dry_run and current not in marked:
    sys.exit("the copy of this run is not in the listing")
kept = (([current] if current else []) + sorted(marked - {current}, reverse=True))[:keep]
doomed = set()
if keep and len(kept) == keep:
    doomed = {s for s in folders if s < min(kept) and (s in marked or prune_unmarked)}
# a copy "from the future": which ones are the newest cannot be told
later = [s for s in marked if s > now]
if doomed and later:
    print("later", max(later))
    doomed = set()
if doomed:
    files, size = (int(new[0]), int(new[1])) if new else folders[kept[0]]
    found = fuller(files, size, doomed)
    if found:
        print("refuse", found, *folders[found])
        doomed = set()
for folder in sorted(folders):
    if folder in doomed:
        print("delete", folder, "marked" if folder in marked else "unmarked")
    elif folder not in marked:
        print("left", folder)
PY

py() { python3 -I -X utf8 -c "$@"; }

MANIFEST=$(mktemp) || {
    echo "ERROR: cannot make a temporary file in ${TMPDIR:-/tmp} (disk full or not writable?). Nothing was uploaded or deleted." >&2
    exit 1
}
trap 'rm -f "$MANIFEST"' EXIT

FAILED=()   # sources that could not be uploaded and checked
SENT=false          # true: files went up and passed the check
LIST_FAILED=false   # true: a source's folder in the bucket could not be listed

# source_failed PREFIX REASON
source_failed() {
    echo "ERROR: $1: $2" >&2
    FAILED+=("$1")
}

declare -A NEW_COPIES=()   # source (bucket prefix) -> "files bytes" of its new copy

# not_counted PREFIX REASON
not_counted() {
    echo "  NOT MARKED, pruning skipped for $MINIO_BUCKET/$1/: $2."
    echo "    This copy does not count, and nothing of this source is deleted."
}

# sync_source NAME WHAT DIR PREFIX
sync_source() {
    local name=$1 what=$2 dir=$3 prefix=$4 inside="" found count bytes links link listing fuller other others size rc=0
    local base="$MINIO_BUCKET/$prefix"
    local dest="$base/$TIMESTAMP"
    if [ -d "$dir" ]; then
        inside=$(ls -A "$dir") || { source_failed "$prefix" "cannot read $dir"; return 0; }
    else
        py "$ABSENT_PY" "$dir" || { source_failed "$prefix" "cannot read $dir"; return 0; }
    fi
    if [ -z "$inside" ]; then
        echo "  ⊘ No $what found (skip)"
        return 0
    fi
    # Listed before the upload: files a training run adds meanwhile do not count
    found=$(py "$MANIFEST_PY" "$dir" "$MANIFEST") || rc=$?
    # The other sources would fail the same way, so the run ends here
    if [ "$rc" -eq 3 ]; then
        echo "ERROR: cannot write the list of files to upload (see above): is ${TMPDIR:-/tmp} full?" >&2
        echo "  The checkpoints are not at fault. Nothing was deleted; run again when there is room." >&2
        exit 1
    fi
    [ "$rc" -eq 0 ] || { source_failed "$prefix" "cannot read everything under $dir"; return 0; }
    read -r count bytes links link <<<"$found"
    count=${count:-0}
    bytes=${bytes:-0}
    links=${links:-0}
    if [ "$DRY_RUN" = true ]; then
        echo "Would upload $count file(s) from $dir/ to $dest/"
    else
        echo "Syncing $what..."
        mc mirror --overwrite "$dir/" "$dest/" \
            || { source_failed "$prefix" "the upload of $dir to $dest/ failed"; return 0; }
        if [ "$count" -gt 0 ]; then
            listing=$(mc_timed ls --recursive --json "$dest/") \
                || { source_failed "$prefix" "cannot list $dest/ to check the upload"; return 0; }
            py "$VERIFY_PY" "$MANIFEST" "$dir" <<<"$listing" \
                || { source_failed "$prefix" "the copy in $dest/ failed the check"; return 0; }
            SENT=true
        fi
    fi
    if [ "$links" -gt 0 ]; then
        not_counted "$prefix" "$dir holds $links link(s) to directories (e.g. $link), whose contents are not checked"
    elif [ "$count" -gt 0 ]; then
        # (only empty directories: nothing reaches the bucket, so that is no copy)
        if ! listing=$(mc_timed ls --recursive --json "$base/") \
            || ! fuller=$(py "$COPIES_PY" fuller "$TIMESTAMP" "$count" "$bytes" "$DRY_RUN" <<<"$listing"); then
            warn "cannot compare with the older copies in $base/: this copy is not marked, nothing deleted there"
        elif [ -n "$fuller" ]; then
            read -r other others size <<<"$fuller"
            not_counted "$prefix" "it has $count file(s), $bytes bytes, less than half of $base/$other/ ($others files, $size bytes). If the smaller set is right: mc rm $base/$other.complete"
        else
            if [ "$DRY_RUN" = false ]; then
                printf '%s files checked\n' "$count" | mc pipe "$dest.complete" > /dev/null \
                    || { source_failed "$prefix" "cannot mark $dest/ as complete"; return 0; }
            fi
            NEW_COPIES[$prefix]="$count $bytes"
        fi
    fi
    [ "$DRY_RUN" = true ] || echo "  ✓ $name synced"
}

# retain PREFIX KEEP: name the folders without a mark and delete what copies.py
# plans (KEEP 0: nothing). A failure here only warns: the next run tries again.
retain() {
    local prefix=$1 keep=$2 listing plan action folder first second files size quiet=false
    local base="$MINIO_BUCKET/$prefix"
    local -a new=()
    if [ "$keep" -gt 0 ] && [ -n "${NEW_COPIES[$prefix]:-}" ]; then
        read -r files size <<<"${NEW_COPIES[$prefix]}"
        new=("$files" "$size")
    fi
    listing=$(mc_timed ls --recursive --json "$base/") || {
        LIST_FAILED=true
        warn "cannot list $base/: nothing deleted there, unmarked folders not named"
        return 0
    }
    plan=$(py "$COPIES_PY" plan "$keep" "$PRUNE_UNMARKED" "$DRY_RUN" "$TIMESTAMP" "${new[@]}" <<<"$listing") \
        || { LIST_FAILED=true; warn "cannot tell the copies in $base/ apart: nothing deleted there"; return 0; }
    while read -r action folder first second; do
        case "$action" in
            left)
                echo "  left alone (no .complete mark): $base/$folder/" ;;
            refuse)
                quiet=true
                echo "  PRUNING SKIPPED for $base/: $base/$folder/ ($first files, $second bytes) holds more than twice the newest copy" ;;
            later)
                quiet=true
                echo "  PRUNING SKIPPED for $base/: $base/$folder/ is dated later than this run (wrong clock?). If it is not the newest copy: mc rm $base/$folder.complete" ;;
            delete)
                quiet=true
                if [ "$DRY_RUN" = true ]; then
                    echo "  would delete $base/$folder/ ($first)"
                # The mark first: a folder half deleted must no longer count as a copy
                elif [ "$first" = marked ] && ! mc rm --force "$base/$folder.complete" < /dev/null > /dev/null; then
                    warn "cannot delete $base/$folder.complete: $folder/ is kept"
                elif mc rm --recursive --force "$base/$folder/" < /dev/null > /dev/null; then
                    echo "  deleted $base/$folder/ ($first)"
                else
                    warn "cannot delete $base/$folder/"
                fi ;;
        esac
    done <<<"$plan"
    [ "$keep" -eq 0 ] || [ "$quiet" = true ] || echo "  $base/: nothing to delete"
}

if [ "$PRUNE_ONLY" = false ]; then
    sync_source "Axolotl" "Axolotl checkpoints" "$CHECKPOINT_DIR/axolotl" axolotl
    sync_source "Kohya LoRAs" "Kohya LoRAs" "/data/models/comfyui/loras" loras
    sync_source "Unsloth" "Unsloth checkpoints" "$CHECKPOINT_DIR/unsloth" unsloth
    sync_source "Kohya training outputs" "Kohya training outputs" "$CHECKPOINT_DIR/kohya" kohya-outputs
fi

echo ""
if [ "${#FAILED[@]}" -gt 0 ]; then
    echo "ERROR: not synced: ${FAILED[*]}" >&2
    echo "  Nothing was deleted from $MINIO_BUCKET. If a training was writing there, run again when it is done." >&2
    exit 1
fi

# Retention, only after every upload above passed
if [ "$KEEP" -eq 0 ]; then
    echo "Retention is off (keep 0): nothing is deleted. See --help before turning it on."
else
    echo "Keeping the newest $KEEP marked copies of each source..."
fi
for prefix in axolotl loras unsloth kohya-outputs; do
    # Without a new marked copy of a source, nothing of it goes
    if [ "$PRUNE_ONLY" = true ] || [ -n "${NEW_COPIES[$prefix]:-}" ]; then
        retain "$prefix" "$KEEP"
    else
        retain "$prefix" 0
    fi
done

echo ""
[ "$WARNINGS" -eq 0 ] || echo "WARNING: $WARNINGS warning(s), see above" >&2
if [ "$DRY_RUN" = true ]; then
    echo "Dry run complete: nothing was uploaded or deleted."
    exit 0
fi
# Nothing to upload and no listing: the run has not seen that MinIO works
if [ "$LIST_FAILED" = true ] && [ "$SENT" = false ]; then
    echo "ERROR: nothing was uploaded, and $MINIO_BUCKET could not be listed (see above)." >&2
    echo "  Try: mc ls $MINIO_BUCKET/    Look at: docker logs minio" >&2
    exit 1
fi
if [ "$PRUNE_ONLY" = true ]; then
    echo "Pruning complete. Verify with:"
else
    echo "Sync complete. Verify with:"
fi
echo "  mc ls $MINIO_BUCKET/"
