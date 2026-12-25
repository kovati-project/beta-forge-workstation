#!/bin/sh
# Prepares Alertmanager's live configuration (#401). Run by the one-shot
# alertmanager-init-permissions service (docker/compose.monitoring.yml) as root,
# before Alertmanager starts, and again by scripts/update.sh when the default
# changes. POSIX sh: it runs on the Alertmanager image's busybox.
#
# The live file is $LIVE_DIR/alertmanager.yml (on the host
# /data/loadout-manager/alertmanager/), outside the git tree because
# PATCH /api/operations/alert-routing rewrites it.
#   - First run: it is a copy of the tracked default. If the file that used to be
#     live, configs/prometheus/alertmanager.yml, was changed on this host (the UI
#     or a hand edit), that one is copied instead, with its receivers.
#   - Later runs: a live file nobody changed follows the tracked default; an edited
#     one is never overwritten. Delete it to go back to the default.
# .default.yml next to it is the default it was last copied from.
#
# Owner root (loadout-manager writes it), group nobody (Alertmanager reads it), not
# world-readable: receivers can hold webhook URLs and tokens.
set -eu
umask 027

DEFAULT="${DEFAULT_CONFIG:-/defaults/alertmanager.yml}"
LEGACY="${LEGACY_CONFIG:-/legacy/alertmanager.yml}"
LIVE_DIR="${LIVE_DIR:-/live}"
OWNER="${LIVE_OWNER:-0:65534}"
# configs/prometheus/alertmanager.yml as shipped. That file is frozen (changing it
# would stop `git pull` on a host that edited it); anything else is the host's own.
LEGACY_SHA256=a7eaf4948e124f3de2f291aa6b178a92bd146fa58c6cb9f6e92838b3b46e7075

LIVE="$LIVE_DIR/alertmanager.yml"
SEED="$LIVE_DIR/.default.yml"

say() { echo "alertmanager-init: $*"; }
# through a temporary file, so that a reader never sees half a config
put() { cp "$1" "$2.tmp" && mv "$2.tmp" "$2"; }
host_changed_legacy() {
    [ -f "$LEGACY" ] && [ "$(sha256sum < "$LEGACY" | cut -d' ' -f1)" != "$LEGACY_SHA256" ]
}

chown "$OWNER" "$LIVE_DIR"
chmod 0750 "$LIVE_DIR"

if [ ! -e "$LIVE" ]; then
    # no .default.yml either: this host has never had a live file here
    if [ ! -e "$SEED" ] && host_changed_legacy; then
        put "$LEGACY" "$LIVE"
        say "configs/prometheus/alertmanager.yml was changed on this host: copied it to the live config, with its receivers. Compare it with configs/alertmanager/alertmanager.yml (corrected inhibit rule)."
    else
        put "$DEFAULT" "$LIVE"
        say "created the live config from configs/alertmanager/alertmanager.yml"
    fi
    put "$DEFAULT" "$SEED"
elif [ -e "$SEED" ] && cmp -s "$LIVE" "$SEED"; then
    if ! cmp -s "$DEFAULT" "$SEED"; then
        put "$DEFAULT" "$LIVE"
        put "$DEFAULT" "$SEED"
        say "the live config was never edited: updated it to the new default"
    fi
elif ! cmp -s "$DEFAULT" "$SEED"; then
    say "keeping the edited live config; configs/alertmanager/alertmanager.yml has changed since it was made (see configs/alertmanager/README.md)"
fi

for f in "$LIVE" "$SEED"; do
    if [ -f "$f" ]; then
        chown "$OWNER" "$f"
        chmod 0640 "$f"
    fi
done
