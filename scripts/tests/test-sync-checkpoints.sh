#!/usr/bin/env bash
# Test harness for scripts/sync-checkpoints.sh. Runs a copy of the real script, with
# /data pointed into a temp directory, against a stub `mc` that keeps the "bucket" in a
# directory and a stub `date`. The script's PATH holds only the stubs and a few named
# tools. No MinIO, no network, no /data. What it can NOT prove: that the real mc lists,
# mirrors and removes the way the stub does.
#
# Usage: bash scripts/tests/test-sync-checkpoints.sh [-h|--help]   (exit 0 = all passed)

# shellcheck disable=SC2016  # the single-quoted words after `eval` are expanded by eval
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
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; sed 's/^/       | /' <<<"${OUT:-}" | tail -14; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}

STUB="$WORK/bin"
TOOLS="$WORK/tools"
NOFLOCK="$WORK/tools-without-flock"
REPO="$WORK/repo"
DATA="$WORK/data"
STORE="$WORK/store"
LOG="$WORK/calls"
ALL_CALLS="$WORK/all-calls"
mkdir -p "$STUB" "$TOOLS" "$NOFLOCK" "$REPO/scripts" "$REPO/docker" "$WORK/tmp" \
    "$WORK/home/.mc" "$WORK/nohome"
echo '{}' > "$WORK/home/.mc/config.json"
: > "$ALL_CALLS"
cp -R "$ROOT/scripts/lib" "$REPO/scripts/"
sed "s|/data/|$DATA/|g" "$ROOT/scripts/sync-checkpoints.sh" > "$REPO/scripts/sync-checkpoints.sh"

for tool in bash env cat sed awk grep dirname basename readlink ls ln rm mktemp python3 flock printenv timeout; do
    # the system's own first: under `env -i` a toolcache python may not start
    path=$(PATH="/usr/bin:/bin:$PATH"; type -P "$tool") || { echo "ABORT: $tool not found" >&2; exit 1; }
    ln -s "$path" "$TOOLS/$tool"
    [ "$tool" = flock ] || ln -s "$path" "$NOFLOCK/$tool"
done

# mc stub. Objects are files under $STUB_STORE; an empty directory is no folder, as
# in S3. Knobs (env), each a source prefix such as "unsloth" unless said otherwise:
#   STUB_MIRROR_FAIL     uploads one file, then exits 1
#   STUB_MIRROR_SHORT    leaves one file out and still exits 0
#   STUB_MIRROR_CUT      uploads one file one byte short and exits 0
#   STUB_MIRROR_GROW     a new local file appears during the upload
#   STUB_MIRROR_REWRITE  a local file is rewritten during the upload, same size
#   STUB_MIRROR_INT      sends SIGINT to the script and exits 1, as mc on Ctrl-C
#   STUB_RM_INT          the same, for rm of a path that ends in this text
#   STUB_PIPE_FAIL       the completion mark cannot be written
#   STUB_LS_FAIL         the ls of the new folder fails
#   STUB_PLAN_LS         of the ls of a whole source: "fail", "error" (an error answer
#                        with exit 0), "junk" (not JSON) or "empty"; from the
#                        STUB_PLAN_LS_FROM-th such ls of a source on (default 1)
#   STUB_RM_FAIL         rm of a path that ends in this text fails
#   STUB_RM_KILL         rm of a path that ends in this text removes one file, then
#                        sends SIGTERM to the script
#   STUB_ALIAS_RC        exit status of `alias ls`
#   STUB_ALIAS_NOKEYS    `alias ls` answers as a new mc does: `local` without keys
#   STUB_ALIAS_SET_ERR   `alias set` fails with this reason
#   STUB_HANG            a command starting with this never answers ("$" at its end:
#                        only the whole command); the timeout stub cuts it after 1 s
#   STUB_HANG_INT        the same start: SIGINT to the script, which runs mc through
#                        timeout, then exit 1
#   STUB_GROUP_HUP       a command starting with this sends SIGHUP to its process
#                        group (only under setsid)
cat > "$STUB/mc" <<'EOF'
#!/usr/bin/env python3
import json, os, re, shutil, signal, sys, time

args = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a") as log:
    log.write("mc " + " ".join(args) + "\n")
store = os.environ["STUB_STORE"]
words = [a for a in args if not a.startswith("--")]
command = words[0]
knob = os.environ.get
if knob("STUB_HANG") and (" ".join(args) + "$").startswith(knob("STUB_HANG")):
    time.sleep(30)
    sys.exit(1)
if knob("STUB_GROUP_HUP") and " ".join(args).startswith(knob("STUB_GROUP_HUP")):
    os.kill(0, signal.SIGHUP)
    time.sleep(5)
if knob("STUB_HANG_INT") and " ".join(args).startswith(knob("STUB_HANG_INT")):
    with open("/proc/%d/stat" % os.getppid()) as handle:
        script = int(handle.read().rpartition(")")[2].split()[1])
    os.kill(script, signal.SIGINT)
    sys.exit(1)


def path_of(url):
    return os.path.join(store, url.rstrip("/"))


def prefix_of(url):
    return url.split("/")[2]


def files_under(root):
    for base, _, names in os.walk(root):
        for name in names:
            full = os.path.join(base, name)
            yield os.path.relpath(full, root), full


if command == "alias":
    if words[1] == "ls":
        rc = int(knob("STUB_ALIAS_RC", "0"))
        if rc == 0:
            # the answer of the pinned mc: a field without a value is left out
            entry = {"status": "success", "alias": "local", "URL": "http://localhost:9000",
                     "accessKey": "admin", "secretKey": "fake-stored-key", "api": "S3v4", "path": "auto"}
            if knob("STUB_ALIAS_NOKEYS"):
                del entry["accessKey"], entry["secretKey"], entry["api"]
            if "--json" in args:
                print(json.dumps(entry, separators=(",", ":")))
        sys.exit(rc)
    sys.stdin.read()
    if knob("STUB_ALIAS_SET_ERR"):
        sys.exit("mc: <ERROR> Unable to initialize new alias from the provided credentials. "
                 + knob("STUB_ALIAS_SET_ERR"))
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
    if knob("STUB_MIRROR_INT") == prefix:
        os.kill(os.getppid(), signal.SIGINT)
        sys.exit(1)
    if knob("STUB_MIRROR_REWRITE") == prefix:
        path = os.path.join(source, "run/checkpoint-1/model.safetensors")
        size = os.path.getsize(path)
        with open(path, "r+b") as handle:
            handle.write(b"X" * size)
        os.utime(path, (2000000000, 2000000000))
    if knob("STUB_MIRROR_GROW") == prefix:
        with open(os.path.join(source, "written-during-upload"), "w") as handle:
            handle.write("new")
elif command == "pipe":
    if knob("STUB_PIPE_FAIL") == prefix_of(words[1]):
        sys.exit("mc: <ERROR> Unable to write")
    data = sys.stdin.buffer.read()
    with open(path_of(words[1]), "wb") as handle:
        handle.write(data)
elif command == "ls" and words[1:] == ["local/"]:
    pass
elif command == "ls" and "--recursive" in args:
    url = words[1]
    how = None
    if re.search(r"[0-9]{8}-[0-9]{6}/$", url):
        if knob("STUB_LS_FAIL") == prefix_of(url):
            how = "fail"
    else:
        with open(os.environ["STUB_LOG"]) as log:
            seen = log.read().splitlines().count("mc " + " ".join(args))
        if seen >= int(knob("STUB_PLAN_LS_FROM", "1")):
            how = knob("STUB_PLAN_LS")
    if how == "junk":
        print("mc: something that is not JSON")
    elif how in ("fail", "error"):
        print(json.dumps({"status": "error", "error": {"message": "Access Denied."}}))
        sys.exit(0 if how == "error" else 1)
    elif how != "empty":
        for name, full in sorted(files_under(path_of(url))):
            print(json.dumps({"status": "success", "type": "file", "key": name,
                              "size": os.path.getsize(full)}))
elif command == "rm":
    url = words[1]
    if knob("STUB_RM_FAIL") and url.endswith(knob("STUB_RM_FAIL")):
        sys.exit("mc: <ERROR> Failed to remove")
    if knob("STUB_RM_INT") and url.endswith(knob("STUB_RM_INT")):
        os.kill(os.getppid(), signal.SIGINT)
        sys.exit(1)
    if knob("STUB_RM_KILL") and url.endswith(knob("STUB_RM_KILL")):
        os.remove(sorted(files_under(path_of(url)))[0][1])
        os.kill(os.getppid(), signal.SIGTERM)
        sys.exit(1)
    if "--recursive" in args:
        shutil.rmtree(path_of(url))
    else:
        os.remove(path_of(url))
else:
    sys.exit("stub mc: unhandled: " + " ".join(args))
EOF

# mktemp, or what a full disk makes of it. /dev/full is only linked to: rm removes the link.
REAL_MKTEMP="$(readlink "$TOOLS/mktemp")"
cat > "$STUB/mktemp" <<EOF
#!/usr/bin/env bash
case "\${STUB_MKTEMP:-}" in
    fail) echo "mktemp: failed to create file: No space left on device" >&2; exit 1 ;;
    full) ln -s /dev/full "\$TMPDIR/tmp.full" && echo "\$TMPDIR/tmp.full" ;;
    *) exec "$REAL_MKTEMP" "\$@" ;;
esac
EOF

# timeout is the real one. The script's own calls are logged, and the one that STUB_HANG
# names is cut after 1 s: all others keep the script's limit, however busy the machine.
{
    printf '#!/usr/bin/env bash\nreal=%q\n' "$TOOLS/timeout"
    cat <<'EOF'
if [ "${1:-}" = --foreground ]; then   # --foreground -k 5 SECONDS mc ...
    echo "timeout $*" >> "$STUB_LOG"
    if [ -n "${STUB_HANG:-}" ] && [[ "${*:6}\$" == "$STUB_HANG"* ]]; then set -- "${@:1:3}" 1 "${@:5}"; fi
fi
exec "$real" "$@"
EOF
} > "$STUB/timeout"

REAL_DATE="$(type -P date)"
cat > "$STUB/date" <<EOF
#!/usr/bin/env bash
if [ "\${1:-} \${2:-}" = "-u +%Y%m%d-%H%M%S" ]; then echo "\${STUB_NOW:?}"
elif [ "\${1:-}" = "+%Y%m%d-%H%M%S" ]; then echo 19990101-000000   # local time: not wanted
else exec "$REAL_DATE" "\$@"; fi
EOF

# Commands the script must never run: each call is recorded and fails
TRAPPED="sudo docker curl wget gpg apt apt-get systemctl ssh"
for c in $TRAPPED; do
    printf '#!/usr/bin/env bash\necho "TRAPPED %s $*" >> "$STUB_LOG"\nexit 97\n' "$c" > "$STUB/$c"
done
chmod +x "$STUB"/*

# A stub that is not executable would fall through to the real command
for c in mc date mktemp timeout $TRAPPED; do
    for tools in "$TOOLS" "$NOFLOCK"; do
        found=$(env -i PATH="$STUB:$tools" "$TOOLS/bash" -c 'command -v "$1"' _ "$c")
        [ "$found" = "$STUB/$c" ] && [ -x "$STUB/$c" ] \
            || { echo "ABORT: $c resolves to '$found', not to the stub" >&2; exit 1; }
    done
done

SOURCES="axolotl loras unsloth kohya-outputs"
NOW=20260601-120000
BUCKET="$STORE/local/models"
RUN_HOME="$WORK/home"
RUN_TOOLS="$TOOLS"

# new_case: two files in each of the four sources and an empty bucket
new_case() {
    chmod -R u+rwx "$DATA" 2>/dev/null
    rm -rf "$DATA" "$STORE"
    local d
    for d in checkpoints/axolotl checkpoints/unsloth checkpoints/kohya models/comfyui/loras; do
        mkdir -p "$DATA/$d/run/checkpoint-1"
        printf 'weights of %s\n' "$d" > "$DATA/$d/run/checkpoint-1/model.safetensors"
        printf '{}\n' > "$DATA/$d/run/config.json"
    done
    mkdir -p "$BUCKET"
    rm -f "$REPO/docker/.env"
    printf 'MINIO_ROOT_PASSWORD=fake-test-value\n' > "$REPO/docker/.env"
}
setting() { printf 'SYNC_CHECKPOINTS_KEEP=%s\n' "$1" >> "$REPO/docker/.env"; }

# seed <prefix> <stamp> [unmarked]: a copy made earlier, one small file
seed() {
    mkdir -p "$BUCKET/$1/$2"
    echo old > "$BUCKET/$1/$2/model.safetensors"
    [ "${3:-}" = unmarked ] || echo ok > "$BUCKET/$1/$2.complete"
}
seed_all() { local p; for p in $SOURCES; do seed "$p" "$@"; done; }
# full <prefix> <stamp> <files> [bytes each] [unmarked]: a copy of a given size
full() {
    local i
    mkdir -p "$BUCKET/$1/$2"
    for ((i = 0; i < $3; i++)); do head -c "${4:-1}" /dev/zero > "$BUCKET/$1/$2/file$i"; done
    [ "${5:-}" = unmarked ] || echo ok > "$BUCKET/$1/$2.complete"
}
three_old() { new_case; seed_all 20260101-000000; seed_all 20260201-000000; seed_all 20260301-000000; }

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
    OUT=$(env -i PATH="$STUB:$RUN_TOOLS" HOME="$RUN_HOME" TMPDIR="$WORK/tmp" LC_ALL=C \
        STUB_LOG="$LOG" STUB_STORE="$STORE" STUB_NOW="$NOW" ${vars[@]+"${vars[@]}"} \
        timeout 60 bash "$REPO/scripts/sync-checkpoints.sh" "$@" 2>&1)
    RC=$?
    cat "$LOG" >> "$ALL_CALLS"
}
says() { grep -qF -- "$1" <<<"$OUT"; }
called() { grep -q -- "$1" "$LOG"; }
no_rm() { ! called '^mc rm'; }
ok_and_no_rm() { [ "$RC" -eq 0 ] && no_rm; }

echo "arguments"
new_case
for a in --help -h "--dry-run --help"; do
    # shellcheck disable=SC2086  # the words of $a are the arguments
    run -- $a
    check "$a: the usage, exit 0, mc not called" eval '[ "$RC" -eq 0 ] && says "Usage:" && [ ! -s "$LOG" ]'
done
run -- --help
check "--help states the archive consequence" says "deleted locally is eventually deleted in MinIO"
check "--help gives the way out of a full MinIO" says "--keep 1 --prune-only"
for a in "--keep" "--keep abc" "--keep -1" "--keep=-1" "--keep=" "--keep 1234567" \
    "--keep 99999999999999999999" "--nope" "one two" \
    "--prune-only" "--prune-unmarked" "--prune-only --keep 0" "--prune-unmarked --keep 0"; do
    # shellcheck disable=SC2086
    run -- $a
    check "$a: exit 2, mc not called" eval '[ "$RC" -eq 2 ] && says "ERROR:" && [ ! -s "$LOG" ]'
done

run -- --keep ""
check "--keep with an empty value: exit 2, mc not called" eval '[ "$RC" -eq 2 ] && says "ERROR:" && [ ! -s "$LOG" ]'

echo "a stray word stops the run before anything is uploaded or deleted"
for a in dry-run prune-only some-profile "--keep 1 dry-run" "--dry-run=yes"; do
    three_old
    setting 1
    before=$(snapshot)
    # shellcheck disable=SC2086
    run -- $a
    check "$a: exit 2, mc not called, the bucket unchanged" \
        eval '[ "$RC" -eq 2 ] && says "unknown argument" && [ ! -s "$LOG" ] && [ "$(snapshot)" = "$before" ]'
done
run -- ""
check "an empty argument: exit 2, mc not called" eval '[ "$RC" -eq 2 ] && [ ! -s "$LOG" ]'

echo "a first run"
new_case
run --
check "exits 0" [ "$RC" -eq 0 ]
check "one copy of every source, named by the UTC time" all_have "$NOW"
check "each copy is marked" [ "$(marks axolotl) $(marks loras) $(marks unsloth) $(marks kohya-outputs)" = "$NOW $NOW $NOW $NOW" ]
check "nothing is removed" no_rm

echo "retention is off by default"
new_case
for s in 20260101-000000 20260201-000000 20260301-000000 20260401-000000; do seed_all "$s"; done
seed_all 20251201-000000 unmarked
run --
check "exits 0, removes nothing" ok_and_no_rm
check "every copy is there" all_have 20251201-000000 20260101-000000 20260201-000000 20260301-000000 20260401-000000 "$NOW"
check "says retention is off" says "Retention is off"
check "names the unmarked folder" says "left alone (no .complete mark): local/models/loras/20251201-000000/"

echo "--keep 3: the newest 3 marked copies; unmarked ones are left alone"
new_case
for s in 20260101-000000 20260201-000000 20260301-000000 20260401-000000; do seed_all "$s"; done
seed_all 20251201-000000 unmarked
seed axolotl manual-backup unmarked
echo note > "$BUCKET/axolotl/readme.txt"
run -- --keep 3
check "exits 0" [ "$RC" -eq 0 ]
check "keeps this run, the two newest older ones and the unmarked one" \
    has_copies loras 20251201-000000 20260301-000000 20260401-000000 "$NOW"
check "in every source" eval 'for p in unsloth kohya-outputs; do has_copies $p 20251201-000000 20260301-000000 20260401-000000 "$NOW" || exit 1; done'
check "the marks of the deleted copies go too" [ "$(marks loras)" = "20260301-000000 20260401-000000 $NOW" ]
check "a folder that is not a timestamp stays" [ -d "$BUCKET/axolotl/manual-backup" ]
check "a file that is not a mark stays" [ -f "$BUCKET/axolotl/readme.txt" ]
check "says what it deleted" says "deleted local/models/loras/20260101-000000/ (marked)"
check "names the unmarked folder" says "left alone (no .complete mark): local/models/unsloth/20251201-000000/"
check "the mark is removed before its folder" eval '[ "$(grep -n "^mc rm .*loras/20260101-000000.complete" "$LOG" | cut -d: -f1)" -lt "$(grep -n "^mc rm .*loras/20260101-000000/" "$LOG" | cut -d: -f1)" ]'

echo "--prune-unmarked"
new_case
for s in 20260101-000000 20260201-000000; do seed_all "$s"; done
seed_all 20251201-000000 unmarked
run -- --keep 2 --prune-unmarked
check "exits 0" [ "$RC" -eq 0 ]
check "the unmarked folder older than the kept copies goes" all_have 20260201-000000 "$NOW"
check "says it was unmarked" says "deleted local/models/loras/20251201-000000/ (unmarked)"

echo "fewer marked copies than N: nothing is deleted"
new_case
seed_all 20250101-000000 unmarked
seed_all 20250201-000000 unmarked
seed_all 20260401-000000
run -- --keep 3 --prune-unmarked
check "exits 0, removes nothing" ok_and_no_rm
check "all copies are there" has_copies loras 20250101-000000 20250201-000000 20260401-000000 "$NOW"
NOW=20260602-120000 run -- --keep 3 --prune-unmarked
check "the third marked copy lets the unmarked ones go" all_have 20260401-000000 20260601-120000 20260602-120000

echo "copies of failed runs do not push good ones out"
new_case
seed_all 20260101-000000
seed_all 20260201-000000
seed_all 20260301-000000
seed_all 20260401-000000 unmarked   # interrupted
seed_all 20260501-000000 unmarked
run -- --keep 3
check "exits 0" [ "$RC" -eq 0 ]
check "3 marked copies stay, the unmarked ones too" \
    has_copies loras 20260201-000000 20260301-000000 20260401-000000 20260501-000000 "$NOW"

echo "a mark without a folder is not a copy"
new_case
seed loras 20260101-000000
seed loras 20260201-000000
echo ok > "$BUCKET/loras/20260301-000000.complete"
echo ok > "$BUCKET/loras/20260401-000000.complete"
run -- --keep 3
check "both real copies stay" has_copies loras 20260101-000000 20260201-000000 "$NOW"

echo "--keep 1 and --keep 0"
three_old
run -- --keep 1
check "--keep 1: only the copy of this run stays" all_have "$NOW"
three_old
run -- --keep=0
check "--keep=0: exits 0, removes nothing" ok_and_no_rm

echo "the copy of this run stays even when older copies carry later dates"
new_case
seed_all 20270101-000000
seed_all 20270201-000000
run -- --keep 1
check "exits 0" [ "$RC" -eq 0 ]
check "this run's copy is not deleted" all_have "$NOW" 20270101-000000 20270201-000000

echo "where N comes from"
three_old
setting 1
run --
check "docker/.env" all_have "$NOW"
three_old
setting 1
run SYNC_CHECKPOINTS_KEEP=2 --
check "the environment wins over docker/.env" all_have 20260301-000000 "$NOW"
three_old
setting 1
run SYNC_CHECKPOINTS_KEEP=0 --
check "0 in the environment wins over 1 in docker/.env" ok_and_no_rm
three_old
run SYNC_CHECKPOINTS_KEEP=1 -- --keep 3
check "--keep wins over the environment" all_have 20260201-000000 20260301-000000 "$NOW"
three_old
setting 0
run --
check "0 in docker/.env keeps everything" ok_and_no_rm
three_old
run SYNC_CHECKPOINTS_KEEP=08 --
check "08 is eight" ok_and_no_rm
three_old
setting three
run --
check "a bad value: exit 2 before anything" eval '[ "$RC" -eq 2 ] && says "SYNC_CHECKPOINTS_KEEP" && [ ! -s "$LOG" ]'

echo "--keep values: decimal, whatever the leading zeros"
# nine older copies and this run: keeping 8, 9 or 10 each leaves another set
nine_old() { new_case; local n; for n in 1 2 3 4 5 6 7 8 9; do seed loras "2026010$n-000000"; done; }
from() { local n; for ((n = $1; n <= 9; n++)); do printf '2026010%s-000000 ' "$n"; done; printf '%s' "$NOW"; }
for pair in 08:3 09:2 010:1; do
    nine_old
    run -- --keep "${pair%:*}"
    # bash goes on after "value too great for base", so the message is checked too
    check "--keep ${pair%:*}" eval '[ "$RC" -eq 0 ] && ! says "value too great" && has_copies loras $(from "${pair#*:}")'
    nine_old
    run "SYNC_CHECKPOINTS_KEEP=${pair%:*}" --
    check "SYNC_CHECKPOINTS_KEEP=${pair%:*}" eval '[ "$RC" -eq 0 ] && ! says "value too great" && has_copies loras $(from "${pair#*:}")'
done
nine_old
run -- --keep 999999
check "a huge number keeps everything" eval 'ok_and_no_rm && has_copies loras $(from 1)'
three_old
setting 1
run -- --keep 000
check "000 is off, and wins over docker/.env" eval 'ok_and_no_rm && says "Retention is off"'
for v in -1 1000000 99999999999999999999 " " 1.5; do
    three_old
    run "SYNC_CHECKPOINTS_KEEP=$v" --
    check "SYNC_CHECKPOINTS_KEEP='$v': exit 2 before anything" eval '[ "$RC" -eq 2 ] && [ ! -s "$LOG" ]'
done

echo "no readable setting: keep everything"
three_old
rm "$REPO/docker/.env"
run --
check "no docker/.env: exits 0, removes nothing" ok_and_no_rm
check "no docker/.env: every copy is there" all_have 20260101-000000 20260201-000000 20260301-000000 "$NOW"
if [ "$(id -u)" -ne 0 ]; then
    three_old
    setting 1
    chmod 000 "$REPO/docker/.env"
    run --
    check "unreadable docker/.env: exits 0, removes nothing" ok_and_no_rm
    check "unreadable docker/.env: warns" says "cannot read"
    check "unreadable docker/.env: every copy is there" all_have 20260101-000000 20260201-000000 20260301-000000 "$NOW"
    chmod 600 "$REPO/docker/.env"
fi

echo "a source with links to directories is not pruned"
for target in inside outside; do
    three_old
    if [ "$target" = inside ]; then
        ln -s run "$DATA/checkpoints/axolotl/latest"
    else
        mkdir -p "$WORK/elsewhere-run" && echo x > "$WORK/elsewhere-run/weights"
        ln -s "$WORK/elsewhere-run" "$DATA/checkpoints/axolotl/latest"
    fi
    run -- --dry-run --keep 1
    check "$target: the dry run says so" says "NOT MARKED, pruning skipped for local/models/axolotl/"
    check "$target: ...and names no deletion there" eval '! says "would delete local/models/axolotl/"'
    run -- --keep 1
    check "$target: exits 0" [ "$RC" -eq 0 ]
    check "$target: says why" says "link(s) to directories (e.g. 'latest')"
    check "$target: every axolotl copy is there" has_copies axolotl 20260101-000000 20260201-000000 20260301-000000 "$NOW"
    check "$target: the new copy is not marked" [ "$(marks axolotl)" = "20260101-000000 20260201-000000 20260301-000000" ]
    check "$target: the other sources are pruned" has_copies loras "$NOW"
done

echo "a source that shrank does not push out fuller copies"
new_case   # this run has 2 files of each source
full unsloth 20260101-000000 5
seed unsloth 20260201-000000
seed unsloth 20260301-000000
seed loras 20260101-000000
run -- --keep 1
check "exits 0" [ "$RC" -eq 0 ]
check "says why, and the way on" says "less than half of local/models/unsloth/20260101-000000/ (5 files, 5 bytes). If the smaller set is right: mc rm local/models/unsloth/20260101-000000.complete"
check "nothing of that source is deleted" has_copies unsloth 20260101-000000 20260201-000000 20260301-000000 "$NOW"
check "the new copy is not marked" [ "$(marks unsloth)" = "20260101-000000 20260201-000000 20260301-000000" ]
check "the other sources are pruned" has_copies loras "$NOW"
NOW=20260602-120000 run -- --keep 1
check "not on the next run either" has_copies unsloth 20260101-000000 20260201-000000 20260301-000000 20260601-120000 20260602-120000
rm "$BUCKET/unsloth/20260101-000000.complete"
NOW=20260603-120000 run -- --keep 1
check "the mark removed by hand: pruning goes on, the folder stays" \
    has_copies unsloth 20260101-000000 20260601-120000 20260602-120000 20260603-120000
new_case
full loras 20260101-000000 1 100000
run -- --keep 1
check "far fewer bytes: nothing deleted" has_copies loras 20260101-000000 "$NOW"
new_case
full loras 20260101-000000 4
run -- --keep 1
check "exactly half the files is not \"less than half\"" has_copies loras "$NOW"
new_case
full loras 20260101-000000 5 1 unmarked
seed loras 20260201-000000
run -- --keep 1 --prune-unmarked
check "--prune-unmarked does not delete a much fuller folder" has_copies loras 20260101-000000 20260201-000000 "$NOW"
check "...and says so" says "PRUNING SKIPPED for local/models/loras/: local/models/loras/20260101-000000/"

# unsloth is the third source: two copies are uploaded and checked before it
for knob in STUB_MIRROR_FAIL STUB_MIRROR_SHORT STUB_MIRROR_CUT STUB_PIPE_FAIL STUB_LS_FAIL; do
    echo "upload not complete ($knob)"
    three_old
    run "$knob=unsloth" -- --keep 1
    check "exits 1" [ "$RC" -eq 1 ]
    check "says nothing was deleted" says "Nothing was deleted"
    check "removes nothing, of the earlier sources either" no_rm
    check "the source after it is uploaded all the same" [ "$(marks kohya-outputs)" = "20260101-000000 20260201-000000 20260301-000000 $NOW" ]
    check "names the failed source at the end" says "ERROR: not synced: unsloth"
    check "does not say it completed" eval '! says "Sync complete"'
    check "the bad copy is not marked" eval '[[ " $(marks unsloth) " != *" $NOW "* ]]'
    check "the old copies are there" has_copies loras 20260101-000000 20260201-000000 20260301-000000 "$NOW"
done

echo "two sources fail"
three_old
run STUB_MIRROR_FAIL=axolotl STUB_PIPE_FAIL=unsloth -- --keep 1
check "exits 1 and names both" eval '[ "$RC" -eq 1 ] && says "ERROR: not synced: axolotl unsloth"'
check "the other two are uploaded and marked" eval '[[ "$(marks loras)" == *"$NOW" && "$(marks kohya-outputs)" == *"$NOW" ]]'
check "removes nothing" no_rm

echo "a file rewritten during the upload, same size (a training run)"
three_old
run STUB_MIRROR_REWRITE=unsloth -- --keep 1
check "exits 1 and names the source" eval '[ "$RC" -eq 1 ] && says "ERROR: not synced: unsloth"'
check "says why" says "1 of 2 files changed during the upload"
check "the mixed copy is not marked" [ "$(marks unsloth)" = "20260101-000000 20260201-000000 20260301-000000" ]
check "removes nothing" no_rm
check "the source after it is uploaded" [ -f "$BUCKET/kohya-outputs/$NOW.complete" ]

echo "Ctrl-C"
three_old
run STUB_MIRROR_INT=axolotl -- --keep 1
check "during an upload: exit 130, no further upload" eval '[ "$RC" -eq 130 ] && [ "$(grep -c "^mc mirror" "$LOG")" -eq 1 ] && no_rm'
three_old
run STUB_RM_INT=axolotl/20260101-000000.complete -- --keep 1
check "during pruning: exit 130, no further removal" eval '[ "$RC" -eq 130 ] && [ "$(grep -c "^mc rm" "$LOG")" -eq 1 ]'
check "...and every copy is there" all_have 20260101-000000 20260201-000000 20260301-000000 "$NOW"

echo "a marked copy dated later than this run: the order is unknown"
new_case
for s in 20260101-000000 20260201-000000 20270101-000000; do seed_all "$s"; done
run -- --keep 2
check "exits 0, removes nothing" ok_and_no_rm
check "says why, and the way on" says "local/models/loras/20270101-000000/ is dated later than this run (wrong clock?). If it is not the newest copy: mc rm local/models/loras/20270101-000000.complete"
check "every copy is there" all_have 20260101-000000 20260201-000000 "$NOW" 20270101-000000
run -- --keep 1 --prune-only
check "--prune-only too" eval 'ok_and_no_rm && says "is dated later than this run"'
rm "$BUCKET/loras/20270101-000000.complete"
NOW=20260602-120000 run -- --keep 2
check "its mark removed: pruning goes on, the folder stays" has_copies loras 20260601-120000 20260602-120000 20270101-000000

echo "files that appear during the upload"
three_old
run STUB_MIRROR_GROW=unsloth -- --keep 1
check "do not fail the check" eval '[ "$RC" -eq 0 ] && has_copies unsloth "$NOW"'

echo "links to files"
three_old
ln -s run/config.json "$DATA/checkpoints/axolotl/latest.json"
ln -s nowhere "$DATA/checkpoints/axolotl/broken"
run -- --keep 1
check "are followed and checked; broken ones are skipped" eval '[ "$RC" -eq 0 ] && has_copies axolotl "$NOW"'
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
    check "the source after it is uploaded" [ -f "$BUCKET/kohya-outputs/$NOW.complete" ]
    check "names it at the end" says "ERROR: not synced: unsloth"
    chmod 700 "$DATA/checkpoints/unsloth/locked"
    three_old
    chmod 000 "$DATA/checkpoints/unsloth"
    run -- --keep 1
    check "a whole source: exits 1, not taken for empty" [ "$RC" -eq 1 ]
    check "a whole source: names it at the end" says "ERROR: not synced: unsloth"
    check "a whole source: removes nothing" no_rm
    check "a whole source: the one after it is uploaded" [ -f "$BUCKET/kohya-outputs/$NOW.complete" ]
    chmod 755 "$DATA/checkpoints/unsloth"
    for mode in 000 600; do
        three_old
        chmod "$mode" "$DATA/checkpoints"
        run -- --keep 1
        check "the folder above ($mode): exits 1" [ "$RC" -eq 1 ]
        check "the folder above ($mode): names all three" says "ERROR: not synced: axolotl unsloth kohya-outputs"
        check "the folder above ($mode): removes nothing" no_rm
        chmod 755 "$DATA/checkpoints"
    done
fi

echo "a link to a missing folder"
for link in checkpoints/unsloth checkpoints; do
    three_old
    rm -rf "${DATA:?}/$link"
    ln -s "$WORK/not-mounted" "$DATA/$link"
    run -- --keep 1
    check "$link: exits 1" [ "$RC" -eq 1 ]
    check "$link: says so" says "$DATA/$link is a link to a folder that is not there"
    check "$link: removes nothing" no_rm
done
three_old
rm -rf "$DATA/checkpoints/unsloth"
mv "$DATA/checkpoints" "$DATA/other-disk"
ln -s other-disk "$DATA/checkpoints"
run -- --keep 1
check "a missing source below a good link: exits 0" [ "$RC" -eq 0 ]

echo "a source that is a file"
three_old
rm -rf "$DATA/checkpoints/unsloth"
echo x > "$DATA/checkpoints/unsloth"
run -- --keep 1
check "exits 1" [ "$RC" -eq 1 ]
check "says so" says "unsloth is not a folder"
check "removes nothing" no_rm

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
    for from in 1 2; do
        # the first listing of a source decides the mark, the second the deletions
        echo "listing of a source: $how, from listing $from"
        three_old
        run "STUB_PLAN_LS=$how" "STUB_PLAN_LS_FROM=$from" -- --keep 1
        check "exits 0: the upload is fine" [ "$RC" -eq 0 ]
        check "warns" says "nothing deleted there"
        check "removes nothing" no_rm
        if [ "$from" = 1 ]; then
            check "the copy that could not be compared is not marked" \
                eval '[[ " $(marks loras) " != *" $NOW "* ]]'
        fi
    done
done

echo "a delete that fails"
three_old
run STUB_RM_FAIL=loras/20260101-000000.complete -- --keep 1
check "the mark: exits 0 and warns" eval '[ "$RC" -eq 0 ] && says "WARNING: cannot delete"'
check "the mark: its folder is kept" has_copies loras 20260101-000000 "$NOW"
three_old
run STUB_RM_FAIL=loras/20260101-000000/ -- --keep 1
check "the folder: exits 0 and warns" eval '[ "$RC" -eq 0 ] && says "WARNING: cannot delete"'
check "the folder: it no longer counts as a copy" [ "$(marks loras)" = "$NOW" ]

echo "interrupted while pruning"
three_old
echo second > "$BUCKET/loras/20260101-000000/second"
run STUB_RM_KILL=loras/20260101-000000/ -- --keep 1
check "the script stops" [ "$RC" -ne 0 ]
check "the half deleted folder has no mark" [ "$(marks loras)" = "20260201-000000 20260301-000000 $NOW" ]
check "the other copies are whole" eval '[ -f "$BUCKET/loras/20260201-000000/model.safetensors" ] && [ -f "$BUCKET/loras/$NOW/run/config.json" ]'
check "later sources are untouched" has_copies unsloth 20260101-000000 20260201-000000 20260301-000000 "$NOW"
NOW=20260602-120000 run -- --keep 2
check "the next run names it and leaves it" eval '[ "$RC" -eq 0 ] && says "left alone (no .complete mark): local/models/loras/20260101-000000/"'
check "...and prunes the marked ones as usual" has_copies loras 20260101-000000 20260601-120000 20260602-120000
NOW=20260603-120000 run -- --keep 2 --prune-unmarked
check "--prune-unmarked removes it" has_copies loras 20260602-120000 20260603-120000

echo "a new mc: its own \`local\` has no keys"
new_case
run STUB_ALIAS_NOKEYS=1 --
check "it is set up, then the run goes on" eval '[ "$RC" -eq 0 ] && called "^mc alias set local" && called "^mc mirror"'
run --
check "an alias with keys is left as it is" eval '[ "$RC" -eq 0 ] && ! called "^mc alias set"'
check "...and its secret is not printed" eval '! says "fake-stored-key"'
run STUB_ALIAS_NOKEYS=1 MC_HOST_local=http://localhost:9000 --
check "MC_HOST_local is left as the caller set it" eval '[ "$RC" -eq 0 ] && ! called "^mc alias set"'
printf '' > "$REPO/docker/.env"
run STUB_ALIAS_NOKEYS=1 --
check "no keys and no password: exit 1, says so, nothing sent" \
    eval '[ "$RC" -eq 1 ] && says "MINIO_ROOT_PASSWORD is not set" && ! called "^mc mirror"'
run STUB_ALIAS_NOKEYS=1 -- --dry-run
check "no keys, --dry-run: exit 1, and it is not set up" eval '[ "$RC" -eq 1 ] && says "does not set it up" && ! called "alias set"'

echo "nothing to upload and the bucket cannot be listed"
three_old
rm -rf "$DATA"; mkdir -p "$DATA"
for how in fail error junk; do
    run "STUB_PLAN_LS=$how" --
    check "$how: exit 1, says so" eval '[ "$RC" -eq 1 ] && says "nothing was uploaded, and local/models could not be listed"'
    check "$how: does not say it completed" eval '! says "Sync complete"'
done
run STUB_PLAN_LS=fail -- --keep 1 --prune-only
check "--prune-only: exit 1, nothing deleted" eval '[ "$RC" -eq 1 ] && ! says "Pruning complete" && no_rm'
run STUB_PLAN_LS=fail -- --keep 1 --dry-run
check "--dry-run: warns, exit 0 as before" eval '[ "$RC" -eq 0 ] && says "nothing deleted there" && says "Dry run complete"'
run --
check "nothing to upload, the listing works: it completed" eval '[ "$RC" -eq 0 ] && says "Sync complete"'

echo "no mc"
new_case
mv "$STUB/mc" "$WORK/mc.away"
run --
mv "$WORK/mc.away" "$STUB/mc"
check "exit 1, says to copy it out of the image the repo builds" \
    eval '[ "$RC" -eq 1 ] && says "sudo docker cp minio:/usr/bin/mc /usr/local/bin/mc" && says "deploy-phase09.sh"'
check "...and names no download address" eval '! says "dl.min.io"'
# the hint rests on these two
check "the image has mc where the hint says" grep -qE "^COPY --from=build .*/out/mc .* /usr/bin/$" "$ROOT/docker/minio/Dockerfile"
check "...and the container has the name it says" grep -qx "    container_name: minio" "$ROOT/docker/compose.storage.yml"

echo "--prune-only"
three_old
seed_all 20251201-000000 unmarked
run STUB_MIRROR_FAIL=axolotl -- --keep 1
check "a full MinIO: a normal run fails and deletes nothing" eval '[ "$RC" -eq 1 ] && no_rm'
# drop what that run did upload: the other sources go on after a failed one
rm -rf "${BUCKET:?}"/*/"$NOW" "${BUCKET:?}"/*/"$NOW.complete" "$DATA/checkpoints" "$DATA/models"
mkdir -p "$DATA"
before=$(snapshot)
run -- --keep 1 --prune-only --dry-run
check "dry run: names the deletions, changes nothing" eval 'says "would delete local/models/loras/20260201-000000/" && [ "$(snapshot)" = "$before" ]'
run -- --keep 1 --prune-only
check "exits 0" [ "$RC" -eq 0 ]
check "uploads and marks nothing" eval '! called "^mc \(mirror\|pipe\)"'
check "keeps the newest marked copy, leaves the unmarked one" all_have 20251201-000000 20260301-000000
run -- --keep 1 --prune-only --prune-unmarked
check "with --prune-unmarked the unmarked one goes too" all_have 20260301-000000
run -- --keep 1 --prune-only
check "again: the only marked copy is never deleted" eval 'ok_and_no_rm && all_have 20260301-000000'
new_case
full loras 20260101-000000 5
seed loras 20260201-000000
run -- --keep 1 --prune-only
check "a newest copy much smaller than an older one: nothing deleted" eval 'ok_and_no_rm && says "PRUNING SKIPPED for local/models/loras/"'
new_case
setting 2
seed_all 20260101-000000
run -- --prune-only
check "fewer than N: nothing deleted" ok_and_no_rm

echo "--dry-run"
three_old
seed_all 20251201-000000 unmarked
before=$(snapshot)
run -- --dry-run --keep 2 --prune-unmarked
check "exits 0" [ "$RC" -eq 0 ]
check "the bucket is unchanged" [ "$(snapshot)" = "$before" ]
check "no upload, mark, removal or alias set" eval '! called "^mc \(mirror\|pipe\|rm\|alias set\)"'
check "names the upload" says "Would upload 2 file(s) from $DATA/checkpoints/unsloth/ to local/models/unsloth/$NOW/"
would=$(sed -n 's/^  would delete \(.*\) (.*)$/\1/p' <<<"$OUT" | sort)
check "names what would be deleted (3 of each source)" [ "$(grep -c . <<<"$would")" -eq 12 ]
run -- --keep 2 --prune-unmarked
did=$(sed -n 's/^  deleted \(.*\) (.*)$/\1/p' <<<"$OUT" | sort)
check "the real run deletes exactly that" [ "$did" = "$would" ]
new_case
seed_all 20250101-000000 unmarked
run -- --dry-run --keep 1 --prune-unmarked
check "no marked copy yet: the deletions are still named" eval '[ "$RC" -eq 0 ] && says "would delete local/models/loras/20250101-000000/"'
three_old
run STUB_ALIAS_RC=1 -- --dry-run
check "no alias: exit 1, and it is not set up" eval '[ "$RC" -eq 1 ] && says "does not set it up" && ! called "alias set"'
RUN_HOME="$WORK/nohome"
run -- --dry-run
check "no mc config: mc is not run, so none is written" eval '[ "$RC" -eq 1 ] && [ ! -s "$LOG" ] && [ -z "$(ls -A "$WORK/nohome")" ]'
RUN_HOME="$WORK/home"
run STUB_ALIAS_RC=1 --
check "a real run sets the missing alias up" eval '[ "$RC" -eq 0 ] && called "^mc alias set local"'

echo "two runs at once"
new_case
: > "$LOG"
OUT=$(flock -n "$DATA" env -i PATH="$STUB:$TOOLS" HOME="$RUN_HOME" STUB_LOG="$LOG" STUB_STORE="$STORE" \
    STUB_NOW="$NOW" "$TOOLS/bash" "$REPO/scripts/sync-checkpoints.sh" 2>&1)
RC=$?
check "a lock on the data directory refuses the second" eval '[ "$RC" -eq 1 ] && says "another sync-checkpoints.sh is running" && [ ! -s "$LOG" ]'
RUN_TOOLS="$NOFLOCK"
run --
check "no flock: warns and goes on" eval '[ "$RC" -eq 0 ] && says "flock is not installed"'
RUN_TOOLS="$TOOLS"
rm -rf "$DATA"
run --
check "no data directory to lock: warns and goes on" eval 'ok_and_no_rm && says "cannot open $DATA to lock it"'

echo "the list of files cannot be written"
no_temp() { [ -z "$(ls -A "$WORK/tmp")" ]; }
new_case
run STUB_MKTEMP=full -- --keep 1
check "a full /tmp: exit 1, says which write failed" eval '[ "$RC" -eq 1 ] && says "cannot write the list of files to upload" && says "No space left on device"'
check "...and does not blame the checkpoints" eval 'says "checkpoints are not at fault" && ! says "cannot read everything" && ! says "training"'
check "...nothing uploaded or deleted" eval '! called "^mc \(mirror\|rm\)"'
check "...and no temp file is left" no_temp
new_case
run STUB_MKTEMP=fail --
check "no temp file to be had: exit 1, says so" eval '[ "$RC" -eq 1 ] && says "cannot make a temporary file" && ! called "^mc mirror"'

echo "a MinIO that does not answer"
LIMIT=90   # as set; the timeout stub cuts only the call that hangs
new_case
run STUB_HANG="ls local/" MC_CALL_TIMEOUT=$LIMIT --
check "it takes the connection and says nothing: exit 1, says so" eval '[ "$RC" -eq 1 ] && says "MinIO gave no answer in ${LIMIT}s" && says "docker logs minio"'
check "...before anything is uploaded" eval '! called "^mc mirror"'
check "...and no temp file is left" no_temp
run --
check "...and the lock is free for the next run" [ "$RC" -eq 0 ]
new_case
run STUB_ALIAS_NOKEYS=1 MC_CALL_TIMEOUT=77 -- --keep 1
check "a set MC_CALL_TIMEOUT reaches timeout: the login" called "^timeout --foreground -k 5 77 mc alias set local "
check "...the first call and the listings" eval \
    'called "^timeout --foreground -k 5 77 mc ls local/\$" && called "^timeout --foreground -k 5 77 mc ls --recursive "'
check "...and no call with another limit" eval \
    '[ "$RC" -eq 0 ] && ! grep "^timeout " "$LOG" | grep -qv "^timeout --foreground -k 5 77 "'
new_case
run STUB_ALIAS_RC=1 STUB_HANG="alias set" MC_CALL_TIMEOUT=$LIMIT --
check "a login that hangs: exit 1, says so" eval '[ "$RC" -eq 1 ] && says "cannot set up the mc alias" && says "gave no answer in ${LIMIT}s"'
check "...before anything is uploaded" eval '! called "^mc mirror"'
new_case
run STUB_HANG="ls --recursive --json local/models/unsloth/$NOW/" MC_CALL_TIMEOUT=$LIMIT -- --keep 1
check "a listing that hangs: that source fails and says why" eval '[ "$RC" -eq 1 ] && says "gave no answer in ${LIMIT}s" && says "not synced: unsloth"'
check "...and nothing is deleted" no_rm
new_case
run STUB_HANG="ls --recursive --json local/models/unsloth/\$" MC_CALL_TIMEOUT=$LIMIT -- --keep 1
check "the listing of older copies hangs: says why, and the copy is not marked" eval \
    'says "cannot compare with the older copies in local/models/unsloth/" && [ -z "$(marks unsloth)" ]'
# the same listing is asked for again to prune: it says so both times
check "...and both times it is given up after the limit" [ "$(grep -c "gave no answer in ${LIMIT}s" <<<"$OUT")" -eq 2 ]
three_old
run STUB_HANG="ls --recursive --json local/models/unsloth/\$" MC_CALL_TIMEOUT=$LIMIT -- --keep 1 --prune-only
check "the listing to prune by hangs: says why" \
    eval 'says "gave no answer in ${LIMIT}s" && says "cannot list local/models/unsloth/: nothing deleted there"'
check "...and that source keeps its copies" has_copies unsloth 20260101-000000 20260201-000000 20260301-000000
new_case
run MC_CALL_TIMEOUT=0 --
# a timeout of 0 would be none at all: the limit is read off the call
check "MC_CALL_TIMEOUT=0 is the default of 120 s" called "^timeout --foreground -k 5 120 mc ls local/"
check "the upload has no time limit" eval 'called "^mc mirror" && ! called "^timeout .* mc mirror"'
new_case
run STUB_HANG_INT="ls local/" --
check "Ctrl-C while waiting for MinIO: exit 130, no upload" eval '[ "$RC" -eq 130 ] && ! called "^mc mirror"'

# 8 times: without a trap of its own bash loses the cleanup only now and then
new_case
left=0
for _ in 1 2 3 4 5 6 7 8; do
    : > "$LOG"
    setsid -w env -i PATH="$STUB:$TOOLS" HOME="$RUN_HOME" TMPDIR="$WORK/tmp" STUB_LOG="$LOG" \
        STUB_STORE="$STORE" STUB_NOW="$NOW" STUB_GROUP_HUP="ls --recursive" \
        "$TOOLS/bash" "$REPO/scripts/sync-checkpoints.sh" > /dev/null 2>&1
    RC=$?
    [ "$RC" -eq 129 ] && no_temp || left=$((left + 1))
    rm -f "$WORK/tmp"/*
done 2>/dev/null
OUT=""
check "SIGHUP while listing, 8 times: exit 129, no temp file left" [ "$left" -eq 0 ]

new_case
run STUB_ALIAS_RC=1 STUB_ALIAS_SET_ERR='Invalid secret key `fake-test-value`.' --
check "a password mc calls too short: says so" eval '[ "$RC" -eq 1 ] && says "too short"'
check "...in the script's own words" eval '! says "fake-test-value"'
run STUB_ALIAS_RC=1 STUB_ALIAS_SET_ERR="Access Denied." --
check "another refusal keeps mc's reason" eval '[ "$RC" -eq 1 ] && says "Access Denied." && ! called "^mc mirror"'

echo "everything that was run"
rm_target='local/models/(axolotl|loras|unsloth|kohya-outputs)/[0-9]{8}-[0-9]{6}'
removals=$(grep '^mc rm' "$ALL_CALLS")
OUT=$(grep -Ev "^mc rm (--recursive --force $rm_target/|--force $rm_target\\.complete)\$" <<<"$removals")
check "every mc rm names one copy or one mark of a source ($(grep -c . <<<"$removals") calls)" \
    eval '[ -n "$removals" ] && [ -z "$OUT" ]'
check "no sudo, docker, download or service command" eval '! grep -q "^TRAPPED" "$ALL_CALLS"'

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
