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
cp "$REPO/scripts/lib/args.sh" "$REPO/scripts/lib/storage-owner.sh" "$COPY/scripts/lib/"
for s in "${SCRIPTS[@]}"; do
    sed "s#/data\([/ \"']\|\$\)#$DATA\1#g" "$REPO/scripts/$s" > "$COPY/scripts/$s"
done

# STUB_CHOWN_LEFT=<n>: only <n> more owners change, then sudo fails (the run is
# cut off between two of them).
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
        paths=() tests=() uid="" not_uid="" quit="" run=()
        while [ $# -gt 0 ] && [[ $1 != -* && $1 != '!' ]]; do inside "$1"; paths+=("$1"); shift; done
        while [ $# -gt 0 ]; do
            case "$1" in
                -mindepth|-maxdepth|-type|-perm) tests+=("$1" "$2"); shift 2 ;;
                -uid) uid=$2; shift 2 ;;
                -user) [ "$2" = root ] || exit 97; uid=0; shift 2 ;;
                '!') [ "$2" = -uid ] || exit 97; not_uid=$3; shift 3 ;;
                -print) shift ;;
                -quit) quit=1; shift ;;
                -exec) shift; while [ "$1" != '{}' ]; do run+=("$1"); shift; done; shift 2 ;;
                *) echo "sudo stub: find $1" >&2; exit 97 ;;
            esac
        done
        matched=()
        while IFS= read -r f; do
            o=$(owner_of "$f")
            [ -z "$uid" ] || [ "$o" = "$uid" ] || continue
            [ -z "$not_uid" ] || [ "$o" != "$not_uid" ] || continue
            matched+=("$f")
            [ -z "$quit" ] || break
        done < <(find "${paths[@]}" "${tests[@]}")
        [ "${#matched[@]}" -gt 0 ] || exit 0
        if [ "${#run[@]}" -eq 0 ]; then printf '%s\n' "${matched[@]}"
        else [ "${run[0]}" = chown ] || exit 97; do_chown "${run[@]:1}" "${matched[@]}"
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
    ' "$OWNERS" - | sort -k2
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
old=$(umask); umask 077; run_all; umask "$old"
check "no owner changes"                               test "$(listing)" = "$before"
check "no recursive chown or chmod"                    no_recursive
check "a private directory stays 700"                  test "$(mode_of /data/models/vllm)" = 700
check "...and one inside it"                           test "$(mode_of /data/models/vllm/private)" = 700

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
check "says that n8n's directory has another owner"    said "sudo chown -R 1000:1000 $DATA/n8n"
cmd=$(grep -F 'sudo find ' <<<"$OUT" | sed 's/^ *//')
check "prints the command"                             test "$cmd" = \
    "sudo find $DATA/models/vllm $DATA/models/whisper -user root -exec chown -h $ME:$ME {} +"
# shellcheck disable=SC2086  # the printed command, split into words as a shell would
env PATH="$STUB:$PATH" WORK="$WORK" OWNERS="$OWNERS" LOG="$LOG" $cmd
check "the command gives the user what root had there" owned_by "$ME" /data/models/whisper/hub
check "...and leaves Piper's"                          owned_by 911 /data/models/piper/voice.onnx

echo "a parent with something of root's covers its children"
fresh
mkdir -p "$DATA/models/a" "$DATA/models/vllm/b"
run setup-storage.sh
check "exits 0"                                        test "$RC" = 0
check "one folder in the command"                      said "sudo find $DATA/models -user root "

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
