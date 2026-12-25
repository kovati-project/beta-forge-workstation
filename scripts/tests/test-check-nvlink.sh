#!/usr/bin/env bash
# Test harness for scripts/check-nvlink.sh, against a stub nvidia-smi. The
# `nvlink --status` lines follow the driver's "Link N: <speed> GB/s" /
# "Link N: <inactive>" format, as in scripts/tests/test-verify-drivers.sh
# (NOT confirmed against the real host). Also checks that deploy-phase02.sh
# calls the script instead of carrying its own count.
#
# Usage: bash scripts/tests/test-check-nvlink.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SCRIPT="$ROOT/scripts/check-nvlink.sh"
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
# Knobs: STUB_GPUS=<n> GPUs listed (default 4, 0 = none), STUB_DOWN_LINKS=<n>
# links down on GPU1, STUB_LIST_FAIL=1 the GPU list fails, STUB_STATUS_FAIL=<n>
# `nvlink --status` fails for GPU n, STUB_ACTIVE_WORD=1 print "Active" lines.
cat > "$STUB/nvidia-smi" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  "--query-gpu=index --format=csv,noheader")
    if [ "${STUB_LIST_FAIL:-0}" = 1 ]; then
      echo "NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver." >&2
      exit 9
    fi
    n=${STUB_GPUS:-4}
    i=0
    while [ "$i" -lt "$n" ]; do echo "$i"; i=$((i + 1)); done ;;
  "nvlink --status -i "*)
    gpu=${!#}
    if [ "$gpu" = "${STUB_STATUS_FAIL:-x}" ]; then echo "Unable to query NVLink for GPU $gpu" >&2; exit 3; fi
    echo "GPU $gpu: NVIDIA RTX A5500 (UUID: GPU-0000000$gpu)"
    down=0
    [ "$gpu" = 1 ] && down=${STUB_DOWN_LINKS:-0}
    for l in 0 1 2 3; do
      if [ "$l" -lt "$down" ]; then echo "	 Link $l: <inactive>"
      elif [ "${STUB_ACTIVE_WORD:-0}" = 1 ]; then echo "	 Link $l: Active"
      else echo "	 Link $l: 14.062 GB/s"; fi
    done ;;
  *) echo "stub nvidia-smi: unhandled: $*" >&2; exit 99 ;;
esac
EOF
chmod +x "$STUB"/*

# An empty PATH directory, so a real nvidia-smi on the test machine cannot be
# found; bash is run by its full path. The script stops before it needs any
# other command.
NOSMI="$WORK/nosmi"
mkdir -p "$NOSMI"

run() { OUT=$(env PATH="$STUB:$PATH" "$@" bash "$SCRIPT" ${ARGS[@]+"${ARGS[@]}"} 2>&1); RC=$?; }
ARGS=()

echo "check-nvlink.sh: all links up"
run
check "exits 0" [ "$RC" -eq 0 ]
check "reports 4 active links on each of the 4 GPUs" [ "$(grep -c '✓ GPU[0-3] NVLink: 4 active links' <<<"$OUT")" -eq 4 ]
check "says all expected links are active" grep -q 'NVLink: all expected links active' <<<"$OUT"
run STUB_ACTIVE_WORD=1
check "'Active' lines count too" [ "$RC" -eq 0 ]

echo "check-nvlink.sh: some links inactive"
run STUB_DOWN_LINKS=2
check "exits 1" [ "$RC" -eq 1 ]
check "names the degraded GPU and its count" grep -q '✗ GPU1 NVLink: 2 active links, expected 4' <<<"$OUT"
check "the other GPUs still pass" [ "$(grep -c '✓ GPU[023] NVLink: 4 active' <<<"$OUT")" -eq 3 ]
check "says DEGRADED" grep -q 'NVLink: DEGRADED' <<<"$OUT"
run STUB_DOWN_LINKS=4
check "all links down on a GPU: exits 1" [ "$RC" -eq 1 ]
check "...and reports 0" grep -q '✗ GPU1 NVLink: 0 active links' <<<"$OUT"
run STUB_STATUS_FAIL=2
check "a GPU's status cannot be read: exits 1" [ "$RC" -eq 1 ]
check "...and says so with nvidia-smi's message" grep -q '✗ GPU2 NVLink: status could not be read: Unable to query' <<<"$OUT"

echo "check-nvlink.sh: --links"
ARGS=(--links 2)
run STUB_DOWN_LINKS=2
check "--links 2 with 2 up: exits 0" [ "$RC" -eq 0 ]
ARGS=(--links=3)
run STUB_DOWN_LINKS=2
check "--links=3 with 2 up: exits 1" [ "$RC" -eq 1 ]
ARGS=()
run NVLINK_EXPECTED_LINKS=2 STUB_DOWN_LINKS=2
check "NVLINK_EXPECTED_LINKS=2 with 2 up: exits 0" [ "$RC" -eq 0 ]
for bad in 0 x -1; do
    ARGS=(--links "$bad")
    run
    check "--links $bad is refused with exit 2" [ "$RC" -eq 2 ]
done
ARGS=(--links)
run
check "--links without a value: exit 2" [ "$RC" -eq 2 ]
ARGS=(--bogus)
run
check "an unknown argument: exit 2" [ "$RC" -eq 2 ]
check "...and named" grep -q 'unknown argument: --bogus' <<<"$OUT"
ARGS=()

echo "check-nvlink.sh: nvidia-smi missing"
OUT=$(PATH="$NOSMI" "$BASH" "$SCRIPT" 2>&1); RC=$?
check "exits 2" [ "$RC" -eq 2 ]
check "says plainly that nvidia-smi is missing" grep -q 'nvidia-smi not found' <<<"$OUT"
run STUB_LIST_FAIL=1
check "nvidia-smi fails to list GPUs: exits 2" [ "$RC" -eq 2 ]
check "...and passes on its message" grep -q "could not list the GPUs.*couldn't communicate" <<<"$OUT"

echo "check-nvlink.sh: no GPUs"
run STUB_GPUS=0
check "exits 2" [ "$RC" -eq 2 ]
check "says no GPU is listed" grep -q 'nvidia-smi lists no GPU' <<<"$OUT"
run STUB_GPUS=2
check "two GPUs, all links up: checks both, exits 0" bash -c '[ "$1" -eq 0 ] && [ "$(grep -c "✓ GPU" <<<"$2")" -eq 2 ]' _ "$RC" "$OUT"

echo "check-nvlink.sh: --help"
ARGS=(--help)
run
check "exits 0" [ "$RC" -eq 0 ]
check "shows the exit codes" grep -q 'Exit codes:' <<<"$OUT"
check "does not run nvidia-smi" bash -c '! grep -q "GPU0" <<<"$1"' _ "$OUT"
ARGS=()

echo "deploy-phase02.sh: calls check-nvlink.sh"
P02="$ROOT/scripts/deploy-phase02.sh"
# shellcheck disable=SC2016  # the pattern is the script's literal text
check "runs scripts/check-nvlink.sh" grep -q 'bash "$REPO_ROOT/scripts/check-nvlink.sh"' "$P02"
check "a non-zero exit is a warning, not the end of the deploy" grep -Eq '^[[:space:]]*\|\| warn "NVLink' "$P02"
check "no inline nvlink --status count left" bash -c '! grep -q "nvlink --status" "$1"' _ "$P02"

echo ""
echo "Passed: $PASSES  Failed: $FAILS"
[ "$FAILS" -eq 0 ]
