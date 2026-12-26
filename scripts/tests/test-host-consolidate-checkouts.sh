#!/usr/bin/env bash
# Test harness for scripts/host-consolidate-checkouts.sh (#281): the report, the
# --apply archive-then-remove, --switch-main and its refusals.
#
# Everything is in a scratch directory: the canonical checkout is a throwaway
# git repo cloned from a local bare "origin" (WORKSTATION_REPO_DIR), the stale
# copies are scratch directories (STALE_CHECKOUTS), and HOME is scratch, so the
# archives land in $WORK/home/stale-checkouts. git, tar, du and find are the
# real ones on those scratch paths; docker is a stub, and sudo / systemctl are
# stubs that record a call and fail. Nothing touches /srv, /home or Docker.
#
# The "refuses to run as root" guard is checked only where an unprivileged user
# namespace is available (`unshare -r`); otherwise it is skipped and says so.
#
# Usage: bash scripts/tests/test-host-consolidate-checkouts.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SCRIPT="$ROOT/scripts/host-consolidate-checkouts.sh"
WORK="$(mktemp -d)" || exit 1
[[ -n "$WORK" && -d "$WORK" ]] || { echo "mktemp -d gave no directory" >&2; exit 1; }
# The script splits STALE_CHECKOUTS on whitespace: a scratch path with a space
# would name directories outside $WORK for it to archive and remove.
if [[ "$WORK" =~ [[:space:]] ]]; then
    echo "FAIL: the scratch directory '$WORK' contains whitespace; set TMPDIR to a path without any" >&2
    rm -rf "$WORK"
    exit 1
fi
trap 'rm -rf "$WORK"' EXIT

if [[ $EUID -eq 0 ]]; then
    echo "SKIP: run this test as a normal user (the script refuses root by design)"
    exit 0
fi

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; sed 's/^/       /' <<<"${OUT:-}" | tail -15; fi
}
says()   { grep -qF -- "$1" <<<"$OUT"; }
lacks()  { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()  { [[ "$RC" -eq "$1" ]]; }
log_lacks() { ! grep -Eq -- "$1" "$LOG"; }

# ── stubs ─────────────────────────────────────────────────────────────────────
# STUB_PS: lines "name working_dir" for `docker ps`; STUB_PS_FAIL=1: it fails.
# STUB_DIRS: what `docker inspect` answers, lines "/name state directory";
# STUB_INSPECT_FAIL=1: it fails, as when a container is removed in between.
# STUB_VOLUMES: what `docker volume inspect` answers, lines "name device";
# STUB_VOLUMES_FAIL=1: `docker volume ls` fails.
BIN="$WORK/bin"
LOG="$WORK/calls.log"
mkdir -p "$BIN"
cat > "$BIN/docker" <<EOF
#!/usr/bin/env bash
echo "docker \$*" >> "$LOG"
case "\$1" in
  ps)
    [ "\${STUB_PS_FAIL:-0}" = 1 ] && { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
    if [ "\$2" = -aq ]; then [ -z "\${STUB_DIRS:-}\${STUB_INSPECT_FAIL:-}" ] || echo 0123abcd; exit 0; fi
    [ -n "\${STUB_PS:-}" ] && printf '%s\n' "\$STUB_PS"
    exit 0 ;;
  inspect)
    [ -z "\${STUB_INSPECT_FAIL:-}" ] || { echo "Error: No such container: 0123abcd" >&2; exit 1; }
    printf '%s\n' "\$STUB_DIRS" ;;
  volume)
    [ -z "\${STUB_VOLUMES_FAIL:-}" ] || { echo "Error: volumes" >&2; exit 1; }
    [ -n "\${STUB_VOLUMES:-}" ] || exit 0
    if [ "\$2" = ls ]; then echo some-volume; else printf '%s\n' "\$STUB_VOLUMES"; fi ;;
  *) echo "stub docker: unhandled: \$*" >&2; exit 99 ;;
esac
EOF
for c in sudo systemctl; do
    printf '#!/usr/bin/env bash\necho "%s $*" >> "%s"\nexit 1\n' "$c" "$LOG" > "$BIN/$c"
done
chmod +x "$BIN"/*

# tar: the real one, unless STUB_TAR_FAIL=create (making the archive fails) or
# =verify (listing it back fails). Either must leave the copy in place.
REAL_TAR=$(command -v tar)
cat > "$BIN/tar" <<TAREOF
#!/usr/bin/env bash
case "\$1:\${STUB_TAR_FAIL:-}" in
  -czf:create) echo "tar: write error: No space left on device" >&2; exit 2 ;;
  -tzf:verify) echo "tar: Unexpected EOF in archive" >&2; exit 2 ;;
esac
exec "$REAL_TAR" "\$@"
TAREOF
chmod +x "$BIN/tar"

# A PATH without docker, for "docker not available": wrappers for what the
# script needs, nothing else.
NODOCKER="$WORK/nodocker"
mkdir -p "$NODOCKER"
for t in bash git sed awk grep du cut find readlink mkdir chmod tar gzip date basename dirname rm cat env realpath sort; do
    p=$(command -v "$t") || continue
    printf '#!%s\nexec %q "$@"\n' "$(command -v sh)" "$p" > "$NODOCKER/$t"
done
chmod +x "$NODOCKER"/*

# No system or user git settings (commit.gpgsign, hooks, ...) in the scratch repos.
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid \
    GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid
g() { git -c init.defaultBranch=main -c advice.detachedHead=false "$@" >/dev/null 2>&1; }

CANON="$WORK/srv/beta-workstation"
STALE1="$WORK/home/ai-workstation-project"
STALE2="$WORK/home/ai-workstation"
LINKED="$WORK/home/old-link"
LINK_TARGET="$WORK/elsewhere/kept"

# fresh <branch>: a new origin with main + feature, the canonical clone on
# <branch>, and the stale copies (one holding a docker/.env).
fresh() {
    rm -rf "${WORK:?}/srv" "${WORK:?}/home" "${WORK:?}/origin.git" "${WORK:?}/seed" "${WORK:?}/elsewhere"
    mkdir -p "$WORK/home" "$WORK/srv" "$WORK/elsewhere"
    g init "$WORK/seed"
    echo one > "$WORK/seed/README"
    g -C "$WORK/seed" add README
    g -C "$WORK/seed" commit -m "main one"
    g -C "$WORK/seed" branch feature
    g clone --bare "$WORK/seed" "$WORK/origin.git"
    g clone "$WORK/origin.git" "$CANON"
    g -C "$CANON" checkout "$1"
    # main moves on in origin: --switch-main must fast-forward to it.
    echo two > "$WORK/seed/README"
    g -C "$WORK/seed" commit -am "main two"
    g -C "$WORK/seed" push "$WORK/origin.git" main
    mkdir -p "$STALE1/docker" "$STALE2"
    echo "SECRET=x" > "$STALE1/docker/.env"
    echo old > "$STALE2/file"
    mkdir -p "$LINK_TARGET"
    echo keep > "$LINK_TARGET/file"
    ln -s "$LINK_TARGET" "$LINKED" 2>/dev/null || true
}

STALE_LIST="$STALE1 $STALE2 $WORK/home/never-existed"
run() { # run [VAR=value ...] -- [args]: sets OUT and RC
    local envs=()
    while [[ $# -gt 0 && "$1" != -- ]]; do envs+=("$1"); shift; done
    [[ "${1:-}" == -- ]] && shift
    : > "$LOG"
    OUT=$(cd "$WORK" && env HOME="$WORK/home" PATH="$BIN:$PATH" WORKSTATION_REPO_DIR="$CANON" \
        STALE_CHECKOUTS="$STALE_LIST" ${envs[@]+"${envs[@]}"} \
        timeout 60 bash "$SCRIPT" "$@" 2>&1 </dev/null)
    RC=$?
}

echo "host-consolidate-checkouts.sh: arguments"
fresh feature
run -- --help
check "--help exits 0"                             rc_is 0
check "--help prints the usage"                    says "--switch-main   # also put the checkout on main"
check "--help prints comments only, not code"      lacks "set -euo pipefail"
run -- -h
check "-h exits 0"                                 rc_is 0
run -- --frobnicate
check "an unknown option exits 2"                  rc_is 2
check "  and names it"                             says "unknown option: --frobnicate"
check "  before touching anything"                 [ -d "$STALE1" ]

echo "host-consolidate-checkouts.sh: canonical checkout missing"
run WORKSTATION_REPO_DIR="$WORK/nope" --
check "exits 1"                                    rc_is 1
check "says it is not a git checkout"              says "not a git checkout; stopping."
mkdir -p "$WORK/plain"
run WORKSTATION_REPO_DIR="$WORK/plain" -- --apply
check "a directory without .git: --apply exits 1"  rc_is 1
check "  and removes nothing"                      [ -d "$STALE1" ] && [ -d "$STALE2" ]

echo "host-consolidate-checkouts.sh: report (default)"
fresh feature
echo local > "$CANON/README"
echo junk > "$CANON/untracked.txt"
run STUB_PS="$(printf '%s\n' "webui $CANON/docker" "old-svc $STALE2/docker" "plain " \
    "share-svc /home/kasemo/share/src/beta-workstation/docker")" --
check "exits 0"                                    rc_is 0
check "shows the canonical checkout"               says "== Canonical checkout: $CANON"
check "shows its branch"                           says "branch:   feature"
check "shows its upstream"                         says "upstream: origin/feature"
check "lists modified tracked files"               says " M README"
check "lists untracked files as left alone"        says "?? untracked.txt"
check "lists each stale copy"                      says "$STALE1  ("
check "marks a missing one absent"                 says "$WORK/home/never-existed  (absent)"
check "lists a container from a stale directory"   says "old-svc $STALE2/docker"
check "not one from the canonical checkout"        lacks "webui $CANON"
check "not one without a compose directory"        lacks "plain"
check "not one from the share path of the checkout" lacks "share-svc"
check "says it is a report only"                   says "Report only. Re-run with --apply"
check "stale copies kept"                          [ -d "$STALE1" ] && [ -d "$STALE2" ]
check "no archive directory made"                  [ ! -e "$WORK/home/stale-checkouts" ]
check "the branch is unchanged"                    [ "$(git -C "$CANON" rev-parse --abbrev-ref HEAD)" = feature ]
check "the local change is kept"                   grep -qx local "$CANON/README"
check "no sudo or systemctl"                       log_lacks '^(sudo|systemctl) '

run STUB_PS="nothing-here " --
check "no container elsewhere: says none"          says "none"
run STUB_PS_FAIL=1 --
check "docker ps failing is reported, not fatal"   says "docker ps failed: Cannot connect"
check "  exit 0"                                   rc_is 0
OUT=$(cd "$WORK" && env -i HOME="$WORK/home" PATH="$NODOCKER" WORKSTATION_REPO_DIR="$CANON" \
    STALE_CHECKOUTS="$STALE_LIST" "$(command -v bash)" "$SCRIPT" 2>&1 </dev/null)
RC=$?
check "docker missing: says so"                    says "docker not available"
check "  exit 0"                                   rc_is 0

echo "host-consolidate-checkouts.sh: --apply"
fresh feature
HAVE_LINK=false
[[ -L "$LINKED" ]] && HAVE_LINK=true
STALE_LIST="$STALE1 $STALE2 $WORK/home/never-existed $LINKED $CANON/."
run -- --apply
check "exits 0"                                    rc_is 0
check "says Done"                                  says "Done."
ARCH="$WORK/home/stale-checkouts"
A1=$(find "$ARCH" -name 'ai-workstation-project-*.tar.gz' 2>/dev/null | head -1)
A2=$(find "$ARCH" -name 'ai-workstation-[0-9]*.tar.gz' 2>/dev/null | head -1)
check "archives the first copy"                    [ -n "$A1" ]
check "archives the second copy"                   [ -n "$A2" ]
check "the archive holds the copy's docker/.env"   bash -c 'tar -tzf "$1" | grep -qx "ai-workstation-project/docker/.env"' _ "$A1"
check "the archive restores the content"           bash -c 'mkdir -p "$2" && tar -xzf "$1" -C "$2" && grep -qx old "$2/ai-workstation/file"' _ "$A2" "$WORK/restore"
check "removes the stale copies"                   [ ! -e "$STALE1" ] && [ ! -e "$STALE2" ]
check "skips the canonical checkout listed as stale" says "is the canonical checkout; skipping"
check "the canonical checkout is kept"             [ -d "$CANON/.git" ]
check "the branch is unchanged without --switch-main" [ "$(git -C "$CANON" rev-parse --abbrev-ref HEAD)" = feature ]
if [[ "$(uname -s)" == Linux ]]; then
    check "the archive directory is mode 700"      [ "$(stat -c %a "$ARCH")" = 700 ]
    check "the archive is mode 600"                [ "$(stat -c %a "$A1")" = 600 ]
else
    echo "  skip modes (not Linux)"
fi
if $HAVE_LINK; then
    check "a symlinked copy: only the link goes"   says "is a symlink; removing the link only"
    check "  the link is gone"                     [ ! -L "$LINKED" ]
    check "  its target is kept"                   grep -qx keep "$LINK_TARGET/file"
else
    echo "  skip symlink case (ln -s made no symlink here)"
fi
check "no sudo or systemctl"                       log_lacks '^(sudo|systemctl) '

echo "host-consolidate-checkouts.sh: copies that containers use"
STALE_LIST="$STALE1 $STALE2/"
fresh feature
USED="$(printf '%s\n' "/web running $STALE1/configs/web dir" "/web running $STALE1/docker" "/old exited $STALE1" \
    "/other running $STALE2-new/docker" "/exporter running /" "/ok running $CANON/docker")"
run STUB_DIRS="$USED" --
check "report: exits 0"                            rc_is 0
check "report: lists the copy that is used"        says "$STALE1:"
check "  by a running container, once"             [ "$(grep -c '^     web (running)$' <<<"$OUT")" -eq 1 ]
check "  by a stopped one too"                     says "     old (exited)"
check "  not the copy that isn't"                  lacks "$STALE2:"
run STUB_DIRS="$USED" -- --apply
check "--apply: exits 1"                           rc_is 1
check "  keeps that copy"                          [ -f "$STALE1/docker/.env" ]
check "  and says so"                              says "keeping $STALE1: in use"
check "  and lists who, with what to do"           says "     old (exited)"
check "  and that it is not finished"              says "Not finished: 1 stale copy(s) kept"
check "  makes no archive of it"                   [ -z "$(find "$WORK/home/stale-checkouts" -name 'ai-workstation-project-*')" ]
check "  removes the other copy"                   [ ! -e "$STALE2" ]
check "  does not say Done"                        lacks "Done."
if $HAVE_LINK; then
    fresh feature
    ln -s "$STALE1" "$WORK/home/way-in"
    run STUB_DIRS="/web running $WORK/home/way-in/docker" -- --apply
    check "a mount through a link: the copy is kept" [ -f "$STALE1/docker/.env" ]
    run STUB_DIRS="/web running $WORK/home/way-in/not/there/yet" -- --apply
    check "  also when the folders below it are missing" [ -f "$STALE1/docker/.env" ]
    ln -s "$WORK/elsewhere" "$STALE1/inner"
    run STUB_DIRS="/web running $WORK/home/way-in/inner/kept" -- --apply
    check "  and when it goes on through a link in the copy" [ -f "$STALE1/docker/.env" ]
    # A link to a link: the one in the middle is needed too.
    ln -s "$STALE1/inner" "$WORK/home/way-further"
    run STUB_DIRS="/web running $WORK/home/way-further" -- --apply
    check "  and when a link leads out through a link in the copy" [ -f "$STALE1/docker/.env" ]
    ln -s "$LINKED" "$WORK/home/link-to-link"
    STALE_LIST="$LINKED"
    run STUB_DIRS="/web running $WORK/home/link-to-link/docker" -- --apply
    check "a link that another link needs is kept" [ -L "$LINKED" ]
    ln -s loop "$WORK/home/loop"
    run STUB_DIRS="/web running $WORK/home/loop/docker" -- --apply
    check "a link loop: nothing is removed"        [ "$RC" -eq 1 -a -L "$LINKED" ]
    mkdir -p "$WORK/elsewhere/project" "$WORK/home/project"
    STALE_LIST="$LINKED/../project"
    run -- --apply
    check "an entry with .. after a link means what the shell means" \
        [ ! -e "$WORK/elsewhere/project" -a -d "$WORK/home/project" ]
    # With the slash, the link passed for a folder: its target was emptied.
    STALE_LIST="$LINKED/"
    fresh feature
    run STUB_DIRS="/web running $LINK_TARGET" -- --apply
    check "a link given with a slash at the end: its target is kept" grep -qx keep "$LINK_TARGET/file"
    check "  and only the link goes"               [ ! -L "$LINKED" ]
    fresh feature
    run STUB_DIRS="/web running $LINKED/docker" -- --apply
    check "  the link stays when a container uses it" [ -L "$LINKED" ]
    STALE_LIST="home/old-link"
    run STUB_DIRS="/web running $LINKED/docker" -- --apply
    check "a link given as a relative path is kept too" [ -L "$LINKED" ]
    STALE_LIST="$LINKED"
    run STUB_DIRS="/web running $LINKED/docker" -- --apply
    check "a link that a container uses is kept"   [ -L "$LINKED" ]
    run STUB_DIRS="/web running $LINK_TARGET/docker" -- --apply
    check "a container on the link's target: the link can go" [ "$RC" -eq 0 -a ! -L "$LINKED" ]
fi
STALE_LIST="$STALE1 $STALE2"
fresh feature
run STUB_PS_FAIL=1 -- --apply
check "docker ps fails: --apply exits 1"           rc_is 1
check "  says why"                                 says "Cannot tell which copies containers use"
check "  removes nothing"                          [ -d "$STALE1" -a -d "$STALE2" ]
run STUB_INSPECT_FAIL=1 -- --apply
check "docker inspect fails: --apply exits 1"      rc_is 1
check "  removes nothing"                          [ -d "$STALE1" -a -d "$STALE2" ]
run STUB_INSPECT_FAIL=1 --
check "  the report still ends well"               rc_is 0
OUT=$(cd "$WORK" && env -i HOME="$WORK/home" PATH="$NODOCKER" WORKSTATION_REPO_DIR="$CANON" \
    STALE_CHECKOUTS="$STALE_LIST" "$(command -v bash)" "$SCRIPT" --apply 2>&1 </dev/null)
RC=$?
check "docker missing: --apply exits 1"            rc_is 1
check "  removes nothing"                          [ -d "$STALE1" -a -d "$STALE2" ]
run STUB_VOLUMES_FAIL=1 -- --apply
check "docker volume ls fails: --apply exits 1"    rc_is 1
check "  removes nothing"                          [ -d "$STALE1" -a -d "$STALE2" ]
run STUB_VOLUMES="$(printf '%s\n' "plain " "data $STALE1/data")" -- --apply
check "a volume in a copy: the copy is kept"       [ -f "$STALE1/docker/.env" ]
check "  and the volume is named"                  says "     volume data"
fresh feature
run STUB_DIRS="/web running $CANON/docker/a.yml,$STALE1/docker/b.yml" -- --apply
check "a second compose file in a copy: the copy is kept" [ -f "$STALE1/docker/.env" ]
for order in "$STALE1 $STALE1/docker" "$STALE1/docker $STALE1"; do
    fresh feature
    STALE_LIST=$order
    run STUB_DIRS="/web running $STALE1/configs" -- --apply
    check "a copy inside one that is used is kept (${order#"$STALE1"})" [ -f "$STALE1/docker/.env" ]
done
fresh feature
STALE_LIST="$STALE1 $STALE1/docker"
run -- --apply
check "a copy inside an unused one goes with it, without a false message" \
    [ "$RC" -eq 0 -a ! -e "$STALE1" -a "$OUT" = "${OUT/skipping/}" ]
fresh feature
STALE_LIST="$STALE1 $STALE2"
mkdir -p "$WORK/elsewhere/locked"
chmod 000 "$WORK/elsewhere/locked"
run STUB_DIRS="/web running $WORK/elsewhere/locked/way-in/docker" -- --apply
check "a path that can't be followed: --apply exits 1" rc_is 1
check "  says which"                               says "cannot look into $WORK/elsewhere/locked, on the way to"
check "  removes nothing"                          [ -d "$STALE1" -a -d "$STALE2" ]
chmod 700 "$WORK/elsewhere/locked"
STALE_LIST="$WORK/home/never-existed"
run STUB_PS_FAIL=1 -- --apply
check "no copies left and no docker: --apply exits 0" rc_is 0
run STUB_PS_FAIL=1 -- --switch-main
check "  --switch-main switches"                   [ "$RC" -eq 0 -a "$(git -C "$CANON" rev-parse --abbrev-ref HEAD)" = main ]
STALE_LIST="$STALE1 $STALE2"
fresh feature
run STUB_DIRS="/web running $STALE1" -- --switch-main
check "--switch-main with a copy in use: switches" [ "$(git -C "$CANON" rev-parse --abbrev-ref HEAD)" = main ]
check "  keeps the copy and exits 1"               [ "$RC" -eq 1 -a -f "$STALE1/docker/.env" ]
STALE_LIST="$WORK/srv"
run STUB_DIRS="/web running $CANON/docker" -- --apply
check "a folder with the canonical checkout in it: exits 0" rc_is 0
check "a folder with the canonical checkout in it is skipped" says "$WORK/srv contains the canonical checkout"
check "  and kept"                                 [ -d "$CANON/.git" ]

echo "host-consolidate-checkouts.sh: a failed archive keeps the copy"
STALE_LIST="$STALE1 $STALE2"
fresh feature
run STUB_TAR_FAIL=create -- --apply
check "making the archive fails: exits non-zero"   [ "$RC" -ne 0 ]
check "  the copy is kept"                         [ -f "$STALE1/docker/.env" ]
check "  the next copy is not touched"             [ -f "$STALE2/file" ]
check "  says no 'removing'"                       lacks "removing $STALE1"
fresh feature
run STUB_TAR_FAIL=verify -- --apply
check "the archive does not list back: exits non-zero" [ "$RC" -ne 0 ]
check "  the copy is kept"                         [ -f "$STALE1/docker/.env" ]
check "  says no 'removing'"                       lacks "removing $STALE1"

echo "host-consolidate-checkouts.sh: --switch-main"
STALE_LIST="$STALE1 $STALE2"
fresh feature
echo local > "$CANON/README"
run -- --switch-main
check "modified tracked files: exits 1"            rc_is 1
check "  says why"                                 says "Tracked files are modified in $CANON"
check "  archives and removes nothing"             [ -d "$STALE1" ] && [ -d "$STALE2" ] && [ ! -e "$WORK/home/stale-checkouts" ]
check "  stays on the branch"                      [ "$(git -C "$CANON" rev-parse --abbrev-ref HEAD)" = feature ]
check "  keeps the change"                         grep -qx local "$CANON/README"

fresh feature
echo junk > "$CANON/untracked.txt"
run -- --switch-main
check "clean checkout: exits 0"                    rc_is 0
check "  switches to main"                         [ "$(git -C "$CANON" rev-parse --abbrev-ref HEAD)" = main ]
check "  fast-forwards to origin's main"           grep -qx two "$CANON/README"
check "  says where it is now"                     says "now at "
check "  untracked files are left alone"           [ -f "$CANON/untracked.txt" ]
check "  also archives and removes the stale copies" [ ! -e "$STALE1" ] && [ -n "$(ls "$WORK/home/stale-checkouts")" ]
check "  says the containers are unchanged"        says "apply main with: bash scripts/update.sh"

fresh main
run -- --switch-main
check "already on main: exits 0"                   rc_is 0
check "  no switch"                                lacks "== Switching"

echo "host-consolidate-checkouts.sh: refuses root"
if command -v unshare >/dev/null 2>&1 && unshare -r true 2>/dev/null; then
    fresh feature
    OUT=$(cd "$WORK" && HOME="$WORK/home" PATH="$BIN:$PATH" WORKSTATION_REPO_DIR="$CANON" \
        STALE_CHECKOUTS="$STALE1 $STALE2" unshare -r bash "$SCRIPT" --apply 2>&1 </dev/null)
    RC=$?
    check "as root: exits 1"                       rc_is 1
    check "  says not to use sudo"                 says "Do not run this with sudo"
    check "  removes nothing"                      [ -d "$STALE1" ] && [ -d "$STALE2" ]
else
    echo "  skip (no unprivileged user namespace for a fake root here)"
fi

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
