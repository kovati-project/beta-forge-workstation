#!/usr/bin/env bash
# Regenerates the overseer's dependency locks from the .in files (#374):
#
#   requirements.in      -> requirements.txt      (the image installs this)
#   requirements-dev.in  -> requirements-dev.txt  (CI's overseer job; constrained to
#                                                  requirements.txt, so both pin
#                                                  the same versions)
#
# Edit the .in files, never the locks, then run ./lock.sh and commit the result.
# CI runs this script and fails if the committed locks differ from its output.
#
# Same recipe as loadout-manager/lock.sh: the uv release pinned in
# loadout-manager/requirements-uv.txt (any other version is refused), a fixed
# EXCLUDE_NEWER, --upgrade, --generate-hashes and --universal (CI and the image,
# python:3.12.16-slim, are Linux; a Windows dev machine can install it too).
set -euo pipefail
cd "$(dirname "$0")"

usage() { echo "Usage: ./lock.sh [-h|--help]  (no arguments: regenerates the locks from the .in files)"; }
. ../scripts/lib/args.sh
no_args "$@"

EXCLUDE_NEWER=2026-12-24T00:00:00Z

want=$(sed -n 's/^uv==\([^ ]*\).*/\1/p' ../loadout-manager/requirements-uv.txt)
have=$(uv --version 2>/dev/null | awk '{print $2}') || true
if [ -z "$want" ] || [ "$have" != "$want" ]; then
    echo "lock.sh: needs uv ${want:-?} (found ${have:-none}); pip install --require-hashes -r loadout-manager/requirements-uv.txt" >&2
    exit 1
fi

common=(--universal --python-version 3.12 --generate-hashes --upgrade
        --exclude-newer "$EXCLUDE_NEWER" --custom-compile-command ./lock.sh --quiet)
uv pip compile requirements.in "${common[@]}" -o requirements.txt
uv pip compile requirements-dev.in -c requirements.txt "${common[@]}" -o requirements-dev.txt
