#!/usr/bin/env bash
# Stub tests for three scripts that had none: migrate-network.sh,
# pull-voice-models.sh and setup-phase08.sh. docker, sudo, wget and the
# Hugging Face Python are stubs, and /data is a temp directory (the scripts run
# from a copy with that path replaced). No daemon, network or root needed.
#
# At the end: every script that is run uses `set -u`, and the branches of the
# scripts that got it which no other harness runs, in an environment without HOME
# and USER (a systemd unit has neither), so that none stops on "unbound variable".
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
run setup-phase08 SUDO_UID=1234 SUDO_GID=1235
check "under sudo, the folders belong to the user behind it" logged "sudo chown -R 1234:1235 $N8N_DIRS"
run setup-phase08 SUDO_UID=0 SUDO_GID=0
check "as plain root, ownership is left alone" not_logged "sudo chown"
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
    "alias ls") exit "${STUB_ALIAS_RC:-0}" ;;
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
