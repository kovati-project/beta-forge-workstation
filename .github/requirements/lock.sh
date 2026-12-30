#!/usr/bin/env bash
# Regenerates the locks of CI jobs that install Python packages outside any
# image (#376):
#
#   caddy.in        -> caddy.txt        (caddy.yml, route tests: pytest)
#   ci-scripts.in   -> ci-scripts.txt   (tests.yml, scripts-checks: PyYAML)
#   fp8-convert.in  -> fp8-convert.txt  (tests.yml, fp8-convert: CPU torch)
#
# Usage: ./lock.sh [caddy] [ci-scripts] [fp8-convert]   (no argument: all)
# Edit the .in files, never the locks, then run ./lock.sh and commit the result.
# Each job runs this script for its own lock and fails if the committed lock
# differs from its output, then installs it with pip install --require-hashes.
#
# Same recipe as loadout-manager/lock.sh (#374): the uv release pinned in
# loadout-manager/requirements-uv.txt (any other version is refused), a fixed
# EXCLUDE_NEWER, --upgrade and --generate-hashes.
#
# fp8-convert: --torch-backend cpu takes torch from download.pytorch.org/whl/cpu
# (the +cpu build, no CUDA libraries) and everything else from PyPI; the lock
# holds the sha256 of every file of torch 2.16.0+cpu, read from the index, so
# nothing is downloaded to generate it. Resolved for CI's runner (ubuntu-latest,
# glibc 2.39) and Python 3.11, binary only. The pytorch index has no upload
# times, so EXCLUDE_NEWER does not apply to torch: fp8-convert.in pins it.
set -euo pipefail
cd "$(dirname "$0")"
usage() { echo "Usage: ./lock.sh [-h|--help] [caddy] [ci-scripts] [fp8-convert]   (no name: all)"; }
. ../../scripts/lib/args.sh
help_arg "$@"

EXCLUDE_NEWER=2026-12-24T00:00:00Z

want=$(sed -n 's/^uv==\([^ ]*\).*/\1/p' ../../loadout-manager/requirements-uv.txt)
have=$(uv --version 2>/dev/null | awk '{print $2}') || true
if [ -z "$want" ] || [ "$have" != "$want" ]; then
    echo "lock.sh: needs uv ${want:-?} (found ${have:-none}); pip install --require-hashes -r loadout-manager/requirements-uv.txt" >&2
    exit 1
fi

common=(--generate-hashes --upgrade --exclude-newer "$EXCLUDE_NEWER"
        --custom-compile-command ./lock.sh --quiet)
[ $# -gt 0 ] || set -- caddy ci-scripts fp8-convert
for lock in "$@"; do
    case $lock in
        caddy)
            uv pip compile caddy.in "${common[@]}" --universal --python-version 3.12 -o caddy.txt ;;
        ci-scripts)
            uv pip compile ci-scripts.in "${common[@]}" --universal --python-version 3.12 -o ci-scripts.txt ;;
        fp8-convert)
            uv pip compile fp8-convert.in "${common[@]}" --only-binary :all: --torch-backend cpu \
                --python-version 3.11 --python-platform x86_64-manylinux_2_39 -o fp8-convert.txt ;;
        *)
            echo "lock.sh: unknown lock '$lock' (caddy, ci-scripts, fp8-convert)" >&2; exit 2 ;;
    esac
done
