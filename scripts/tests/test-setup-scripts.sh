#!/usr/bin/env bash
# Stub tests for three scripts that had none: migrate-network.sh,
# pull-voice-models.sh and setup-phase08.sh, and how setup-minio-buckets.sh fails
# (a login that does not work, a hang). docker, sudo, wget, mc and the Hugging Face
# Python are stubs, and /data is a temp directory (the scripts run from a copy with
# that path replaced). No daemon, network or root needed.
#
# At the end: every script that is run uses `set -u`, and the branches of the
# scripts that got it which no other harness runs, in an environment without HOME
# and USER (a systemd unit has neither), so that none stops on "unbound variable".
#
# Usage: bash scripts/tests/test-setup-scripts.sh   (exit 0 = all passed)

# shellcheck disable=SC2016  # the single-quoted words after `eval` are expanded by eval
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
has()  { grep -qF -- "$1" <<<"$OUT"; }
hasnt() { ! has "$1"; }
logged() { grep -qxF -- "$1" "$WORK/log"; }
not_logged() { ! grep -qF -- "$1" "$WORK/log"; }

STUB="$WORK/bin"
DATA="$WORK/data"
COPY="$WORK/repo"
mkdir -p "$STUB" "$COPY/scripts" "$COPY/docker" "$WORK/tmp"
cp -R "$REPO/scripts/lib" "$COPY/scripts/"
for s in migrate-network pull-voice-models setup-phase08; do
    sed "s|/data/|$DATA/|g" "$REPO/scripts/$s.sh" > "$COPY/scripts/$s.sh"
done

# Networks are files under $STUB_NETS, one container name per line. Like Docker,
# connect refuses a container that is on the network already.
cat > "$STUB/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
nets=$STUB_NETS
case "$1 $2" in
"network inspect")
    [ -e "$nets/$3" ] || { echo "Error: No such network: $3" >&2; exit 1; }
    [ "${4:-}" != --format ] || { tr '\n' ' ' < "$nets/$3"; echo; } ;;
"network create") : > "$nets/$3" ;;
"network connect")
    if [ "$4" = "${STUB_NO_CONNECT:-}" ]; then echo "Error: cannot connect" >&2; exit 1; fi
    if grep -qx "$4" "$nets/$3"; then echo "Error: endpoint with name $4 already exists in network $3" >&2; exit 1; fi
    echo "$4" >> "$nets/$3" ;;
"network disconnect")
    if [ "$4" = "${STUB_NO_DISCONNECT:-}" ]; then echo "Error: cannot disconnect" >&2; exit 1; fi
    grep -vx "$4" "$nets/$3" > "$nets/.new"; mv "$nets/.new" "$nets/$3" ;;
"inspect --format")
    for n in "$nets"/*; do if grep -qx "$4" "$n"; then basename "$n"; fi; done ;;
*) echo "stub docker: unhandled: $*" >&2; exit 99 ;;
esac
EOF
# chown to another user needs root: only recorded. With STUB_ROOT_GID, a group stands
# in for root's ownership: "-uid 0" and "-user root" then mean that group, and an owner
# U:G is the group G. STUB_FIND_FAIL: a search below a folder fails.
# STUB_SECURE_PATH: the PATH of what runs under sudo, as sudoers' secure_path sets it.
cat > "$STUB/sudo" <<'EOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$STUB_LOG"
[ -z "${STUB_SECURE_PATH:-}" ] || PATH=$STUB_SECURE_PATH
[[ -z "${STUB_FIND_FAIL:-}" || "$1" != find || "$*" != *-mindepth* ]] || exit 1
if [ -n "${STUB_ROOT_GID:-}" ] && { [ "$1" = chown ] || [ "$1" = find ]; }; then
    [[ "$*" != *911:911* ]] || exit 0   # Piper's directory: not looked at
    args=()
    while [ $# -gt 0 ]; do
        case $1 in
            chown) args+=(chgrp) ;;
            -uid | -user) args+=(-gid "$STUB_ROOT_GID"); shift ;;
            [0-9]*:[0-9]*) args+=("${1#*:}") ;;
            *) args+=("$1") ;;
        esac
        shift
    done
    exec "${args[@]}"
fi
[ "$1" = chown ] || exec "$@"
EOF
# wget [options] -O FILE URL. With STUB_WGET_FAIL=<part of a URL> it leaves a partial
# file, as an interrupted download does, and exits STUB_WGET_RC (4), after printing
# STUB_WGET_SAY, or after sending STUB_WGET_SIGNAL to its process group (setsid only).
# STUB_WGET_HANDLES=1: it handles that signal itself and goes on to exit, as wget2 does.
# STUB_WGET_NOTHING=1: exit 0 with no file, as wget2 does when it cannot connect.
cat > "$STUB/wget" <<'EOF'
#!/usr/bin/env bash
echo "wget ${*: -1}" >> "$STUB_LOG"
echo "wget-options ${*:1:$#-3}" >> "$STUB_LOG"
while [ $# -gt 1 ]; do [ "$1" != -O ] || out=$2; shift; done
echo "wget-to $out" >> "$STUB_LOG"
[ -z "${STUB_WGET_NOTHING:-}" ] || exit 0
if [ -n "${STUB_WGET_FAIL:-}" ] && [[ "$1" == *"$STUB_WGET_FAIL"* ]]; then
    printf 'half' > "$out"
    if [ -n "${STUB_WGET_SIGNAL:-}" ]; then
        [ -z "${STUB_WGET_HANDLES:-}" ] || trap '' "$STUB_WGET_SIGNAL"
        kill -s "$STUB_WGET_SIGNAL" 0
        [ -n "${STUB_WGET_HANDLES:-}" ] || sleep 5
    fi
    [ -z "${STUB_WGET_SAY:-}" ] || echo "$STUB_WGET_SAY" >&2
    exit "${STUB_WGET_RC:-4}"
fi
echo "quiet unless it fails" >&2
echo "content of $1" > "$out"
EOF
# The system Python that has huggingface_hub: records the model, the cache, and who
# downloads with which HOME. STUB_NO_HUB: it has none, and the venv that is made
# records its own path.
cat > "$STUB/python3" <<'EOF'
#!/usr/bin/env bash
[ "$1" != -c ] || exit "${STUB_NO_HUB:-0}"
if [ "$1 $2" = "-m venv" ]; then
    mkdir -p "$3/bin" && printf '#!/bin/sh\n[ "$1" = -c ] || { cat > /dev/null; echo "venv-download $0" >> "$STUB_LOG"; }\n' > "$3/bin/python"
    chmod +x "$3/bin/python"
    exit
fi
[ "$1" = - ] || { echo "stub python3: unhandled: $*" >&2; exit 99; }
cat > /dev/null
echo "hf $2 cache=$HF_HUB_CACHE" >> "$STUB_LOG"
echo "download-as ${AS_OTHER:+another }HOME=$HOME" >> "$STUB_LOG"
[ "${STUB_HF_RC:-0}" = 0 ] || echo "PermissionError: [Errno 13] Permission denied (stub)" >&2
exit "${STUB_HF_RC:-0}"
EOF
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/huggingface-cli"
# Another user needs root: the ids are recorded, the command runs as this user, and
# AS_OTHER tells the cat below that it is the one that writes the voice.
# STUB_SETPRIV_FAIL: it cannot change the ids.
cat > "$STUB/setpriv" <<'EOF'
#!/usr/bin/env bash
echo "setpriv ${*:1:5}" >> "$STUB_LOG"
echo "setpriv-path $PATH" >> "$STUB_LOG"
echo "setpriv-runs ${*:6:2}" >> "$STUB_LOG"
[ -z "${STUB_SETPRIV_FAIL:-}" ] || { echo "setpriv: setresuid failed: Operation not permitted" >&2; exit 127; }
shift 5
PATH="${0%/*}:$PATH" AS_OTHER=1 exec "$@"
EOF
# STUB_COPY=full: the disk fills up. short: the input just ends. INT|TERM|HUP: that
# signal reaches the process group (setsid only). Each after half a file. twice: a
# second run, from start to end, while this copy is open; its status goes to
# STUB_SECOND.
cat > "$STUB/cat" <<'EOF'
#!/usr/bin/env bash
[ -n "${AS_OTHER:-}" ] && [ -n "${STUB_COPY:-}" ] || exec /bin/cat "$@"
if [ "$STUB_COPY" = twice ]; then
    if [ ! -e "$STUB_SECOND" ]; then
        : > "$STUB_SECOND"
        env -u AS_OTHER -u STUB_COPY bash "$STUB_SCRIPT" < /dev/null > "$STUB_SECOND.out" 2>&1
        echo $? > "$STUB_SECOND"
    fi
    exec /bin/cat "$@"
fi
printf half
case $STUB_COPY in
    full) echo "cat: write error: No space left on device" >&2; exit 1 ;;
    short) exit 0 ;;
    *) kill -s "$STUB_COPY" 0; sleep 5 ;;
esac
EOF
# A mv that looks through a link to a folder before it renames: the script must not
# depend on how mv treats a link at the name it moves to.
cat > "$STUB/mv" <<'EOF'
#!/usr/bin/env bash
if [ -n "${AS_OTHER:-}" ] && [ -L "${!#}" ] && [ -d "${!#}" ]; then
    echo "mv: cannot overwrite directory with non-directory (stub)" >&2
    exit 1
fi
exec /bin/mv "$@"
EOF
# STUB_UID: the user id the script sees. STUB_HUB_UID: the owner it sees for the cache
# folder. STUB_PIPER_UID: for where the Piper folder leads (911: the stubs change none).
cat > "$STUB/id" <<'EOF'
#!/usr/bin/env bash
if [ "$*" = -u ] && [ -n "${STUB_UID:-}" ]; then echo "$STUB_UID"; else exec /usr/bin/id "$@"; fi
EOF
cat > "$STUB/stat" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == "-L -c %u -- "*/piper ]]; then echo "${STUB_PIPER_UID:-911}"
elif [ -n "${STUB_HUB_UID:-}" ] && [[ "$*" == "-c %u -- "*/hub ]]; then echo "$STUB_HUB_UID"
elif [ -n "${STUB_HUB_UID:-}" ] && [[ "$*" == "-c %U -- "*/hub ]]; then echo somebody
else exec /usr/bin/stat "$@"; fi
EOF
# The passwd entry of the sudo caller of these tests; no other uid above 4000 has one.
cat > "$STUB/getent" <<'EOF'
#!/usr/bin/env bash
[ "$1" = passwd ] && [[ $2 == 4??? ]] || exec /usr/bin/getent "$@"
[ "$2" = 4242 ] || exit 2
echo "caller:x:4242:4343::$STUB_CALLER_HOME:/bin/sh"
EOF
chmod +x "$STUB"/*

RUN_IN=()   # (setsid -w): a process group of its own, for the cases that send a signal
run() { # SCRIPT [VAR=value...] [-- ARGS...]
    local script=$1 vars=()
    shift
    while [ $# -gt 0 ] && [ "$1" != -- ]; do vars+=("$1"); shift; done
    [ $# -eq 0 ] || shift
    : > "$WORK/log"
    OUT=$(env -u WHISPER_MODEL -u PIPER_VOICE -u WORKSTATION_HOST -u SUDO_UID -u SUDO_GID PATH="$STUB:$PATH" HOME="$WORK/home" \
        TMPDIR="$WORK/tmp" STUB_LOG="$WORK/log" STUB_NETS="$WORK/nets" STUB_CALLER_HOME="$WORK/caller-home" "${vars[@]}" \
        ${RUN_IN[@]+"${RUN_IN[@]}"} bash "$COPY/scripts/$script.sh" "$@" 2>&1)
    RC=$?
}
nets() { # "container ..." on docker_default, then on ai-workstation ("-": no such network)
    rm -rf "$WORK/nets"; mkdir -p "$WORK/nets"
    [ "$1" = - ] || printf '%s\n' $1 > "$WORK/nets/docker_default"
    [ "$2" = - ] || printf '%s\n' $2 > "$WORK/nets/ai-workstation"
}
on() { grep -qx "$2" "$WORK/nets/$1"; }
off() { ! on "$@"; }

echo "migrate-network.sh --check"
nets "a b" -
run migrate-network -- --check
check "no target network: exit 1" [ "$RC" -eq 1 ]
check "...and says so" has "MISSING"
check "...and does not create it" not_logged "network create"
nets "b a" ""
run migrate-network -- --check
check "containers to migrate: exit 1" [ "$RC" -eq 1 ]
check "...and lists them" bash -c 'grep -q -- "- a" <<<"$1" && grep -q -- "- b" <<<"$1"' _ "$OUT"
check "...and changes nothing" not_logged "connect "
nets - ""
run migrate-network -- --check
check "no old network: exit 0" [ "$RC" -eq 0 ]
nets "a" ""
run migrate-network -- --chekc
check "a mistyped option is refused" [ "$RC" -eq 2 ]
check "...and nothing is migrated" on docker_default a

echo "migrate-network.sh"
nets "a b" -
run migrate-network
check "exit 0" [ "$RC" -eq 0 ]
check "creates the network" logged "docker network create ai-workstation"
check "both containers are on the new network" eval 'on ai-workstation a && on ai-workstation b'
check "...and off the old one" eval 'off docker_default a && off docker_default b'
check "connects before it disconnects" [ "$(grep -c . <<<"$(grep -n ' a$' "$WORK/log" | grep connect)")" -ge 2 ]
check "...in that order" bash -c 'grep " a$" "$1" | grep -o "network [dc][a-z]*connect\|network connect" | head -1 | grep -qx "network connect"' _ "$WORK/log"
check "counts them" has "2 migrated"
run migrate-network
check "again: nothing to do, exit 0" [ "$RC" -eq 0 ]
check "...and says so" has "nothing to migrate"

nets "a b" "a"
run migrate-network
check "a container that is on both networks: exit 0" [ "$RC" -eq 0 ]
check "...leaves the old network" off docker_default a
check "...and stays on the new one" on ai-workstation a
run migrate-network -- --check
check "...so --check is satisfied afterwards" [ "$RC" -eq 0 ]

nets "a b" ""
run migrate-network STUB_NO_CONNECT=a
check "a container that cannot be connected: exit 1" [ "$RC" -eq 1 ]
check "...keeps its old network" on docker_default a
check "...shows Docker's reason" has "cannot connect"
check "...and the others are migrated" eval 'on ai-workstation b && off docker_default b'
nets "a" ""
run migrate-network STUB_NO_DISCONNECT=a
check "a container that cannot leave the old network: exit 1" [ "$RC" -eq 1 ]
check "...is not reported as migrated" has "0 migrated, 1 failed"

echo "pull-voice-models.sh"
P="$DATA/models/piper"
rm -rf "$DATA"
run pull-voice-models
check "exit 0" [ "$RC" -eq 0 ]
check "the default Whisper model goes into the cache the container reads" \
    logged "hf Systran/faster-whisper-large-v3 cache=$DATA/models/whisper/hub"
for v in en_US-lessac-high en_US-ryan-high en_US-lessac-medium; do
    check "$v: model and config" [ -s "$P/$v.onnx" -a -s "$P/$v.onnx.json" ]
done
check "the URL has the language, name and quality" \
    logged "wget https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/high/en_US-lessac-high.onnx"
check "the Piper folder is given to its container's user, a link not followed" logged "sudo chown -h 911:911 $P"
check "...and each voice file by its name" eval \
    'logged "sudo chown -h 911:911 $P/en_US-lessac-high.onnx $P/en_US-lessac-high.onnx.json" && not_logged "chown -R"'
check "nothing unfinished is left" [ -z "$(find "$P" -name '*.part*')" ]
check "...and what runs as Piper's user gets a fixed PATH" logged "setpriv-path /usr/bin:/bin"
no_temp() { [ -z "$(ls -A "$WORK/tmp")" ]; }
downloads_in_tmp() { [ "$(grep -c "^wget-to $WORK/tmp/" "$WORK/log")" -eq "$1" ] && [ "$(grep -c '^wget-to ' "$WORK/log")" -eq "$1" ]; }
check "the voices are downloaded into a temporary folder in TMPDIR" downloads_in_tmp 6
check "...which is removed afterwards" no_temp
check "...and put in place with the ids of Piper's user, each file" \
    [ "$(grep -cx 'setpriv-runs bash -c' "$WORK/log")" -eq 6 ]
check "...every call with those ids" eval '[ "$(grep -c "^setpriv " "$WORK/log")" -eq "$(grep -cx "setpriv --reuid 911 --regid 911 --clear-groups" "$WORK/log")" ]'
check "...without sudo for the download or the move" eval '! grep -Eq "^sudo (wget|mv|cp|install|tee|rm) " "$WORK/log"'
run pull-voice-models
check "again: exit 0" [ "$RC" -eq 0 ]
check "...and no voice is downloaded twice" not_logged "wget "
rm -rf "$DATA"
old=$(umask); umask 077; run pull-voice-models; umask "$old"
check "under umask 077 the new folders can still be entered" \
    [ "$(stat -c %a "$DATA/models" "$DATA/models/whisper" "$DATA/models/whisper/hub" "$P" | sort -u)" = 755 ]

printf 'WHISPER_MODEL=org/from-env-file\nPIPER_VOICE=de_DE-thorsten-medium\n' > "$COPY/docker/.env"
run pull-voice-models
check "docker/.env sets the model" logged "hf org/from-env-file cache=$DATA/models/whisper/hub"
check "...and the voice" logged "wget https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/medium/de_DE-thorsten-medium.onnx"
run pull-voice-models WHISPER_MODEL=org/from-environment
check "the environment wins over docker/.env" logged "hf org/from-environment cache=$DATA/models/whisper/hub"
rm "$COPY/docker/.env"

rm -rf "$DATA"
run pull-voice-models STUB_WGET_FAIL=lessac-high.onnx
check "an interrupted voice download: exit is not 0" [ "$RC" -ne 0 ]
check "...names the voice" has "en_US-lessac-high"
check "...does not claim success" hasnt "Voice Models Ready"
check "...leaves no file that looks finished" [ ! -e "$P/en_US-lessac-high.onnx" ]
run pull-voice-models
check "...and the next run downloads it" grep -q "^content of" "$P/en_US-lessac-high.onnx"

rm -rf "$DATA"
run pull-voice-models STUB_HF_RC=1
check "a failed Whisper download: exit is not 0" [ "$RC" -ne 0 ]
check "...does not claim success" hasnt "cached (large-v3"

rm -rf "$DATA"
run pull-voice-models
check "wget gets time limits, and prints its errors to stderr also after a HUP" \
    logged "wget-options -nv --timeout=60 --tries=3 -o /dev/stderr"
check "...and nothing on a download that works" hasnt "quiet unless it fails"

no_part() { [ -z "$(find "$P" -name '*.part*')" ]; }
for case in "8|the server answered with an error (404" "3|is the disk full?" "4|network: no connection" \
    "5|TLS certificate" "7|wget exit 7"; do
    rm -rf "$DATA"
    run pull-voice-models STUB_WGET_FAIL=lessac-high.onnx "STUB_WGET_RC=${case%%|*}" \
        "STUB_WGET_SAY=wget says why ${case%%|*}"
    check "wget exit ${case%%|*}: exit 1 and the reason" eval '[ "$RC" -eq 1 ] && has "${case#*|}"'
    check "...with what wget printed" has "wget says why ${case%%|*}"
    check "...and no unfinished file is left" eval 'no_part && no_temp'
done
rm -rf "$DATA"
run pull-voice-models STUB_WGET_FAIL=lessac-high.onnx STUB_WGET_RC=3
check "a full disk during the download: names the place" has "could not be written into $WORK/tmp: is the disk full?"
rm -rf "$DATA"
run pull-voice-models STUB_WGET_NOTHING=1
check "wget exits 0 with nothing written: a network failure" eval '[ "$RC" -eq 1 ] && has "network: no connection"'
check "...and no voice is there" [ -z "$(find "$P" -type f)" ]

rm -rf "$DATA"; mkdir -p "$P"
echo keep > "$P/en_US-lessac-high.onnx"
run pull-voice-models STUB_WGET_FAIL=lessac-high.onnx.json
check "a failed config download: exit 1" [ "$RC" -eq 1 ]
check "...leaves the model that was there" grep -qx keep "$P/en_US-lessac-high.onnx"
check "...and no unfinished file" no_part

RUN_IN=(setsid -w)
for sig in INT:130 TERM:143; do
    rm -rf "$DATA"
    run pull-voice-models STUB_WGET_FAIL=lessac-high.onnx "STUB_WGET_SIGNAL=${sig%:*}"
    check "SIG${sig%:*} during a download: exit ${sig#*:}" [ "$RC" -eq "${sig#*:}" ]
    check "...and no unfinished file is left" eval 'no_part && no_temp'
done
rm -rf "$DATA"
run pull-voice-models STUB_WGET_FAIL=lessac-high.onnx STUB_WGET_SIGNAL=INT STUB_WGET_HANDLES=1 STUB_WGET_RC=7
check "Ctrl-C to a wget that handles it itself: exit 130, not a download error" \
    eval '[ "$RC" -eq 130 ] && hasnt "could not download" && no_part && no_temp'
# 8 times: without a trap of its own bash loses the cleanup only now and then
left=0
for _ in 1 2 3 4 5 6 7 8; do
    rm -rf "$DATA"
    run pull-voice-models STUB_WGET_FAIL=lessac-high.onnx STUB_WGET_SIGNAL=HUP
    [ "$RC" -eq 129 ] && no_part && no_temp || left=$((left + 1))
done 2>/dev/null
check "SIGHUP during a download, 8 times: exit 129, nothing unfinished left" [ "$left" -eq 0 ]
for sig in INT:130 TERM:143 HUP:129; do
    rm -rf "$DATA"
    run pull-voice-models "STUB_COPY=${sig%:*}"
    check "SIG${sig%:*} while a voice is put in place: exit ${sig#*:}" [ "$RC" -eq "${sig#*:}" ]
    check "...and no part of it is left, under no name" eval '[ -z "$(find "$P" -type f)" ] && no_temp'
done
RUN_IN=()
rm -rf "$DATA"
# wget stopped by a signal that did not reach the script
run pull-voice-models STUB_WGET_FAIL=lessac-high.onnx STUB_WGET_RC=130
check "wget stopped by a signal: that status, not a download error" eval '[ "$RC" -eq 130 ] && hasnt "could not download"'
check "...and no unfinished file is left" eval 'no_part && no_temp'

for how in full short; do
    rm -rf "$DATA"
    run pull-voice-models "STUB_COPY=$how"
    check "a copy into the Piper folder that ends early ($how): exit 1" [ "$RC" -eq 1 ]
    check "...says which folder" has "could not put en_US-lessac-high.onnx into $P"
    check "...and no part of it is left" eval '[ -z "$(find "$P" -type f)" ] && no_temp && hasnt "✓ en_US"'
done
check "a short copy: says so" has "the copy is incomplete"

# real links in the folder
O="$WORK/outside"
links() {
    rm -rf "$DATA" "$O"; mkdir -p "$P" "$O/folder"
    echo keep > "$O/file"; : > "$O/empty"
}
left_alone() { grep -qx keep "$O/file" && [ ! -s "$O/empty" ] && [ -z "$(ls -A "$O/folder")" ] && [ ! -e "$O/missing" ]; }
voice_file() { [ -f "$1" ] && [ ! -L "$1" ] && grep -q "^content of" "$1"; }
links
ln -s "$O/empty" "$P/en_US-lessac-high.onnx"
ln -s "$O/missing" "$P/en_US-lessac-high.onnx.json"
ln -s "$O/folder" "$P/en_US-ryan-high.onnx"
run pull-voice-models
check "a voice file that is a link is replaced" eval '[ "$RC" -eq 0 ] && voice_file "$P/en_US-lessac-high.onnx" &&
    voice_file "$P/en_US-lessac-high.onnx.json" && voice_file "$P/en_US-ryan-high.onnx"'
check "...and the targets are unchanged" left_alone
links
ln -s "$O/file" "$P/en_US-lessac-high.onnx.part"
ln -s "$O/folder" "$P/en_US-lessac-high.onnx.json.part"
ln -s "$O/missing" "$P/en_US-ryan-high.onnx.part"
run pull-voice-models
check "a link under the temporary name: the voice is there" eval '[ "$RC" -eq 0 ] && voice_file "$P/en_US-lessac-high.onnx" &&
    voice_file "$P/en_US-lessac-high.onnx.json" && voice_file "$P/en_US-ryan-high.onnx" && no_part'
check "...the targets unchanged here too" left_alone
links
ln -s "$O/file" "$P/my-voice.onnx"; ln -s "$O/file" "$P/my-voice.onnx.json"
run pull-voice-models PIPER_VOICE=my-voice
check "a voice of your own that is a link to a file stays one" eval \
    '[ "$RC" -eq 0 ] && [ -L "$P/my-voice.onnx" ] && left_alone'
links
mkdir "$P/my-voice.onnx"; echo mine > "$P/my-voice.onnx.json"
run pull-voice-models PIPER_VOICE=my-voice
check "a folder is no voice of your own" eval '[ "$RC" -eq 2 ] && has "check the voice name"'
links
mkdir "$P/en_US-lessac-high.onnx"
run pull-voice-models
check "a folder where a voice file belongs: exit 1, not reported as there" \
    eval '[ "$RC" -eq 1 ] && hasnt "✓ en_US" && has "could not put en_US-lessac-high.onnx"'
check "...and nothing is put into it" eval '[ -z "$(ls -A "$P/en_US-lessac-high.onnx")" ] && no_part'
links
rmdir "$P"; ln -s "$O/folder" "$P"
run pull-voice-models
check "a Piper folder that is a link: the voices go where it points" \
    eval '[ "$RC" -eq 0 ] && voice_file "$O/folder/en_US-lessac-high.onnx"'
rm -f "$O"/folder/*
run pull-voice-models STUB_COPY=full
check "...and a copy that fails there is a full disk's" eval 'has "a full disk" && hasnt "cannot write"'
rm -f "$O"/folder/*
run pull-voice-models STUB_PIPER_UID=1000
check "a linked folder of another owner that can be written: the voices go there" \
    eval '[ "$RC" -eq 0 ] && voice_file "$O/folder/en_US-lessac-high.onnx"'
check "...and no voice file changes owner there" not_logged "sudo chown -h 911:911 $P/"
if [ "$(id -u)" -eq 0 ]; then
    echo "  skip a folder that cannot be written (root can write it)"
else
    rm -f "$O"/folder/*; chmod 500 "$O/folder"
    run pull-voice-models STUB_PIPER_UID=1000
    check "a linked folder that cannot be written: exit 1 before the long download" \
        eval '[ "$RC" -eq 1 ] && not_logged "hf " && not_logged "wget "'
    check "...names the folder and where it leads" eval \
        'has "uid 911) cannot write to $P." && has "It is a link to $(readlink -f "$O/folder")."'
    check "...and the next step" eval 'has "bash scripts/deploy-phase12.sh" && has "give that folder to uid 911"'
    check "...with no full-disk hint and no command on the folder" eval 'hasnt "full disk" && hasnt "chown"'
    chmod 755 "$O/folder"
    run pull-voice-models STUB_PIPER_UID=1000
    chmod 500 "$O/folder"
    run pull-voice-models STUB_PIPER_UID=1000
    check "...but with every voice in place there is nothing to stop for" \
        eval '[ "$RC" -eq 0 ] && logged "hf Systran/faster-whisper-large-v3 cache=$DATA/models/whisper/hub"'
    chmod 755 "$O/folder"
    rm -rf "$DATA"; mkdir -p "$P"; chmod 500 "$P"
    run pull-voice-models
    check "a folder that cannot be written, found at the copy: says that, not a full disk" eval \
        '[ "$RC" -eq 1 ] && has "cannot write to $P." && hasnt "full disk" && hasnt "It is a link"'
    chmod 755 "$P"
fi

voices_there() {
    local v
    for v in en_US-lessac-high en_US-ryan-high en_US-lessac-medium; do
        voice_file "$P/$v.onnx" && voice_file "$P/$v.onnx.json" || return 1
    done
}
rm -rf "$DATA" "$WORK/second"
run pull-voice-models STUB_COPY=twice "STUB_SECOND=$WORK/second" "STUB_SCRIPT=$COPY/scripts/pull-voice-models.sh"
check "two runs at the same time both succeed" eval '[ "$RC" -eq 0 ] && grep -qx 0 "$WORK/second"'
check "...with every voice complete and nothing left over" eval 'voices_there && no_part && no_temp'
rm -rf "$DATA"
old=$(umask); umask 077; run pull-voice-models; umask "$old"
check "under umask 077 the voice files are still readable" \
    [ "$(stat -c %a "$P"/*.onnx "$P"/*.onnx.json | sort -u)" = 644 ]

# another setpriv that records that it ran
stray() { printf '#!/bin/sh\necho ran > "%s"\n' "$WORK/stray-ran" > "$1/setpriv"; chmod +x "$1/setpriv"; }
# shellcheck disable=SC2016  # the script's own text
check "setpriv is called by the full path that was looked up" \
    eval 'grep -qF "exec \"\$setpriv\" " "$COPY/scripts/pull-voice-models.sh" &&
          ! grep -vE "^ *#" "$COPY/scripts/pull-voice-models.sh" | grep -E "(exec|sudo|&&|;) +setpriv( |\$)"'
rm -rf "$DATA" "$WORK/stray-ran" "$WORK/here"; mkdir -p "$WORK/here"; stray "$WORK/here"
pushd "$WORK/here" > /dev/null || exit 1
run pull-voice-models "STUB_SECURE_PATH=.:$STUB:/usr/bin:/bin"
popd > /dev/null || exit 1
check "a setpriv found only by a relative path is refused" eval \
    '[ "$RC" -eq 1 ] && has "no setpriv with an absolute path" && [ ! -e "$WORK/stray-ran" ] && [ -z "$(find "$P" -type f)" ]'
check "...said once, with nothing about a full disk" eval \
    '[ "$(grep -c "no setpriv" <<<"$OUT")" -eq 1 ] && hasnt "full disk"'
check "...before anything is downloaded" eval 'not_logged "wget " && not_logged "hf "'
rm -rf "$DATA"
run pull-voice-models STUB_SETPRIV_FAIL=1
check "a setpriv that cannot change the ids: exit 1, its reason once, no full disk" eval \
    '[ "$RC" -eq 1 ] && [ "$(grep -c "setresuid failed" <<<"$OUT")" -eq 1 ] && hasnt "full disk"'
check "...before anything is downloaded" eval 'not_logged "wget " && not_logged "hf "'
run pull-voice-models
run pull-voice-models STUB_SETPRIV_FAIL=1
check "...with every voice in place nothing is needed from it: exit 0, silent" eval \
    '[ "$RC" -eq 0 ] && hasnt "setresuid" && hasnt "part file"'

# part files of runs that could not remove them
rm -rf "$DATA"; run pull-voice-models
old_parts=(en_US-ryan-high.onnx.part.AbC123 my-voice.onnx.json.part.zZ9999)
kept=(en_US-lessac-high.onnx.part.NeW123 unrelated.part.AbC123 en_US-ryan-high.onnx.part.longer7)
for f in "${old_parts[@]}" "${kept[@]}"; do : > "$P/$f"; done
mkdir "$P/folder.onnx.part.AbC123"
touch -d '25 hours ago' "$P/folder.onnx.part.AbC123" "$P/${old_parts[0]}" "$P/${old_parts[1]}" "$P/${kept[1]}" "$P/${kept[2]}"
touch -d '23 hours ago' "$P/${kept[0]}"
run pull-voice-models
check "part files older than a day are removed" eval \
    '[ "$RC" -eq 0 ] && [ ! -e "$P/${old_parts[0]}" ] && [ ! -e "$P/${old_parts[1]}" ]'
check "...a younger one and other files stay" eval '[ -e "$P/${kept[0]}" ] && [ -e "$P/${kept[1]}" ] && [ -e "$P/${kept[2]}" ]'
check "...and so does a folder" [ -d "$P/folder.onnx.part.AbC123" ]
check "...as Piper's user" eval 'logged "setpriv-runs find ." && not_logged "sudo find $P"'

for bad in en_US-lessac a/b; do
    rm -rf "$DATA"
    run pull-voice-models "PIPER_VOICE=$bad"
    check "PIPER_VOICE=$bad: refused" eval '[ "$RC" -eq 2 ] && has "check the voice name" && has "en_US-lessac-high"'
    check "...before anything is downloaded or changed" eval 'not_logged "wget" && not_logged "hf " && not_logged "sudo "'
done
for good in pt_PT-tugão-medium zh_CN-huayan-x_low en_US-libritts_r-medium; do
    rm -rf "$DATA"
    # LC_ALL=C, as under cron: there a letter like ã is no [a-z]
    run pull-voice-models "PIPER_VOICE=$good" LC_ALL=C
    check "PIPER_VOICE=$good is a voice name" [ "$RC" -eq 0 -a -s "$P/$good.onnx" ]
done
rm -rf "$DATA"; mkdir -p "$P"
echo mine > "$P/my-voice.onnx"; echo mine > "$P/my-voice.onnx.json"
run pull-voice-models PIPER_VOICE=my-voice
check "a voice of your own that is in place: kept, whatever its name" eval '[ "$RC" -eq 0 ] && grep -qx mine "$P/my-voice.onnx"'

echo "pull-voice-models.sh: what root owns in the Whisper cache"
H="$DATA/models/whisper/hub"
MORE="$WORK/more"
ME="$(id -u):$(id -g)"
SUDOER=(STUB_UID=0 SUDO_UID=4242 SUDO_GID=4343)   # under sudo: the same lines whoever runs the tests
TAKE="sudo find $H -maxdepth 0 -type d -uid 0 -execdir chown -h 4242:4343 {} +"
LOOK="sudo find $H -mindepth 1 -uid 0 -print -quit"
LINK_NOTE="NOTE: a cache folder that is a link is left to you: $H"
times() { [ "$(grep -cxF -- "$1" <<<"$2")" -eq "$3" ]; }   # LINE TEXT COUNT
chowns() { [ "$(grep -F -- "$H" "$WORK/log" | grep -c chown)" -eq "$1" ]; }   # sudo lines that change owners there
rm -rf "$DATA"
run pull-voice-models "${SUDOER[@]}"
check "of the cache, only the folder itself is given to the user, and only from root" \
    eval 'logged "$TAKE" && chowns 1'
check "...and below it, root's entries are looked for" logged "$LOOK"
run pull-voice-models
[ "$(id -u)" -eq 0 ] || check "without sudo, the user is the one who runs it" \
    logged "sudo find $H -maxdepth 0 -type d -uid 0 -execdir chown -h $ME {} +"
[ "$(id -u)" -eq 0 ] || {
    run pull-voice-models SUDO_UID=4242 SUDO_GID=4343
    check "under sudo -u, SUDO_UID is the caller: the cache goes to the user of this run" \
        logged "sudo find $H -maxdepth 0 -type d -uid 0 -execdir chown -h $ME {} +"
}
run pull-voice-models STUB_UID=0 SUDO_UID=0 SUDO_GID=0
check "as plain root, owners are left alone" eval '[ "$RC" -eq 0 ] && chowns 0 && not_logged "sudo find"'
rm -rf "$DATA"
for who in "SUDO_UID= SUDO_GID=" "SUDO_UID=0 SUDO_GID=0" "SUDO_UID=caller SUDO_GID=4343" \
    "SUDO_UID=4242 SUDO_GID=" "SUDO_UID=4999 SUDO_GID=4343"; do
    # shellcheck disable=SC2086  # two assignments
    run pull-voice-models STUB_UID=0 $who
    check "root, $who: the Whisper model is not downloaded" eval \
        '[ "$RC" -eq 0 ] && not_logged "hf " && not_logged "download-as" && not_logged "--init-groups"'
    check "...it says so, and the voices are there" eval \
        'has "not downloading the Whisper model as root" && has "Whisper: not downloaded" && hasnt "cached (large-v3" && voices_there'
    [[ $who == SUDO_UID=4999* ]] || check "...and no owner step on the cache" chowns 0
done
rm -rf "$DATA"
run pull-voice-models "${SUDOER[@]}"
check "under sudo, the download runs with the ids of the caller" eval \
    'logged "setpriv --reuid 4242 --regid 4343 --init-groups" && logged "download-as another HOME=$WORK/caller-home"'
check "...into the cache the container reads" logged "hf Systran/faster-whisper-large-v3 cache=$H"
run pull-voice-models "${SUDOER[@]}" STUB_NO_HUB=1
check "...and a venv that has to be made is under that HOME" \
    logged "venv-download $WORK/caller-home/.local/share/beta-forge/hf-venv/bin/python"
run pull-voice-models "${SUDOER[@]}" STUB_NO_HUB=1 "HF_VENV=$WORK/named-venv"
check "...unless HF_VENV names one" logged "venv-download $WORK/named-venv/bin/python"
run pull-voice-models
check "not root: the download runs as it is" eval \
    '[ "$RC" -eq 0 ] && logged "download-as HOME=$WORK/home" && not_logged "--init-groups"'
[ "$(id -u)" -eq 0 ] || {
    run pull-voice-models SUDO_UID=4242 SUDO_GID=4343
    check "...also under sudo -u" eval '[ "$RC" -eq 0 ] && logged "download-as HOME=$WORK/home" && not_logged "--init-groups"'
}
mkdir -p "$WORK/here"; stray "$WORK/here"; rm -f "$WORK/stray-ran"
pushd "$WORK/here" > /dev/null || exit 1
run pull-voice-models "${SUDOER[@]}" "PATH=.:$STUB:$PATH" "STUB_SECURE_PATH=$STUB:/usr/bin:/bin"
popd > /dev/null || exit 1
check "the caller's download needs a setpriv with an absolute path too" eval \
    '[ "$RC" -eq 1 ] && has "no setpriv with an absolute path" && [ ! -e "$WORK/stray-ran" ] && not_logged "hf "'
run pull-voice-models "${SUDOER[@]}" STUB_FIND_FAIL=1
check "a search that fails: one line, and the download goes on" eval \
    '[ "$RC" -eq 0 ] && has "NOTE: could not check $H for files of root." && logged "hf Systran/faster-whisper-large-v3 cache=$H"'
run pull-voice-models "${SUDOER[@]}" STUB_HF_RC=1
check "a failed download: what root owns is looked for again" \
    eval '[ "$RC" -eq 1 ] && times "$LOOK" "$(cat "$WORK/log")" 2'
THIRD="NOTE: $H belongs to somebody (uid 999), not to you."
run pull-voice-models "${SUDOER[@]}" STUB_HF_RC=1 STUB_HUB_UID=999
check "a failed download into a cache folder of a third user: says whose it is" times "$THIRD" "$OUT" 1
run pull-voice-models "${SUDOER[@]}" STUB_HUB_UID=999
check "...but not after a download that works" eval '[ "$RC" -eq 0 ] && hasnt "belongs to"'
for uid in 4242 0; do
    run pull-voice-models "${SUDOER[@]}" STUB_HF_RC=1 "STUB_HUB_UID=$uid"
    check "...nor when the folder is that of uid $uid (yours, root's)" eval '[ "$RC" -eq 1 ] && hasnt "belongs to"'
done
rm -rf "$DATA" "$MORE"
mkdir -p "$MORE/hub" "${H%/*}"
ln -s "$MORE/hub" "$H"
run pull-voice-models "${SUDOER[@]}"
check "a hub that is a link: says that it is left to you, and goes on" eval \
    '[ "$RC" -eq 0 ] && has "$LINK_NOTE" && logged "hf Systran/faster-whisper-large-v3 cache=$H"'
check "...with no owner step on it" eval 'chowns 0 && not_logged "sudo find"'
run pull-voice-models "${SUDOER[@]}" STUB_HF_RC=1
check "...and says it again after a failed download" eval '[ "$RC" -eq 1 ] && times "$LINK_NOTE" "$OUT" 2'

# chown needs root: of this user's groups, one stands in for root and one for another owner.
read -r ROOT_GID OTHER_GID _ <<<"$(id -G | tr ' ' '\n' | grep -vx "$(id -g)" | tr '\n' ' ')"
# group PATH...: the group of each (of a link itself), if they all have the same
group() { stat -c %g -- "$@" | sort -u | tr '\n' ' ' | sed 's/ $//'; }
# the group of all below the two folders
owners() { find "$H/" "$MORE" -mindepth 1 -printf '%p %G\n' | sort; }
cache() { # a cache as the container leaves it, all of it "root's", but for others/
    rm -rf "$DATA" "$MORE"
    mkdir -p "$H/models--x/blobs" "$H/models--x/snapshots" "$H/others" "$MORE/folder"
    : > "$H/models--x/blobs/aaa"
    : > "$H/others/of-root"
    : > "$MORE/file"
    : > "$MORE/folder/file"
    ln -s ../blobs/aaa "$H/models--x/snapshots/a"
    ln -s ../blobs/gone "$H/models--x/snapshots/dangling"
    ln -s "$MORE/file" "$H/models--x/snapshots/b"
    ln -s "$MORE/folder" "$H/models--x/snapshots/c"
    chgrp -Rh "$ROOT_GID" "$H" "$MORE"
    chgrp "$OTHER_GID" "$H/others"
}
if [ -z "${OTHER_GID:-}" ] || [ "$(id -u)" -eq 0 ]; then
    echo "  skip owners (needs a normal user with two more groups to stand in for them)"
else
    MINE=$(id -g)
    CMD="sudo find $H -user root -execdir chown -h $ME {} +"
    NOTE="NOTE: root owns files or folders in $H"
    cache
    before=$(owners)
    run pull-voice-models "STUB_ROOT_GID=$ROOT_GID"
    check "root's entries in the cache: the download goes on" \
        eval '[ "$RC" -eq 0 ] && logged "hf Systran/faster-whisper-large-v3 cache=$H"'
    check "...the cache folder is the user's" [ "$(group "$H")" = "$MINE" ]
    check "...and nothing below it changes owner" [ "$(owners)" = "$before" ]
    check "...what root owns is named, with the command" eval 'times "$NOTE" "$OUT" 1 && times "  $CMD" "$OUT" 1'
    cmd=$(sed -n 's/^  \(sudo find .*\)/\1/p' <<<"$OUT")
    if [ "$cmd" = "$CMD" ]; then   # nothing but the expected command, with the stub sudo
        # shellcheck disable=SC2086  # the printed command, split into words as a shell would
        env PATH="$STUB:/usr/bin:/bin" STUB_LOG="$WORK/log" STUB_ROOT_GID="$ROOT_GID" $cmd
    fi
    check "the printed command gives the user what root had, links themselves too" eval \
        '[ "$(group "$H/models--x" "$H/models--x/blobs/aaa" "$H/others/of-root" "$H/models--x/snapshots"/*)" = "$MINE" ]'
    check "...and nothing else" eval \
        '[ "$(group "$MORE/file" "$MORE/folder" "$MORE/folder/file")" = "$ROOT_GID" ] && [ "$(group "$H/others")" = "$OTHER_GID" ]'
    cache
    chgrp -Rh "$MINE" "$H"
    chgrp "$ROOT_GID" "$H"
    run pull-voice-models "STUB_ROOT_GID=$ROOT_GID"
    check "nothing of root's below the folder: no note" \
        eval '[ "$RC" -eq 0 ] && hasnt "root owns" && [ "$(group "$H")" = "$MINE" ]'
    cache
    chgrp "$OTHER_GID" "$H"
    run pull-voice-models "STUB_ROOT_GID=$ROOT_GID"
    check "a cache folder of another owner stays theirs" [ "$(group "$H")" = "$OTHER_GID" ]
    cache
    mv "$H" "$MORE/hub"
    ln -s "$MORE/hub" "$H"
    before=$(owners; group "$H"; group "$MORE/hub")
    run pull-voice-models "STUB_ROOT_GID=$ROOT_GID"
    check "a hub that is a link: nothing changes owner" \
        eval '[ "$RC" -eq 0 ] && [ "$(owners; group "$H"; group "$MORE/hub")" = "$before" ]'
    check "...and no command is printed for it" eval 'has "$LINK_NOTE" && hasnt "sudo find"'
    cache
    run pull-voice-models "STUB_ROOT_GID=$ROOT_GID" STUB_HF_RC=1
    check "a failed download: exit 1, and the note again after the error" eval \
        '[ "$RC" -eq 1 ] && [[ "${OUT#*PermissionError}" == *"$NOTE"*"then run this again:"*"  $CMD"* ]] && times "$NOTE" "$OUT" 2'
fi

echo "setup-minio-buckets.sh: a login that does not work, a hang"
cp "$REPO/scripts/setup-minio-buckets.sh" "$COPY/scripts/"
echo 'MINIO_ROOT_PASSWORD=fake-test-value' > "$COPY/docker/.env"
M="$WORK/minio-bin"
mkdir -p "$M"
# docker: `exec` runs the command here. STUB_HANG=inspect|exec never answers.
cat > "$M/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $1" >> "$STUB_LOG"
[ "${STUB_HANG:-}" != "$1" ] || exec /bin/sleep 30
case "$1" in
    inspect) echo true ;;
    exec)
        shift
        while [ "$1" = -e ]; do shift 2; done
        shift
        exec "$@" ;;
esac
EOF
# mc: the first STUB_LOGIN_FAILS logins fail with STUB_LOGIN_ERROR, worded as the pinned
# release words them. Every bucket and the 90-day rule are there.
cat > "$M/mc" <<'EOF'
#!/usr/bin/env bash
echo "mc $*" >> "$STUB_LOG"
case "$1 ${2:-}" in
    "alias set")
        cat > /dev/null
        [ -z "${STUB_LOGIN_SLOW:-}" ] || /bin/sleep "$STUB_LOGIN_SLOW"
        if (( $(grep -c '^mc alias set' "$STUB_LOG") <= ${STUB_LOGIN_FAILS:-0} )); then
            echo "mc: <ERROR> Unable to initialize new alias from the provided credentials. $STUB_LOGIN_ERROR" >&2
            exit 1
        fi ;;
    "ilm rule") echo '{"status":"success","config":{"Rules":[{"Expiration":{"Days":90},"ID":"x","Status":"Enabled"}]}}' ;;
esac
EOF
printf '#!/usr/bin/env bash\necho "sleep $*" >> "$STUB_LOG"\n' > "$M/sleep"
chmod +x "$M"/*
minio() { run setup-minio-buckets "PATH=$M:/usr/bin:/bin" "$@"; }
logins() { [ "$(grep -c '^mc alias set' "$WORK/log")" -eq "$1" ]; }

for why in "Server not initialized yet, please try again." \
    'Get "http://localhost:9000/": dial tcp 127.0.0.1:9000: connect: connection refused.'; do
    minio STUB_LOGIN_FAILS=99 "STUB_LOGIN_ERROR=$why"
    check "no login, ${why%% *}...: exit 3, not answering yet" eval '[ "$RC" -eq 3 ] && has "MinIO is not answering yet"'
    check "...with mc's reason and where to look" eval 'has "$why" && has "docker logs minio"'
    check "...without blaming the password" hasnt "MINIO_ROOT_PASSWORD"
    check "...after 5 tries, 2 s apart" eval 'logins 5 && [ "$(grep -cx "sleep 2" "$WORK/log")" -eq 4 ]'
done
minio STUB_LOGIN_FAILS=2 "STUB_LOGIN_ERROR=Server not initialized yet, please try again."
check "MinIO ready at the third try: exit 0" eval '[ "$RC" -eq 0 ] && has "MinIO buckets: OK" && logins 3'
for why in "The request signature we calculated does not match the signature you provided. Check your key and signing method." \
    "The Access Key Id you provided does not exist in our records."; do
    minio STUB_LOGIN_FAILS=99 "STUB_LOGIN_ERROR=$why"
    check "refused keys (${why%% we*}): exit 3 with the password advice" \
        eval '[ "$RC" -eq 3 ] && has "$why" && has "Check MINIO_ROOT_PASSWORD"'
    check "...tried once" logins 1
done
minio STUB_LOGIN_FAILS=99 'STUB_LOGIN_ERROR=Invalid secret key `fake-test-value`.'
check "a password mc calls too short: says so, exit 3" eval '[ "$RC" -eq 3 ] && has "too short" && has "Check MINIO_ROOT_PASSWORD"'
check "...in the script's own words" hasnt "fake-test-value"
minio MINIO_ROOT_USER=ab STUB_LOGIN_FAILS=99 'STUB_LOGIN_ERROR=Invalid access key `ab`.'
check "a user name mc calls too short: says so, exit 3, tried once" \
    eval '[ "$RC" -eq 3 ] && has "too short" && has "Check MINIO_ROOT_PASSWORD" && logins 1'
# 5 tries of 0.8 s take longer than the limit of one docker call
minio STUB_LOGIN_FAILS=99 STUB_LOGIN_SLOW=0.8 DOCKER_CALL_TIMEOUT=3 \
    "STUB_LOGIN_ERROR=Server not initialized yet, please try again."
check "logins that fail slowly: still not answering yet, with mc's reason" \
    eval '[ "$RC" -eq 3 ] && has "MinIO is not answering yet: " && has "not initialized" && logins 5'

minio STUB_HANG=inspect DOCKER_CALL_TIMEOUT=1
check "a Docker that hangs: exit 1 and says so" eval '[ "$RC" -eq 1 ] && has "Docker does not answer (docker inspect"'
check "...not that the container is stopped" hasnt "is not running"
minio STUB_HANG=exec DOCKER_CALL_TIMEOUT=2
check "a login that hangs: exit 1, MinIO is not answering" eval '[ "$RC" -eq 1 ] && has "MinIO is not answering" && has "docker logs minio"'
rm "$COPY/docker/.env"

echo "setup-phase08.sh"
C="$DATA/n8n-credentials/README.md"
W="$DATA/n8n-workflows/README.md"
rm -rf "$DATA"
run setup-phase08
check "exit 0" [ "$RC" -eq 0 ]
check "writes both files" [ -s "$C" -a -s "$W" ]
check "uses the default host" grep -qF "http://10.10.10.2:8800" "$C"
check "points at the stable model endpoint" grep -qF "http://loadout-manager:8801/v1" "$C"
check "gives no password, only where it is" bash -c 'grep -q "Password: N8N_DB_PASSWORD from docker/.env" "$1" && ! grep -q "difypassword" "$1"' _ "$C"
# n8n is not on Dify's database network, and mounts one shared folder (compose.agentic.yml).
check "the database is one n8n can reach" bash -c 'grep -q "Host: postgres$" "$1" && ! grep -q "Host: dify-db" "$1"' _ "$C"
check "...with a user that init.sql creates" grep -q "^CREATE DATABASE n8n OWNER n8n;" "$REPO/configs/postgres/init.sql.template"
check "n8n mounts the folder the notes name" grep -qF -- "- /data/n8n-files:/files" "$REPO/docker/compose.agentic.yml"
check "file triggers watch folders n8n has" bash -c 'grep -q "Trigger: Local File Trigger" "$1" && ! grep "Trigger: .*File" "$1" | grep -qv "watch /files/"' _ "$W"
check "the workflow notes name no fixed model" bash -c 'grep -q kovati-chat "$1" && ! grep -qi qwen "$1"' _ "$W"
check "training goes through a loadout" grep -q "POST /activate/training-lora-text" "$W"
check "...that exists" grep -q "^  training-lora-text:" "$REPO/loadout-manager/profiles.yaml"
check "...after a stop, and looks at the container only after the switch" bash -c '
    [ "$(grep -oE "POST /stop|POST /activate/training-lora-text|\"switching\" is false|status=exited" "$1" | sed "/status=exited/q" | tr "\n" "|")" = \
        "POST /stop|\"switching\" is false|POST /activate/training-lora-text|\"switching\" is false|status=exited|" ]' _ "$W"
check "no step uses what the stack doesn't have" bash -c '! grep -E "Docker Run|Real-ESRGAN|LLM vision|training queue|/data/documents" "$1"' _ "$W"
# Text in double braces is an expression to n8n when it is pasted into a node.
check "no command has double braces" bash -c '! grep -F "{{" "$1"' _ "$W"
N8N_DIRS="$DATA/n8n-credentials $DATA/n8n-workflows"
run setup-phase08 SUDO_UID= SUDO_GID=
if [ "$(id -u)" != 0 ]; then
    check "the folders belong to the user" logged "sudo chown -R $(id -u):$(id -g) $N8N_DIRS"
fi
run setup-phase08 STUB_UID=0 SUDO_UID=1234 SUDO_GID=1235
check "under sudo, the folders belong to the user behind it" logged "sudo chown -R 1234:1235 $N8N_DIRS"
run setup-phase08 STUB_UID=0 SUDO_UID=0 SUDO_GID=0
check "as plain root, ownership is left alone" not_logged "sudo chown"
if [ "$(id -u)" != 0 ]; then
    run setup-phase08 SUDO_UID=1234 SUDO_GID=1235
    check "under sudo -u, the folders belong to the user of the run" logged "sudo chown -R $(id -u):$(id -g) $N8N_DIRS"
fi
printf 'WORKSTATION_HOST=box.example\n' > "$COPY/docker/.env"
run setup-phase08
check "again, with a host in docker/.env: exit 0" [ "$RC" -eq 0 ]
check "...and the file has that host" grep -qF "http://box.example:8800" "$C"

# ══ set -u ═══════════════════════════════════════════════════════════════════
# A misspelled or missing variable is an error, not an empty string.
echo "set -u: every script that is run"
# Still without it. Add it, then take the name off this list; a new script gets
# no entry: give it `set -u`.
ALLOWED='
deploy-phase13.sh
start-all.sh
'
nounset() { # the first `set` line of the file turns nounset on
    local line
    line=$(grep -m1 -E '^set [-+]' "$1") || return 1
    [[ "$line" =~ ^set\ -[A-Za-z]*u || "$line" == *"-o nounset"* ]]
}
for sample in 'set -u' 'set -eu' 'set -Eeuo pipefail' 'set -e -o nounset'; do
    printf '#!/bin/bash\n%s\n' "$sample" > "$WORK/sample.sh"
    check "the check accepts: $sample" nounset "$WORK/sample.sh"
done
for sample in 'set -e' 'set -eo pipefail' '# set -u' 'set +u' 'echo set -u'; do
    printf '#!/bin/bash\n%s\n' "$sample" > "$WORK/sample.sh"
    check "the check rejects: $sample" eval '! nounset "$WORK/sample.sh"'
done
missing="" scanned=0
for f in "$REPO"/scripts/*.sh; do    # not lib/ (the caller's options) nor archive/
    name=${f##*/}
    scanned=$((scanned + 1))
    if ! nounset "$f"; then
        grep -qx -- "$name" <<<"$ALLOWED" || missing="$missing $name"
    elif grep -qx -- "$name" <<<"$ALLOWED"; then
        echo "  note $name uses set -u now: take it off ALLOWED in this test"
    fi
    ! grep -qE '^[[:space:]]*set [^#]*\+u' "$f" || missing="$missing $name(set+u)"
done
check "no script without set -u (of $scanned):${missing:- none}" [ -z "$missing" -a "$scanned" -gt 20 ]

# A tree of its own: compose files, configs, stubs. The scripts run from copies
# with /data, /etc and /tmp/test_* pointed into $WORK.
T="$WORK/setu"
S="$WORK/setu-bin"
mkdir -p "$T/scripts" "$T/docker" "$T/configs/systemd" "$WORK/elsewhere" "$WORK/tmp" "$WORK/units" "$S"
cp -R "$REPO/scripts/lib" "$T/scripts/"
cp "$REPO"/docker/compose.*.yml "$T/docker/"                 # never docker/.env
cp -R "$REPO/configs/prometheus" "$REPO/configs/postgres" "$T/configs/"
rm -f "$T/configs/postgres/init.sql"
cp "$REPO"/configs/systemd/* "$T/configs/systemd/"
for s in deploy-phase09 deploy-phase10 deploy-phase12 validate-phase09 validate-phase12 \
    sync-checkpoints update-system; do
    sed "s|/data/|$WORK/setu-data/|g; s|/tmp/test_|$WORK/tmp/test_|g; s|/etc/os-release|$WORK/os-release|g" \
        "$REPO/scripts/$s.sh" > "$T/scripts/$s.sh"
done
# no root check, units into $WORK/units
sed "s|/etc/systemd/system|$WORK/units|g; s|\"\\\$EUID\" -ne 0|0 -ne 0|" \
    "$REPO/scripts/setup-systemd-service.sh" > "$T/scripts/setup-systemd-service.sh"
sed 's|"\$EUID" -ne 0|1 -ne 0|' "$REPO/scripts/setup-systemd-service.sh" > "$T/scripts/setup-systemd-notroot.sh"
sed 's|/dev/tty|/nonexistent/tty|g' "$REPO/scripts/init-secrets.sh" > "$T/scripts/init-secrets.sh"
for s in start-all healthcheck backup install-backup-timer setup-minio-buckets; do
    printf '#!/usr/bin/env bash\nexit ${STUB_%s_RC:-0}\n' "${s//-/_}" > "$T/scripts/$s.sh"
done
: > "$T/scripts/setup-qdrant.py"

cat > "$S/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
case "$1 ${2:-}" in
    "compose "*)
        file="" prev=""
        for a in "$@"; do [[ "$prev" != -f ]] || file=$a; prev=$a; done
        [[ " $* " != *" build "* ]] || exit "${STUB_BUILD_RC:-0}"
        [[ " $* " != *" config "* || "${file##*/}" != "${STUB_BAD_COMPOSE:-}" ]] || exit 1
        [[ " $* " != *" config --services "* ]] \
            || awk '/^[a-z]/ { s = /^services:/ } s && /^  [a-z0-9_-]+:/ { sub(/:.*/, ""); print $1 }' "$file" ;;
    "ps "*) printf '%s\n' ${STUB_PS:-} ;;
    "exec "*) exit "${STUB_PG_RC:-0}" ;;
    "inspect "*)
        # STUB_ORPHAN=<name>: a running container of that name, of another project
        if [[ "${!#}" == "${STUB_ORPHAN:-}" ]]; then
            case "$*" in *Labels*) echo elsewhere ;; *State.Running*) echo true ;; esac
            exit 0
        fi
        grep -q '^docker compose .* up ' "$STUB_LOG" || exit 1
        case "$*" in
            *State.Restarting*) [ "${STUB_DB_STATE:-}" != gone ] || exit 1
                echo "${STUB_DB_STATE:-healthy true false t0}" ;;
            *State.Running*) echo true ;;
        esac ;;
esac
exit 0
EOF
cat > "$S/curl" <<'EOF'
#!/usr/bin/env bash
[ -z "${STUB_CURL_FAIL:-}" ] || exit 7
out="" code="" url=""
while [ $# -gt 0 ]; do
    case "$1" in
        -o) out=$2; shift ;;
        -w) code=1; shift ;;
        -d) echo "curl-data $2" >> "$STUB_LOG"; shift ;;
        http*) url=$1 ;;
    esac
    shift
done
# STUB_CURL_REFUSE=<part of a URL>: refused, the first STUB_CURL_REFUSALS times (all)
if [[ -n "${STUB_CURL_REFUSE:-}" && "$url" == *"$STUB_CURL_REFUSE"* ]] \
    && (( $(grep -c '^curl-refused' "$STUB_LOG") < ${STUB_CURL_REFUSALS:-999999} )); then
    echo curl-refused >> "$STUB_LOG"; exit 7
fi
case "$url" in
    */transcriptions) body='The quick brown fox' ;;
    */audio/speech) body='RIFF0000WAVE, more than the 44 bytes of a WAV header' ;;
    */status) body="{\"active_profile\": null, \"switching\": ${STUB_SWITCHING:-false}, \"running_services\": []}" ;;
    *) body='{"status":"ok"}' ;;
esac
if [ -n "$out" ]; then [ "$out" = /dev/null ] || echo "$body" > "$out" || exit 23; fi
if [ -n "$code" ]; then printf 200; elif [ -z "$out" ]; then echo "$body"; fi
EOF
# sudo records and runs nothing: `sudo apt`, `sudo reboot`, `sudo mkdir` stay away.
cat > "$S/sudo" <<'EOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$STUB_LOG"
[[ "$*" != "apt install"* ]] || exit "${STUB_APT_RC:-0}"
EOF
cat > "$S/mc" <<'EOF'
#!/usr/bin/env bash
echo "mc $*" >> "$STUB_LOG"
case "$1 ${2:-}" in
    "alias ls") [ "${STUB_ALIAS_RC:-0}" != 0 ] || echo '{"status":"success","alias":"local","accessKey":"admin"}'
        exit "${STUB_ALIAS_RC:-0}" ;;
    "alias set") cat > /dev/null ;;
esac
EOF
printf '#!/usr/bin/env bash\n[ "${1:-}" != -c ] || [[ "${2:-}" != *huggingface* ]] || exit 1\nexit "${STUB_PY_RC:-0}"\n' > "$S/python3"
printf '#!/usr/bin/env bash\necho "huggingface-cli $*" >> "$STUB_LOG"\n' > "$S/hf-cli"
for c in apt dpkg-query systemctl sleep reboot pip pg_isready chown; do
    printf '#!/usr/bin/env bash\necho "%s $*" >> "$STUB_LOG"\n' "$c" > "$S/$c"
done
printf '#!/usr/bin/env bash\nexit 1\n' > "$S/nvidia-smi"
# a huggingface venv that is already there
mkdir -p "$WORK/hf-venv/bin"
printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/hf-venv/bin/python"
cp "$S/hf-cli" "$WORK/hf-venv/bin/huggingface-cli"
chmod +x "$S"/* "$WORK"/hf-venv/bin/*

# urun SCRIPT [VAR=value...] [-- ARGS...]: no HOME, no USER; stdin is $IN
IN=""
urun() {
    local script=$1 vars=()
    shift
    while [ $# -gt 0 ] && [ "$1" != -- ]; do vars+=("$1"); shift; done
    [ $# -eq 0 ] || shift
    : > "$WORK/log"
    OUT=$(cd "$T" && printf '%s' "$IN" | env -i PATH="$S:/usr/bin:/bin" STUB_LOG="$WORK/log" TMPDIR="$WORK/tmp" \
        NVIDIA_PROC_VERSION="$WORK/none" NVIDIA_PCI_DIR="$WORK/none" LOADOUT_STATE_FILE="$WORK/none" \
        "${vars[@]}" timeout 60 bash "$T/scripts/$script.sh" "$@" 2>&1)
    RC=$?
}
# ran EXIT TEXT: that exit status, that text, and no unbound variable on the way
ran() { [ "$RC" -eq "$1" ] && has "$2" && hasnt "unbound variable" || { tail -5 <<<"$OUT" | sed 's/^/       /'; return 1; }; }

echo "set -u: update-system.sh"
urun update-system;                  check "no argument: the help" ran 0 "Usage:"
for a in help --help -h; do
    urun update-system -- "$a";      check "$a" ran 0 "Commands:"
done
urun update-system -- nonsense;      check "unknown command" ran 1 "Unknown command: nonsense"
urun update-system -- model-add;     check "model-add without a repo" ran 1 "Hugging Face repo required"
cp "$S/hf-cli" "$S/huggingface-cli"
urun update-system VLLM_MODELS="$WORK/models" -- model-add Org/Some-Model
check "model-add without a local name: the repo's, lower case" ran 0 "$WORK/models/some-model"
check "...is what is downloaded to" logged "huggingface-cli download Org/Some-Model --local-dir $WORK/models/some-model --exclude *.gguf"
urun update-system VLLM_MODELS="$WORK/models" -- model-add org/repo mine
check "model-add with a local name" ran 0 "$WORK/models/mine"
urun update-system -- model-add org/repo .hidden; check "model-add: a name it refuses" ran 1 "Invalid local name"
rm "$S/huggingface-cli"
if [ ! -e /usr/bin/huggingface-cli ] && [ ! -e /bin/huggingface-cli ]; then   # never a real download
    urun update-system VLLM_MODELS="$WORK/models" HF_VENV="$WORK/hf-venv" -- model-add org/repo
    check "model-add without huggingface-cli: the venv's" ran 0 "Model 'org/repo' is in"
fi
# only sourced: ensure_hf_hub would create that directory
check "lib/hf-hub.sh without HOME or HF_VENV" env -i PATH=/usr/bin:/bin bash -uc '. "$0"' "$T/scripts/lib/hf-hub.sh"
urun update-system VLLM_MODELS="$WORK/models" -- model-remove
check "model-remove without a name" ran 1 "Local model name required"
urun update-system VLLM_MODELS="$WORK/models" -- model-remove --force
check "model-remove --force without a name" ran 1 "Local model name required"
urun update-system VLLM_MODELS="$WORK/models" -- model-remove nothing
check "model-remove: no such model" ran 1 "No model directory"
mkdir -p "$WORK/models/old"
urun update-system VLLM_MODELS="$WORK/models" -- model-remove old
check "model-remove: no answer on stdin cancels" ran 0 "Cancelled"
check "...and keeps the model" [ -d "$WORK/models/old" ]
# a closed stdin: read fails and leaves a variable it did not find unset
OUT=$(env -i PATH="$S:/usr/bin:/bin" VLLM_MODELS="$WORK/models" \
    bash "$T/scripts/update-system.sh" model-remove old 2>&1 <&-)
RC=$?
check "model-remove with stdin closed cancels" ran 0 "Cancelled"
urun update-system -- driver --dry-run 595;  check "driver VERSION --dry-run" ran 0 "nvidia-driver-595"
urun update-system -- driver --open --dry-run 595; check "driver --open" ran 0 "nvidia-driver-595-open"
urun update-system -- driver --proprietary --dry-run 595; check "driver --proprietary" ran 0 "nvidia-driver-595"
urun update-system -- driver;                check "driver without a version, nothing newer" ran 0 "Already on latest driver"
urun update-system -- driver 595;            check "driver: no answer on stdin cancels" ran 0 "Cancelled"
OUT=$(cd "$T" && env -i PATH="$S:/usr/bin:/bin" STUB_LOG="$WORK/log" NVIDIA_PROC_VERSION="$WORK/none" \
    NVIDIA_PCI_DIR="$WORK/none" LOADOUT_STATE_FILE="$WORK/none" \
    bash "$T/scripts/update-system.sh" driver 595 2>&1 <&-)
RC=$?
check "driver with stdin closed cancels" ran 0 "Cancelled"
IN=$'yes\n'
urun update-system STUB_backup_RC=1 -- driver 595
check "driver: a failed backup aborts" ran 1 "Backup failed"
urun update-system STUB_APT_RC=1 -- driver 595
check "driver: a failed apt install" ran 1 "Driver installation failed"
check "...does not reboot" not_logged "sudo reboot"
urun update-system -- driver 595 --force;    check "driver --force, stubbed to the reboot" ran 0 "System will reboot"
check "...which is only the stub" logged "sudo reboot"
# a resume marker from an earlier run that did not get to the reboot, no loadout now
printf 'huihui\n1\n2\n' > "$T/scripts/.resume-loadout"
urun update-system -- driver 595;            check "driver: an older resume marker" ran 0 "System will reboot"
rm -f "$T/scripts/.resume-loadout"
IN=""
printf 'NAME=x\n' > "$WORK/os-release"       # ID is optional there
printf 'x\n' > "$T/requirements.txt"
printf '#!/usr/bin/env bash\necho 595.00\n' > "$S/nvidia-smi"
urun update-system -- check;                 check "check: os-release without ID" ran 0 "Current: 595.00"
printf 'ID=ubuntu\n' > "$WORK/os-release"
mkdir -p "$WORK/apt/periodic"; touch "$WORK/apt/periodic/update-success-stamp"   # not the age of this machine's list
urun update-system APT_STATE_DIR="$WORK/apt" -- check
check "check: ubuntu, nothing to upgrade" ran 0 "Up to date"
rm "$T/requirements.txt" "$T/docker/compose.voice.yml"
urun update-system -- check;                 check "check: a compose file is missing" ran 0 "compose.voice.yml not found"
urun update-system STUB_SWITCHING=true -- images
check "images: mid-switch, a compose file is missing" ran 0 "mid-switch"
urun update-system STUB_BAD_COMPOSE=compose.caddy.yml -- images
check "images: a stack whose services cannot be listed" ran 1 "compose.caddy.yml: could not list services"
urun update-system STUB_CURL_FAIL=1 -- images --all-profiles
check "images --all-profiles" ran 0 "pulling every service"
cp "$REPO/docker/compose.voice.yml" "$T/docker/"
printf '#!/usr/bin/env bash\nexit 1\n' > "$S/nvidia-smi"

echo "set -u: sync-checkpoints.sh"
D="$WORK/setu-data"
rm -rf "$D" "$T/docker/.env"
urun sync-checkpoints;               check "nothing to sync, no docker/.env" ran 0 "No Kohya training outputs found"
urun sync-checkpoints STUB_ALIAS_RC=1
check "no alias, no password anywhere" ran 1 "MINIO_ROOT_PASSWORD is not set"
: > "$T/docker/.env"
urun sync-checkpoints STUB_ALIAS_RC=1
check "no alias, empty docker/.env" ran 1 "MINIO_ROOT_PASSWORD is not set"
urun sync-checkpoints STUB_ALIAS_RC=1 MINIO_ROOT_PASSWORD=fake-test-value
check "no alias, the password from the environment" ran 0 "Configuring MinIO alias"
mkdir -p "$D/checkpoints/"{axolotl,unsloth,kohya}/run "$D/models/comfyui/loras/x"
urun sync-checkpoints
check "every source is mirrored" ran 0 "Kohya training outputs synced"
check "...all four" [ "$(grep -c '^mc mirror' "$WORK/log")" -eq 4 ]

echo "set -u: setup-systemd-service.sh"
urun setup-systemd-notroot;          check "not root" ran 1 "must be run as root"
urun setup-systemd-service;          check "no SUDO_USER, HOME or USER (a unit, cron)" ran 0 "Setup Complete"
check "...renders the unit for whoami" grep -qx "User=$(id -un)" "$WORK/units/ai-workstation.service"
urun setup-systemd-service SUDO_USER=root BACKUP_ONCALENDAR=hourly
check "SUDO_USER and BACKUP_ONCALENDAR" ran 0 "daily at hourly"
urun setup-systemd-service
check "no BACKUP_ONCALENDAR: names no time (the timer keeps its own)" ran 0 "daily at the installed time shown above"
for s in start-all healthcheck backup; do
    mv "$T/scripts/$s.sh" "$WORK/aside"
    urun setup-systemd-service;      check "$s.sh missing" ran 1 "$s.sh not found"
    mv "$WORK/aside" "$T/scripts/$s.sh"
done
mv "$T/configs/systemd" "$WORK/aside"
urun setup-systemd-service;          check "unit template missing" ran 1 "Unit template not found"
mv "$WORK/aside" "$T/configs/systemd"
cp -R "$T" "$WORK/with space"
urun "../../with space/scripts/setup-systemd-service"
check "a project path with a space is refused" ran 1 "contains whitespace"

echo "set -u: deploy-phase09, 10, 12"
rm -f "$T/docker/.env"
urun deploy-phase09;                 check "09 without docker/.env: says what to run" ran 1 "init-secrets.sh"
printf 'LANGFUSE_DB_PASSWORD=aaaaaaaaaaaaaaaaaaaa\nDIFY_DB_PASSWORD=bbbbbbbbbbbbbbbbbbbb\nN8N_DB_PASSWORD=cccccccccccccccccccc\n' > "$T/docker/.env"
mkdir "$T/configs/postgres/init.sql"
urun deploy-phase09;                 check "09 with init.sql as a directory: warns against new secrets" ran 1 "Do not run init-secrets.sh without an"
rmdir "$T/configs/postgres/init.sql"
: > "$T/docker/.env"
echo "-- fake" > "$T/configs/postgres/init.sql"
urun deploy-phase09;                 check "09 with an empty docker/.env" ran 0 "Setup Complete"
urun deploy-phase09 PHASE09_TIMEOUT=soon
check "09: a timeout that is a word is warned about" ran 0 "PHASE09_TIMEOUT is not a whole number"
urun deploy-phase09 STUB_BUILD_RC=1; check "09: the image build fails" ran 1 "MinIO image build failed"
urun deploy-phase09 STUB_PG_RC=1 PHASE09_TIMEOUT=0
check "09: PostgreSQL does not answer" ran 1 "PostgreSQL not accepting connections after 0s"
urun deploy-phase09 STUB_setup_minio_buckets_RC=1; check "09: bucket setup fails" ran 1 "bucket setup failed"
urun deploy-phase09 STUB_PY_RC=1;    check "09: Qdrant setup fails" ran 1 "collection setup failed"
urun deploy-phase09 STUB_DB_STATE="none true false t0"
check "09: databases without a healthcheck" ran 0 "Setup Complete"
urun deploy-phase09 STUB_DB_STATE="none false true t0" DB_WAIT_TIMEOUT=4
check "09: a database that keeps restarting" ran 1 "postgres is not healthy"
urun deploy-phase09 STUB_DB_STATE=gone
check "09: a database that cannot be inspected" ran 1 "Cannot inspect the container"
printf "A='never closed\n" > "$T/docker/.env"
urun deploy-phase09
check "09: an unclosed quote in docker/.env, no salt added" has "LANGFUSE_SALT was not added"
check "...and no unbound variable" hasnt "unbound variable"
: > "$T/docker/.env"
cp "$T/scripts/init-secrets.sh" "$WORK/aside"
printf '#!/usr/bin/env bash\nexit 1\n' > "$T/scripts/init-secrets.sh"
urun deploy-phase09;                 check "09: the salt cannot be added" has "LANGFUSE_SALT is missing"
check "...and no unbound variable" hasnt "unbound variable"
mv "$WORK/aside" "$T/scripts/init-secrets.sh"
urun deploy-phase10 STUB_ORPHAN=grafana
check "10: a running container of another project is kept" ran 1 "REFUSING to remove running container grafana"
urun deploy-phase12 STUB_ORPHAN=piper REMOVE_ORPHAN_FORCE=1
check "12: REMOVE_ORPHAN_FORCE removes it" ran 0 "Removing orphaned container piper"
urun deploy-phase10;                 check "10 with an empty docker/.env" ran 0 "Setup Complete"
# The GPU (12239) and Node Exporter Full (1860) dashboards are provisioned from
# configs/grafana/provisioning/dashboards/json/; only 893 is a manual import.
check "10: only dashboard 893 is to be imported by hand" has "Import → ID 893"
check "...not 12239 or 1860" eval '! grep -qE "ID (12239|1860)" <<<"$OUT"'
check "validate-phase10 asks to import only 893" eval \
    '! grep -qE "ID (12239|1860)" "$REPO/scripts/validate-phase10.sh" && grep -qF "Import → ID 893" "$REPO/scripts/validate-phase10.sh"'
urun deploy-phase10 PHASE10_TIMEOUT=soon
check "10: a timeout that is a word is warned about" ran 0 "PHASE10_TIMEOUT is not a whole number"
urun deploy-phase10 STUB_CURL_REFUSE=:8989 PHASE10_TIMEOUT=0
check "10: cAdvisor down after its wait fails" ran 1 "cAdvisor not responding on :8989 after 0s"
check "...named with its log, no 'Setup Complete'" eval 'has "cadvisor (not running) logs:" && hasnt "Setup Complete"'
urun deploy-phase10 STUB_CURL_REFUSE=:8989 STUB_CURL_REFUSALS=2 PHASE10_TIMEOUT=20
check "10: a slow cAdvisor is waited for" ran 0 "cAdvisor running on :8989"
urun deploy-phase12;                 check "12 with an empty docker/.env" ran 0 "Setup Complete"
urun deploy-phase12 PHASE12_TIMEOUT=never
check "12: a timeout that is a word is warned about" ran 0 "PHASE12_TIMEOUT is not a whole number"
urun deploy-phase12 PHASE12_TIMEOUT=99999999999999999999
check "12: so is one that is far too large" ran 0 "PHASE12_TIMEOUT is not a whole number"
urun deploy-phase12 PHASE12_TIMEOUT=09
check "12: a leading zero is not octal" ran 0 "up to 9s"
urun deploy-phase12 STUB_BAD_COMPOSE=compose.voice.yml
check "12: an invalid compose file" ran 1 "compose.voice.yml has errors"
rm -f "$T/docker/.env"
urun deploy-phase10;                 check "10 without docker/.env" ran 0 "Setup Complete"
urun deploy-phase12;                 check "12 without docker/.env" ran 0 "Setup Complete"
printf 'A=1\nB=2\n' > "$T/docker/.env.bak-write-one"
printf 'A=1\n' > "$T/docker/.env.bak-write-two"
urun deploy-phase12;                 check "12: unfinished writes of docker/.env stop it" ran 1 "did not finish"
rm -f "$T"/docker/.env.bak-write-one "$T"/docker/.env.bak-write-two

echo "set -u: validate-phase09, 12"
rm -rf "$D"
urun validate-phase09 STUB_CURL_FAIL=1 STUB_BAD_COMPOSE=compose.storage.yml
check "09 with everything failing" ran 1 "compose.storage.yml syntax error"
urun validate-phase12 STUB_CURL_FAIL=1 STUB_BAD_COMPOSE=compose.voice.yml STUB_PY_RC=1
check "12 with everything failing" ran 1 "Piper TTS request failed: no connection"
mkdir -p "$D/models/whisper/hub/models--Systran--faster-whisper-large-v3/snapshots" "$D/models/piper" "$D/audio"
: > "$D/models/piper/voice.onnx"
urun validate-phase12 STUB_PS="whisper piper piper-openai"
check "12 with everything passing, no docker/.env" ran 0 "Phase 12 READY"
check "...the round trip too" has "Round trip transcribed: The quick brown fox"
check "12: the TTS tests name no voice, so Piper uses the configured one" eval \
    'grep -q "curl-data .*\"input\":\"Test\"" "$WORK/log" && ! grep -q "curl-data .*\"voice\"" "$WORK/log"'
# Folders stand in for another user's files of an earlier run: neither can be written.
rm -rf "$WORK/tmp"; mkdir -p "$WORK"/tmp/test_{tone,tts,roundtrip}.wav
urun validate-phase12 STUB_PS="whisper piper piper-openai"
check "12 with another user's test files in /tmp" ran 0 "Piper TTS API working"
check "...the round trip too" has "Round trip transcribed: The quick brown fox"
check "...and it leaves nothing behind" [ "$(cd "$WORK/tmp" && echo *)" = "test_roundtrip.wav test_tone.wav test_tts.wav" ]
rm -rf "$WORK/tmp"; mkdir "$WORK/tmp"
urun validate-phase12 TMPDIR="$WORK/none"
check "12 without a place for the test audio: says so" ran 1 "cannot create a temporary folder"

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
