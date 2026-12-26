#!/usr/bin/env bash
# Release helper (docs/releasing.md). Local only: it edits files in the repo and
# can create a local tag. It never pushes, never talks to GitHub, never deploys.
#
# Usage (-h or --help anywhere prints this text and does nothing else):
#   scripts/release.sh check [--release]
#                                      VERSION, ui/package.json, ui/package-lock.json
#                                      and the newest CHANGELOG entry must agree, and
#                                      the files in changelog.d/ must be well formed;
#                                      with --release there must be none left
#   scripts/release.sh bump X.Y.Z      write X.Y.Z to VERSION, package.json and the
#                                      lockfile (then write the CHANGELOG entry)
#   scripts/release.sh changelog       move the entries in changelog.d/ into the
#                                      [Unreleased] section of CHANGELOG.md
#   scripts/release.sh notes [X.Y.Z]   print that CHANGELOG section (default: VERSION);
#                                      .github/workflows/release.yml uses this
#   scripts/release.sh tag             after `check --release`, create the annotated
#                                      tag vX.Y.Z on HEAD, locally. Push it yourself.
#
# RELEASE_ROOT overrides the repository root (the stub test uses a temp copy).

set -euo pipefail

usage() { sed -n '2,/^set /{/^#/p}' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
usage_error() { echo "release.sh: $*" >&2; usage >&2; exit 2; }

# All arguments are checked before anything runs: `tag --help` must not tag.
for arg in "$@"; do
    case "$arg" in -h|--help) usage; exit 0 ;; esac
done
case "${1:-}" in
    check)         max=2; [[ $# -lt 2 || "$2" == --release ]] || usage_error "unknown argument: $2" ;;
    bump|notes)    max=2; [[ "${2-}" != -* ]] || usage_error "unknown argument: $2" ;;
    changelog|tag) max=1 ;;
    "")            usage >&2; exit 2 ;;
    *)             usage_error "unknown command: $1" ;;
esac
[ $# -le "$max" ] || usage_error "unknown argument: ${*:max+1:1}"

ROOT="${RELEASE_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SEMVER='^[0-9]+\.[0-9]+\.[0-9]+$'
# changelog.d/<topic>.<group>.md: group -> "### " heading, in the order of CHANGELOG.md
GROUPS_IN_ORDER=(security added changed removed fixed docs operations-scripts monitoring upgrade-notes)
HEADINGS=(Security Added Changed Removed Fixed Docs "Operations / Scripts" Monitoring "Upgrade notes")

die() { echo "release.sh: $*" >&2; exit 1; }

file_version() { [[ -f "$ROOT/VERSION" ]] || die "VERSION is missing"; tr -d '[:space:]' < "$ROOT/VERSION"; }

# First "version" at the given indent of a package(-lock).json
json_version() { # file indent-regex
    sed -n "s/^$2\"version\": \"\([^\"]*\)\".*/\1/p" "$1" | head -1
}

changelog_top() {
    sed -n 's/^## \[\([0-9][0-9.]*\)\].*/\1/p' "$ROOT/CHANGELOG.md" | head -1
}

# Everything in changelog.d/ but its README, in C order. Of the hidden files only
# the *.md: fragment_problem refuses those, so that no entry is overlooked.
list_fragments() {
    local LC_ALL=C f
    FRAGMENTS=()
    for f in "$ROOT"/changelog.d/* "$ROOT"/changelog.d/.*.md; do
        [[ -e "$f" || -L "$f" ]] || continue          # nothing matched
        [[ "${f##*/}" == README.md ]] || FRAGMENTS+=("$f")
    done
}

# Why this file cannot go into CHANGELOG.md; prints nothing when it can.
fragment_problem() {
    local name=${1##*/} group g known=
    group=${name%.md}; group=${group##*.}
    [[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*\.[^.]+\.md$ ]] \
        || { echo "the name is not <topic>.<group>.md (letters, digits, '.', '_' and '-')"; return; }
    for g in "${GROUPS_IN_ORDER[@]}"; do [[ "$g" != "$group" ]] || known=1; done
    [[ -n "$known" ]] || { echo "unknown group '$group' (one of: ${GROUPS_IN_ORDER[*]})"; return; }
    [[ -f "$1" ]] || { echo "not a file"; return; }
    grep -q '[^[:space:]]' "$1" || { echo "empty"; return; }
    awk '
        function bad(why) { print "line " NR ": " why; exit }
        /\r/                                    { bad("CRLF line ending") }
        /^(<<<<<<<|=======|>>>>>>>|\|\|\|\|\|\|\|)/ { bad("conflict marker") }
        /^#+([ \t]|$)/                          { bad("heading (the group comes from the file name)") }
        NR == 1 && !/^- /                       { bad("does not start with \"- \"") }
        !/^(- |[ \t]|$)/                        { bad("neither a \"- \" bullet nor indented") }' "$1"
}

check_fragments() {
    local f why bad=0
    list_fragments
    for f in "${FRAGMENTS[@]}"; do
        why=$(fragment_problem "$f")
        [[ -z "$why" ]] || { echo "  bad entry: ${f#"$ROOT"/}: $why" >&2; bad=1; }
    done
    return $bad
}

# stdin: CHANGELOG.md; stdout: the same with the bullets of file $2 at the end of
# the first "### $1" of [Unreleased]. A missing group or section is created.
insert_bullets() {
    awk -v want="$1" -v block="$2" -v order="$(IFS='|'; echo "${HEADINGS[*]}")" '
        function title(s) { sub(/^### /, "", s); sub(/[ \t]+$/, "", s); return s }
        function blank(i) { return line[i] ~ /^[ \t]*$/ }
        function add(s)   { extra[++m] = s }
        function bullets(  s) { while ((getline s < block) > 0) add(s) }
        { line[NR] = $0 }
        END {
            k = split(order, o, "|")
            for (i = 1; i <= k; i++) rank[o[i]] = i
            for (i = 1; i <= NR && !u; i++) if (line[i] ~ /^## \[Unreleased\]/) u = i
            if (!u) {                           # new section above the newest release
                for (i = 1; i <= NR && line[i] !~ /^(## |\[[^]]+\]: )/; i++) ;
                at = i - 1
                if (at && !blank(at)) add("")
                add("## [Unreleased]"); add(""); add("### " want); add(""); bullets()
                if (at < NR) add("")
            } else {
                for (e = u + 1; e <= NR && line[e] !~ /^(## |\[[^]]+\]: )/; e++) ;
                for (i = u + 1; i < e && !h; i++) if (line[i] ~ /^### / && title(line[i]) == want) h = i
                if (h) {
                    for (i = h + 1; i < e && line[i] !~ /^### /; i++) ;
                    for (at = i - 1; blank(at); at--) ;
                    if (at == h) add("")
                    bullets()
                    if (at == h && at < NR && !blank(at + 1)) add("")
                } else {
                    for (i = u + 1; i < e && !p; i++)
                        if (line[i] ~ /^### / && rank[title(line[i])] > rank[want]) p = i
                    if (p) {                    # before the first later group
                        at = p - 1
                        if (!blank(at)) add("")
                        add("### " want); add(""); bullets(); add("")
                    } else {                    # at the end of the section
                        for (at = e - 1; blank(at); at--) ;
                        add(""); add("### " want); add(""); bullets()
                        if (at < NR && !blank(at + 1)) add("")
                    }
                }
            }
            for (i = 0; i <= NR; i++) {
                if (i) print line[i]
                if (i == at) for (j = 1; j <= m; j++) print extra[j]
            }
        }'
}

cmd_changelog() {
    local i f work
    [[ -f "$ROOT/CHANGELOG.md" ]] || die "CHANGELOG.md is missing"
    check_fragments || die "nothing was changed"
    [[ ${#FRAGMENTS[@]} -gt 0 ]] || { echo "changelog.d has no entries; CHANGELOG.md is unchanged"; return; }
    work=$(mktemp -d)
    # shellcheck disable=SC2064  # expand now: work is local
    trap "rm -rf '$work'" EXIT
    cp "$ROOT/CHANGELOG.md" "$work/log"
    for i in "${!GROUPS_IN_ORDER[@]}"; do
        : > "$work/block"
        for f in "${FRAGMENTS[@]}"; do
            [[ "$f" == *".${GROUPS_IN_ORDER[i]}.md" ]] || continue
            # without blank lines at the end of the file
            awk '/^[ \t]*$/ { held = held $0 "\n"; next } { printf "%s", held; held = ""; print }' "$f" >> "$work/block"
        done
        [[ -s "$work/block" ]] || continue
        insert_bullets "${HEADINGS[i]}" "$work/block" < "$work/log" > "$work/next"
        mv "$work/next" "$work/log"
    done
    cp -p "$ROOT/CHANGELOG.md" "$ROOT/CHANGELOG.md.tmp"    # keeps the file mode
    cat "$work/log" > "$ROOT/CHANGELOG.md.tmp"
    mv "$ROOT/CHANGELOG.md.tmp" "$ROOT/CHANGELOG.md"
    rm -- "${FRAGMENTS[@]}"
    for f in "${FRAGMENTS[@]}"; do echo "joined ${f#"$ROOT"/}"; done
}

cmd_check() {
    local release=${1:-} v bad=0 pkg lock lockpkg top
    [[ -z "$release" || "$release" == --release ]] || die "usage: release.sh check [--release]"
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
    check_fragments || bad=1
    if [[ -n "$release" && ${#FRAGMENTS[@]} -gt 0 ]]; then
        echo "  not in CHANGELOG.md yet (release.sh changelog):" >&2
        printf '    %s\n' "${FRAGMENTS[@]#"$ROOT"/}" >&2
        bad=1
    fi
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
    echo "next: scripts/release.sh changelog, head its entries '## [$new] - $(date +%F)' in CHANGELOG.md,"
    echo "      then: scripts/release.sh check --release"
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
    cmd_check --release
    local v tag
    v=$(file_version); tag="v$v"
    git -C "$ROOT" rev-parse -q --verify "refs/tags/$tag" >/dev/null && die "tag $tag already exists"
    [[ -z "$(git -C "$ROOT" status --porcelain --untracked-files=no)" ]] || die "uncommitted changes; commit or stash first"
    git -C "$ROOT" tag -a "$tag" -m "Release $v"
    echo "created local tag $tag on $(git -C "$ROOT" rev-parse --short HEAD)"
    echo "push it when ready: git push origin $tag"
}

case "${1:-}" in
    check) shift; cmd_check "$@" ;;
    changelog) cmd_changelog ;;
    bump)  shift; cmd_bump "$@" ;;
    notes) shift; cmd_notes "$@" ;;
    tag)   cmd_tag ;;
esac
