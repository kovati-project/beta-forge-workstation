#!/usr/bin/env bash
# Stub test for the storage step of deploy-phase02.sh (step 8): a re-run on a
# deployed host must not change the owner of service data under /data. Runs the
# whole --post-reboot path from a copy with /data replaced by a temp directory;
# sudo, docker, nvidia-smi and the rest are stubs. No root or network needed.
#
# Usage: bash scripts/tests/test-phase02-storage.sh   (exit 0 = all passed)

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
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
DATA="$WORK/data"
COPY="$WORK/repo"
mkdir -p "$STUB" "$COPY/scripts/lib" "$COPY/configs/drivers" "$WORK/home"
cp "$REPO"/scripts/lib/{nvidia-driver,docker-logs}.sh "$COPY/scripts/lib/"
printf 'exit 0\n' > "$COPY/scripts/enable-gpu-persistence.sh"
# No root check (CI may differ), and /data is the temp directory.
# shellcheck disable=SC2016  # the pattern is the script's literal text
sed -e 's#\[\[ \$EUID -ne 0 \]\]#true#' \
    -e "s#/data\([/ \"';]\|\$\)#$DATA\1#g" \
    "$REPO/scripts/deploy-phase02.sh" > "$COPY/scripts/deploy-phase02.sh"

# sudo records every call. Only mkdir and test really run, and mkdir only inside
# the temp directory; chown to another user would need root.
cat > "$STUB/sudo" <<'EOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$STUB_LOG"
case "$1" in
  test) exec "$@" ;;
  mkdir)
    for a in "${@:2}"; do
      case "$a" in -*|"$STUB_WORK"/*) ;; *) exit 0 ;; esac
    done
    exec "$@" ;;
  tee) cat > /dev/null ;;
esac
exit 0
EOF
printf '#!/usr/bin/env bash\ncase "$*" in *name*) printf "GPU\\nGPU\\nGPU\\nGPU\\n" ;; *driver_version*) echo 595.0 ;; esac\n' > "$STUB/nvidia-smi"
printf '#!/usr/bin/env bash\necho "tester docker"\n' > "$STUB/groups"
for c in docker dpkg nvcc curl; do printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/$c"; done
chmod +x "$STUB"/*

run_phase02() {
    : > "$WORK/log"
    OUT=$(env PATH="$STUB:$PATH" HOME="$WORK/home" USER=tester STUB_LOG="$WORK/log" \
        STUB_WORK="$WORK" bash "$COPY/scripts/deploy-phase02.sh" --post-reboot 2>&1)
    RC=$?
}
logged() { grep -qxF -- "$1" "$WORK/log"; }
chowned() { grep '^sudo chown' "$WORK/log"; }
no_recursive() { ! grep -Eq '^sudo (chown|chmod) (.* )?(-[a-zA-Z]*R|--recursive)[a-zA-Z]* .*'"$DATA" "$WORK/log"; }

# What phase 02 creates, parents included.
DIRS=(models models/vllm models/comfyui models/comfyui/checkpoints models/comfyui/loras
    models/comfyui/vae models/comfyui/upscale_models checkpoints datasets outputs
    outputs/comfyui outputs/upscaled backups config n8n-files openhands)

echo "fresh host"
run_phase02
[ "$RC" = 0 ] || echo "$OUT"
check "exits 0"                                     test "$RC" = 0
check "no recursive chown or chmod under /data"     no_recursive
check "/data gets the owner"                        logged "sudo chown tester:tester $DATA"
for d in "${DIRS[@]}"; do
    check "$d is created"                           test -d "$DATA/$d"
    check "$d gets the owner"                       logged "sudo chown tester:tester $DATA/$d"
done
check "nothing else is chowned"                     test "$(chowned | wc -l)" = $((${#DIRS[@]} + 1))

echo "re-run on a deployed host"
mkdir -p "$DATA/authentik/postgres" "$DATA/minio" "$DATA/qdrant" "$DATA/models/vllm/some-model"
run_phase02
check "exits 0"                                     test "$RC" = 0
check "no recursive chown or chmod under /data"     no_recursive
check "only /data itself is chowned"                test "$(chowned)" = "sudo chown tester:tester $DATA"

echo "one directory missing"
rmdir "$DATA/outputs/upscaled"
run_phase02
check "exits 0"                                     test "$RC" = 0
check "it gets the owner"                           logged "sudo chown tester:tester $DATA/outputs/upscaled"
check "its existing neighbours do not"              test "$(chowned | wc -l)" = 2

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" = 0 ]
