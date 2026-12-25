#!/usr/bin/env bash
# Offline test of the tag policy in scripts/tests/check-compose-images.sh
# (--tags-only: no registry access). Runs the real script against throwaway
# compose files via COMPOSE_DIR.
#
# Usage: bash scripts/tests/test-check-compose-images.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/check-compose-images.sh"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { local desc=$1; shift; if "$@"; then pass "$desc"; else fail "$desc"; fi; }

RC=0; OUT=""
# run_raw <image>...: one service per image in a fresh compose dir
# run_images <image>...: the same, plus the one allowlisted image, so that the
# stale-allowlist check does not fire in cases that are about something else
run_images() { run_raw "$@" unsloth/unsloth:v0.1.924-beta; }
run_raw() {
    local d="$WORK/c$((++N))" i=0 img
    mkdir -p "$d"
    { echo "services:"; for img in "$@"; do i=$((i + 1)); printf '  s%d:\n    image: %s\n' "$i" "$img"; done; } > "$d/compose.t.yml"
    RC=0
    OUT=$(COMPOSE_DIR="$d" bash "$SCRIPT" --tags-only 2>&1) || RC=$?
}
N=0
flagged() { grep -q "^FAIL    $1 " <<<"$OUT"; }
clean()   { ! grep -q "^FAIL    $1 " <<<"$OUT"; }

echo "mutable tags (existing policy)"
run_images a/x b/y:latest c/z:main d/w:latest-cuda e/v:12-latest f/u:nightly g/t:stable h/s:develop i/r:Latest
check "exit 1" [ "$RC" -eq 1 ]
for img in a/x b/y:latest c/z:main d/w:latest-cuda e/v:12-latest f/u:nightly g/t:stable h/s:develop i/r:Latest; do
    check "flagged mutable: $img" flagged "$img"
done
check "no tag says mutable" grep -q "^FAIL    a/x (mutable" <<<"$OUT"

echo "pre-release tags"
run_images a/x:1.2.3-rc1 b/y:v2.0.0-beta c/z:3.0.0-alpha.2 d/w:1.0rc2 e/v:2.0.0-beta3-cuda f/u:1.4.0-preview g/t:1.1.0-dev h/s:5.0.0-snapshot i/r:2.0.0_rc.1 j/q:0.9.0b-canary
check "exit 1" [ "$RC" -eq 1 ]
for img in a/x:1.2.3-rc1 b/y:v2.0.0-beta c/z:3.0.0-alpha.2 d/w:1.0rc2 e/v:2.0.0-beta3-cuda f/u:1.4.0-preview g/t:1.1.0-dev h/s:5.0.0-snapshot i/r:2.0.0_rc.1 j/q:0.9.0b-canary; do
    check "flagged pre-release: $img" flagged "$img"
done
check "the message says pre-release and how to allow it" grep -q "^FAIL    a/x:1.2.3-rc1 (prerelease tag; .*ALLOW_PRERELEASE" <<<"$OUT"

echo "dated rolling tags"
run_images a/x:20261129 b/y:2026-11-29 c/z:v2026.11.29 d/w:nightly-20261129 e/v:main-20261129 f/u:dev_2026-11-29
check "exit 1" [ "$RC" -eq 1 ]
for img in a/x:20261129 b/y:2026-11-29 c/z:v2026.11.29 d/w:nightly-20261129 e/v:main-20261129 f/u:dev_2026-11-29; do
    check "flagged dated: $img" flagged "$img"
done
check "the message says dated" grep -q "^FAIL    a/x:20261129 (dated tag" <<<"$OUT"

echo "codename tags (#376)"
run_images debian:bookworm-slim ubuntu:noble x/y:trixie a/b:alpine
check "exit 1" [ "$RC" -eq 1 ]
for img in debian:bookworm-slim ubuntu:noble x/y:trixie a/b:alpine; do
    check "$img is flagged" flagged "$img"
done
check "the message says codename and how to pin" grep -q "^FAIL    debian:bookworm-slim (codename tag .*bookworm-YYYYMMDD-slim" <<<"$OUT"
run_images debian:bookworm-20261218-slim golang:1.24.8-bookworm ubuntu:24.04 node:24.24.0-alpine3.25
check "dated and versioned codename tags pass (exit 0)" [ "$RC" -eq 0 ]

echo "pinned tags pass"
run_images quay.io/jupyter/pytorch-notebook:cuda12-pytorch-2.4.0 searxng/searxng:2026.11.28-d96f0ec9b \
    kovati/mcp-fetch:2026.10.28-auth kovati/minio:RELEASE.2025-10-15T17-29-55Z fedirz/faster-whisper-server:0.5.0-cuda \
    winglian/axolotl:main-py3.11-cu121-2.3.1 postgres:15-alpine localhost:5000/team/app:1.2.3 \
    nvcr.io/nvidia/k8s/dcgm-exporter:3.3.6-3.4.2-ubuntu22.04 x/preview-tools:1.0.0 x/redis:7-alpine
check "exit 0" [ "$RC" -eq 0 ]
check "says all pinned" grep -q "All compose image tags are pinned" <<<"$OUT"
check "nothing flagged" bash -c '! grep -q "^FAIL" <<<"$1"' _ "$OUT"

echo "digest pins are immutable whatever the tag"
run_images ghcr.io/x/y:main-cuda@sha256:8e7dd5f9f526227c4601bce89aa40a66bf20783806841aeae1c826c067ea5526 \
    ghcr.io/x/z:2.0.0-rc1@sha256:8e7dd5f9f526227c4601bce89aa40a66bf20783806841aeae1c826c067ea5526
check "exit 0" [ "$RC" -eq 0 ]

echo "allowlist"
run_raw unsloth/unsloth:v0.1.924-beta
check "unsloth at the current tag is allowed (exit 0)" [ "$RC" -eq 0 ]
check "and reported as allowed with the reason" grep -q "^allow   unsloth/unsloth:v0.1.924-beta .*allowed: " <<<"$OUT"
run_raw unsloth/unsloth:v0.1.999-beta
check "the allowance follows a version bump of the same image" [ "$RC" -eq 0 ]
run_raw unsloth/unsloth:v0.1.999-rc1 other/unsloth:v1-beta
check "another image with the same tag shape is still flagged" flagged other/unsloth:v1-beta
run_raw unsloth/unsloth:1.0.0
check "a stale allowlist entry fails the check" bash -c '[ "$1" -eq 1 ] && grep -q "^STALE   unsloth/unsloth is in ALLOW_PRERELEASE" <<<"$2"' _ "$RC" "$OUT"
run_raw unsloth/unsloth:latest
check "unsloth:latest is still a mutable-tag failure" flagged unsloth/unsloth:latest

echo "Dockerfile base images (#290)"
# run_df <Dockerfile text>: the allowlisted compose image plus one Dockerfile
run_df() {
    local d="$WORK/c$((++N))"
    mkdir -p "$d/sub"
    printf 'services:\n  s1:\n    image: unsloth/unsloth:v0.1.924-beta\n' > "$d/compose.t.yml"
    printf '%s\n' "$1" > "$d/sub/Dockerfile"
    RC=0
    OUT=$(COMPOSE_DIR="$d" bash "$SCRIPT" --tags-only 2>&1) || RC=$?
}
run_df 'FROM python:latest'
check "a floating base image fails" bash -c '[ "$1" -eq 1 ] && grep -q "^FAIL    python:latest (mutable" <<<"$2"' _ "$RC" "$OUT"
run_df 'FROM --platform=linux/amd64 node'
check "an untagged base image after --platform fails" flagged node
run_df $'ARG GO_VERSION=1.24.8\nARG BASE=alpine\nFROM golang:${GO_VERSION}-bookworm AS build\nFROM build AS again\nFROM ${BASE}:${ALPINE_VERSION:-3.22.2}\nFROM scratch'
check "ARG defaults are substituted, stages and scratch skipped (exit 0)" [ "$RC" -eq 0 ]
run_df $'ARG TAG=nightly\nFROM x/y:${TAG}'
check "a floating tag set by an ARG default fails" flagged x/y:nightly
run_df $'FROM a/b:1.0.0 AS build\nFROM build'
check "a stage name is not treated as an untagged image" [ "$RC" -eq 0 ]
run_df 'FROM debian:bookworm-slim'
check "a codename Dockerfile base fails (#376)" bash -c '[ "$1" -eq 1 ] && grep -q "^FAIL    debian:bookworm-slim (codename" <<<"$2"' _ "$RC" "$OUT"

echo "the loadout-manager Dockerfile, outside the compose directory (#291)"
d="$WORK/lm"
mkdir -p "$d/docker" "$d/loadout-manager/.venv/pkg"
printf 'services:\n  s1:\n    image: unsloth/unsloth:v0.1.924-beta\n' > "$d/docker/compose.t.yml"
printf 'FROM python:latest\n' > "$d/loadout-manager/Dockerfile"
printf 'FROM vendored:latest\n' > "$d/loadout-manager/.venv/pkg/Dockerfile"
RC=0
OUT=$(COMPOSE_DIR="$d/docker" bash "$SCRIPT" --tags-only 2>&1) || RC=$?
check "its floating base image fails" bash -c '[ "$1" -eq 1 ] && grep -q "^FAIL    python:latest (mutable" <<<"$2"' _ "$RC" "$OUT"
check "Dockerfiles deeper in loadout-manager are not read" clean vendored:latest
check "the workflow runs when that Dockerfile changes" \
    [ "$(grep -c '"loadout-manager/Dockerfile\*"' "$REAL_ROOT/.github/workflows/compose-images.yml")" -eq 2 ]

echo "registry lookup of digest-pinned images (stub docker)"
# The stub knows one digest. Like a registry after the tag was republished,
# name:tag@digest fails verification (the tag now points elsewhere), while
# name@digest still resolves. Plain tags resolve.
GOOD=sha256:8e7dd5f9f526227c4601bce89aa40a66bf20783806841aeae1c826c067ea5526
BAD=sha256:0000000000000000000000000000000000000000000000000000000000000000
mkdir -p "$WORK/stubbin"
cat > "$WORK/stubbin/docker" <<STUB
#!/usr/bin/env bash
[ "\$1 \$2" = "manifest inspect" ] || exit 0
verbose=0; [ "\$3" = -v ] && { verbose=1; shift; }
amd='{"platform": {"architecture": "amd64", "os": "linux"}}'
arm='{"platform": {"architecture": "arm64", "os": "linux", "variant": "v8"}}'
none='{"platform": {"architecture": "unknown", "os": "unknown"}}'
name=\${3%@*}
case "\$3" in
    *@sha256:*) [[ "\${name##*/}" == *:* ]] && { echo "manifest verification failed for digest \${3#*@}" >&2; exit 1; } ;;
esac
case "\$3" in
    *@$GOOD)      echo "{\"manifests\": [\$amd, \$none, \$arm]}"; exit 0 ;;
    *@sha256:*)   echo "manifest unknown" >&2; exit 1 ;;
    arm/index:*)  echo "{\"manifests\": [\$arm, \$none]}"; exit 0 ;;
    # a single image: the platform is only in the -v output
    arm/single:*) if [ \$verbose = 1 ]; then echo "{\"Descriptor\": \$arm}"; else echo '{"config": {}}'; fi; exit 0 ;;
    amd/single:*) if [ \$verbose = 1 ]; then echo "{\"Descriptor\": \$amd}"; else echo '{"config": {}}'; fi; exit 0 ;;
    no/platform:*) echo '{}'; exit 0 ;;
    *)            echo "{\"manifests\": [\$amd]}"; exit 0 ;;
esac
STUB
chmod +x "$WORK/stubbin/docker"
run_registry() {
    local d="$WORK/c$((++N))" i=0 img
    mkdir -p "$d"
    { echo "services:"; for img in "$@" unsloth/unsloth:v0.1.924-beta; do i=$((i + 1)); printf '  s%d:\n    image: %s\n' "$i" "$img"; done; } > "$d/compose.t.yml"
    RC=0
    OUT=$(PATH="$WORK/stubbin:$PATH" COMPOSE_DIR="$d" bash "$SCRIPT" 2>&1) || RC=$?
}
run_registry "ubuntu/squid:7.2-26.04@$GOOD" "localhost:5000/team/app:1.2.3@$GOOD" caddy:2.11.9-alpine
check "a moved tag with a still-valid digest resolves (exit 0)" [ "$RC" -eq 0 ]
check "and is reported ok" grep -q "^ok      ubuntu/squid:7.2-26.04@$GOOD" <<<"$OUT"
check "a registry with a port keeps it in the lookup" grep -q "^ok      localhost:5000/team/app:1.2.3@$GOOD" <<<"$OUT"
run_registry "ubuntu/squid:7.2-26.04@$BAD"
check "a digest the registry does not have fails (exit 1)" \
    bash -c '[ "$1" -eq 1 ] && grep -q "^FAIL    ubuntu/squid:7.2-26.04@$2: manifest unknown" <<<"$3"' _ "$RC" "$BAD" "$OUT"

echo "architecture (the host is x86_64)"
run_registry amd/single:1.0 no/platform:1.0
check "an amd64 image passes, single-arch too (exit 0)" bash -c '[ "$1" -eq 0 ] && grep -q "^ok      amd/single:1.0" <<<"$2"' _ "$RC" "$OUT"
check "no readable platform is reported, not failed" grep -q "^unknown no/platform:1.0" <<<"$OUT"
run_registry arm/index:1.0 arm/single:1.0
check "arm64-only images fail (exit 1)" [ "$RC" -eq 1 ]
check "an index without amd64 is flagged" flagged arm/index:1.0
check "a single arm64 image is flagged" flagged arm/single:1.0

echo "the repository's own compose files"
RC=0
OUT=$(bash "$SCRIPT" --tags-only 2>&1) || RC=$?
check "pass the tag policy" [ "$RC" -eq 0 ]

echo "bad argument"
RC=0
OUT=$(bash "$SCRIPT" --nope 2>&1) || RC=$?
check "exit 2 with usage" bash -c '[ "$1" -eq 2 ] && grep -q usage <<<"$2"' _ "$RC" "$OUT"

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
