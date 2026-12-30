#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Pre-download voice models: the Whisper STT model and Piper TTS voices.
# Optional: both containers download on first use. Pre-seeding avoids a
# multi-GB download on the first transcription request.
# Run before deploying Phase 12.
#
# The Whisper model comes from WHISPER_MODEL in docker/.env (default
# Systran/faster-whisper-large-v3), the same variable compose.inference.yml passes
# to the server, so the cached model is always the one that gets loaded.

set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/pull-voice-models.sh [-h|--help]

Downloads the Whisper model into /data/models/whisper/hub and the Piper voices
(PIPER_VOICE, en_US-ryan-high, en_US-lessac-medium) into /data/models/piper.
Creates those directories and /data/audio with sudo, and gives the Piper directory
and these voices to Piper's user (uid 911). A voice is downloaded as you into a
temporary folder (in TMPDIR, else /tmp; up to about 120 MB at a time), then put in
place as Piper's user. Gives you the Whisper cache folder if root has it, says what
root owns in the cache and prints the command that gives it to you.

A Piper directory that is a link keeps its owner: uid 911 has to be able to write to
the folder it leads to. Starting Piper once (bash scripts/deploy-phase12.sh) does
that, or give the folder to uid 911.

Environment (WHISPER_MODEL and PIPER_VOICE are read from docker/.env when unset):
  WHISPER_MODEL  Hugging Face repo (default Systran/faster-whisper-large-v3)
  PIPER_VOICE    voice name (default en_US-lessac-high): language, name and quality,
                 or a voice of your own that is already in /data/models/piper
  HF_VENV        venv made for huggingface_hub when the system Python lacks it
                 (default ~/.local/share/beta-forge/hf-venv)
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$REPO_ROOT/docker/.env"
# shellcheck source=lib/env-file.sh
source "$REPO_ROOT/scripts/lib/env-file.sh"   # env_file_value
# shellcheck source=lib/storage-owner.sh
source "$REPO_ROOT/scripts/lib/storage-owner.sh"   # own_dirs, root_note

env_value() {  # env_value NAME DEFAULT: process env, then docker/.env, then DEFAULT
    local name=$1 default=$2 val="${!1:-}"
    if [ -z "$val" ]; then
        val=$(env_file_value "$ENV_FILE" "$name")
    fi
    echo "${val:-$default}"
}

WHISPER_MODEL=$(env_value WHISPER_MODEL Systran/faster-whisper-large-v3)
PIPER_VOICE=$(env_value PIPER_VOICE en_US-lessac-high)

# The whisper container mounts /data/models/whisper at /root/.cache/huggingface,
# so the Hugging Face hub cache it reads is /data/models/whisper/hub.
WHISPER_HUB=/data/models/whisper/hub
# linuxserver/piper uses /config (= /data/models/piper) as --data-dir and
# --download-dir and looks for <voice>.onnx directly in it.
PIPER_DIR=/data/models/piper

# Check the voice name before anything is downloaded: <language>-<name>-<quality>. A
# voice that is in place needs no download, so it may be called anything.
VOICE_NAME='^[a-z]{2,3}_[A-Z]{2}-[^-/.?#%[:space:]]+-(x_low|low|medium|high)$'
in_place() { [ -f "$1" ] && [ -s "$1" ]; }   # a file with content, or a link to one
if [[ "$PIPER_VOICE" == */* ]] ||
    { [[ ! "$PIPER_VOICE" =~ $VOICE_NAME ]] &&
      ! { in_place "$PIPER_DIR/$PIPER_VOICE.onnx" && in_place "$PIPER_DIR/$PIPER_VOICE.onnx.json"; }; }; then
    echo "ERROR: check the voice name: PIPER_VOICE '$PIPER_VOICE' is not a Piper voice name." >&2
    echo "       One looks like en_US-lessac-high (the quality: x_low, low, medium or high)." >&2
    exit 2
fi

# Where a voice is downloaded to, removed however the script ends.
TMP=""
trap '[ -z "$TMP" ] || rm -rf -- "$TMP"' EXIT
# A closed terminal: without its own trap the cleanup above is sometimes skipped.
trap 'exit 129' HUP

PIPER_UID=911   # linuxserver/piper runs as abc
VOICES=("$PIPER_VOICE" en_US-ryan-high en_US-lessac-medium)

as_piper() {    # as_piper COMMAND...: run it in the Piper folder, as Piper's user
    # setpriv by its full path, looked up before the cd; a fixed PATH for what it runs.
    # cd while still root: the folders above may be closed to Piper's user.
    sudo sh -c 'setpriv=$(command -v setpriv) || setpriv=
        case $setpriv in /*) ;; *) echo "ERROR: no setpriv with an absolute path" >&2; exit 1 ;; esac
        cd -- "$1" && shift && PATH=/usr/bin:/bin && exec "$setpriv" "$@"' sh "$PIPER_DIR" \
        --reuid "$PIPER_UID" --regid "$PIPER_UID" --clear-groups "$@"
}
piper_can_write() { as_piper bash -c '[ -w . ] || exit 3'; }   # 3: it cannot
pipers_folder() { [ "$(stat -L -c %u -- "$PIPER_DIR")" = "$PIPER_UID" ]; }   # where it leads

no_write_note() {
    echo "ERROR: Piper's user (uid $PIPER_UID) cannot write to $PIPER_DIR." >&2
    [ ! -L "$PIPER_DIR" ] || echo "       It is a link to $(readlink -f -- "$PIPER_DIR")." >&2
    echo "       Start Piper once (bash scripts/deploy-phase12.sh), which takes the folder over," >&2
    echo "       or give that folder to uid $PIPER_UID; then run this again." >&2
}

voices_missing() {
    local v
    for v in "${VOICES[@]}"; do
        in_place "$PIPER_DIR/$v.onnx" && in_place "$PIPER_DIR/$v.onnx.json" || return 0
    done
    return 1
}

echo "=== Downloading Voice Models ==="
echo ""

sudo mkdir -p "$WHISPER_HUB" "$PIPER_DIR" /data/audio
# A link keeps the owner of where it leads: stop here, not after the long download.
if [ -L "$PIPER_DIR" ] && voices_missing; then
    rc=0
    piper_can_write || rc=$?
    [ "$rc" != 3 ] || no_write_note
    [ "$rc" = 0 ] || exit 1
fi
# The download below runs as the current user; the container runs as root and can
# still read and write the cache. What it downloaded there is root's: it is named,
# with the command that gives it to the user. As in the setup-storage scripts, the
# user is the one who called sudo, and plain root is left alone. Without root,
# SUDO_UID is whoever ran `sudo -u`, not the user of this run.
owner_uid=$(id -u)
owner_gid=$(id -g)
if [ "$owner_uid" = 0 ]; then
    owner_uid=${SUDO_UID:-0}
    owner_gid=${SUDO_GID:-$owner_gid}
fi
owner="$owner_uid:$owner_gid"
link_note() { echo "NOTE: a cache folder that is a link is left to you: $WHISPER_HUB"; }
if [ "$owner_uid" != 0 ]; then
    if [ -L "$WHISPER_HUB" ]; then link_note; else own_dirs "$owner" "$WHISPER_HUB"; fi
fi
echo "✓ Model directories ready"
echo ""

# ========== WHISPER STT MODEL ==========
# A venv when the system Python lacks it: pip3 into it fails on PEP 668 hosts (#291).
# shellcheck source=lib/hf-hub.sh
source "$REPO_ROOT/scripts/lib/hf-hub.sh"
ensure_hf_hub || exit 1

echo "Downloading Whisper model $WHISPER_MODEL into $WHISPER_HUB ..."
rc=0
HF_HUB_CACHE="$WHISPER_HUB" "$HF_PYTHON" - "$WHISPER_MODEL" <<'PY' || rc=$?
import sys
from huggingface_hub import snapshot_download
path = snapshot_download(repo_id=sys.argv[1])
print(f"  cached at {path}")
PY
if [ "$rc" -ne 0 ]; then
    # Once more, below the error: a traceback alone does not say what to do
    if [ "$owner_uid" = 0 ]; then :
    elif [ -L "$WHISPER_HUB" ]; then link_note >&2
    else
        hub_uid=$(stat -c %u -- "$WHISPER_HUB") || hub_uid=""
        case $hub_uid in
            "" | 0 | "$owner_uid") ;;
            *) echo "NOTE: $WHISPER_HUB belongs to $(stat -c %U -- "$WHISPER_HUB") (uid $hub_uid), not to you." >&2 ;;
        esac
        root_note "$owner" "If that was a PermissionError, this gives you what root owns there; then run this again:" \
            "$WHISPER_HUB" >&2
    fi
    exit "$rc"
fi
echo "✓ Whisper $WHISPER_MODEL cached (large-v3 is about 3 GB)"
echo ""

# ========== PIPER TTS VOICES ==========
# A voice is downloaded as the user, then moved into place by Piper's user.
# shellcheck disable=SC2329  # runs in a bash of its own, started through as_piper
put_voice() {   # put_voice NAME BYTES, the content on stdin, in the Piper folder
    # Under a name of this run's own until it is complete: two runs may overlap.
    # A NAME.part that an older version of this script left goes.
    rm -f -- "./$1.part" && part=$(mktemp "./$1.part.XXXXXX") || exit 1
    trap 'rm -f -- "$part"' EXIT
    trap 'exit 129' HUP   # as above: a closed terminal
    # mktemp makes it 600
    chmod 644 -- "$part" && cat > "$part" || exit 1
    # sudo may pass the file on itself: were it killed, the file would just end early
    [ "$(stat -c %s -- "$part")" = "$2" ] || { echo "the copy is incomplete" >&2; exit 1; }
    # a link at the name goes first
    [ ! -L "./$1" ] || rm -f -- "./$1" || exit 1
    mv -f -T -- "$part" "./$1"
}

download_voice() {  # download_voice en_US-lessac-high
    local voice=$1 lang region name quality base file size rc said why writable
    IFS=- read -r lang name quality <<< "$voice"
    region=${lang%%_*}
    base="https://huggingface.co/rhasspy/piper-voices/resolve/main/${region}/${lang}/${name}/${quality}/${voice}"
    for ext in onnx onnx.json; do
        if in_place "$PIPER_DIR/$voice.$ext"; then
            continue
        fi
        [ -n "$TMP" ] || TMP=$(mktemp -d)
        file=$TMP/$voice.$ext
        # --timeout is for a server that goes silent, not for the whole download: a
        # slow one that keeps sending is not cut off. -o: after a HUP, GNU wget would
        # move its messages to ./wget-log. Both wget and wget2 know these.
        rc=0
        said=$(wget -nv --timeout=60 --tries=3 -o /dev/stderr -O "$file" "$base.$ext" 2>&1) || rc=$?
        # wget2 can exit 0 with nothing written (connection refused, unknown host)
        if (( rc == 0 )) && [ ! -s "$file" ]; then rc=4; fi
        if (( rc != 0 )); then
            [ -z "$said" ] || printf '%s\n' "$said" >&2
            (( rc < 128 )) || exit "$rc"   # wget was stopped by a signal
            case $rc in
                3) why="the file could not be written into ${TMPDIR:-/tmp}: is the disk full? (TMPDIR names another folder)" ;;
                4) why="network: no connection, unknown host, or nothing received for 60 s" ;;
                5) why="the TLS certificate check failed" ;;
                8) why="the server answered with an error (404: there is no voice of this name)" ;;
                *) why="wget exit $rc" ;;
            esac
            echo "ERROR: could not download $voice.$ext: $why" >&2
            echo "       from $base.$ext" >&2
            exit 1
        fi
        size=$(stat -c %s -- "$file")
        rc=0
        as_piper bash -c "$(declare -f put_voice); put_voice \"\$@\"" bash \
            "$voice.$ext" "$size" < "$file" || rc=$?
        if (( rc != 0 )); then
            (( rc < 128 )) || exit "$rc"   # stopped by a signal
            writable=0
            piper_can_write || writable=$?
            if [ "$writable" = 3 ]; then
                no_write_note
            else
                echo "ERROR: could not put $voice.$ext into $PIPER_DIR: the reason is above (a full disk would be that folder's)" >&2
            fi
            exit 1
        fi
        rm -f -- "$file"
    done
    # a voice copied there by hand may be closed to Piper's user; only in a folder of Piper's
    if pipers_folder; then
        sudo chown -h "$PIPER_UID:$PIPER_UID" "$PIPER_DIR/$voice.onnx" "$PIPER_DIR/$voice.onnx.json"
    fi
    echo "✓ $voice"
}

echo "Downloading Piper voices into $PIPER_DIR ..."
# the folder itself, so that Piper's user can write there
sudo chown -h "$PIPER_UID:$PIPER_UID" "$PIPER_DIR"
for v in "${VOICES[@]}"; do
    download_voice "$v"
done

echo ""
echo "=== Voice Models Ready ==="
echo ""
echo "  Whisper: $WHISPER_HUB (model $WHISPER_MODEL)"
echo "  Piper voices: $PIPER_DIR"
echo ""
echo "Next: bash scripts/deploy-phase12.sh"
