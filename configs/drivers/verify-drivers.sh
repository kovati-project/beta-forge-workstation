#!/usr/bin/env bash
# verify-drivers.sh — Phase 02 Step 2 post-reboot validation
# Brief ID: P02S2-001
#
# Run after reboot to confirm:
#   - Driver 580+ loaded
#   - All 4x RTX A5500 visible
#   - NVLink shows 4 active links per GPU (runs scripts/check-nvlink.sh)
#   - Topology matrix shows NVLink connections
#   - Persistence mode enabled
#
# Exit 0 = all checks passed
# Exit 1 = one or more checks failed

set -euo pipefail

PASS=0
FAIL=1
result=0

RED='\033[0;31m'
GRN='\033[0;32m'
YLW='\033[1;33m'
NC='\033[0m'

ok()   { printf "${GRN}  PASS${NC}  %s\n" "$1"; }
fail() { printf "${RED}  FAIL${NC}  %s\n" "$1"; result=1; }
info() { printf "${YLW}  INFO${NC}  %s\n" "$1"; }

echo "================================================================"
echo "  NVIDIA Driver Verification — Phase 02 Step 2"
echo "  $(date)"
echo "================================================================"
echo ""

# ---------------------------------------------------------------------------
# 1. nvidia-smi available
# ---------------------------------------------------------------------------
echo "--- [1] nvidia-smi availability ---"
if ! command -v nvidia-smi &>/dev/null; then
    fail "nvidia-smi not found in PATH"
    echo ""
    echo "Cannot continue — driver not loaded. Check dmesg for errors."
    exit 1
fi
ok "nvidia-smi found"

# ---------------------------------------------------------------------------
# 2. Driver version >= 580 (CUDA 13.0, required by the pinned vLLM image)
# ---------------------------------------------------------------------------
echo ""
echo "--- [2] Driver version ---"
# sed -n 1p, not head -1: head exits after one line, closing the pipe on a multi-GPU
# nvidia-smi, which then dies of SIGPIPE (141) and pipefail aborts the script.
DRIVER_VER=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | sed -n 1p)
DRIVER_MAJOR=$(echo "$DRIVER_VER" | cut -d'.' -f1)
info "Detected driver: $DRIVER_VER"
if [[ "$DRIVER_MAJOR" -ge 580 ]]; then
    ok "Driver >= 580 (CUDA 13.0: vLLM image; Unsloth needs >= 570)"
else
    fail "Driver $DRIVER_VER is below minimum 580; vLLM (CUDA 13.0) and Unsloth (CUDA 12.8) containers will not start"
fi

# ---------------------------------------------------------------------------
# 3. GPU count = 4
# ---------------------------------------------------------------------------
echo ""
echo "--- [3] GPU count ---"
GPU_COUNT=$(nvidia-smi --query-gpu=name --format=csv,noheader | wc -l)
info "Detected $GPU_COUNT GPU(s)"
if [[ "$GPU_COUNT" -eq 4 ]]; then
    ok "4 GPUs detected"
else
    fail "Expected 4 GPUs, found $GPU_COUNT"
fi

# ---------------------------------------------------------------------------
# 4. GPU model = RTX A5500
# ---------------------------------------------------------------------------
echo ""
echo "--- [4] GPU model ---"
while IFS= read -r gpu_name; do
    if grep -qi "A5500" <<< "$gpu_name"; then
        ok "  $gpu_name"
    else
        fail "  Unexpected GPU: $gpu_name"
    fi
done < <(nvidia-smi --query-gpu=name --format=csv,noheader)

# ---------------------------------------------------------------------------
# 5. NVLink link count per GPU (expect 4 links per GPU)
# ---------------------------------------------------------------------------
echo ""
echo "--- [5] NVLink link status (4 links expected per GPU) ---"
EXPECTED_LINKS=4
# scripts/check-nvlink.sh does the count (one parse for this script and
# deploy-phase02.sh). Found relative to this file (the real one, if it was started
# through a symlink), not the working directory; install-nvidia.sh says to run this
# as `bash verify-drivers.sh` from here.
NVLINK_CHECK="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/check-nvlink.sh"
if [[ ! -f "$NVLINK_CHECK" ]]; then
    fail "NVLink not checked: $NVLINK_CHECK not found. This script runs scripts/check-nvlink.sh from the same checkout; run it from a checkout of the repository, not a lone copy."
else
    # Exit codes: 0 all links up, 1 a link down or a GPU's status unreadable,
    # 2 nothing checked (nvidia-smi failed or listed no GPU). Every non-zero
    # code fails the check, as a down link did before.
    nv_rc=0
    NVLINK_OUT=$(bash "$NVLINK_CHECK" --links "$EXPECTED_LINKS" 2>&1) || nv_rc=$?
    printf '%s\n' "$NVLINK_OUT" | sed 's/^/        /'
    case "$nv_rc" in
        0) ok "NVLink OK (${EXPECTED_LINKS}/${EXPECTED_LINKS} links active on every GPU)" ;;
        1) fail "NVLink DEGRADED (fewer than ${EXPECTED_LINKS} links active, or status unreadable, on a GPU; see above). Check the bridges" ;;
        2) fail "NVLink could not be checked (see above)" ;;
        *) fail "NVLink check ended with unexpected exit code $nv_rc (see above)" ;;
    esac
fi

# ---------------------------------------------------------------------------
# 6. Topology — check for NVLink connections (NV4) on expected pairs
# ---------------------------------------------------------------------------
echo ""
echo "--- [6] NVLink topology (GPU0↔GPU3 = pair A, GPU1↔GPU2 = pair B) ---"
# (Under set -e a bare failing $(...) would end the script with no message.)
TOPO_OUTPUT=$(nvidia-smi topo -m 2>&1) || {
    fail "nvidia-smi topo -m failed: $TOPO_OUTPUT"
    TOPO_OUTPUT=""
}
# Strip colour codes some driver versions emit
TOPO_OUTPUT=$(printf '%s\n' "$TOPO_OUTPUT" | sed 's/\x1b\[[0-9;]*m//g')
echo "$TOPO_OUTPUT" | grep -E "^GPU[0-9]" || true
echo ""

# Matrix cell for row GPU<a>, column GPU<b> (e.g. "NV4", "PHB", "X").
# The header row is "<tab>GPU0<tab>GPU1..."; data rows are "GPU0<tab>X<tab>PHB...".
topo_cell() {
    local a=$1 b=$2
    printf '%s\n' "$TOPO_OUTPUT" | awk -v row="GPU$a" -v col="GPU$b" '
        !hdr && $1 ~ /^GPU[0-9]+$/ && $2 ~ /^GPU[0-9]+$/ {
            for (i = 1; i <= NF; i++) if ($i == col) c = i + 1
            hdr = 1; next
        }
        hdr && c && $1 == row { print $c; exit }'
}

# The expected pair must be linked by NVLink (NV<n>) in both directions. The
# old check also accepted any "NV" anywhere in the output, which the NV# legend
# that topo -m always prints satisfied, so this check could never fail.
check_topo_pair() {
    local a=$1 b=$2 label=$3 ab ba
    ab=$(topo_cell "$a" "$b")
    ba=$(topo_cell "$b" "$a")
    if [[ "$ab" =~ ^NV[0-9]+$ && "$ba" =~ ^NV[0-9]+$ ]]; then
        ok "NVLink in topology ($label: $ab)"
    else
        fail "No NVLink in topology ($label: GPU${a}→GPU${b}='${ab:-?}', GPU${b}→GPU${a}='${ba:-?}') — check bridge seating"
    fi
}
check_topo_pair 0 3 "pair A: GPU0↔GPU3"
check_topo_pair 1 2 "pair B: GPU1↔GPU2"

# ---------------------------------------------------------------------------
# 7. Persistence mode enabled
# ---------------------------------------------------------------------------
echo ""
echo "--- [7] Persistence mode ---"
PERSIST_ALL=$(nvidia-smi --query-gpu=persistence_mode --format=csv,noheader)
info "Persistence mode: $(paste -sd, - <<<"$PERSIST_ALL")"
if [ -n "$PERSIST_ALL" ] && ! grep -qvi '^ *enabled *$' <<<"$PERSIST_ALL"; then
    ok "Persistence mode enabled on all GPUs"
else
    fail "Persistence mode not enabled on every GPU. Fix: bash scripts/enable-gpu-persistence.sh --apply (dry run without --apply)"
fi

# ---------------------------------------------------------------------------
# 8. No Xorg / display server consuming VRAM on GPU0
# ---------------------------------------------------------------------------
echo ""
echo "--- [8] No display server on GPU0 ---"
XORG_PROCS=$(pgrep -x Xorg || true)
if [[ -z "$XORG_PROCS" ]]; then
    ok "No Xorg process detected (correct — no desktop environment)"
else
    fail "Xorg is running — it will consume VRAM from GPU0. Remove the desktop environment."
fi

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo ""
echo "================================================================"
if [[ "$result" -eq 0 ]]; then
    printf "${GRN}  ALL CHECKS PASSED — ready for Phase 02 Step 4 (CUDA toolkit)${NC}\n"
else
    printf "${RED}  ONE OR MORE CHECKS FAILED — review failures above before proceeding${NC}\n"
fi
echo "================================================================"
echo ""

exit "$result"
