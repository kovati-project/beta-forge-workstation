#!/usr/bin/env bash
# Regenerates loadout-manager's dependency locks from the .in files (#361, #374):
#
#   requirements.in      -> requirements.txt      (the image installs this)
#   requirements-dev.in  -> requirements-dev.txt  (CI's pytest job; constrained to
#                                                  requirements.txt, so both pin
#                                                  the same versions)
#
# Edit the .in files, never the locks, then run ./lock.sh and commit the result.
# CI runs this script and fails if the committed locks differ from its output.
#
# The output depends only on the .in files, the uv version and EXCLUDE_NEWER:
# - uv is pinned in requirements-uv.txt (pip install --require-hashes -r requirements-uv.txt);
#   this script refuses to run with any other version.
# - EXCLUDE_NEWER hides every release and every file uploaded after that time, so a
#   new upstream release or a wheel added later to an existing release does not
#   change the locks. To take newer versions, move it forward and rerun.
# - --upgrade ignores the existing pins, so a hand edit to a lock is undone.
#
# --universal keeps platform markers (uvloop off Windows, pywin32/colorama only on
# Windows), so the same lock installs in the Linux image (python:3.12.16-slim) and
# on a Windows dev machine. --generate-hashes records the sha256 of every file of
# every pinned release, including the cp312 manylinux wheels the image installs;
# install with pip install --require-hashes.
set -euo pipefail
cd "$(dirname "$0")"

usage() { echo "Usage: ./lock.sh [-h|--help]  (no arguments: regenerates the locks from the .in files)"; }
. ../scripts/lib/args.sh
no_args "$@"

EXCLUDE_NEWER=2026-12-24T00:00:00Z

want=$(sed -n 's/^uv==\([^ ]*\).*/\1/p' requirements-uv.txt)
have=$(uv --version 2>/dev/null | awk '{print $2}') || true
if [ -z "$want" ] || [ "$have" != "$want" ]; then
    echo "lock.sh: needs uv ${want:-?} (found ${have:-none}); pip install --require-hashes -r requirements-uv.txt" >&2
    exit 1
fi

common=(--universal --python-version 3.12 --generate-hashes --upgrade
        --exclude-newer "$EXCLUDE_NEWER" --custom-compile-command ./lock.sh --quiet)
uv pip compile requirements.in "${common[@]}" -o requirements.txt
uv pip compile requirements-dev.in -c requirements.txt "${common[@]}" -o requirements-dev.txt
