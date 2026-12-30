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
to Piper's user. Gives you the Whisper cache folder if root has it, says what root
owns in the cache and prints the command that gives it to you.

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
if [[ "$PIPER_VOICE" == */* ]] ||
    { [[ ! "$PIPER_VOICE" =~ $VOICE_NAME ]] &&
      ! { [ -s "$PIPER_DIR/$PIPER_VOICE.onnx" ] && [ -s "$PIPER_DIR/$PIPER_VOICE.onnx.json" ]; }; }; then
    echo "ERROR: check the voice name: PIPER_VOICE '$PIPER_VOICE' is not a Piper voice name." >&2
    echo "       One looks like en_US-lessac-high (the quality: x_low, low, medium or high)." >&2
    exit 2
fi

# The unfinished download, removed however the script ends.
PART=""
drop_part() {
    [ -z "$PART" ] || sudo rm -f "$PART" || echo "WARNING: remove the unfinished $PART by hand" >&2
    PART=""
}
trap drop_part EXIT
# A closed terminal: without its own trap the cleanup above is sometimes skipped.
trap 'exit 129' HUP

echo "=== Downloading Voice Models ==="
echo ""

sudo mkdir -p "$WHISPER_HUB" "$PIPER_DIR" /data/audio
# The download below runs as the current user; the container runs as root and can
# still read and write the cache. What it downloaded there is root's: it is named,
# with the command that gives it to the user. As in the setup-storage scripts, the
# user is the one who called sudo, and plain root is left alone.
owner_uid="${SUDO_UID:-$(id -u)}"
owner="$owner_uid:${SUDO_GID:-$(id -g)}"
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
        root_note "$owner" "If that was a PermissionError, this gives you what root owns there; then run this again:" \
            "$WHISPER_HUB" >&2
    fi
    exit "$rc"
fi
echo "✓ Whisper $WHISPER_MODEL cached (large-v3 is about 3 GB)"
echo ""

# ========== PIPER TTS VOICES ==========
download_voice() {  # download_voice en_US-lessac-high
    local voice=$1 lang region name quality base rc said why
    IFS=- read -r lang name quality <<< "$voice"
    region=${lang%%_*}
    base="https://huggingface.co/rhasspy/piper-voices/resolve/main/${region}/${lang}/${name}/${quality}/${voice}"
    for ext in onnx onnx.json; do
        if [ -s "$PIPER_DIR/$voice.$ext" ]; then
            continue
        fi
        # Under another name until it is complete: an interrupted download would
        # otherwise count as present on the next run.
        PART="$PIPER_DIR/$voice.$ext.part"
        # --timeout is for a server that goes silent, not for the whole download: a
        # slow one that keeps sending is not cut off. -o: after a HUP, GNU wget would
        # move its messages to ./wget-log. Both wget and wget2 know these.
        rc=0
        said=$(sudo wget -nv --timeout=60 --tries=3 -o /dev/stderr -O "$PART" "$base.$ext" 2>&1) || rc=$?
        # wget2 can exit 0 with nothing written (connection refused, unknown host)
        if (( rc == 0 )) && ! sudo test -s "$PART"; then rc=4; fi
        if (( rc != 0 )); then
            [ -z "$said" ] || printf '%s\n' "$said" >&2
            (( rc < 128 )) || exit "$rc"   # wget was stopped by a signal
            case $rc in
                3) why="the file could not be written: is the disk full?" ;;
                4) why="network: no connection, unknown host, or nothing received for 60 s" ;;
                5) why="the TLS certificate check failed" ;;
                8) why="the server answered with an error (404: there is no voice of this name)" ;;
                *) why="wget exit $rc" ;;
            esac
            echo "ERROR: could not download $voice.$ext: $why" >&2
            echo "       from $base.$ext" >&2
            exit 1
        fi
        sudo mv "$PART" "$PIPER_DIR/$voice.$ext"
        PART=""
    done
    echo "✓ $voice"
}

echo "Downloading Piper voices into $PIPER_DIR ..."
for v in "$PIPER_VOICE" en_US-ryan-high en_US-lessac-medium; do
    download_voice "$v"
done
# linuxserver/piper runs as abc (uid 911) and writes into /config.
sudo chown -R 911:911 "$PIPER_DIR"

echo ""
echo "=== Voice Models Ready ==="
echo ""
echo "  Whisper: $WHISPER_HUB (model $WHISPER_MODEL)"
echo "  Piper voices: $PIPER_DIR"
echo ""
echo "Next: bash scripts/deploy-phase12.sh"
