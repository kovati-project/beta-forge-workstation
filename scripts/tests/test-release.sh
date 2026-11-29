#!/usr/bin/env bash
# Test for scripts/release.sh (docs/releasing.md): the consistency check, bump,
# notes extraction and the local-only tag, run in a throwaway git repo. Nothing
# is pushed and nothing touches the real repo's files or tags. The last check
# runs `release.sh check` on the real tree, so a half-bumped release fails CI.
#
# Usage: bash scripts/tests/test-release.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { local d=$1; shift; if "$@" >/dev/null 2>&1; then pass "$d"; else fail "$d"; fi; }
check_not() { local d=$1; shift; if "$@" >/dev/null 2>&1; then fail "$d"; else pass "$d"; fi; }

R="$WORK/repo"
mkdir -p "$R/ui" "$R/scripts"
cp "$REAL_ROOT/scripts/release.sh" "$R/scripts/"
cat > "$R/ui/package.json" <<'J'
{
  "name": "x",
  "version": "1.2.3",
  "dependencies": { "a": "^1" }
}
J
cat > "$R/ui/package-lock.json" <<'J'
{
  "name": "x",
  "version": "1.2.3",
  "packages": {
    "": {
      "name": "x",
      "version": "1.2.3",
      "dependencies": { "a": "^1" }
    },
    "node_modules/a": {
      "version": "1.0.0"
    }
  }
}
J
printf '1.2.3\n' > "$R/VERSION"
cat > "$R/CHANGELOG.md" <<'C'
# Changelog

## [Unreleased]

## [1.2.3] - 2026-01-02

### Added

- thing (#1)

### Fixed

- other (#2)

## [1.2.2] - 2026-01-01

- older

[Unreleased]: https://example.invalid/compare/v1.2.3...HEAD
[1.2.3]: https://example.invalid/releases/tag/v1.2.3
C
REL="env RELEASE_ROOT=$R bash $R/scripts/release.sh"

echo "check"
check "agreeing files pass" $REL check
printf '1.2.4\n' > "$R/VERSION"
check_not "VERSION ahead of the others fails" $REL check
printf '1.2.3\n' > "$R/VERSION"
sed -i 's/^  "version": "1.2.3"/  "version": "1.2.0"/' "$R/ui/package.json"
check_not "package.json mismatch fails" $REL check
sed -i 's/^  "version": "1.2.0"/  "version": "1.2.3"/' "$R/ui/package.json"
sed -i 's/^      "version": "1.2.3"/      "version": "1.1.0"/' "$R/ui/package-lock.json"
check_not "lockfile packages[\"\"] mismatch fails" $REL check
sed -i 's/^      "version": "1.1.0"/      "version": "1.2.3"/' "$R/ui/package-lock.json"
check "restored files pass again" $REL check
printf 'v1.2.3\n' > "$R/VERSION"
check_not "VERSION must be bare X.Y.Z" $REL check
printf '1.2.3\n' > "$R/VERSION"

echo "notes"
$REL notes > "$WORK/notes.md" 2>&1
check "notes has the section body" grep -q '^- thing (#1)$' "$WORK/notes.md"
check "notes includes every subsection" grep -q '^### Fixed$' "$WORK/notes.md"
check_not "notes stops at the next entry" grep -q 'older' "$WORK/notes.md"
check_not "notes drops the heading and link references" grep -qE '^## |example.invalid' "$WORK/notes.md"
check "notes can name an older version" $REL notes 1.2.2
check_not "notes for a missing version fails" $REL notes 9.9.9

echo "bump"
check_not "bump rejects a non-semver argument" $REL bump v2
check "bump 1.3.0" $REL bump 1.3.0
check "VERSION written" grep -qx '1.3.0' "$R/VERSION"
check "package.json written" grep -q '^  "version": "1.3.0",' "$R/ui/package.json"
check "lockfile top-level and root package written" test "$(grep -c '"version": "1.3.0"' "$R/ui/package-lock.json")" = 2
check "lockfile dependency versions untouched" grep -q '"version": "1.0.0"' "$R/ui/package-lock.json"
check_not "check fails until the CHANGELOG has the entry" $REL check

echo "tag"
sed -i 's/^## \[Unreleased\]$/## [Unreleased]\n\n## [1.3.0] - 2026-01-03\n\n- new/' "$R/CHANGELOG.md"
check "check passes after the CHANGELOG entry" $REL check
git -C "$R" init -q
git -C "$R" -c user.name=t -c user.email=t@example.invalid add -A
git -C "$R" -c user.name=t -c user.email=t@example.invalid commit -q -m init
check "tag creates an annotated local tag" env GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid RELEASE_ROOT="$R" bash "$R/scripts/release.sh" tag
check "tag is annotated v1.3.0" test "$(git -C "$R" cat-file -t v1.3.0)" = tag
check_not "tagging again refuses" env GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid RELEASE_ROOT="$R" bash "$R/scripts/release.sh" tag
check_not "no remote exists, nothing was pushed" git -C "$R" remote get-url origin

echo "the real tree"
check "VERSION, package.json, lockfile and CHANGELOG agree" bash "$REAL_ROOT/scripts/release.sh" check

echo
echo "$PASSES passed, $FAILS failed"
[[ $FAILS -eq 0 ]]
