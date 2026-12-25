#!/usr/bin/env bash
# Stub tests for three scripts that had none: migrate-network.sh,
# pull-voice-models.sh and setup-phase08.sh. docker, sudo, wget and the
# Hugging Face Python are stubs, and /data is a temp directory (the scripts run
# from a copy with that path replaced). No daemon, network or root needed.
#
# Usage: bash scripts/tests/test-setup-scripts.sh   (exit 0 = all passed)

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
mkdir -p "$STUB" "$COPY/scripts" "$COPY/docker"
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
# chown to another user needs root: only recorded.
cat > "$STUB/sudo" <<'EOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$STUB_LOG"
[ "$1" = chown ] || exec "$@"
EOF
# wget -q -O FILE URL. With STUB_WGET_FAIL=<part of a URL> it leaves a partial file, as
# an interrupted download does.
cat > "$STUB/wget" <<'EOF'
#!/usr/bin/env bash
echo "wget ${*: -1}" >> "$STUB_LOG"
while [ $# -gt 1 ]; do [ "$1" != -O ] || out=$2; shift; done
if [ -n "${STUB_WGET_FAIL:-}" ] && [[ "$1" == *"$STUB_WGET_FAIL"* ]]; then printf 'half' > "$out"; exit 4; fi
echo "content of $1" > "$out"
EOF
# The system Python that has huggingface_hub: records the model and the cache.
cat > "$STUB/python3" <<'EOF'
#!/usr/bin/env bash
[ "$1" != -c ] || exit 0
[ "$1" = - ] || { echo "stub python3: unhandled: $*" >&2; exit 99; }
cat > /dev/null
echo "hf $2 cache=$HF_HUB_CACHE" >> "$STUB_LOG"
exit "${STUB_HF_RC:-0}"
EOF
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/huggingface-cli"
chmod +x "$STUB"/*

run() { # SCRIPT [VAR=value...] [-- ARGS...]
    local script=$1 vars=()
    shift
    while [ $# -gt 0 ] && [ "$1" != -- ]; do vars+=("$1"); shift; done
    [ $# -eq 0 ] || shift
    : > "$WORK/log"
    OUT=$(env -u WHISPER_MODEL -u PIPER_VOICE -u WORKSTATION_HOST PATH="$STUB:$PATH" HOME="$WORK/home" \
        STUB_LOG="$WORK/log" STUB_NETS="$WORK/nets" "${vars[@]}" \
        bash "$COPY/scripts/$script.sh" "$@" 2>&1)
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
check "the Piper folder is given to its container's user" logged "sudo chown -R 911:911 $P"
check "nothing unfinished is left" [ -z "$(find "$P" -name '*.part')" ]
run pull-voice-models
check "again: exit 0" [ "$RC" -eq 0 ]
check "...and no voice is downloaded twice" not_logged "wget "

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

echo "setup-phase08.sh"
C="$DATA/n8n-credentials/README.md"
W="$DATA/n8n-workflows/README.md"
rm -rf "$DATA"
run setup-phase08
check "exit 0" [ "$RC" -eq 0 ]
check "writes both files" [ -s "$C" -a -s "$W" ]
check "uses the default host" grep -qF "http://10.10.10.2:8800" "$C"
check "points at the stable model endpoint" grep -qF "http://loadout-manager:8801/v1" "$C"
check "gives no password, only where it is" bash -c 'grep -q "Password: DIFY_DB_PASSWORD from docker/.env" "$1" && ! grep -q "difypassword" "$1"' _ "$C"
check "the folders belong to the user" logged "sudo chown -R $(id -u):$(id -g) $DATA/n8n-credentials $DATA/n8n-workflows"
printf 'WORKSTATION_HOST=box.example\n' > "$COPY/docker/.env"
run setup-phase08
check "again, with a host in docker/.env: exit 0" [ "$RC" -eq 0 ]
check "...and the file has that host" grep -qF "http://box.example:8800" "$C"

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
