#!/usr/bin/env bash
# Test harness for `scripts/update-system.sh model-remove`. Runs the real script
# against a stub `docker` on PATH and a temporary VLLM_MODELS, so it needs no
# daemon and no /data. What it can NOT prove: that the real `docker inspect`
# prints Mounts/Args the way the stub does, or that `findmnt -r` escapes a mount
# point the way the STUB_MOUNTS lines do. Folders of another user are stood in for
# by folders without write or read permission, and by a stubbed `id -u`.
#
# Usage: bash scripts/tests/test-update-system-model-remove.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "$HERE/.." && pwd)/update-system.sh"
WORK="$(mktemp -d)"
trap 'chmod -R u+rwX "$WORK" 2>/dev/null; rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}

# docker stub. Knobs (env):
#   STUB_DOCKER_DOWN=1     `docker ps` fails like a stopped daemon
#   STUB_CONTAINERS="a b"  ids `docker ps -q` prints
#   STUB_INSPECT_<id>=...  what `docker inspect --format` prints for <id>,
#                          in the script's "name|image|src:dst |args " shape
# Other stubs pass through to the real command unless their knob is set:
#   STUB_MOUNTS=...        what `findmnt` prints; STUB_FINDMNT_FAIL=1 makes it fail
#   STUB_UID=n             what `id -u` prints
#   STUB_FIND_FAIL=arg     a `find` given this argument ends in an error
#   STUB_MOUNTS_FILE=f     once f exists, `findmnt` prints it
#   STUB_DU_DO=code        `du` (run for the yes/no question) runs it first: a
#                          change while the question waits
#   STUB_RM_FAIL=file      `rm -rf` removes only that file and fails
# `sudo` only records its arguments in $SUDO_LOG.
STUB="$WORK/bin"
mkdir -p "$STUB"
cat > "$STUB/docker" <<'EOS'
#!/usr/bin/env bash
case "$1" in
  ps)
    if [ -n "${STUB_DOCKER_DOWN:-}" ]; then
      echo "Cannot connect to the Docker daemon" >&2; exit 1
    fi
    for c in ${STUB_CONTAINERS:-}; do echo "$c"; done ;;
  inspect)
    v="STUB_INSPECT_${!#}"
    [ -n "${!v:-}" ] || { echo "Error: No such object" >&2; exit 1; }
    echo "${!v}" ;;
  *) echo "stub docker: unhandled: $*" >&2; exit 99 ;;
esac
EOS
cat > "$STUB/findmnt" <<'EOS'
#!/usr/bin/env bash
[ -z "${STUB_FINDMNT_FAIL:-}" ] || exit 1
[ -z "${STUB_MOUNTS:-}" ] || { printf '%s\n' "$STUB_MOUNTS"; exit 0; }
[ ! -f "${STUB_MOUNTS_FILE:-}" ] || exec cat "$STUB_MOUNTS_FILE"
exec /usr/bin/findmnt "$@"
EOS
cat > "$STUB/id" <<'EOS'
#!/usr/bin/env bash
[ -z "${STUB_UID:-}" ] || { echo "$STUB_UID"; exit 0; }
exec /usr/bin/id "$@"
EOS
cat > "$STUB/find" <<'EOS'
#!/usr/bin/env bash
/usr/bin/find "$@"
rc=$?
[ -z "${STUB_FIND_FAIL:-}" ] || case " $* " in *" $STUB_FIND_FAIL "*) exit 1 ;; esac
exit "$rc"
EOS
cat > "$STUB/du" <<'EOS'
#!/usr/bin/env bash
[ -z "${STUB_DU_DO:-}" ] || eval "$STUB_DU_DO"
exec /usr/bin/du "$@"
EOS
cat > "$STUB/rm" <<'EOS'
#!/usr/bin/env bash
if [ -n "${STUB_RM_FAIL:-}" ] && [ "$1" = -rf ]; then
    /bin/rm -f "$STUB_RM_FAIL"
    echo "rm: cannot remove: Input/output error" >&2
    exit 1
fi
exec /bin/rm "$@"
EOS
cat > "$STUB/sudo" <<'EOS'
#!/usr/bin/env bash
printf '%s\0' "$@" >> "$SUDO_LOG"
EOS
chmod +x "$STUB"/*
export SUDO_LOG="$WORK/sudo.log"

N=0
# new_env: fresh VLLM_MODELS with models alpha, beta, gamma and slot current -> alpha
new_env() {
    N=$((N + 1))
    M="$WORK/case$N/vllm"
    mkdir -p "$M/alpha" "$M/beta" "$M/gamma"
    echo w > "$M/alpha/w.bin"; echo w > "$M/beta/w.bin"; echo w > "$M/gamma/w.bin"
    ln -s alpha "$M/current"
    unset STUB_CONTAINERS STUB_INSPECT_c1 STUB_INSPECT_c2 STUB_INSPECT_c3 STUB_DOCKER_DOWN
    unset STUB_MOUNTS STUB_MOUNTS_FILE STUB_FINDMNT_FAIL STUB_UID STUB_FIND_FAIL STUB_DU_DO STUB_RM_FAIL
}

# run_rm <args...>: answers "yes" to the prompt; sets RC and OUT
run_rm() {
    OUT=$(echo yes | PATH="$STUB:$PATH" VLLM_MODELS="$M" bash "$SCRIPT" model-remove "$@" 2>&1)
    RC=$?
}

echo "model-remove: unused model, no containers"
new_env
run_rm beta
check "exits 0" [ "$RC" -eq 0 ]
check "removes the directory" [ ! -e "$M/beta" ]

echo "model-remove: slot symlink target"
new_env
run_rm alpha
check "exits 1" [ "$RC" -eq 1 ]
check "names the symlink" grep -q "symlink $M/current" <<<"$OUT"
check "keeps the directory" [ -d "$M/alpha" ]
run_rm alpha --force
check "--force does not override" [ "$RC" -eq 1 ] && [ -d "$M/alpha" ]

echo "model-remove: non-slot symlink target"
new_env
ln -s "$M/gamma" "$M/registered"
run_rm gamma
check "exits 1" [ "$RC" -eq 1 ]
check "names the symlink" grep -q "symlink $M/registered" <<<"$OUT"

echo "model-remove: container mounts the model dir directly"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M/beta:/model |--model /model "
run_rm beta
check "exits 1" [ "$RC" -eq 1 ]
check "names the container" grep -q "container vllm-x mounts $M/beta" <<<"$OUT"
check "keeps the directory" [ -d "$M/beta" ]
run_rm beta --force
check "--force does not override" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]
run_rm gamma
check "other model is removable" [ "$RC" -eq 0 ] && [ ! -e "$M/gamma" ]

echo "model-remove: container mounts the parent dir, --model names the subdir"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--model /models/beta --port 8000 "
run_rm beta
check "refuses the served model" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]
check "says what serves it" grep -q "container vllm-x serves /models/beta" <<<"$OUT"
run_rm gamma
check "removes a model it does not serve" [ "$RC" -eq 0 ] && [ ! -e "$M/gamma" ]

echo "model-remove: --model=<path> form"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--model=/models/beta "
run_rm beta
check "refuses the served model" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]

echo "model-remove: parent mount, --model goes through a slot symlink"
new_env
ln -sfn beta "$M/current"
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--model /models/current "
run_rm beta
check "refuses (slot and container)" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]
check "names the container" grep -q "container vllm-x serves /models/current" <<<"$OUT"

echo "model-remove: the loadout-manager mounts the models root (every real deployment)"
new_env
M_PARENT=$(dirname "$M")
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/loadout-manager|kovati/loadout-manager:latest|$M:/data/models/vllm $M_PARENT:/data/models |--reload "
run_rm beta
check "a non-serving container with a parent mount does not need --force" [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]
check "no 'cannot confirm' refusal"                          bash -c '! grep -q "Cannot confirm" <<<"$0"' "$OUT"

echo "model-remove: realistic deployment (manager + vLLM serving through a slot + embed)"
new_env
ln -sfn alpha "$M/large"
export STUB_CONTAINERS="c1 c2 c3"
M_PARENT=$(dirname "$M")
export STUB_INSPECT_c1="/loadout-manager|kovati/loadout-manager:latest|$M:/data/models/vllm $M_PARENT:/data/models |--reload "
export STUB_INSPECT_c2="/vllm-4gpu|vllm/vllm-openai:v0.23.0|$M:/models $WORK/hf:/root/.cache/huggingface |/models/large --served-model-name x "
export STUB_INSPECT_c3="/vllm-embed|vllm/vllm-openai:v0.23.0|$WORK/hf:/root/.cache/huggingface |--model nomic-ai/nomic-embed-text-v1.5 "
run_rm beta
check "an unused model is removable without --force"        [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]
run_rm alpha
check "the model served through the slot is refused"         [ "$RC" -eq 1 ] && [ -d "$M/alpha" ]
check "names the serving container"                          grep -q "container vllm-4gpu serves /models/large" <<<"$OUT"
run_rm alpha --force
check "--force does not override a served model"             [ "$RC" -eq 1 ] && [ -d "$M/alpha" ]

echo "model-remove: vLLM container serving another model through a parent mount"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |/models/gamma --port 8000 "
run_rm beta
check "does not block removing a different model"           [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

echo "model-remove: vLLM container, parent mount, HF repo id (nothing local is served)"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--model Qwen/Qwen3-8B "
run_rm beta
check "removable"                                            [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

echo "model-remove: vLLM container, parent mount, args name no model (unsure)"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--port 8000 "
run_rm beta
check "exits 1"                                              [ "$RC" -eq 1 ]
check "asks for --force"                                     grep -q -- "--force" <<<"$OUT"
check "prints what is using it"                              grep -q "vLLM container vllm-x mounts parent" <<<"$OUT"
check "keeps the directory"                                  [ -d "$M/beta" ]
run_rm beta --force
check "--force removes it"                                   [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

echo "model-remove: one container is unsure, another definitely serves it"
new_env
export STUB_CONTAINERS="c1 c2"
export STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--port 8000 "
export STUB_INSPECT_c2="/vllm-y|vllm/vllm-openai:v0.23.0|$M:/models |/models/beta "
run_rm beta --force
check "--force still refuses the definite one"               [ "$RC" -eq 1 ] && [ -d "$M/beta" ]

echo "model-remove: unrelated container"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/redis|redis:7|$WORK/other:/data |--save "
run_rm beta
check "removes the model" [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

echo "model-remove: docker unreachable (unsure)"
new_env
export STUB_DOCKER_DOWN=1
run_rm beta
check "refuses" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]
check "says docker cannot be queried" grep -q "cannot query docker" <<<"$OUT"
run_rm beta --force
check "--force removes it" [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

# --- all of it or nothing: what the user may not delete (downloads by a container run as root)

# beta with a subfolder, and the real path the script has to name
new_tree() {
    new_env
    mkdir -p "$M/beta/sub/deep"
    echo w > "$M/beta/sub/x"; echo w > "$M/beta/sub/deep/y"
    REAL=$(cd -P "$M" && pwd)
    BEFORE=$(tree)
}
tree() { (cd "$M" && /usr/bin/find . -printf '%y %p\n' | LC_ALL=C sort); }
intact() { chmod -R u+rwX "$M" && [ "$(tree)" = "$BEFORE" ]; }
says() { grep -qF -- "$1" <<<"$OUT"; }
silent() { ! says "$1"; }
sudo_line() { grep '^  sudo ' <<<"$OUT"; }
command_for() { [ "$(sudo_line)" = "  sudo rm -rf -- $1" ]; }
no_command() { ! grep -qE '^ *sudo |sudo rm' <<<"$OUT"; }
refused() { # nothing asked, nothing gone
    check "exits 1" [ "$RC" -eq 1 ]
    check "asks no question" silent "(yes/no)"
    check "every file is still there" intact
}

if [ "$(id -u)" -eq 0 ]; then
    echo "SKIP: root passes every permission check; run this suite as a normal user for these"
else
    echo "model-remove: a subfolder the user may not delete from"
    new_tree
    chmod 555 "$M/beta/sub"
    run_rm beta
    check "names the folder" says "$REAL/beta/sub: no permission to delete what is in it"
    check "prints the sudo command" command_for "$REAL/beta"
    check "no word of unconfirmed use" silent "unconfirmed"
    refused

    echo "model-remove: a subfolder that cannot be listed"
    new_tree
    chmod 000 "$M/beta/sub"
    run_rm beta
    check "names the folder" says "$REAL/beta/sub: no permission to list it"
    check "prints the sudo command" command_for "$REAL/beta"
    refused

    echo "model-remove: a subfolder that cannot be entered"
    new_tree
    chmod 600 "$M/beta/sub"
    run_rm beta
    check "names the folder" says "$REAL/beta/sub: no permission to delete what is in it"
    refused

    echo "model-remove: the model folder itself not writable"
    new_tree
    chmod 555 "$M/beta"
    run_rm beta
    check "names the folder" says "$REAL/beta: no permission to delete what is in it"
    refused

    echo "model-remove: the models folder not writable"
    new_tree
    chmod 555 "$M"
    run_rm beta
    check "names the models folder" says "$REAL (the models folder): no permission"
    check "prints the sudo command" command_for "$REAL/beta"
    refused

    echo "model-remove: the models folder cannot be listed, so its slot links are unseen"
    new_tree
    ln -sfn beta "$M/current"
    BEFORE=$(tree)
    chmod 333 "$M"
    run_rm beta
    check "says so" says "slot link in it would go unseen"
    check "prints no command" no_command
    refused

    echo "model-remove: more blocked folders than are listed"
    new_tree
    for i in 1 2 3 4 5 6 7; do mkdir "$M/beta/r$i"; echo w > "$M/beta/r$i/f"; chmod 555 "$M/beta/r$i"; done
    BEFORE=$(tree)
    run_rm beta
    check "counts the rest" says "and 2 more"
    refused

    echo "model-remove: what rm can delete does not block"
    new_tree
    mkdir -p "$M/beta/empty" "$WORK/case$N/outside"
    echo k > "$WORK/case$N/outside/keep"
    ln -s "$WORK/case$N/outside" "$M/beta/sub/out"
    chmod 444 "$M/beta/sub/x" "$M/beta/w.bin"
    chmod 555 "$M/beta/empty" "$WORK/case$N/outside"
    run_rm beta
    check "removes it (read-only files, an empty read-only folder, a link out)" \
        test "$RC" -eq 0 -a ! -e "$M/beta"
    check "leaves what the link points at" [ -e "$WORK/case$N/outside/keep" ]

    echo "model-remove: the checks on use come first"
    new_tree
    chmod 555 "$M/beta/sub"
    ln -s beta "$M/large"
    BEFORE=$(tree)
    run_rm beta --force
    check "a slot target is refused as in use" says "is in use and cannot be removed"
    check "prints no command for it" no_command
    refused
    new_tree
    chmod 555 "$M/beta/sub"
    export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M/beta:/model |--model /model "
    run_rm beta --force
    check "a mounted model: no command" no_command
    refused

    echo "model-remove: unsure use and a folder the user may not delete from"
    new_tree
    chmod 555 "$M/beta/sub"
    export STUB_DOCKER_DOWN=1
    run_rm beta
    check "without --force: the use refusal, no command" no_command
    refused
    new_tree
    chmod 555 "$M/beta/sub"
    export STUB_DOCKER_DOWN=1
    run_rm beta --force
    check "--force: prints the command" command_for "$REAL/beta"
    check "says use is still unconfirmed" says "Its use is still unconfirmed"
    refused

    echo "model-remove: the models folder is a link"
    new_tree
    ln -s "$M" "$WORK/case$N/models"
    chmod 555 "$M/beta/sub"
    real_m=$M M="$WORK/case$N/models"
    run_rm beta
    M=$real_m
    check "the command names the real folder" command_for "$REAL/beta"
    refused

    echo "model-remove: a plain path is printed as it is, and bash and dash read it alike"
    for name in beta '-Qwen3.8_27B+fp8.v2'; do
        new_env
        mkdir -p "$M/$name/sub"
        echo w > "$M/$name/sub/x"
        chmod 555 "$M/$name/sub"
        run_rm "$name"
        check "prints it unquoted: $name" command_for "$(cd -P "$M" && pwd)/$name"
        for shell in bash dash; do
            if ! command -v "$shell" >/dev/null; then
                echo "SKIP: no $shell here"
                continue
            fi
            rm -f "$SUDO_LOG"
            PATH="$STUB:$PATH" "$shell" -c "$(sudo_line)"
            check "$shell gives sudo exactly the folder: $name" \
                cmp -s "$SUDO_LOG" <(printf '%s\0' rm -rf -- "$(cd -P "$M" && pwd)/$name")
        done
    done
    rm -f "$SUDO_LOG"

    echo "model-remove: no command for a path with unusual characters"
    # shellcheck disable=SC2016  # the names hold these characters as they stand
    odd=('my model' "q\"u'o" 'a$b' $'new\nline' $'trail\n' 'uni-é' 'a;b' 'back\slash' '~')
    for name in "${odd[@]}"; do
        new_env
        mkdir -p "$M/$name/sub"
        echo w > "$M/$name/sub/x"
        BEFORE=$(tree)
        chmod 555 "$M/$name/sub"
        run_rm "$name"
        shown=$(printf '%q' "$name")
        check "says why: $shown" says "unusual characters"
        check "prints no command: $shown" no_command
        check "every file is still there: $shown" intact
    done
    new_env
    mv "$M" "$M dir"
    M="$M dir"
    chmod 555 "$M/beta"
    run_rm beta
    check "a plain name in an unusual models folder: no command" no_command
    check "and it says why" says "unusual characters"
    chmod 755 "$M/beta"

    # a locale whose a-z takes accented letters, with bash told to follow it
    if grep -qix 'en_US\.utf-\?8' <<<"$(locale -a 2>/dev/null)"; then
        new_env
        mkdir -p "$M/uni-é/sub"
        echo w > "$M/uni-é/sub/x"
        chmod 555 "$M/uni-é/sub"
        OUT=$(echo yes | LC_ALL=en_US.UTF-8 PATH="$STUB:$PATH" VLLM_MODELS="$M" \
            bash +O globasciiranges "$SCRIPT" model-remove 'uni-é' 2>&1)
        check "compares in the C locale" no_command
    else
        echo "SKIP: no en_US.UTF-8 locale for the accented-letter case"
    fi

    echo "model-remove: a change while the question waits"
    new_tree
    export STUB_DU_DO="chmod 555 '$M/beta/sub'"
    run_rm beta
    check "lost permission: it was asked" says "(yes/no)"
    check "and is refused after the yes" [ "$RC" -eq 1 ]
    check "every file is still there" intact
    new_tree
    export STUB_DU_DO="ln -s beta '$M/large'"
    run_rm beta
    check "a slot pointed at it meanwhile: refused" says "is in use and cannot be removed"
    check "exits 1" [ "$RC" -eq 1 ]
    rm "$M/large"
    check "every file is still there" intact
    new_tree
    export STUB_MOUNTS_FILE="$WORK/case$N/mounts"
    export STUB_DU_DO="echo '$REAL/beta/sub' > '$STUB_MOUNTS_FILE'"
    run_rm beta
    check "something mounted meanwhile: refused" says "mounted at or in"
    check "exits 1" [ "$RC" -eq 1 ]
    check "every file is still there" intact

    echo "model-remove: rm fails although the checks passed"
    new_tree
    export STUB_RM_FAIL="$M/beta/sub/x"
    run_rm beta
    check "exits 1" [ "$RC" -eq 1 ]
    check "says the model is incomplete" says "is now incomplete: do not serve it"
    check "the command to go on keeps VLLM_MODELS" \
        grep -qxF "  VLLM_MODELS=$REAL bash scripts/update-system.sh model-remove beta" <<<"$OUT"
    check "claims no success" silent "Model 'beta' removed"
    new_env
    mkdir -p "$M/my model"
    echo w > "$M/my model/x"
    export STUB_RM_FAIL="$M/my model/x"
    run_rm "my model"
    check "an unusual name: says to run it again" says "run model-remove for this model again"
    check "and prints no command to paste" silent "update-system.sh model-remove"
fi

echo "model-remove: sticky folders of another user"
new_tree
chmod 1755 "$M/beta/sub"
export STUB_UID=4242
run_rm beta
check "names the sticky folder" says "$REAL/beta/sub: sticky, and holds another user's files"
check "prints the sudo command" command_for "$REAL/beta"
refused
new_tree
chmod 1755 "$M"
export STUB_UID=4242
run_rm beta
check "a sticky models folder blocks another user's model" says "another user's, in a sticky models folder"
refused
new_tree
chmod 1755 "$M" "$M/beta/sub"
run_rm beta
check "one's own files in one's own sticky folders are removed" test "$RC" -eq 0 -a ! -e "$M/beta"
new_tree
chmod 1755 "$M" "$M/beta/sub"
export STUB_UID=0
run_rm beta
check "the sticky bit does not stop root" test "$RC" -eq 0 -a ! -e "$M/beta"

echo "model-remove: something mounted in or at the model folder"
new_tree
export STUB_MOUNTS="/
$REAL/beta/sub"
run_rm beta
check "names the mount point" says "  - $REAL/beta/sub"
check "prints no command" no_command
refused
new_tree
export STUB_MOUNTS="$REAL/beta"
run_rm beta
check "the folder as a mount point: no command" no_command
refused
new_env
mkdir -p "$M/my model/a b"
REAL=$(cd -P "$M" && pwd)
BEFORE=$(tree)
export STUB_MOUNTS="${REAL// /\\x20}/my\\x20model/a\\x20b"
run_rm "my model"
check "finds a mount point findmnt has escaped" says "mounted at or in"
refused
new_tree
export STUB_MOUNTS="$REAL
$REAL/beta2/sub"
run_rm beta
check "a mount elsewhere does not block" test "$RC" -eq 0 -a ! -e "$M/beta"

echo "model-remove: the check itself fails"
new_tree
export STUB_FINDMNT_FAIL=1
run_rm beta
check "says nothing was deleted" says "so nothing was deleted"
check "prints no command" no_command
refused
new_tree
export STUB_FIND_FAIL=-readable                        # the pass over the folders
run_rm beta
check "says nothing was deleted" says "so nothing was deleted"
check "prints no command" no_command
refused
new_tree
chmod 1755 "$M"
export STUB_FIND_FAIL=-maxdepth STUB_UID=4242          # who owns the model folder
run_rm beta
check "says nothing was deleted" says "Could not see who owns"
check "prints no command" no_command
refused
new_tree
chmod 1755 "$M/beta/sub"
export STUB_FIND_FAIL=-quit STUB_UID=4242              # inside a sticky folder
run_rm beta
check "says nothing was deleted" says "Could not look through"
check "prints no command" no_command
refused

echo "model-remove: the models folder is a link, and a slot points at the model"
new_tree
real_m=$M
ln -s "$M" "$WORK/case$N/models"
M="$WORK/case$N/models"
mkdir "$M/alpha/sub"
BEFORE=$(tree)
run_rm alpha
check "sees the slot" says "symlink $M/current"
check "exits 1" [ "$RC" -eq 1 ]
check "every file is still there" intact
run_rm alpha --force
check "--force does not override" [ "$RC" -eq 1 ]
echo w > "$M/alpha/sub/x"
BEFORE=$(tree)
export STUB_UID=4242                                  # with a folder it may not delete from
chmod 1755 "$M/alpha/sub"
run_rm alpha
check "a blocked model in use: says in use" says "is in use and cannot be removed"
check "and prints no command" no_command
check "every file is still there" intact
M=$real_m

echo "model-remove: names that docker's output cannot be searched for"
running() { export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/redis|redis:7|$WORK/other:/data |--save "; }
for name in 'my model' $'tab\there' $'new\nline' $'trail\n' 'a|b'; do
    new_env
    mkdir "$M/$name"
    echo w > "$M/$name/x"
    BEFORE=$(tree)
    running
    run_rm "$name"
    shown=$(printf '%q' "$name")
    check "refused without --force: $shown" [ "$RC" -eq 1 ]
    check "says why: $shown" says "cannot tell for a name with spaces"
    check "every file is still there: $shown" intact
    run_rm "$name" --force
    check "--force removes it: $shown" test "$RC" -eq 0 -a ! -e "$M/$name"
done
new_env
mkdir "$M/my model"
run_rm "my model"
check "no container running: removed as before" test "$RC" -eq 0 -a ! -e "$M/my model"
# the space in the models folder's own path: behind a link, or in the link's name
new_env
mv "$M" "$M x"
ln -s "$M x" "$M"
running
run_rm beta
check "a space in the real models folder: needs --force" test "$RC" -eq 1 -a -e "$M/beta/w.bin"
new_env
ln -s "$M" "$M link"
M="$M link"
running
run_rm beta
check "a space in the link to it: needs --force" test "$RC" -eq 1 -a -e "$M/beta/w.bin"

check "the script never ran sudo itself" [ ! -e "$SUDO_LOG" ]

echo
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
