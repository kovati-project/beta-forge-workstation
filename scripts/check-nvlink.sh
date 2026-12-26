#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# check-nvlink.sh: are all NVLink links of every GPU up?
#
# Asks `nvidia-smi nvlink --status -i <n>` for each GPU that nvidia-smi lists
# and counts the links that are up. An up link prints "Link N: 14.062 GB/s",
# a down one "Link N: <inactive>"; the word "Active" does not appear on the
# 4x RTX A5500 workstation (a line that says "Active" still counts, for other
# driver formats). configs/drivers/verify-drivers.sh check [5] runs this script.
#
# This only reads link state. For the measured bandwidth of each NVLink pair,
# run /opt/scripts/validate-nvlink.py (installed by deploy-phase02.sh step 7).
#
#   bash scripts/check-nvlink.sh                 # expect 4 active links per GPU
#   bash scripts/check-nvlink.sh --links 2       # expect 2 per GPU
#
# Options:
#   --links N   active links expected on each GPU (default 4, or NVLINK_EXPECTED_LINKS)
#   --help, -h  show this help
#
# Exit codes:
#   0  every GPU has at least the expected number of active links
#   1  a GPU has fewer, or its link status could not be read
#   2  cannot check: nvidia-smi is missing or failed, no GPU found, or a bad argument
#
# Runs nvidia-smi only; needs no root and changes nothing.

set -euo pipefail

usage() { sed -n '3,/^set /{/^#/p}' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
die2() { echo "ERROR: $*" >&2; exit 2; }

EXPECTED="${NVLINK_EXPECTED_LINKS:-4}"
while [ $# -gt 0 ]; do
    case "$1" in
        --help|-h) usage; exit 0 ;;
        --links)
            [ $# -ge 2 ] || die2 "--links needs a number (try --help)"
            EXPECTED=$2; shift 2 ;;
        --links=*) EXPECTED=${1#--links=}; shift ;;
        *) die2 "unknown argument: $1 (try --help)" ;;
    esac
done
[[ "$EXPECTED" =~ ^[0-9]+$ ]] && [ "$EXPECTED" -ge 1 ] \
    || die2 "the expected link count must be a whole number of 1 or more (got '$EXPECTED')"

command -v nvidia-smi >/dev/null 2>&1 \
    || die2 "nvidia-smi not found: the NVIDIA driver is not installed or not on PATH, so NVLink cannot be checked."

GPUS=$(nvidia-smi --query-gpu=index --format=csv,noheader 2>&1) \
    || die2 "nvidia-smi could not list the GPUs (is the driver loaded?): $GPUS"
GPUS=$(printf '%s\n' "$GPUS" | tr -d ' \r' | grep -E '^[0-9]+$' || true)
[ -n "$GPUS" ] || die2 "nvidia-smi lists no GPU, so there is no NVLink to check."

count_active_links() {
    grep -Ec '^[[:space:]]*Link [0-9]+:.*([0-9.]+ ?GB/s|(^|[^[:alpha:]])Active)' || true
}

rc=0
for i in $GPUS; do
    if ! STATUS=$(nvidia-smi nvlink --status -i "$i" 2>&1); then
        echo "  ✗ GPU$i NVLink: status could not be read: $STATUS"
        rc=1
        continue
    fi
    LINKS=$(printf '%s\n' "$STATUS" | count_active_links)
    if [ "$LINKS" -ge "$EXPECTED" ]; then
        echo "  ✓ GPU$i NVLink: $LINKS active links (expected $EXPECTED)"
    else
        echo "  ✗ GPU$i NVLink: $LINKS active links, expected $EXPECTED"
        rc=1
    fi
done

if [ "$rc" -eq 0 ]; then
    echo "NVLink: all expected links active"
else
    echo "NVLink: DEGRADED, not every expected link is active (check the bridges)"
fi
exit "$rc"
