#!/usr/bin/env bash
# Stub test for the owners and modes that setup-storage.sh, -phase04.sh and
# -phase07.sh leave behind: a first run, a re-run, a run over what docker or an
# earlier sudo command made, an interrupted run and a strict umask.
#
# The scripts run from a copy with /data replaced by a temp directory. Owners are
# simulated, so no root is needed: the sudo stub runs mkdir and chmod for real
# (inside the temp directory only), and keeps chown and find's owner tests in a
# table. A path that is not in the table belongs to root, as what sudo mkdir or
# docker makes does.
#
# Usage: bash scripts/tests/test-storage-owner.sh   (exit 0 = all passed)

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
check() {
    local desc=$1
    shift
    if "$@"; then PASSES=$((PASSES + 1)); echo "  ok   $desc"
    else FAILS=$((FAILS + 1)); echo "  FAIL $desc"; fi
}

STUB="$WORK/bin"
DATA="$WORK/data"
COPY="$WORK/repo"
OWNERS="$WORK/owners"
LOG="$WORK/log"
ME=4242     # the user who runs the scripts
SCRIPTS=(setup-storage.sh setup-storage-phase04.sh setup-storage-phase07.sh)
mkdir -p "$STUB" "$COPY/scripts/lib"
cp "$REPO/scripts/lib/args.sh" "$REPO/scripts/lib/storage-owner.sh" "$REPO/scripts/lib/data-disk.sh" "$COPY/scripts/lib/"
cp "$REPO/scripts/mark-data-disk.sh" "$COPY/scripts/"   # setup-storage.sh calls it; tested in test-data-disk.sh
for s in "${SCRIPTS[@]}"; do
    sed "s#/data\([/ \"']\|\$\)#$DATA\1#g" "$REPO/scripts/$s" > "$COPY/scripts/$s"
done

# STUB_CHOWN_LEFT=<n>: only <n> more owners change, then sudo fails (the run is
# cut off between two of them).
# STUB_FIND_FAIL=<dir>: a find that only looks, from <dir>, fails after its output.
# STUB_SWAP=<dir>: <dir> becomes a link between find matching it and the chown.
cat > "$STUB/sudo" <<'EOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$LOG"
inside() {
    case "$1" in "$WORK"/*) ;; *) echo "sudo stub: outside the temp directory: $1" >&2; exit 97 ;; esac
}
owner_of() { awk -v p="$1" '$2 == p { u = $1 } END { print u + 0 }' "$OWNERS"; }
set_owner() { # set_owner <uid[:gid]> <path>
    inside "$2"
    if [ -n "${STUB_CHOWN_LEFT:-}" ]; then
        local left
        left=$(cat "$WORK/chown-left")
        [ "$left" -gt 0 ] || { echo "sudo stub: cut off" >&2; exit 130; }
        echo $((left - 1)) > "$WORK/chown-left"
    fi
    echo "${1%%:*} $2" >> "$OWNERS"
}
do_chown() { # do_chown [-R] [-h] <owner> <path>...
    local recursive="" link="" owner p f
    while :; do
        case "$1" in -R) recursive=1 ;; -h) link=1 ;; -*) exit 97 ;; *) break ;; esac
        shift
    done
    owner=$1
    shift
    for p in "$@"; do
        [ -n "$link$recursive" ] || p=$(readlink -f "$p")
        if [ -n "$recursive" ]; then
            while IFS= read -r f; do set_owner "$owner" "$f" || exit; done < <(find "$p")
        else
            set_owner "$owner" "$p" || exit
        fi
    done
}
case "$1" in
    mkdir|chmod)
        for a in "${@:2}"; do
            case "$a" in -*|[0-7][0-7][0-7]) ;; *) inside "$a" ;; esac
        done
        exec "$@" ;;
    chown) shift; do_chown "$@" ;;
    find)
        shift
        paths=() tests=() uid="" quit="" run=()
        while [ $# -gt 0 ] && [[ $1 != -* && $1 != '(' ]]; do inside "$1"; paths+=("$1"); shift; done
        while [ $# -gt 0 ]; do
            case "$1" in
                -mindepth|-maxdepth|-type|-perm|-path) tests+=("$1" "$2"); shift 2 ;;
                '('|')'|-o|-prune|-follow) tests+=("$1"); shift ;;
                -uid) uid=$2; shift 2 ;;
                -user) [ "$2" = root ] || exit 97; uid=0; shift 2 ;;
                -print) shift ;;
                -quit) quit=1; shift ;;
                -exec|-execdir) shift; while [ "$1" != '{}' ]; do run+=("$1"); shift; done; shift 2 ;;
                *) echo "sudo stub: find $1" >&2; exit 97 ;;
            esac
        done
        matched=()
        while IFS= read -r f; do
            o=$(owner_of "$f")
            [ -z "$uid" ] || [ "$o" = "$uid" ] || continue
            matched+=("$f")
            [ -z "$quit" ] || break
        done < <(find "${paths[@]}" "${tests[@]}" -print)
        if [ "${#run[@]}" -eq 0 ]; then
            [ "${#matched[@]}" -eq 0 ] || printf '%s\n' "${matched[@]}"
            [ "${paths[0]}" != "${STUB_FIND_FAIL:-}" ] || { echo "find: stub failure" >&2; exit 1; }
        elif [ "${#matched[@]}" -gt 0 ]; then
            [ "${run[0]}" = chown ] || exit 97
            if [[ -n "${STUB_SWAP:-}" && " ${matched[*]} " == *" $STUB_SWAP "* ]]; then
                rmdir "$STUB_SWAP" && ln -s "$WORK/elsewhere" "$STUB_SWAP"
            fi
            do_chown "${run[@]:1}" "${matched[@]}"
        fi ;;
    *) echo "sudo stub: $1" >&2; exit 97 ;;
esac
EOF
# shellcheck disable=SC2016  # the stub's own expansion
printf '#!/usr/bin/env bash\ncase "$1" in -u|-g) echo "${STUB_UID:-4242}" ;; *) exec /usr/bin/id "$@" ;; esac\n' > "$STUB/id"
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/df"
chmod +x "$STUB"/*

fresh() { rm -rf "$DATA" "$WORK/elsewhere"; : > "$OWNERS"; : > "$LOG"; }
run() { # run <script> [VAR=value ...]: sets OUT and RC
    local s=$1
    shift
    OUT=$(env PATH="$STUB:$PATH" SUDO_UID= SUDO_GID= WORK="$WORK" OWNERS="$OWNERS" LOG="$LOG" \
        "$@" bash "$COPY/scripts/$s" 2>&1)
    RC=$?
    [ "$RC" = 0 ] || [[ " $* " == *STUB_CHOWN_LEFT* ]] || printf '%s\n' "$OUT" | sed 's/^/       /'
}
run_all() { for s in "${SCRIPTS[@]}"; do run "$s"; check "$s: exits 0" test "$RC" = 0; done; }

# "uid path" for what find lists under /data (arguments: find's tests)
listing() {
    find "$DATA" "$@" | awk -v data="$DATA" '
        FILENAME != "-" { u[$2] = $1; next }
        { print ($0 in u ? u[$0] : 0), "/data" substr($0, length(data) + 1) }
    ' "$OWNERS" - | LC_ALL=C sort -k2
}
owned_by() { [ "$(listing -path "$DATA${2#/data}" | cut -d' ' -f1)" = "$1" ]; }
dirs_of() { listing -type d | awk -v u="$1" '$1 == u { print $2 }' | tr '\n' ' '; }
dirs_are() { # dirs_are <uid> <expected list, sorted, space after each>
    local got
    got=$(dirs_of "$1")
    [ "$got" = "$2" ] || { echo "       uid $1 has: $got"; return 1; }
}
only_uids() { ! grep -qvE "^($1) " <<<"$(listing -type d)"; }
mode_of() { stat -c %a "$DATA${1#/data}"; }
own() { echo "$1 $DATA${2#/data}" >> "$OWNERS"; }   # own <uid> </data/...>: as a container does
no_recursive() { ! grep -Eq '^sudo (chown|chmod) (.* )?(-[a-zA-Z]*R|--recursive)' "$LOG"; }
said() { grep -qF -- "$1" <<<"$OUT"; }
quiet() { ! grep -q '^NOTE' <<<"$OUT"; }

# What stays root's on a new host, and what is n8n's, per script.
declare -A ROOTS=(
    [setup-storage.sh]="/data /data/docker /data/loadout-manager "
    [setup-storage-phase04.sh]="/data /data/models "
    [setup-storage-phase07.sh]="/data /data/unsloth /data/unsloth/studio /data/unsloth/workspace "
)
declare -A N8N=([setup-storage-phase07.sh]="/data/n8n /data/n8n-files ")

echo "first run, under umask 077"
for s in "${SCRIPTS[@]}"; do
    fresh
    old=$(umask); umask 077; run "$s"; umask "$old"
    check "$s: exits 0"                                test "$RC" = 0
    check "$s: these stay root's"                      dirs_are 0 "${ROOTS[$s]}"
    check "$s: n8n's are uid 1000's"                   dirs_are 1000 "${N8N[$s]:-}"
    check "$s: every other directory is the user's"    only_uids "0|1000|$ME"
    check "$s: every directory is 755"                 test -z "$(find "$DATA" -type d ! -perm 755)"
    check "$s: no recursive chown or chmod"            no_recursive
    check "$s: no note"                                quiet
done

echo "re-run on a used host"
fresh
run_all
# what the containers and pull-voice-models.sh leave behind
mkdir -p "$DATA/models/piper" "$DATA/notebooks/work" "$DATA/models/vllm/private"
for f in models/piper/voice.onnx notebooks/work/a.ipynb n8n/database.sqlite datasets/text/raw/t.jsonl; do
    : > "$DATA/$f"
done
own 911 /data/models/piper
own 911 /data/models/piper/voice.onnx
own 1000 /data/notebooks
own 1000 /data/notebooks/work
own 1000 /data/notebooks/work/a.ipynb
own 1000 /data/n8n/database.sqlite
own 999 /data/datasets/text/raw/t.jsonl
own 999 /data/models/comfyui
own "$ME" /data/models/vllm/private
chmod 700 "$DATA/models/vllm" "$DATA/models/vllm/private" "$DATA/loadout-manager"
before=$(listing)
: > "$LOG"
old=$(umask); umask 077
for s in "${SCRIPTS[@]}"; do
    run "$s"
    check "$s: exits 0"                                test "$RC" = 0
    check "$s: no note about containers' own files"    bash -c '! grep -q "root owns" <<<"$0"' "$OUT"
done
umask "$old"
check "no owner changes"                               test "$(listing)" = "$before"
check "no recursive chown or chmod"                    no_recursive
check "a private directory stays 700"                  test "$(mode_of /data/models/vllm)" = 700
check "...and one inside it"                           test "$(mode_of /data/models/vllm/private)" = 700

echo "sudo -u: SUDO_UID names the one who typed it, not the user of the run"
for s in "${SCRIPTS[@]}"; do
    fresh
    run "$s" SUDO_UID=2000 SUDO_GID=2000
    check "$s: exits 0"                                test "$RC" = 0
    check "$s: the directories are the run's user's"   only_uids "0|1000|$ME"
    fresh
    run "$s" STUB_UID=0 SUDO_UID=2000 SUDO_GID=2000
    check "$s: under sudo, they are the caller's"      only_uids "0|1000|2000"
done
# sudo -u typed by root: phase04 and phase07 take that for plain root
fresh
run setup-storage.sh SUDO_UID=0 SUDO_GID=0
check "setup-storage.sh, after sudo -u by root: the user's"  owned_by "$ME" /data/models

echo "docker and older runs were there first"
fresh
mkdir -p "$DATA"/{models/comfyui/loras,models/vllm/some-model,models/whisper/hub,models/piper} \
    "$DATA"/{datasets/images/raw,checkpoints/kohya,notebooks,n8n,n8n-files}
: > "$DATA/n8n/config"
: > "$DATA/models/piper/voice.onnx"
own 911 /data/models/piper
own 911 /data/models/piper/voice.onnx
own "$ME" /data/n8n-files            # deploy-phase02.sh makes it for the user
run setup-storage-phase07.sh
check "exits 0"                                        test "$RC" = 0
for d in models models/comfyui models/comfyui/loras models/vllm models/whisper datasets \
    datasets/images datasets/images/raw checkpoints checkpoints/kohya notebooks; do
    check "$d, root's before, is the user's"           owned_by "$ME" "/data/$d"
done
check "Piper's directory stays 911's"                  owned_by 911 /data/models/piper
check "...with its voice"                              owned_by 911 /data/models/piper/voice.onnx
check "n8n's directory goes to uid 1000"               owned_by 1000 /data/n8n
check "the user's n8n-files too"                       owned_by 1000 /data/n8n-files
check "what root made inside stays root's"             owned_by 0 /data/models/vllm/some-model
check "...also the whisper cache"                      owned_by 0 /data/models/whisper/hub
check "...and the file in n8n's directory"             owned_by 0 /data/n8n/config
check "names the folders with something of root's"     said "NOTE: root owns files or folders in $DATA/models/vllm $DATA/models/whisper"
check "names n8n's directory for root's file"          said "NOTE: root owns files or folders in $DATA/n8n"
check "...with a command for uid 1000"                 said "  sudo find $DATA/n8n -user root -execdir chown -h 1000:1000 {} +"
cmd=$(grep -F "sudo find $DATA/models" <<<"$OUT" | sed 's/^ *//')
check "prints the command"                             test "$cmd" = \
    "sudo find $DATA/models/vllm $DATA/models/whisper -user root -execdir chown -h $ME:$ME {} +"
# shellcheck disable=SC2086  # the printed command, split into words as a shell would
env PATH="$STUB:$PATH" WORK="$WORK" OWNERS="$OWNERS" LOG="$LOG" $cmd
check "the command gives the user what root had there" owned_by "$ME" /data/models/whisper/hub
check "...and leaves Piper's"                          owned_by 911 /data/models/piper/voice.onnx

echo "root's files deep inside, on a used host"
fresh
run_all
# made by the user or a container: the folders above; made as root: the last one or two
mine() { # mine <dir under /data>: it, and the new directories above it, are the user's
    local d=$1
    mkdir -p "$DATA/$d"
    while [ "$d" != . ]; do
        if owned_by 0 "/data/$d"; then own "$ME" "/data/$d"; fi
        d=$(dirname "$d")
    done
}
mine models/hf-cache/hub
mine models/whisper/hub
mine checkpoints/axolotl/run1
mine datasets/images/raw/set
mine datasets/text/raw
own 999 /data/datasets   # listed folders keep the owner they have
own 911 /data/models/piper
mine n8n/binaryData/a
own 1000 /data/n8n
own 1000 /data/n8n/binaryData
own 1000 /data/n8n/binaryData/a
mkdir -p "$DATA"/models/hf-cache/hub/models--org--new "$DATA"/models/whisper/hub/models--x \
    "$DATA"/checkpoints/axolotl/run1/checkpoint-500 "$DATA"/n8n-files/inbox "$WORK/elsewhere/sub"
: > "$DATA/datasets/images/raw/set/img.png"
: > "$DATA/n8n/binaryData/a/blob"
: > "$DATA/models/piper/voice.onnx"
: > "$DATA/models/piper/other"
own 911 /data/models/piper/voice.onnx
own 911 /data/models/piper/other
# a link to files of root's outside: not followed
ln -s "$WORK/elsewhere" "$DATA/datasets/text/raw/link"
own "$ME" /data/datasets/text/raw/link

check "no folder above the listed ones is root's"      test "$(dirs_of 0 | grep -cE 'hub/ |run1/ |set/ ')" = 0
run setup-storage-phase07.sh
check "exits 0"                                        test "$RC" = 0
named="$DATA/datasets/images/raw $DATA/checkpoints/axolotl $DATA/models/hf-cache $DATA/models/whisper"
check "names the listed folders, at any depth"         said "NOTE: root owns files or folders in $named
"
check "...and one command for them"                    said "  sudo find $named -user root -execdir chown -h $ME:$ME {} +"
check "n8n's two directories, at any depth"            said "  sudo find $DATA/n8n $DATA/n8n-files -user root -execdir chown -h 1000:1000 {} +"
cmds=$(grep -F 'sudo find ' <<<"$OUT" | sed 's/^ *//')
before=$(listing)
while IFS= read -r cmd; do
    # shellcheck disable=SC2086  # the printed command, split into words as a shell would
    env PATH="$STUB:$PATH" WORK="$WORK" OWNERS="$OWNERS" LOG="$LOG" $cmd
done <<<"$cmds"
changed=$(diff <(echo "$before") <(listing) | sed -n 's/^< 0 //p' | tr '\n' ' ')
check "the commands take what root had"                test "$changed" = \
    "/data/checkpoints/axolotl/run1/checkpoint-500 /data/datasets/images/raw/set/img.png /data/models/hf-cache/hub/models--org--new /data/models/whisper/hub/models--x /data/n8n-files/inbox /data/n8n/binaryData/a/blob "
check "...and nothing else"                            test "$(diff <(echo "$before") <(listing) | grep -c '^<')" = 6
run setup-storage-phase07.sh
check "no note after them"                             quiet

own 0 /data/models/piper/other
mkdir -p "$DATA/models/extra/deep"
own "$ME" /data/models/extra
run setup-storage-phase07.sh
check "root's file in Piper's folder names it"         said "NOTE: root owns files or folders in $DATA/models $DATA/models/piper
"
run setup-storage-phase04.sh
check "phase04 lists neither: no note"                 quiet
own 0 /data/models/hf-cache/hub/models--org--new
run setup-storage.sh
check "setup-storage names its own folders"            said "NOTE: root owns files or folders in $DATA/models
"
own "$ME" /data/models/piper/other
own "$ME" /data/models/extra/deep
run setup-storage.sh
check "...a listed folder below by itself"             said "NOTE: root owns files or folders in $DATA/models/hf-cache
"

echo "a check that fails"
run setup-storage.sh STUB_FIND_FAIL="$DATA/checkpoints"
check "exits 0"                                        test "$RC" = 0
check "says what could not be checked"                 said "NOTE: could not check $DATA/checkpoints for files of root."
check "...and still names what was found"              said "NOTE: root owns files or folders in $DATA/models/hf-cache"
run setup-storage.sh STUB_FIND_FAIL="$DATA/models/hf-cache"
check "a folder with a find before the fault is named" said "NOTE: root owns files or folders in $DATA/models/hf-cache"
check "...not called unchecked"                        bash -c '! grep -q "could not check" <<<"$0"' "$OUT"
run setup-storage-phase07.sh STUB_FIND_FAIL="$DATA/n8n"
check "n8n's too: exits 0"                             test "$RC" = 0
check "...and says it"                                 said "NOTE: could not check $DATA/n8n for files of root."
run setup-storage.sh STUB_FIND_FAIL="$DATA"
check "the closed directories too: exits 0"            test "$RC" = 0
check "...and says it"                                 said "NOTE: could not check who can open $DATA and $DATA/loadout-manager."

echo "a link swapped in just before the chown"
fresh
mkdir -p "$WORK/elsewhere"
run setup-storage.sh STUB_SWAP="$DATA/models/hf-cache"
check "exits 0"                                        test "$RC" = 0
check "it was swapped"                                 test -L "$DATA/models/hf-cache"
check "the link is not followed"                       test "$(awk -v p="$WORK/elsewhere" '$2 == p' "$OWNERS")" = ""

echo "the printed command with the real find"
# No root: the file is matched as this user's, and chown records where it runs and
# what it gets.
TREE="$WORK/tree"
mkdir -p "$WORK/record" "$TREE/models/x"
: > "$TREE/models/x/weights"
# shellcheck disable=SC2016  # the stub's own expansion
printf '#!/usr/bin/env bash\necho "$PWD ${*:3}" >> "$SEEN"\n' > "$WORK/record/chown"
chmod +x "$WORK/record/chown"
# shellcheck disable=SC1091,SC2329  # the copy made above, which calls this sudo
cmd=$(sudo() { echo found; }; . "$COPY/scripts/lib/storage-owner.sh"; root_note 1:1 why "$TREE/models")
cmd=$(sed -n 's/^  sudo //p' <<<"$cmd")
cmd=${cmd/-user root/-name weights -uid $(/usr/bin/id -u)}
# shellcheck disable=SC2086  # the printed command, split into words as a shell would
env PATH="$WORK/record:/usr/bin:/bin" SEEN="$WORK/seen" $cmd
check "chown is run in the file's folder, with its name" test "$(cat "$WORK/seen")" = \
    "$(readlink -f "$TREE/models/x") ./weights"

echo "cut off between two owners"
for s in "${SCRIPTS[@]}"; do
    for left in 0 3; do
        fresh
        echo "$left" > "$WORK/chown-left"
        run "$s" STUB_CHOWN_LEFT=1
        check "$s: the run after $left owners fails"   test "$RC" != 0
        run "$s"
        check "$s: ...the next one exits 0"            test "$RC" = 0
        check "$s: ...root keeps only its own"         dirs_are 0 "${ROOTS[$s]}"
        check "$s: ...n8n's are uid 1000's"            dirs_are 1000 "${N8N[$s]:-}"
        check "$s: ...every other one is the user's"   only_uids "0|1000|$ME"
    done
done

echo "as plain root"
fresh
for s in "${SCRIPTS[@]}"; do run "$s" STUB_UID=0; check "$s: exits 0" test "$RC" = 0; done
check "only n8n's directories change owner"            only_uids "0|1000"

echo "a directory that is a link"
fresh
mkdir -p "$DATA/models" "$WORK/elsewhere"
ln -s "$WORK/elsewhere" "$DATA/models/vllm"
ln -s "$WORK/elsewhere" "$DATA/n8n-files"
: > "$WORK/elsewhere/weights"
run_all
check "a link is not followed"                           test "$(awk -v p="$WORK/elsewhere" '$2 == p' "$OWNERS")" = ""

echo "directories only root can open"
fresh
mkdir -p "$DATA/loadout-manager"
chmod 700 "$DATA" "$DATA/loadout-manager"
run setup-storage.sh
check "exits 0"                                        test "$RC" = 0
check "prints how to open them"                        said "  sudo chmod 755 $DATA $DATA/loadout-manager"
check "leaves them closed"                             test "$(mode_of /data) $(mode_of /data/loadout-manager)" = "700 700"

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" = 0 ]
