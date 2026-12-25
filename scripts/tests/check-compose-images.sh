#!/bin/bash
# Check that every image referenced in docker/compose.*.yml can still be pulled.
#
# Images are resolved with `docker manifest inspect` (registry metadata only,
# nothing is downloaded). ${VAR:-default} references are resolved to their
# default. Services with a build: key (loadout-manager, minio, the MCP servers)
# are built locally rather than pulled, so their images are skipped; the base
# images their Dockerfiles start FROM (every Dockerfile under COMPOSE_DIR, and
# those of ../loadout-manager, the one build context outside it) are checked
# instead, with ARG defaults substituted (#290). FROM scratch and FROM an earlier
# build stage are not images and are skipped.
#
# An image must have a linux/amd64 build: the workstation is x86_64, and a registry can
# replace a multi-arch tag with an arm64-only one (ghcr.io/goauthentik/server:2025.2.4).
# Such a tag still resolves, and the container then dies with "exec format error".
#
# KNOWN_BROKEN lists images with an open issue. They are reported, not failed,
# and the check fails if one of them starts resolving again so the list cannot
# go stale.
#
# Images with no tag, :latest, :main, a latest-*/*-latest tag or another floating
# channel name (master, develop, dev, nightly, edge, stable, ...) fail (#135);
# built images such as loadout-manager:latest are exempt, and so is anything
# pinned by digest (@sha256:...).
#
# A tag with no digit at all is a name, not a release: a distribution codename
# (debian:bookworm-slim, ubuntu:noble) or a bare variant (alpine, slim) moves to
# every new snapshot of that release, so it fails too (#376). Pin a dated or
# versioned tag instead (debian:bookworm-20261218-slim, golang:1.24.8-bookworm).
#
# Pre-release tags (-rc, -alpha, -beta, -pre, -preview, -dev, -nightly,
# -snapshot, -canary, -edge, -unstable, 1.2rc1) and bare dated build tags
# (20261129, 2026-11-29, nightly-20261129) fail too: a stateful service should
# not float onto an unfinished build. An intentional one is listed in
# ALLOW_PRERELEASE under its image name WITHOUT the tag, with the reason, so a
# version bump of the same image needs no edit. The check fails if an entry no
# longer matches anything, so the list cannot go stale. A dated tag that also
# carries a version or a commit (2026.11.28-d96f0ec9b, 2026.10.28-auth) is a
# pin, not a rolling tag, and passes.
#
# Usage: bash scripts/tests/check-compose-images.sh [--tags-only]
#        --tags-only: only the tag policy above (no registry access, fast)
#        COMPOSE_DIR=<dir>  read docker/compose.*.yml from there (the offline test)
# Exit:  0 all resolve (or known broken), 1 a new unresolvable image, a bad tag
#        or a stale KNOWN_BROKEN / ALLOW_PRERELEASE entry

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
COMPOSE_DIR="${COMPOSE_DIR:-$REPO_ROOT/docker}"

TAGS_ONLY=0
case "${1:-}" in
    "")          ;;
    --tags-only) TAGS_ONLY=1 ;;
    *)           echo "usage: bash $0 [--tags-only]" >&2; exit 2 ;;
esac

declare -A KNOWN_BROKEN=(
)

# image name (no tag) -> why a pre-release or dated tag is intentional
declare -A ALLOW_PRERELEASE=(
    ["unsloth/unsloth"]="Unsloth Studio is only versioned as exact v0.1.N-beta releases (#95); pinned, not floating"
)

# One "<built> <image>" line per service; built=1 when the service also has a
# build: key. Services sit at two-space indent under `services:`, keys at four.
list_images() {
    awk '
        function flush() { if (img != "") print built, img; img = ""; built = 0 }
        /^[^ #]/      { flush(); in_svc = ($0 ~ /^services:/); next }
        !in_svc       { next }
        /^  [^ #]/    { flush(); next }
        /^    build:/ { built = 1 }
        /^    image:/ { img = $0; sub(/^    image:[ \t]*/, "", img) }
        END           { flush() }
    ' "$COMPOSE_DIR"/compose.*.yml \
        | sed -E 's/["'"'"']//g; s/\s+#.*$//' \
        | sed -E 's/\$\{[A-Za-z_][A-Za-z0-9_]*:-([^}]*)\}/\1/g'
}
# NUL-separated paths of the Dockerfiles to read. loadout-manager is not searched
# below its top level: a .venv or node_modules there is not ours to check.
list_dockerfiles() {
    local names=( \( -name Dockerfile -o -name 'Dockerfile.*' -o -name '*.Dockerfile' \) )
    find "$COMPOSE_DIR" -type f "${names[@]}" -print0
    if [ -d "$COMPOSE_DIR/../loadout-manager" ]; then
        find "$COMPOSE_DIR/../loadout-manager" -maxdepth 1 -type f "${names[@]}" -print0
    fi
}
# One image per FROM line of every listed Dockerfile. ${ARG} and
# ${ARG:-x} are replaced with the ARG's default from the same file; stage names
# (FROM x AS build ... FROM build) and scratch are not images.
list_base_images() {
    local f
    while IFS= read -r -d '' f; do
        awk '
            { sub(/\r$/, "") }
            toupper($1) == "ARG" && $2 ~ /=/ {
                split($2, kv, "="); v = substr($2, length(kv[1]) + 2)
                gsub(/["'"'"']/, "", v); arg[kv[1]] = v; next
            }
            toupper($1) == "FROM" {
                i = 2; while ($i ~ /^--/) i++
                img = $i
                while (match(img, /\$\{[A-Za-z_][A-Za-z0-9_]*(:-[^}]*)?\}/)) {
                    ref = substr(img, RSTART + 2, RLENGTH - 3); name = ref; def = ""
                    if (index(ref, ":-")) { name = substr(ref, 1, index(ref, ":-") - 1); def = substr(ref, index(ref, ":-") + 2) }
                    val = (name in arg) ? arg[name] : def
                    img = substr(img, 1, RSTART - 1) val substr(img, RSTART + RLENGTH)
                }
                if (tolower(img) != "scratch" && !(img in stage)) print img
                if (toupper($(i + 1)) == "AS") stage[$(i + 2)] = 1
            }
        ' "$f"
    done < <(list_dockerfiles)
}
mapfile -t BUILT < <(list_images | awk '$1 == 1 { print $2 }' | sort -u)
mapfile -t IMAGES < <({ list_images | awk '$1 == 0 { print $2 }'; list_base_images; } | sort -u)

# classify_tag <image>: prints "mutable", "codename", "prerelease" or "dated", or
# nothing when the tag is a pin. A digest pin is immutable whatever the tag says.
classify_tag() {
    local img=$1 name tag
    [[ "$img" == *@sha256:* ]] && return 0
    name="${img##*/}"
    tag="${name#*:}"
    if [ "$tag" = "$name" ]; then echo mutable; return 0; fi
    tag="${tag,,}"
    case "$tag" in
        latest|main|master|develop|dev|nightly|edge|stable|rolling|canary|unstable|next|head|trunk|latest-*|*-latest)
            echo mutable; return 0 ;;
    esac
    if [[ ! "$tag" =~ [0-9] ]]; then echo codename; return 0; fi
    local pre='(rc|alpha|beta|pre|preview|dev|nightly|snapshot|canary|edge|unstable)'
    local date='([0-9]{8}|[0-9]{4}[-.][0-9]{2}[-.][0-9]{2})'
    if [[ "$tag" =~ (^|[-_.])${pre}[0-9]*([-_.]|$) ]] || [[ "$tag" =~ [0-9](rc|alpha|beta)[0-9]*([-_.]|$) ]]; then
        echo prerelease; return 0
    fi
    if [[ "$tag" =~ ^v?${date}$ ]] || [[ "$tag" =~ ^(main|master|dev|develop|nightly|edge|stable)[-_]${date}$ ]]; then
        echo dated; return 0
    fi
}

# image_repo <image>: the image name without its tag or digest (registry port safe)
image_repo() {
    local img=${1%%@*} name
    name="${img##*/}"
    if [[ "$img" == */* ]]; then echo "${img%/*}/${name%%:*}"; else echo "${name%%:*}"; fi
}

# has_amd64 <image> <its manifest>: yes, no, or unknown when no platform can be read
# (a rate limit, or a manifest without one). A multi-arch index names its platforms;
# for a single image they take a second request (-v reads its config).
has_amd64() {
    local json=$2 platforms
    if ! grep -q '"platform"' <<<"$json"; then json=$(docker manifest inspect -v "$1" 2>/dev/null) || true; fi
    platforms=$(tr -d ' \t\n' <<<"$json" | grep -oE '"platform":\{[^}]*\}' | grep -v '"unknown"') || true
    if [ -z "$platforms" ]; then echo unknown
    elif grep -qE '"architecture":"amd64".*"os":"linux"|"os":"linux".*"architecture":"amd64"' <<<"$platforms"; then echo yes
    else echo no; fi
}

fail=0
declare -A ALLOW_USED=()
# Mutable tags (none, :latest, :main, latest-*, *-latest, floating channels) float
# under a stateful service and get pulled by `update-system.sh images` (#135).
# Pre-release and dated build tags are the same risk in a politer form.
for img in "${IMAGES[@]}"; do
    case "$(classify_tag "$img")" in
        mutable)
            echo "FAIL    $img (mutable tag; pin a released version, see docker/.env.example)"
            fail=1 ;;
        codename)
            echo "FAIL    $img (codename tag with no version or date; pin a dated or versioned tag, e.g. bookworm-YYYYMMDD-slim)"
            fail=1 ;;
        prerelease|dated)
            kind=$(classify_tag "$img")
            repo=$(image_repo "$img")
            if [ -n "${ALLOW_PRERELEASE[$repo]:-}" ]; then
                ALLOW_USED[$repo]=1
                echo "allow   $img ($kind tag, allowed: ${ALLOW_PRERELEASE[$repo]})"
            else
                echo "FAIL    $img ($kind tag; pin a stable release, or list $repo in ALLOW_PRERELEASE with the reason)"
                fail=1
            fi ;;
    esac
done
for repo in "${!ALLOW_PRERELEASE[@]}"; do
    [ -n "${ALLOW_USED[$repo]:-}" ] \
        || { echo "STALE   $repo is in ALLOW_PRERELEASE but no compose file uses it with a pre-release or dated tag"; fail=1; }
done
if [ "$TAGS_ONLY" = 1 ]; then
    [ "$fail" = 0 ] && echo "All compose image tags are pinned." || echo "Compose image tag problems found."
    exit $fail
fi
for img in "${BUILT[@]}"; do echo "skip    $img (built locally)"; done
for img in "${IMAGES[@]}"; do
    if [[ "$img" == *'$'* ]]; then echo "FAIL    $img (unresolved variable)"; fail=1; continue; fi

    # name:tag@sha256:... is pulled by the digest alone. `manifest inspect` on the
    # full reference fetches by tag and fails once the tag has moved on, though the
    # pinned digest still pulls, so look up name@digest instead.
    ref=$img
    if [[ "$img" == *@sha256:* ]]; then ref="$(image_repo "$img")@${img#*@}"; fi
    if out=$(docker manifest inspect "$ref" 2>&1); then
        arch=$(has_amd64 "$ref" "$out")
        if [ "$arch" = no ] && [ -n "${KNOWN_BROKEN[$img]:-}" ]; then
            echo "known   $img (${KNOWN_BROKEN[$img]})"
        elif [ "$arch" = no ]; then
            echo "FAIL    $img (no linux/amd64 image behind this tag)"
            fail=1
        elif [ "$arch" = unknown ]; then
            echo "unknown $img (resolves, but its architecture could not be read)"
        elif [ -n "${KNOWN_BROKEN[$img]:-}" ]; then
            echo "STALE   $img resolves again; remove it from KNOWN_BROKEN (${KNOWN_BROKEN[$img]})"
            fail=1
        else
            echo "ok      $img"
        fi
    elif [[ "$out" == *toomanyrequests* || "$out" == *"rate limit"* ]]; then
        # Docker Hub's anonymous limit, not a property of the image: don't fail
        echo "unknown $img (registry rate limit, not checked)"
    elif [ -n "${KNOWN_BROKEN[$img]:-}" ]; then
        echo "known   $img (${KNOWN_BROKEN[$img]})"
    else
        echo "FAIL    $img: $(echo "$out" | head -n1 | cut -c1-120)"
        fail=1
    fi
done

for img in "${!KNOWN_BROKEN[@]}"; do
    grep -qxF "$img" < <(printf '%s\n' "${IMAGES[@]}") \
        || { echo "STALE   $img is in KNOWN_BROKEN but no compose file uses it"; fail=1; }
done

[ "$fail" = 0 ] && echo "All compose images resolve." || echo "Unresolvable compose images found."
exit $fail
