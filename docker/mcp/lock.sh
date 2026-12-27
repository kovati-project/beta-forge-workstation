#!/usr/bin/env bash
# Regenerates the MCP servers' dependency locks from the .in files (#376):
#
#   code-exec/requirements.in   -> code-exec/requirements.txt   (mcp-code-exec image)
#   filesystem/requirements.in  -> filesystem/requirements.txt  (mcp-filesystem image)
#   fetch/requirements.in       -> fetch/requirements.txt       (mcp-fetch, /opt/fetch)
#   fetch/requirements-proxy.in -> fetch/requirements-proxy.txt (mcp-fetch, /opt/mcp-proxy)
#   requirements-ci.in          -> requirements-ci.txt          (mcp-code-exec.yml's
#                                                                test client)
#
# Edit the .in files, never the locks, then run ./lock.sh and commit the result.
# .github/workflows/mcp-code-exec.yml runs this script and fails if the committed
# locks differ from its output.
#
# Same recipe as loadout-manager/lock.sh (#374): the uv release pinned in
# loadout-manager/requirements-uv.txt (any other version is refused), a fixed
# EXCLUDE_NEWER, --upgrade so a hand edit to a lock is undone, and
# --generate-hashes (the sha256 of every file of every pinned release); the images
# and CI install with pip install --require-hashes.
#
# Each image lock is resolved for that image's own interpreter and platform, with
# --only-binary :all: so every pin is known to have a wheel the image can install
# (the images install with --only-binary :all: too; nothing is built from source):
# - mcp-code-exec: debian:bookworm-20261218-slim's python3 (3.11), glibc 2.36.
# - mcp-filesystem: node:24.24.0-alpine3.25's python3 (3.14) on musl, so the
#   resolution takes musllinux wheels, not the manylinux ones.
# - mcp-fetch: python:3.12.16-slim (Debian trixie, glibc 2.41; manylinux_2_40 is
#   the newest tag uv knows).
# If a base image changes its Python, change the matching --python-version here.
set -euo pipefail
cd "$(dirname "$0")"

usage() { echo "Usage: ./lock.sh [-h|--help]  (no arguments: regenerates the locks from the .in files)"; }
. ../../scripts/lib/args.sh
no_args "$@"

EXCLUDE_NEWER=2026-12-24T00:00:00Z

want=$(sed -n 's/^uv==\([^ ]*\).*/\1/p' ../../loadout-manager/requirements-uv.txt)
have=$(uv --version 2>/dev/null | awk '{print $2}') || true
if [ -z "$want" ] || [ "$have" != "$want" ]; then
    echo "lock.sh: needs uv ${want:-?} (found ${have:-none}); pip install --require-hashes -r loadout-manager/requirements-uv.txt" >&2
    exit 1
fi

common=(--generate-hashes --upgrade --exclude-newer "$EXCLUDE_NEWER"
        --custom-compile-command ./lock.sh --quiet)
uv pip compile code-exec/requirements.in "${common[@]}" --only-binary :all: \
    --python-version 3.11 --python-platform x86_64-manylinux_2_36 -o code-exec/requirements.txt
uv pip compile filesystem/requirements.in "${common[@]}" --only-binary :all: \
    --python-version 3.14 --python-platform x86_64-unknown-linux-musl -o filesystem/requirements.txt
for venv in requirements requirements-proxy; do
    uv pip compile "fetch/$venv.in" "${common[@]}" --only-binary :all: \
        --python-version 3.12 --python-platform x86_64-manylinux_2_40 -o "fetch/$venv.txt"
done
uv pip compile requirements-ci.in "${common[@]}" \
    --universal --python-version 3.12 -o requirements-ci.txt
