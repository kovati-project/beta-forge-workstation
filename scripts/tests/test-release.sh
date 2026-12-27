#!/usr/bin/env bash
# Test for scripts/release.sh (docs/releasing.md): the consistency check, bump,
# notes extraction, the changelog.d/ join and the local-only tag, run in throwaway
# git repos. Nothing is pushed and nothing touches the real repo's files or tags.
# The last check runs `release.sh check` on the real tree, so a half-bumped
# release fails CI.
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

echo "changelog.d"
C="$WORK/cl"
mkdir -p "$C/ui" "$C/scripts" "$C/changelog.d"
cp "$R/ui/package.json" "$R/ui/package-lock.json" "$C/ui/"
cp "$R/VERSION" "$C/"
cp "$REAL_ROOT/scripts/release.sh" "$C/scripts/"
echo "how to" > "$C/changelog.d/README.md"
CL="env RELEASE_ROOT=$C bash $C/scripts/release.sh"
# an existing entry, a heading with no blank line before it, links at the end
changelog_start() {
    cat > "$C/CHANGELOG.md" <<'C'
# Changelog

## [Unreleased]

### Changed

- old change
### Added

- old addition

### Upgrade notes

- old note

## [1.3.0] - 2026-01-03

### Changed

- released

[Unreleased]: https://example.invalid/compare/v1.3.0...HEAD
C
}
entry() { printf '%s\n' "${@:2}" > "$C/changelog.d/$1"; }
same() { diff <(printf '%s\n' "${@:2}") "$1"; }
left() { ls "$C/changelog.d"; }

changelog_start; cp "$C/CHANGELOG.md" "$WORK/before.md"
check "nothing to join is not an error" $CL changelog
check "nothing to join changes nothing" cmp "$WORK/before.md" "$C/CHANGELOG.md"

entry b.changed.md "- change b"
entry a.changed.md "- change a" "  second line" "" "  second paragraph" ""
entry z.added.md "- addition z"
entry m.security.md "- security m"
entry m.fixed.md "- fix m"
entry o.operations-scripts.md "- ops o"
chmod 644 "$C/CHANGELOG.md"
check "check accepts good entries" $CL check
check_not "check --release refuses them" $CL check --release
check "join" $CL changelog
check "bullets are added to existing groups and missing ones are created in order" same "$C/CHANGELOG.md" \
    "# Changelog" "" "## [Unreleased]" "" \
    "### Security" "" "- security m" "" \
    "### Changed" "" "- old change" "- change a" "  second line" "" "  second paragraph" "- change b" \
    "### Added" "" "- old addition" "- addition z" "" \
    "### Fixed" "" "- fix m" "" \
    "### Operations / Scripts" "" "- ops o" "" \
    "### Upgrade notes" "" "- old note" "" \
    "## [1.3.0] - 2026-01-03" "" "### Changed" "" "- released" "" \
    "[Unreleased]: https://example.invalid/compare/v1.3.0...HEAD"
check "the joined files are removed, the README stays" test "$(left)" = README.md
check "the file mode is kept" test "$(stat -c %a "$C/CHANGELOG.md")" = 644
cp "$C/CHANGELOG.md" "$WORK/joined.md"
check "a second join succeeds" $CL changelog
check "a second join changes nothing" cmp "$WORK/joined.md" "$C/CHANGELOG.md"
check "check --release passes afterwards" $CL check --release

printf '# Changelog\n\n## [1.3.0] - 2026-01-03\n\n- released\n' > "$C/CHANGELOG.md"
entry n.monitoring.md "- monitor n"
entry n.upgrade-notes.md "- note n"
check "join without an [Unreleased] section" $CL changelog
check "the section is created above the newest release" same "$C/CHANGELOG.md" \
    "# Changelog" "" "## [Unreleased]" "" "### Monitoring" "" "- monitor n" "" \
    "### Upgrade notes" "" "- note n" "" "## [1.3.0] - 2026-01-03" "" "- released"
check "the version check still reads the newest release" $CL check

printf '## [Unreleased]\n\n[Unreleased]: https://example.invalid/\n' > "$C/CHANGELOG.md"
entry e.fixed.md "- fix e"
check "join into an empty section" $CL changelog
check "the link references stay below" same "$C/CHANGELOG.md" \
    "## [Unreleased]" "" "### Fixed" "" "- fix e" "" "[Unreleased]: https://example.invalid/"

printf '## [Unreleased]\n\n### Fixed\n\n- one\n\n### Fixed\n\n- two\n' > "$C/CHANGELOG.md"
entry e.fixed.md "- fix e"
check "join where a group is there twice" $CL changelog
check "the entry goes to the first of them" same "$C/CHANGELOG.md" \
    "## [Unreleased]" "" "### Fixed" "" "- one" "- fix e" "" "### Fixed" "" "- two"

changelog_start; cp "$C/CHANGELOG.md" "$WORK/before.md"
# bad NAME REASON CONTENT: a good entry beside it must not be joined either
bad() {
    entry good.changed.md "- good"
    printf '%b' "$3" > "$C/changelog.d/$1"
    $CL changelog > "$WORK/bad.log" 2>&1; local rc=$?
    check "$1 ($2): join fails" test "$rc" -ne 0
    check "$1 ($2): names the file and the reason" grep -qF "changelog.d/$1: " "$WORK/bad.log"
    check "$1 ($2): says why" grep -qF "$2" "$WORK/bad.log"
    check "$1 ($2): CHANGELOG.md untouched" cmp "$WORK/before.md" "$C/CHANGELOG.md"
    check "$1 ($2): files kept" test -f "$C/changelog.d/good.changed.md" -a -f "$C/changelog.d/$1"
    check_not "$1 ($2): check fails too" $CL check
    rm "$C/changelog.d/$1" "$C/changelog.d/good.changed.md"
}
bad x.improved.md "unknown group" '- x\n'
bad x.md "not <topic>.<group>.md" '- x\n'
bad "x.security added.md" "unknown group" '- x\n'
bad "x y.changed.md" "not <topic>.<group>.md" '- x\n'
bad .x.changed.md "not <topic>.<group>.md" '- x\n'
bad -x.changed.md "not <topic>.<group>.md" '- x\n'
bad x.changed.txt "not <topic>.<group>.md" '- x\n'
bad x.changed.md "empty" ''
bad x.changed.md "empty" '\n  \n'
bad x.changed.md 'does not start with "- "' 'x\n'
bad x.changed.md 'does not start with "- "' '\n- x\n'
bad x.changed.md "heading" '- x\n\n### Added\n\n- y\n'
bad x.changed.md "conflict marker" '- x\n<<<<<<< HEAD\n- y\n=======\n- z\n>>>>>>> other\n'
bad x.changed.md "neither" '- x\nnot indented\n'
bad x.changed.md "CRLF" '- x\r\n'

entry left.fixed.md "- left over"
git -C "$C" init -q
git -C "$C" -c user.name=t -c user.email=t@example.invalid add -A
git -C "$C" -c user.name=t -c user.email=t@example.invalid commit -q -m init
tag_cl() { env GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid RELEASE_ROOT="$C" bash "$C/scripts/release.sh" tag; }
tag_cl > "$WORK/tag.log" 2>&1
check "tag refuses while an entry is left" test $? -ne 0
check "and names it" grep -qF "changelog.d/left.fixed.md" "$WORK/tag.log"
check_not "no tag was made" git -C "$C" rev-parse -q --verify refs/tags/v1.3.0

echo "merging"
g() { git -C "$C" -c user.name=t -c user.email=t@example.invalid "$@"; }
base=$(git -C "$C" symbolic-ref --short HEAD)
for b in one two; do
    g switch -q -c "$b" "$base"; entry "$b.changed.md" "- from $b"; g add -A; g commit -q -m "$b"
done
g switch -q -c direct "$base"
sed -i 's/^- old change$/- old change\n- edited directly/' "$C/CHANGELOG.md"
g commit -q -a -m direct
g switch -q "$base"
for b in one direct two; do
    check "branch $b merges without a conflict" g merge -q --no-edit "$b"
done
check "join after the merges" $CL changelog
check "every entry is in CHANGELOG.md" test "$(grep -cE '^- (from one|from two|edited directly|left over)$' "$C/CHANGELOG.md")" = 4

echo "the real tree"
check "VERSION, package.json, lockfile and CHANGELOG agree" bash "$REAL_ROOT/scripts/release.sh" check

echo
echo "$PASSES passed, $FAILS failed"
[[ $FAILS -eq 0 ]]
