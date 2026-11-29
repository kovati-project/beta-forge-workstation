#!/usr/bin/env bash
# Release helper (docs/releasing.md). Local only: it edits files in the repo and
# can create a local tag. It never pushes, never talks to GitHub, never deploys.
#
#   scripts/release.sh check           VERSION, ui/package.json, ui/package-lock.json
#                                      and the newest CHANGELOG entry must agree
#   scripts/release.sh bump X.Y.Z      write X.Y.Z to VERSION, package.json and the
#                                      lockfile (then write the CHANGELOG entry)
#   scripts/release.sh notes [X.Y.Z]   print that CHANGELOG section (default: VERSION);
#                                      .github/workflows/release.yml uses this
#   scripts/release.sh tag             after `check`, create the annotated tag vX.Y.Z
#                                      on HEAD, locally. Push it yourself.
#
# RELEASE_ROOT overrides the repository root (the stub test uses a temp copy).

set -euo pipefail

ROOT="${RELEASE_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SEMVER='^[0-9]+\.[0-9]+\.[0-9]+$'

die() { echo "release.sh: $*" >&2; exit 1; }

file_version() { [[ -f "$ROOT/VERSION" ]] || die "VERSION is missing"; tr -d '[:space:]' < "$ROOT/VERSION"; }

# First "version" at the given indent of a package(-lock).json
json_version() { # file indent-regex
    sed -n "s/^$2\"version\": \"\([^\"]*\)\".*/\1/p" "$1" | head -1
}

changelog_top() {
    sed -n 's/^## \[\([0-9][0-9.]*\)\].*/\1/p' "$ROOT/CHANGELOG.md" | head -1
}

cmd_check() {
    local v bad=0 pkg lock lockpkg top
    v=$(file_version)
    [[ "$v" =~ $SEMVER ]] || die "VERSION '$v' is not X.Y.Z"
    pkg=$(json_version "$ROOT/ui/package.json" '  ')
    lock=$(json_version "$ROOT/ui/package-lock.json" '  ')
    lockpkg=$(json_version "$ROOT/ui/package-lock.json" '      ')   # packages[""]
    top=$(changelog_top)
    echo "VERSION                      $v"
    echo "ui/package.json              ${pkg:-?}"
    echo "ui/package-lock.json         ${lock:-?} (packages[\"\"]: ${lockpkg:-?})"
    echo "CHANGELOG.md top entry       ${top:-?}"
    [[ "$pkg" == "$v" ]]     || { echo "  mismatch: ui/package.json" >&2; bad=1; }
    [[ "$lock" == "$v" ]]    || { echo "  mismatch: ui/package-lock.json version" >&2; bad=1; }
    [[ "$lockpkg" == "$v" ]] || { echo "  mismatch: ui/package-lock.json packages[\"\"]" >&2; bad=1; }
    [[ "$top" == "$v" ]]     || { echo "  mismatch: CHANGELOG.md top entry" >&2; bad=1; }
    [[ $bad -eq 0 ]] || exit 1
    echo "ok: all agree on $v"
}

cmd_bump() {
    local new=${1:-}
    [[ "$new" =~ $SEMVER ]] || die "usage: release.sh bump X.Y.Z"
    printf '%s\n' "$new" > "$ROOT/VERSION"
    sed -i "0,/^  \"version\": \"[^\"]*\"/s//  \"version\": \"$new\"/" "$ROOT/ui/package.json"
    # lockfile: the top-level version and the first 6-space one (packages[""])
    awk -v v="$new" '
        !a && /^  "version": "/      { sub(/"version": "[^"]*"/, "\"version\": \"" v "\""); a=1 }
        !b && /^      "version": "/  { sub(/"version": "[^"]*"/, "\"version\": \"" v "\""); b=1 }
        { print }' "$ROOT/ui/package-lock.json" > "$ROOT/ui/package-lock.json.tmp"
    mv "$ROOT/ui/package-lock.json.tmp" "$ROOT/ui/package-lock.json"
    echo "bumped VERSION, ui/package.json, ui/package-lock.json to $new"
    echo "next: add '## [$new] - $(date +%F)' to CHANGELOG.md, then: scripts/release.sh check"
}

cmd_notes() {
    local v=${1:-$(file_version)} out
    out=$(awk -v h="## [$v]" '
        index($0, h) == 1 { f = 1; next }
        f && /^## \[/     { exit }
        f && /^\[[^]]+\]: / { next }      # link references at the end of the file
        f                 { print }' "$ROOT/CHANGELOG.md" \
        | sed -e :a -e '/^[[:space:]]*$/{$d;N;ba' -e '}' | sed '/./,$!d')
    [[ -n "$out" ]] || die "CHANGELOG.md has no entry (or an empty one) for $v"
    printf '%s\n' "$out"
}

cmd_tag() {
    cmd_check
    local v tag
    v=$(file_version); tag="v$v"
    git -C "$ROOT" rev-parse -q --verify "refs/tags/$tag" >/dev/null && die "tag $tag already exists"
    [[ -z "$(git -C "$ROOT" status --porcelain --untracked-files=no)" ]] || die "uncommitted changes; commit or stash first"
    git -C "$ROOT" tag -a "$tag" -m "Release $v"
    echo "created local tag $tag on $(git -C "$ROOT" rev-parse --short HEAD)"
    echo "push it when ready: git push origin $tag"
}

case "${1:-}" in
    check) cmd_check ;;
    bump)  shift; cmd_bump "$@" ;;
    notes) shift; cmd_notes "$@" ;;
    tag)   cmd_tag ;;
    *)     sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
