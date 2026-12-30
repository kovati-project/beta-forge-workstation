#!/usr/bin/env bash
# Stub test for partial installs: deploy-phase02.sh keeps no half-downloaded
# keyring or package list and recovers from one, and deploy-phase04.sh does not
# print "Deploy complete" when ComfyUI-Manager failed to install, tells a complete
# install from a half one and keeps what a half one held; validate-phase04.sh
# judges it the same way (scripts/lib/comfyui-manager.sh). Runs copies of the scripts;
# sudo, wget, curl, gpg, docker, git and pip are stubs, dpkg-deb is real. PATH
# holds the stubs and links to the few real tools listed below, nothing else.
# No root, network or daemon needed.
#
# Usage: bash scripts/tests/test-deploy-partial-installs.sh   (exit 0 = all passed)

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
out_has() { grep -qF -- "$1" <<< "$OUT"; }
out_lacks() { ! out_has "$1"; }
logged() { grep -qF -- "$1" "$STUB_LOG"; }
not_logged() { ! logged "$1"; }
stub() { printf '#!/usr/bin/env bash\n%s\n' "$2" > "$1"; chmod +x "$1"; }
# The only real tools a script under test can reach.
REAL="$WORK/real"
mkdir -p "$REAL"
for c in bash env dirname readlink cat cp mv rm mkdir chmod mktemp head tail tr wc grep sed awk cut \
    paste date stat python3 dpkg-deb tar gzip xz zstd tee sleep timeout; do
    ln -s "$(command -v "$c")" "$REAL/$c" || exit 1
done
# Stops the test before a script could reach a real command that is stubbed.
# Commands a case does not provide fail.
only_stubs() {   # only_stubs <dir> <command>...
    local dir=$1 c
    shift
    for c in sudo docker curl wget gpg apt apt-get systemctl mc; do
        [ -e "$dir/$c" ] || stub "$dir/$c" 'exit 1'
    done
    chmod +x "$dir"/*
    for c in sudo docker curl wget gpg apt apt-get systemctl mc "$@"; do
        [ "$(PATH="$dir:$REAL" command -v "$c")" = "$dir/$c" ] \
            || { echo "ERROR: $c is not stubbed" >&2; exit 1; }
    done
}

export STUB_LOG="$WORK/calls.log"

# ── deploy-phase02.sh ─────────────────────────────────────────────────────────
STUB="$WORK/bin2"
COPY="$WORK/repo2"
TMP="$WORK/tmp"            # TMPDIR of the script
KEYS="$WORK/keyrings"      # stands for /usr/share/keyrings
export DATA="$WORK/data"
mkdir -p "$STUB" "$COPY/scripts/lib" "$COPY/configs/drivers" "$TMP" "$KEYS" "$WORK/home" \
    "$WORK/deb/DEBIAN" "$WORK/deb/usr/share"
cp "$REPO"/scripts/lib/{nvidia-driver,docker-logs}.sh "$COPY/scripts/lib/"
printf 'exit 0\n' > "$COPY/scripts/check-nvlink.sh"
printf 'exit 0\n' > "$COPY/scripts/enable-gpu-persistence.sh"
# shellcheck disable=SC2016  # the pattern is the script's literal text
sed -e 's#\[\[ \$EUID -ne 0 \]\]#true#' \
    -e "s#/usr/share/keyrings#$KEYS#g" \
    -e "s#/etc/#$WORK/etc/#g" \
    -e "s#/data\([/ \"';]\|\$\)#$DATA\1#g" \
    "$REPO/scripts/deploy-phase02.sh" > "$COPY/scripts/deploy-phase02.sh"

# A real package, so that dpkg-deb judges a whole and a cut-off one.
printf 'Package: t\nVersion: 1\nArchitecture: all\nMaintainer: t <t@example.com>\nDescription: t\n' \
    > "$WORK/deb/DEBIAN/control"
head -c 200000 /dev/urandom > "$WORK/deb/usr/share/blob"
dpkg-deb --root-owner-group --build "$WORK/deb" "$WORK/good.deb" > /dev/null || exit 1
head -c 100000 "$WORK/good.deb" > "$WORK/cut.deb"

# Only file operations inside the temp directory really run.
cat > "$STUB/sudo" <<'EOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$STUB_LOG"
case "$1" in
  mktemp|chmod|mv|rm) case "${*: -1}" in "$STUB_WORK"/*) exec "$@" ;; esac ;;
  gpg) exec "$@" ;;
  dpkg)   # keeps what was installed, and the mode of its folder
    cp "${*: -1}" "$STUB_WORK/installed.deb"
    stat -c %a "$(dirname "${*: -1}")" > "$STUB_WORK/installed.mode" ;;
  tee)   # only the apt lists are written; STUB_TEE=fail stops half way
    case "${*: -1}" in "$STUB_WORK"/etc/apt/*)
      [ "${STUB_TEE:-ok}" = ok ] || { printf 'deb ' > "${*: -1}"; exit 1; }
      exec "$@" ;;
    esac
    cat > /dev/null ;;
esac
exit 0
EOF
# STUB_WGET: ok, short (exit 0, cut file) or fail (cut file, then error).
cat > "$STUB/wget" <<'EOF'
#!/usr/bin/env bash
echo "wget $*" >> "$STUB_LOG"
out=""
while [ $# -gt 0 ]; do [ "$1" = -O ] && out=$2; shift; done
case "${STUB_WGET:-ok}" in
  ok) cp "$STUB_WORK/good.deb" "$out" ;;
  short) cp "$STUB_WORK/cut.deb" "$out" ;;
  *) cp "$STUB_WORK/cut.deb" "$out"; exit 4 ;;
esac
EOF
# curl fails for the key when STUB_CURL_KEY=fail, after sending a part of it.
# STUB_CURL_LIST, the toolkit's package list: ok, fail (a part, then an error),
# empty or page (both exit 0: nothing, or a web page).
cat > "$STUB/curl" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  *gpgkey*) echo "new key"; [ "${STUB_CURL_KEY:-ok}" = ok ] || exit 18 ;;
  *nvidia-container-toolkit.list*)
    case "${STUB_CURL_LIST:-ok}" in
      ok) echo 'deb https://nvidia.example/stable/deb/$(ARCH) /'
          echo '#deb https://nvidia.example/experimental/deb/$(ARCH) /' ;;
      fail) printf 'deb https://nvid'; exit 18 ;;
      page) echo '<html><a href="https://example.com">sign in</a></html>' ;;
    esac ;;
esac
exit 0
EOF
cat > "$STUB/gpg" <<'EOF'
#!/usr/bin/env bash
out=""
while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done
cat > "$out"
EOF
# The toolkit is not installed, so step 5 fetches its key.
stub "$STUB/dpkg" '[ "$1" != -l ]'
stub "$STUB/dpkg-query" 'exit 1'
stub "$STUB/node" 'echo v22.0.0'
stub "$STUB/npm" 'echo 10.0.0'
stub "$STUB/hostname" 'echo adapress'
stub "$STUB/groups" 'echo "tester docker"'
stub "$STUB/nvidia-smi" 'case "$*" in *name*) printf "GPU\nGPU\nGPU\nGPU\n" ;; *) echo 595.0 ;; esac'
for c in docker nvcc; do stub "$STUB/$c" 'exit 0'; done
only_stubs "$STUB" sudo wget curl gpg docker dpkg dpkg-query nvidia-smi

run_phase02() {   # run_phase02 <flag or ''> [VAR=value]...
    local flag=$1
    shift
    : > "$STUB_LOG"
    # shellcheck disable=SC2086  # an empty flag is no argument
    OUT=$(env PATH="$STUB:$REAL" HOME="$WORK/home" USER=tester STUB_WORK="$WORK" TMPDIR="$TMP" \
        "$@" bash "$COPY/scripts/deploy-phase02.sh" $flag 2>&1)
    RC=$?
}
tmp_left() { find "$TMP" -mindepth 1 | wc -l; }

echo "deploy-phase02.sh: the download fails"
run_phase02 '' STUB_WGET=fail
check "exits non-zero"                              test "$RC" != 0
check "says what failed"                            out_has "Could not download cuda-keyring"
check "the temporary folder is removed"             test "$(tmp_left)" = 0
check "nothing is installed from it"                not_logged "sudo dpkg -i"

echo "deploy-phase02.sh: wget succeeds with a cut-off file"
run_phase02 '' STUB_WGET=short
check "exits non-zero"                              test "$RC" != 0
check "the temporary folder is removed"             test "$(tmp_left)" = 0
check "nothing is installed from it"                not_logged "sudo dpkg -i"

installed_from_tmp() {
    grep -qE "^sudo dpkg -i $TMP/[^/]+/cuda-keyring_1\.1-1_all\.deb\$" "$STUB_LOG"
}
# A cut-off file under the package's name, as an earlier run could leave it.
cp "$WORK/cut.deb" "$TMP/cuda-keyring_1.1-1_all.deb"
for run in first second; do
    echo "deploy-phase02.sh: $run complete run"
    rm -f "$WORK/installed.deb" "$WORK/installed.mode"
    run_phase02 ''
    [ "$RC" = 0 ] || echo "$OUT"
    check "exits 0"                                 test "$RC" = 0
    check "downloads the package"                   logged "wget "
    check "installs it from a folder of its own"    installed_from_tmp
    check "the whole package is installed"          cmp -s "$WORK/installed.deb" "$WORK/good.deb"
    check "the folder is private"                   test "$(cat "$WORK/installed.mode")" = 700
    check "the folder is removed"                   test "$(tmp_left)" = 1
done

KEY="$KEYS/nvidia-container-toolkit-keyring.gpg"
LISTS="$WORK/etc/apt/sources.list.d"
LIST="$LISTS/nvidia-container-toolkit.list"
mkdir -p "$LISTS"
echo "deploy-phase02.sh: the toolkit key download fails"
echo "old key" > "$KEY"
run_phase02 --post-reboot STUB_CURL_KEY=fail
check "exits non-zero"                              test "$RC" != 0
check "says what failed"                            out_has "Could not download the NVIDIA Container Toolkit key"
check "the keyring is left as it was"               test "$(cat "$KEY")" = "old key"
check "no temporary file is left"                   test "$(find "$KEYS" -type f | wc -l)" = 1

echo "deploy-phase02.sh: the next run"
run_phase02 --post-reboot
[ "$RC" = 0 ] || echo "$OUT"
check "exits 0"                                     test "$RC" = 0
check "the new keyring is in place"                 test "$(cat "$KEY")" = "new key"
check "apt can read it"                             test "$(stat -c %a "$KEY")" = 644
check "no temporary file is left"                   test "$(find "$KEYS" -type f | wc -l)" = 1

one_list() { [ "$(find "$LISTS" -type f | wc -l)" = 1 ]; }
for bad in STUB_CURL_LIST=fail STUB_CURL_LIST=empty STUB_CURL_LIST=page STUB_TEE=fail; do
    echo "deploy-phase02.sh: the toolkit package list, $bad"
    echo "old list" > "$LIST"
    run_phase02 --post-reboot "$bad"
    check "exits non-zero"                          test "$RC" != 0
    check "the list is left as it was"              test "$(cat "$LIST")" = "old list"
    check "no temporary file is left"               one_list
    [ "$bad" = STUB_TEE=fail ] \
        || check "says what failed"                 out_has "Could not download the NVIDIA Container Toolkit package list"
done

echo "deploy-phase02.sh: the toolkit package list, the next run"
rm -f "$LIST"
run_phase02 --post-reboot
[ "$RC" = 0 ] || echo "$OUT"
check "exits 0"                                     test "$RC" = 0
check "the list names the keyring"                  grep -qF "deb [signed-by=$KEYS/nvidia-container-toolkit-keyring.gpg] https://nvidia.example/" "$LIST"
check "apt can read it"                             test "$(stat -c %a "$LIST")" = 644
# apt reads *.list in that folder: the temporary file must not be one
check "written as a file apt does not read"         grep -qE "^sudo mktemp $LIST\.X+\$" "$STUB_LOG"
check "no temporary file is left"                   one_list

# ── deploy-phase04.sh ─────────────────────────────────────────────────────────
STUB="$WORK/bin4"
COPY="$WORK/repo4"
NODES="$WORK/custom_nodes"   # stands for the container's custom_nodes volume
PKGS="$WORK/site-packages"   # there while the requirements are installed in the container
MANAGER="$NODES/ComfyUI-Manager"
mkdir -p "$STUB" "$COPY/scripts/lib" "$COPY/docker" "$NODES" \
    "$DATA/models/comfyui/checkpoints" "$DATA/outputs/comfyui" "$DATA/comfyui/user" \
    "$DATA/comfyui/input" "$DATA/invokeai"
cp "$REPO"/scripts/lib/*.sh "$COPY/scripts/lib/"
: > "$COPY/docker/compose.studio.yml"
printf 'exit 0\n' > "$COPY/scripts/setup-storage-phase04.sh"
# The helpers that look at the daemon or the network are not under test.
cat > "$COPY/scripts/lib/container-helpers.sh" <<'EOF'
env_file_complete() { return 0; }
remove_orphan() { :; }
ensure_workstation_network() { :; }
EOF
echo 'container_running() { return 0; }' > "$COPY/scripts/lib/loadout-state.sh"
echo 'wait_for_url() { [[ "$1" != *8188* || "${STUB_COMFY_BACK:-1}" = 1 ]]; }' \
    >> "$COPY/scripts/lib/wait-helpers.sh"
sed "s#/data/#$DATA/#g" "$REPO/scripts/deploy-phase04.sh" > "$COPY/scripts/deploy-phase04.sh"
sed "s#/data/#$DATA/#g" "$REPO/scripts/validate-phase04.sh" > "$COPY/scripts/validate-phase04.sh"

# "docker exec comfyui bash -c <script>" runs the script here, in $NODES.
cat > "$STUB/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $1 $2" >> "$STUB_LOG"
case "$*" in
  "exec comfyui test -d "*) [ -d "$NODES/ComfyUI-Manager" ] ;;
  "exec comfyui bash -c "*) bash -c "${5//\/opt\/ComfyUI\/custom_nodes/$NODES}" ;;
esac
EOF
# STUB_OFFLINE=1: neither the clone nor a download works.
cat > "$STUB/git" <<'EOF'
#!/usr/bin/env bash
echo "git $*" >> "$STUB_LOG"
[ "${STUB_GIT:-ok}" = ok ] && [ -z "${STUB_OFFLINE:-}" ] || exit 128
mkdir ComfyUI-Manager ComfyUI-Manager/.git || exit 128
: > ComfyUI-Manager/__init__.py
: > ComfyUI-Manager/requirements.txt
: > ComfyUI-Manager/.git/index
EOF
# Like pip, it needs the -r file. With --no-index it succeeds only if everything is
# installed already. STUB_CONFLICT=1: an indirect dependency is at a wrong version,
# which only --no-deps does not look at.
cat > "$STUB/pip" <<'EOF'
#!/usr/bin/env bash
echo "pip $*" >> "$STUB_LOG"
[ -f "${!#}" ] || exit 1
case " $* " in
    *" --no-index "*)
        [ -z "${STUB_CONFLICT:-}" ] || [[ " $* " == *" --no-deps "* ]] || exit 1
        [ -e "$PKGS" ]; exit ;;
esac
[ "${STUB_PIP:-ok}" = ok ] && [ -z "${STUB_OFFLINE:-}" ] || exit 1
: > "$PKGS"
EOF
only_stubs "$STUB" docker git pip
# the other libs are partly stubbed above; this one is under test
check "the Manager check under test is the repo's" \
    cmp -s "$REPO/scripts/lib/comfyui-manager.sh" "$COPY/scripts/lib/comfyui-manager.sh"

run_phase04() {   # run_phase04 [VAR=value]...
    : > "$STUB_LOG"
    OUT=$(env PATH="$STUB:$REAL" NODES="$NODES" PKGS="$PKGS" "$@" \
        bash "$COPY/scripts/deploy-phase04.sh" 2>&1)
    RC=$?
}
# validate-phase04.sh's line for the Manager; its other checks are not looked at
validated() {   # validated <✓|✗>
    local out
    out=$(env PATH="$STUB:$REAL" NODES="$NODES" PKGS="$PKGS" \
        bash "$COPY/scripts/validate-phase04.sh" 2>&1 | sed 's/\x1b\[[0-9;]*m//g')
    grep -qxF -- "$1 ComfyUI Manager installed" <<< "$out"
}
downloaded() { grep -qE '^(git|pip) ' < <(grep -v -- --no-index "$STUB_LOG"); }
not_downloaded() { ! downloaded; }
aside() { find "$NODES" -maxdepth 1 -name 'ComfyUI-Manager.incomplete-*.disabled'; }
warned() {
    check "exits 0 (the Manager is optional)"       test "$RC" = 0
    check "no 'Deploy complete'"                    out_lacks "=== Deploy complete ==="
    check "warns"                                   out_has "WARNING: ComfyUI Manager install failed"
    check "ends with the warning summary"           test "$(tail -n 2 <<< "$OUT" | head -n 1)" = "=== Completed with warnings ==="
}

echo "deploy-phase04.sh: the clone fails"
run_phase04 STUB_GIT=fail DEPLOY_WARNINGS_FILE="$WORK/warnings"
warned
check "the warning is noted for deploy-all.sh"      grep -qF "ComfyUI Manager install failed" "$WORK/warnings"
check "once"                                        test "$(wc -l < "$WORK/warnings")" = 1

echo "deploy-phase04.sh: pip fails"
run_phase04 STUB_PIP=fail
warned
check "the half install is removed"                 test ! -e "$NODES/ComfyUI-Manager"

echo "deploy-phase04.sh: the next run installs it"
rm -f "$WORK/warnings"
run_phase04 DEPLOY_WARNINGS_FILE="$WORK/warnings"
check "nothing is noted for deploy-all.sh"          test ! -s "$WORK/warnings"
[ "$RC" = 0 ] || echo "$OUT"
check "exits 0"                                     test "$RC" = 0
check "says it is installed"                        out_has "✓ ComfyUI Manager installed"
check "prints 'Deploy complete'"                    out_has "=== Deploy complete ==="
check "no warning"                                  out_lacks "WARNING: ComfyUI Manager"

echo "deploy-phase04.sh: a complete install, no network"
run_phase04 STUB_OFFLINE=1
check "exits 0"                                     test "$RC" = 0
check "says it is already installed"                out_has "✓ ComfyUI Manager already installed"
check "prints 'Deploy complete'"                    out_has "=== Deploy complete ==="
check "downloads nothing"                           not_downloaded
check "does not restart ComfyUI"                    not_logged "docker restart"
check "validate-phase04 agrees"                     validated ✓

echo "deploy-phase04.sh: a conflict further down the dependencies"
run_phase04 STUB_CONFLICT=1 STUB_OFFLINE=1
check "still counts as installed"                   out_has "✓ ComfyUI Manager already installed"
check "does not restart ComfyUI"                    not_logged "docker restart"

# What a loadout switch or Stop leaves: the volume, a container without the packages.
echo "deploy-phase04.sh: the container was recreated, no network"
echo "mine" > "$MANAGER/config.ini"
rm -f "$PKGS"
check "validate-phase04: not installed"             validated ✗
run_phase04 STUB_OFFLINE=1
warned
check "the folder and its settings stay"            test "$(cat "$MANAGER/config.ini")" = mine
check "it is not moved aside"                       test -z "$(aside)"

echo "deploy-phase04.sh: the container was recreated"
run_phase04
[ "$RC" = 0 ] || echo "$OUT"
check "says it is installed"                        out_has "✓ ComfyUI Manager installed"
check "installs the requirements"                   test -e "$PKGS"
check "restarts ComfyUI"                            logged "docker restart"
check "does not clone again"                        not_logged "git "
check "the settings stay"                           test "$(cat "$MANAGER/config.ini")" = mine

echo "deploy-phase04.sh: a folder copied in without git"
rm -rf "$MANAGER/.git"
run_phase04 STUB_OFFLINE=1
check "counts as installed"                         out_has "✓ ComfyUI Manager already installed"
check "it is not moved aside"                       test -z "$(aside)"

# No .git/index: the clone was interrupted during the checkout.
interrupted() {
    rm -rf "$NODES" "$PKGS"
    mkdir -p "$MANAGER/.git" "$MANAGER/snapshots"
    : > "$MANAGER/__init__.py"
    : > "$MANAGER/requirements.txt"
    echo "mine" > "$MANAGER/snapshots/one.json"
}
echo "deploy-phase04.sh: an interrupted clone"
interrupted
: > "$PKGS"   # the requirements alone do not make it complete
check "validate-phase04: not installed"             validated ✗
check "validate-phase04 changes nothing"            test -e "$MANAGER/snapshots/one.json" -a -z "$(aside)"
rm -f "$PKGS"
run_phase04
[ "$RC" = 0 ] || echo "$OUT"
check "exits 0"                                     test "$RC" = 0
check "says it is installed"                        out_has "✓ ComfyUI Manager installed"
check "says where the old folder went"              out_has "Unfinished install kept as custom_nodes/ComfyUI-Manager.incomplete-"
check "a fresh clone is in place"                   test -e "$MANAGER/.git/index"
check "with its requirements"                       test -e "$PKGS"
check "what the old folder held is kept"            test "$(cat "$(aside)/snapshots/one.json")" = mine

echo "deploy-phase04.sh: an interrupted clone, no network"
interrupted
run_phase04 STUB_OFFLINE=1
warned
check "what the old folder held is kept"            test "$(cat "$(aside)/snapshots/one.json")" = mine

echo "deploy-phase04.sh: an interrupted clone before any file"
rm -rf "$NODES" "$PKGS"
mkdir -p "$MANAGER/.git"
run_phase04
check "says it is installed"                        out_has "✓ ComfyUI Manager installed"
check "a fresh clone is in place"                   test -e "$MANAGER/__init__.py"

# Each of these alone makes a folder unfinished, the requirements being met.
for broken in "no __init__.py" "no requirements.txt"; do
    echo "deploy-phase04.sh: $broken"
    interrupted
    : > "$MANAGER/.git/index"
    : > "$PKGS"
    case $broken in
        "no __init__.py")      rm "$MANAGER/__init__.py" ;;
        "no requirements.txt") rm "$MANAGER/requirements.txt" ;;
    esac
    run_phase04
    [ "$RC" = 0 ] || echo "$OUT"
    check "is not taken for installed"              out_lacks "already installed"
    check "says it is installed afterwards"         out_has "✓ ComfyUI Manager installed"
    check "a whole clone is in place"               test -f "$MANAGER/__init__.py" -a -f "$MANAGER/requirements.txt" -a -f "$MANAGER/.git/index"
    check "what the old folder held is kept"        test "$(cat "$(aside)/snapshots/one.json")" = mine
done

echo "deploy-phase04.sh: a worktree or submodule, its .git a file"
interrupted
rm -r "$MANAGER/.git"; echo "gitdir: ../elsewhere" > "$MANAGER/.git"
: > "$PKGS"
run_phase04
check "says it is already installed"                out_has "✓ ComfyUI Manager already installed"
check "the folder is left alone"                    test -f "$MANAGER/.git"

echo "deploy-phase04.sh: ComfyUI does not come back"
rm -rf "$MANAGER" "$PKGS"
run_phase04 STUB_COMFY_BACK=0
warned

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" = 0 ]
