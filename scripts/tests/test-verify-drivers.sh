#!/usr/bin/env bash
# Test harness for the NVLink checks ([5] link count, [6] topology) in
# configs/drivers/verify-drivers.sh, against a stub nvidia-smi. Check [5] runs
# scripts/check-nvlink.sh, so the stub answers its queries too, the same way as
# scripts/tests/test-check-nvlink.sh. The topology
# matrix is the one captured on the host (docs/validation/TASK-014-*); the
# `nvlink --status` lines follow the driver's "Link N: <speed> GB/s" /
# "Link N: <inactive>" format, which is NOT confirmed against the real host.
#
# Usage: bash scripts/tests/test-verify-drivers.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "$HERE/../.." && pwd)/configs/drivers/verify-drivers.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
check() {
    local desc=$1
    shift
    if "$@"; then PASSES=$((PASSES + 1)); echo "  ok   $desc"
    else FAILS=$((FAILS + 1)); echo "  FAIL $desc"; fi
}

STUB="$WORK/bin"
mkdir -p "$STUB"
# Knobs: STUB_TOPO=healthy|no-nvlink|fail, STUB_DOWN_LINKS=<n> links down on GPU1,
# STUB_PERSIST=Enabled|Disabled (all GPUs), STUB_PERSIST_OFF_GPU=<n> one GPU disabled,
# STUB_DRIVER=<version> (default 595.71.05, the version on the workstation),
# STUB_GPUS=<n> GPUs in the index list check-nvlink.sh reads (default 4, 0 = none),
# STUB_LIST_FAIL=1 that list fails, STUB_STATUS_FAIL=<n> `nvlink --status` fails for GPU n
cat > "$STUB/nvidia-smi" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  "--query-gpu=driver_version --format=csv,noheader")
    for i in 0 1 2 3; do echo "${STUB_DRIVER:-595.71.05}"; done ;;
  "--query-gpu=index --format=csv,noheader")
    if [ "${STUB_LIST_FAIL:-0}" = 1 ]; then
      echo "NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver." >&2
      exit 9
    fi
    n=${STUB_GPUS:-4}
    i=0
    while [ "$i" -lt "$n" ]; do echo "$i"; i=$((i + 1)); done ;;
  "--query-gpu=name --format=csv,noheader")
    for i in 0 1 2 3; do echo "NVIDIA RTX A5500"; done ;;
  "--query-gpu=persistence_mode --format=csv,noheader")
    for i in 0 1 2 3; do
      if [ "$i" = "${STUB_PERSIST_OFF_GPU:-x}" ]; then echo "Disabled"; else echo "${STUB_PERSIST:-Enabled}"; fi
    done ;;
  "nvlink --status -i "*)
    gpu=${!#}
    if [ "$gpu" = "${STUB_STATUS_FAIL:-x}" ]; then echo "Unable to query NVLink for GPU $gpu" >&2; exit 3; fi
    echo "GPU $gpu: NVIDIA RTX A5500 (UUID: GPU-0000000$gpu)"
    down=0
    [ "$gpu" = 1 ] && down=${STUB_DOWN_LINKS:-0}
    for l in 0 1 2 3; do
      if [ "$l" -lt "$down" ]; then echo "	 Link $l: <inactive>"
      else echo "	 Link $l: 14.062 GB/s"; fi
    done ;;
  "topo -m")
    case "${STUB_TOPO:-healthy}" in
      fail) echo "Failed to initialize NVML" >&2; exit 9 ;;
      healthy) a=NV4 ;;
      no-nvlink) a=PHB ;;
    esac
    printf '\tGPU0\tGPU1\tGPU2\tGPU3\tCPU Affinity\tNUMA Affinity\tGPU NUMA ID\n'
    printf 'GPU0\t X \tPHB\tNODE\t%s\t0-31\t0\t\tN/A\n' "$a"
    printf 'GPU1\tPHB\t X \t%s\tNODE\t0-31\t0\t\tN/A\n' "$a"
    printf 'GPU2\tNODE\t%s\t X \tPHB\t0-31\t0\t\tN/A\n' "$a"
    printf 'GPU3\t%s\tNODE\tPHB\t X \t0-31\t0\t\tN/A\n' "$a"
    printf '\nLegend:\n\n  X    = Self\n  PHB  = Connection traversing PCIe as well as a PCIe Host Bridge\n'
    printf '  NODE = Connection traversing PCIe as well as the interconnect between PCIe Host Bridges within a NUMA node\n'
    printf '  NV#  = Connection traversing a bonded set of # NVLinks\n' ;;
  *) echo "stub nvidia-smi: unhandled: $*" >&2; exit 99 ;;
esac
EOF
# No Xorg on the test machine (check [8])
printf '#!/usr/bin/env bash\nexit 1\n' > "$STUB/pgrep"
chmod +x "$STUB"/*

# Run from another directory: the script must find check-nvlink.sh from its
# own location, not the working directory.
run() { OUT=$(cd "$WORK" && PATH="$STUB:$PATH" bash "$SCRIPT" 2>&1); RC=$?; }

echo "verify-drivers.sh: healthy host"
run
check "exits 0" [ "$RC" -eq 0 ]
check "check-nvlink.sh counts 4 links on every GPU" [ "$(grep -c '✓ GPU[0-3] NVLink: 4 active links' <<<"$OUT")" -eq 4 ]
check "check [5] passes" grep -q 'PASS.*NVLink OK (4/4 links active on every GPU)' <<<"$OUT"
check "pair A is NV4" grep -q "NVLink in topology (pair A: GPU0↔GPU3: NV4)" <<<"$OUT"
check "pair B is NV4" grep -q "NVLink in topology (pair B: GPU1↔GPU2: NV4)" <<<"$OUT"

echo "verify-drivers.sh: no NVLink in topology (legend still lists NV#)"
STUB_TOPO=no-nvlink run
check "exits 1" [ "$RC" -eq 1 ]
check "fails pair A" grep -q "No NVLink in topology (pair A" <<<"$OUT"
check "fails pair B" grep -q "No NVLink in topology (pair B" <<<"$OUT"

echo "verify-drivers.sh: two links down on GPU1 (check-nvlink.sh exit 1)"
STUB_DOWN_LINKS=2 run
check "exits 1" [ "$RC" -eq 1 ]
check "shows GPU1 with 2 of 4" grep -q '✗ GPU1 NVLink: 2 active links, expected 4' <<<"$OUT"
check "other GPUs still OK" [ "$(grep -c '✓ GPU[023] NVLink: 4 active' <<<"$OUT")" -eq 3 ]
check "check [5] fails as DEGRADED" grep -q 'FAIL.*NVLink DEGRADED' <<<"$OUT"
check "the later checks still run" grep -q "NVLink in topology (pair A" <<<"$OUT"

echo "verify-drivers.sh: GPU2's link status unreadable (check-nvlink.sh exit 1)"
STUB_STATUS_FAIL=2 run
check "exits 1" [ "$RC" -eq 1 ]
check "passes on nvidia-smi's message" grep -q '✗ GPU2 NVLink: status could not be read: Unable to query' <<<"$OUT"
check "check [5] fails as DEGRADED" grep -q 'FAIL.*NVLink DEGRADED' <<<"$OUT"

echo "verify-drivers.sh: no GPU in the index list (check-nvlink.sh exit 2)"
STUB_GPUS=0 run
check "exits 1" [ "$RC" -eq 1 ]
check "shows check-nvlink.sh's reason" grep -q 'nvidia-smi lists no GPU' <<<"$OUT"
check "check [5] fails as not checked" grep -q 'FAIL.*NVLink could not be checked' <<<"$OUT"
check "still prints the summary" grep -q "ONE OR MORE CHECKS FAILED" <<<"$OUT"
STUB_LIST_FAIL=1 run
check "GPU list fails: exits 1" [ "$RC" -eq 1 ]
check "...and check [5] fails as not checked" grep -q 'FAIL.*NVLink could not be checked' <<<"$OUT"

echo "verify-drivers.sh: started through a symlink"
mkdir -p "$WORK/links"
ln -s "$SCRIPT" "$WORK/links/direct"
ln -s direct "$WORK/links/chained"
for link in direct chained; do
    OUT=$(cd "$WORK" && PATH="$STUB:$PATH" bash "links/$link" 2>&1); RC=$?
    check "$link link: exits 0" [ "$RC" -eq 0 ]
    check "...and check [5] passes" grep -q 'PASS.*NVLink OK' <<<"$OUT"
done

echo "verify-drivers.sh: check-nvlink.sh missing or misbehaving"
# A lone copy of verify-drivers.sh, with no scripts/ beside it
mkdir -p "$WORK/lone"
cp "$SCRIPT" "$WORK/lone/verify-drivers.sh"
OUT=$(cd "$WORK" && PATH="$STUB:$PATH" bash "$WORK/lone/verify-drivers.sh" 2>&1); RC=$?
check "exits 1" [ "$RC" -eq 1 ]
check "says check-nvlink.sh is missing" grep -q 'FAIL.*NVLink not checked: .*check-nvlink.sh not found' <<<"$OUT"
check "the later checks still run" grep -q "NVLink in topology (pair A" <<<"$OUT"
# A tree whose check-nvlink.sh records its arguments and exits 7
mkdir -p "$WORK/tree/configs/drivers" "$WORK/tree/scripts"
cp "$SCRIPT" "$WORK/tree/configs/drivers/verify-drivers.sh"
printf '#!/usr/bin/env bash\necho "args: $*"\nexit 7\n' > "$WORK/tree/scripts/check-nvlink.sh"
OUT=$(cd "$WORK" && PATH="$STUB:$PATH" bash "$WORK/tree/configs/drivers/verify-drivers.sh" 2>&1); RC=$?
check "asks for 4 links" grep -q 'args: --links 4' <<<"$OUT"
check "an unexpected exit code fails check [5]" grep -q 'FAIL.*unexpected exit code 7' <<<"$OUT"
check "...and the script" [ "$RC" -eq 1 ]

echo "verify-drivers.sh: no link count of its own"
check "no inline nvlink --status parsing left" bash -c '! grep -q "nvlink --status" "$1"' _ "$SCRIPT"

echo "verify-drivers.sh: driver below the 580 floor"
STUB_DRIVER=570.86.15 run
check "exits 1" [ "$RC" -eq 1 ]
check "names the 580 minimum" grep -q "Driver 570.86.15 is below minimum 580" <<<"$OUT"

echo "verify-drivers.sh: topo -m fails"
STUB_TOPO=fail run
check "exits 1 (does not die silently)" [ "$RC" -eq 1 ]
check "reports the topo failure" grep -q "topo -m failed: Failed to initialize NVML" <<<"$OUT"
check "still prints the summary" grep -q "ONE OR MORE CHECKS FAILED" <<<"$OUT"

echo "verify-drivers.sh: persistence mode disabled on all GPUs"
STUB_PERSIST=Disabled run
check "exits 1" [ "$RC" -eq 1 ]
check "check [7] points at the fix script" grep -q "enable-gpu-persistence.sh --apply" <<<"$OUT"

echo "verify-drivers.sh: persistence mode disabled on GPU2 only"
STUB_PERSIST_OFF_GPU=2 run
check "exits 1 (not just GPU0 is checked)" [ "$RC" -eq 1 ]
check "check [7] fails" grep -q "Persistence mode not enabled on every GPU" <<<"$OUT"

echo ""
echo "verify-drivers.sh tests: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
