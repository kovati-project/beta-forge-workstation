#!/usr/bin/env bash
# Test harness for scripts/sync-checkpoints.sh. Runs a copy of the real script, with
# /data pointed into a temp directory, against a stub `mc` that keeps the "bucket" in a
# directory and a stub `date`. No MinIO, no network, no /data. What it can NOT prove:
# that the real mc lists, mirrors and removes the way the stub does.
#
# Usage: bash scripts/tests/test-sync-checkpoints.sh [-h|--help]   (exit 0 = all passed)

set -uo pipefail

case "${1-}" in
    -h|--help) echo "Usage: bash scripts/tests/test-sync-checkpoints.sh   (no options; exit 0 = all passed)"; exit 0 ;;
    "") ;;
    *) echo "ERROR: unknown argument: $1" >&2; exit 2 ;;
esac

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
trap 'chmod -R u+rwx "$WORK" 2>/dev/null; rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; sed 's/^/       | /' <<<"${OUT:-}" | tail -12; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}

STUB="$WORK/bin"
REPO="$WORK/repo"
DATA="$WORK/data"
STORE="$WORK/store"
LOG="$WORK/calls"
mkdir -p "$STUB" "$REPO/scripts" "$REPO/docker" "$WORK/home" "$WORK/tmp"
cp -R "$ROOT/scripts/lib" "$REPO/scripts/"
sed "s|/data/|$DATA/|g" "$ROOT/scripts/sync-checkpoints.sh" > "$REPO/scripts/sync-checkpoints.sh"

# mc stub. Objects are files under $STUB_STORE; an empty directory is no folder, as
# in S3. Knobs (env), each a source prefix such as "unsloth" unless said otherwise:
#   STUB_MIRROR_FAIL     uploads one file, then exits 1
#   STUB_MIRROR_SHORT    leaves one file out and still exits 0
#   STUB_MIRROR_CUT      uploads one file one byte short and exits 0
#   STUB_MIRROR_GROW     a new local file appears during the upload
#   STUB_PIPE_FAIL       the completion mark cannot be written
#   STUB_LS_FAIL         any ls of that prefix fails
#   STUB_PLAN_LS         of the ls without --recursive: "fail", "error" (an error
#                        answer with exit 0), "junk" (not JSON) or "empty"
#   STUB_RM_FAIL         rm of a path that ends in this text fails
cat > "$STUB/mc" <<'EOF'
#!/usr/bin/env python3
import json, os, shutil, sys

args = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a") as log:
    log.write("mc " + " ".join(args) + "\n")
store = os.environ["STUB_STORE"]
words = [a for a in args if not a.startswith("--")]
command = words[0]
knob = os.environ.get


def path_of(url):
    return os.path.join(store, url.rstrip("/"))


def prefix_of(url):
    return url.split("/")[2]


def files_under(root):
    for base, _, names in os.walk(root):
        for name in names:
            full = os.path.join(base, name)
            yield os.path.relpath(full, root), full


def entry(kind, key, size):
    print(json.dumps({"status": "success", "type": kind, "key": key, "size": size}))


if command == "alias":
    sys.exit(0)
if command == "mirror":
    source, dest = words[1], words[2]
    prefix = prefix_of(dest)
    found = sorted((name, full) for name, full in files_under(source) if os.path.isfile(full))
    if knob("STUB_MIRROR_SHORT") == prefix:
        found = found[1:]
    for number, (name, full) in enumerate(found):
        target = os.path.join(path_of(dest), name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(full, target)
        if knob("STUB_MIRROR_CUT") == prefix and number == 0:
            os.truncate(target, os.path.getsize(target) - 1)
        if knob("STUB_MIRROR_FAIL") == prefix:
            sys.exit("mc: <ERROR> Failed to copy")
    if knob("STUB_MIRROR_GROW") == prefix:
        with open(os.path.join(source, "written-during-upload"), "w") as handle:
            handle.write("new")
elif command == "pipe":
    if knob("STUB_PIPE_FAIL") == prefix_of(words[1]):
        sys.exit("mc: <ERROR> Unable to write")
    data = sys.stdin.buffer.read()
    with open(path_of(words[1]), "wb") as handle:
        handle.write(data)
elif command == "ls":
    url = words[1]
    recursive = "--recursive" in args
    how = None if recursive else knob("STUB_PLAN_LS")
    if how == "junk":
        print("mc: something that is not JSON")
        sys.exit(0)
    if how == "empty":
        sys.exit(0)
    if how in ("fail", "error") or knob("STUB_LS_FAIL") == prefix_of(url):
        print(json.dumps({"status": "error", "error": {"message": "Access Denied."}}))
        sys.exit(0 if how == "error" else 1)
    root = path_of(url)
    if recursive:
        for name, full in sorted(files_under(root)):
            entry("file", name, os.path.getsize(full))
    elif os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            full = os.path.join(root, name)
            if os.path.isfile(full):
                entry("file", name, os.path.getsize(full))
            elif any(files_under(full)):
                entry("folder", name + "/", 0)
elif command == "rm":
    url = words[1]
    if knob("STUB_RM_FAIL") and url.endswith(knob("STUB_RM_FAIL")):
        sys.exit("mc: <ERROR> Failed to remove")
    if "--recursive" in args:
        shutil.rmtree(path_of(url))
    else:
        os.remove(path_of(url))
else:
    sys.exit("stub mc: unhandled: " + " ".join(args))
EOF

REAL_DATE="$(type -P date)"
cat > "$STUB/date" <<EOF
#!/usr/bin/env bash
if [ "\${1:-}" = "+%Y%m%d-%H%M%S" ]; then echo "\${STUB_NOW:?}"; else exec "$REAL_DATE" "\$@"; fi
EOF
chmod +x "$STUB"/*

SOURCES="axolotl loras unsloth kohya-outputs"
NOW=20260601-120000
BUCKET="$STORE/local/models"

# new_case: two files in each of the four sources and an empty bucket
new_case() {
    rm -rf "$DATA" "$STORE"
    local d
    for d in checkpoints/axolotl checkpoints/unsloth checkpoints/kohya models/comfyui/loras; do
        mkdir -p "$DATA/$d/run/checkpoint-1"
        printf 'weights of %s\n' "$d" > "$DATA/$d/run/checkpoint-1/model.safetensors"
        printf '{}\n' > "$DATA/$d/run/config.json"
    done
    mkdir -p "$BUCKET"
    printf 'MINIO_ROOT_PASSWORD=fake-test-value\n' > "$REPO/docker/.env"
}

# seed <prefix> <stamp> [unmarked]: a copy made earlier
seed() {
    mkdir -p "$BUCKET/$1/$2"
    echo old > "$BUCKET/$1/$2/model.safetensors"
    [ "${3:-}" = unmarked ] || echo ok > "$BUCKET/$1/$2.complete"
}
seed_all() { local p; for p in $SOURCES; do seed "$p" "$@"; done; }

# copies <prefix> / marks <prefix>: what the bucket holds, oldest first, on one line
copies() { find "$BUCKET/$1" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' 2>/dev/null | sort | tr '\n' ' ' | sed 's/ $//'; }
marks() { find "$BUCKET/$1" -mindepth 1 -maxdepth 1 -name '*.complete' -printf '%f\n' 2>/dev/null | sed 's/\.complete$//' | sort | tr '\n' ' ' | sed 's/ $//'; }
has_copies() { # <prefix> <stamps...>
    local p=$1
    shift
    [ "$(copies "$p")" = "$*" ] || { echo "       $p holds: $(copies "$p")"; return 1; }
}
all_have() { local p; for p in $SOURCES; do has_copies "$p" "$@" || return 1; done; }
snapshot() { (cd "$STORE" && find . -type f -printf '%p %s\n' | sort); }

# run [VAR=value...] -- [script args...]: sets RC and OUT
run() {
    local vars=()
    while [ $# -gt 0 ] && [ "$1" != -- ]; do vars+=("$1"); shift; done
    [ $# -eq 0 ] || shift
    : > "$LOG"
    OUT=$(env -i PATH="$STUB:/usr/bin:/bin" HOME="$WORK/home" TMPDIR="$WORK/tmp" LC_ALL=C \
        STUB_LOG="$LOG" STUB_STORE="$STORE" STUB_NOW="$NOW" ${vars[@]+"${vars[@]}"} \
        timeout 60 bash "$REPO/scripts/sync-checkpoints.sh" "$@" 2>&1)
    RC=$?
}
says() { grep -qF -- "$1" <<<"$OUT"; }
called() { grep -q -- "$1" "$LOG"; }
no_rm() { ! called '^mc rm'; }

echo "arguments"
new_case
for a in --help -h "--dry-run --help"; do
    # shellcheck disable=SC2086  # the words of $a are the arguments
    run -- $a
    check "$a: the usage, exit 0, mc not called" eval '[ "$RC" -eq 0 ] && says "Usage:" && [ ! -s "$LOG" ]'
done
for a in "--keep" "--keep abc" "--keep -1" "--keep=" "--keep 1234567" "--nope" "one two"; do
    # shellcheck disable=SC2086
    run -- $a
    check "$a: exit 2, mc not called" eval '[ "$RC" -eq 2 ] && says "ERROR:" && [ ! -s "$LOG" ]'
done

echo "a first run"
new_case
run -- some-profile
check "exits 0" [ "$RC" -eq 0 ]
check "says the profile is ignored" says "'some-profile' is ignored"
check "one copy of every source" all_have "$NOW"
check "each copy is marked" [ "$(marks axolotl) $(marks loras) $(marks unsloth) $(marks kohya-outputs)" = "$NOW $NOW $NOW $NOW" ]
check "nothing is removed" no_rm

echo "default: keeps the newest 3 checked copies"
new_case
for s in 20260101-000000 20260201-000000 20260301-000000 20260401-000000; do seed_all "$s"; done
seed_all 20251201-000000 unmarked
seed axolotl manual-backup unmarked
echo note > "$BUCKET/axolotl/readme.txt"
run --
check "exits 0" [ "$RC" -eq 0 ]
check "keeps this run and the two newest older ones" has_copies loras 20260301-000000 20260401-000000 "$NOW"
check "in every source" eval 'has_copies unsloth 20260301-000000 20260401-000000 "$NOW" && has_copies kohya-outputs 20260301-000000 20260401-000000 "$NOW" && has_copies axolotl 20260301-000000 20260401-000000 "$NOW" manual-backup'
check "the marks of the deleted copies go too" [ "$(marks loras)" = "20260301-000000 20260401-000000 $NOW" ]
check "a folder that is not a timestamp stays" [ -d "$BUCKET/axolotl/manual-backup" ]
check "a file that is not a mark stays" [ -f "$BUCKET/axolotl/readme.txt" ]
check "says what it deleted" says "deleted local/models/loras/20260101-000000/ (marked)"
check "and that the unmarked old copy was one" says "deleted local/models/loras/20251201-000000/ (unmarked)"
check "the mark is removed before its folder" eval '[ "$(grep -n "^mc rm .*loras/20260101-000000.complete" "$LOG" | cut -d: -f1)" -lt "$(grep -n "^mc rm .*loras/20260101-000000/" "$LOG" | cut -d: -f1)" ]'

echo "fewer checked copies than N: nothing is deleted"
new_case
seed_all 20250101-000000 unmarked
seed_all 20250201-000000 unmarked
seed_all 20260401-000000
run --
check "exits 0" [ "$RC" -eq 0 ]
check "all copies are there" has_copies loras 20250101-000000 20250201-000000 20260401-000000 "$NOW"
check "nothing is removed" no_rm
NOW=20260602-120000 run --
check "the third checked copy lets the unmarked ones go" all_have 20260401-000000 20260601-120000 20260602-120000

echo "copies of failed runs do not push good ones out"
new_case
seed_all 20260101-000000
seed_all 20260201-000000
seed_all 20260301-000000
seed_all 20260401-000000 unmarked   # interrupted
seed_all 20260501-000000 unmarked
run --
check "exits 0" [ "$RC" -eq 0 ]
check "3 checked copies stay, the partial ones between them too" \
    has_copies loras 20260201-000000 20260301-000000 20260401-000000 20260501-000000 "$NOW"

echo "a mark without a folder is not a copy"
new_case
seed loras 20260101-000000
seed loras 20260201-000000
echo ok > "$BUCKET/loras/20260301-000000.complete"
echo ok > "$BUCKET/loras/20260401-000000.complete"
run --
check "both real copies stay" has_copies loras 20260101-000000 20260201-000000 "$NOW"

echo "--keep 1 and --keep 0"
new_case
seed_all 20260101-000000
seed_all 20260201-000000 unmarked
run -- --keep 1
check "--keep 1: exits 0" [ "$RC" -eq 0 ]
check "--keep 1: only the copy of this run stays" all_have "$NOW"
new_case
for s in 20260101-000000 20260201-000000 20260301-000000 20260401-000000; do seed_all "$s"; done
run -- --keep=0
check "--keep=0: exits 0" [ "$RC" -eq 0 ]
check "--keep=0: every copy stays" all_have 20260101-000000 20260201-000000 20260301-000000 20260401-000000 "$NOW"
check "--keep=0: says so" says "Retention is off"

echo "the copy of this run stays even when older copies carry later dates"
new_case
seed_all 20270101-000000
seed_all 20270201-000000
run -- --keep 1
check "exits 0" [ "$RC" -eq 0 ]
check "this run's copy is not deleted" all_have "$NOW" 20270101-000000 20270201-000000

echo "where N comes from"
three_old() { new_case; seed_all 20260101-000000; seed_all 20260201-000000; seed_all 20260301-000000; }
three_old
printf 'SYNC_CHECKPOINTS_KEEP=1\n' >> "$REPO/docker/.env"
run --
check "docker/.env" all_have "$NOW"
three_old
printf 'SYNC_CHECKPOINTS_KEEP=1\n' >> "$REPO/docker/.env"
run SYNC_CHECKPOINTS_KEEP=2 --
check "the environment wins over docker/.env" all_have 20260301-000000 "$NOW"
three_old
run SYNC_CHECKPOINTS_KEEP=1 -- --keep 3
check "--keep wins over the environment" all_have 20260201-000000 20260301-000000 "$NOW"
three_old
run SYNC_CHECKPOINTS_KEEP=08 --
check "08 is eight" eval '[ "$RC" -eq 0 ] && no_rm'
three_old
printf 'SYNC_CHECKPOINTS_KEEP=three\n' >> "$REPO/docker/.env"
run --
check "a bad value: exit 2 before anything" eval '[ "$RC" -eq 2 ] && says "SYNC_CHECKPOINTS_KEEP" && [ ! -s "$LOG" ]'

# unsloth is the third source: two copies are uploaded and checked before it
for knob in STUB_MIRROR_FAIL STUB_MIRROR_SHORT STUB_MIRROR_CUT STUB_PIPE_FAIL STUB_LS_FAIL; do
    echo "upload not complete ($knob)"
    three_old
    run "$knob=unsloth" -- --keep 1
    check "exits 1" [ "$RC" -eq 1 ]
    check "says nothing was deleted" says "Nothing was deleted"
    check "removes nothing, of the earlier sources either" no_rm
    check "the bad copy is not marked" eval '[[ " $(marks unsloth) " != *" $NOW "* ]]'
    check "the old copies are there" has_copies loras 20260101-000000 20260201-000000 20260301-000000 "$NOW"
done

echo "files that appear during the upload"
three_old
run STUB_MIRROR_GROW=unsloth -- --keep 1
check "do not fail the check" eval '[ "$RC" -eq 0 ] && has_copies unsloth "$NOW"'

echo "links in a source"
new_case
ln -s run/config.json "$DATA/checkpoints/axolotl/latest.json"
ln -s run "$DATA/checkpoints/axolotl/latest"
ln -s nowhere "$DATA/checkpoints/axolotl/broken"
run --
check "linked files are checked, linked and broken directories are not" [ "$RC" -eq 0 ]
check "the linked file was uploaded" [ -f "$BUCKET/axolotl/$NOW/latest.json" ]

if [ "$(id -u)" -ne 0 ]; then
    echo "a directory that cannot be read"
    three_old
    mkdir -p "$DATA/checkpoints/unsloth/locked"
    echo x > "$DATA/checkpoints/unsloth/locked/file"
    chmod 000 "$DATA/checkpoints/unsloth/locked"
    run -- --keep 1
    check "exits 1" [ "$RC" -eq 1 ]
    check "says so" says "cannot read everything"
    check "removes nothing" no_rm
    chmod 700 "$DATA/checkpoints/unsloth/locked"
fi

echo "sources with nothing to upload"
three_old
rm -rf "$DATA/checkpoints/axolotl" "$DATA/checkpoints/unsloth/run"
find "$DATA/checkpoints/kohya" -type f -delete
run -- --keep 1
check "exits 0" [ "$RC" -eq 0 ]
for p in axolotl unsloth kohya-outputs; do
    check "$p: no new copy, so its old ones stay" has_copies "$p" 20260101-000000 20260201-000000 20260301-000000
done
check "only empty directories: no mark" [ "$(marks kohya-outputs)" = "20260101-000000 20260201-000000 20260301-000000" ]
check "the source that was uploaded is pruned" has_copies loras "$NOW"

for how in fail error junk empty; do
    echo "the listing for retention: $how"
    three_old
    run "STUB_PLAN_LS=$how" -- --keep 1
    check "exits 0: the upload is fine" [ "$RC" -eq 0 ]
    check "warns" says "nothing deleted there"
    check "removes nothing" no_rm
done

echo "a delete that fails"
three_old
run STUB_RM_FAIL=loras/20260101-000000.complete -- --keep 1
check "the mark: exits 0 and warns" eval '[ "$RC" -eq 0 ] && says "WARNING: cannot delete"'
check "the mark: its folder is kept" has_copies loras 20260101-000000 "$NOW"
three_old
run STUB_RM_FAIL=loras/20260101-000000/ -- --keep 1
check "the folder: exits 0 and warns" eval '[ "$RC" -eq 0 ] && says "WARNING: cannot delete"'
check "the folder: it no longer counts as checked" [ "$(marks loras)" = "$NOW" ]
NOW=20260602-120000 run -- --keep 1
check "the next run deletes it" has_copies loras 20260602-120000

echo "--dry-run"
three_old
seed_all 20251201-000000 unmarked
before=$(snapshot)
run -- --dry-run --keep 2
check "exits 0" [ "$RC" -eq 0 ]
check "the bucket is unchanged" [ "$(snapshot)" = "$before" ]
check "no upload, mark or removal" eval '! called "^mc \(mirror\|pipe\|rm\)"'
check "names the upload" says "Would upload 2 file(s) from $DATA/checkpoints/unsloth/ to local/models/unsloth/$NOW/"
would=$(sed -n 's/^  would delete \(.*\) (.*)$/\1/p' <<<"$OUT" | sort)
check "names what would be deleted (3 of each source)" [ "$(grep -c . <<<"$would")" -eq 12 ]
run -- --keep 2
did=$(sed -n 's/^  deleted \(.*\) (.*)$/\1/p' <<<"$OUT" | sort)
check "the real run deletes exactly that" [ "$did" = "$would" ]
new_case
seed_all 20260401-000000
run -- --dry-run
check "below N: would delete nothing" eval '[ "$RC" -eq 0 ] && ! says "would delete" && says "nothing to delete"'

echo "two runs at once"
new_case
OUT=$(flock -n "$REPO/scripts/sync-checkpoints.sh" env -i PATH="$STUB:/usr/bin:/bin" STUB_LOG="$LOG" \
    STUB_STORE="$STORE" STUB_NOW="$NOW" bash "$REPO/scripts/sync-checkpoints.sh" 2>&1)
RC=$?
check "the second is refused" eval '[ "$RC" -eq 1 ] && says "another sync-checkpoints.sh is running"'

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
