#!/usr/bin/env bash
# Stub tests for the scripts that regenerate the hashed dependency locks:
# .github/requirements/lock.sh, docker/mcp/lock.sh, loadout-manager/lock.sh and
# overseer/lock.sh.
# Copies of them run in a temp tree with only stubs and a few tools on PATH. uv
# is a stub that records where it ran and with what, and writes the -o file
# only when it "resolves"; docker, pip and curl fail the run if called. No
# network, daemon, root or uv needed.
#
# What this can NOT prove: that the real uv takes these options, or that it
# leaves the -o file alone when it cannot resolve. CI's drift checks run the
# real one.
#
# Usage: bash scripts/tests/test-lock-scripts.sh   (exit 0 = all passed)

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT
WORK="$(realpath "$WORK")" || exit 1

PASSES=0
FAILS=0
OUT=""
RC=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; sed 's/^/       /' <<<"$OUT" | tail -12; sed 's/^/       uv: /' "$WORK/log"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
says()  { grep -qF -- "$1" <<<"$OUT"; }
rc_is() { [ "$RC" -eq "$1" ]; }

STUB="$WORK/bin"
TOOLS="$WORK/tools"
TREE="$WORK/repo"
PRISTINE="$WORK/pristine"
mkdir -p "$STUB" "$TOOLS" "$WORK/home" "$WORK/elsewhere"
for t in bash env dirname sed awk; do
    ln -s "$(command -v "$t")" "$TOOLS/$t"
done

# STUB_UV_VERSION: what `uv --version` reports. STUB_UV_FAIL: the -o file whose
# resolution fails.
cat > "$STUB/uv" <<'STUB_UV'
#!/usr/bin/env bash
if [ "$*" = --version ]; then echo "uv${STUB_UV_VERSION:+ $STUB_UV_VERSION (stub 2026-01-01)}"; exit 0; fi
echo "${PWD#"$STUB_TREE"/}: $*" >> "$STUB_LOG"
[ "${1-} ${2-}" = "pip compile" ] || exit 99
in=$3 out="" prev=""
for a in "$@"; do
    [ "$prev" != -o ] || out=$a
    [ "$prev" != -c ] || [ -f "$a" ] || { echo "stub uv: no constraint file $a" >&2; exit 2; }
    prev=$a
done
[ -f "$in" ] || { echo "stub uv: no input file $in" >&2; exit 2; }
[ -n "$out" ] || { echo "stub uv: no -o" >&2; exit 99; }
if [ "${STUB_UV_FAIL:-}" = "$out" ]; then echo "stub uv: no solution for $in" >&2; exit 1; fi
echo "locked from $in" > "$out"
STUB_UV
for t in docker pip pip3 curl; do
    printf '#!/usr/bin/env bash\necho "%s $*" >> "$STUB_LOG"\nexit 99\n' "$t" > "$STUB/$t"
done
chmod +x "$STUB"/*

# The tree: the four scripts, their .in files, the uv pin and old locks.
for d in .github/requirements docker/mcp docker/mcp/code-exec docker/mcp/filesystem \
         docker/mcp/fetch loadout-manager overseer; do
    mkdir -p "$PRISTINE/$d"
    for f in "$REPO/$d"/*.in "$REPO/$d"/lock.sh; do
        [ ! -f "$f" ] || cp -p "$f" "$PRISTINE/$d/"
    done
    for f in "$REPO/$d"/*.txt; do
        [ ! -f "$f" ] || echo "old lock" > "$PRISTINE/$d/${f##*/}"
    done
done
cp "$REPO/loadout-manager/requirements-uv.txt" "$PRISTINE/loadout-manager/"
mkdir -p "$PRISTINE/scripts/lib"
cp "$REPO/scripts/lib/args.sh" "$PRISTINE/scripts/lib/"
UV_PIN=$(sed -n 's/^uv==\([^ ]*\).*/\1/p' "$PRISTINE/loadout-manager/requirements-uv.txt")
[ -n "$UV_PIN" ] || { echo "FAIL no uv pin in loadout-manager/requirements-uv.txt" >&2; exit 1; }

fresh() { rm -rf "$TREE"; cp -Rp "$PRISTINE" "$TREE"; : > "$WORK/log"; }
UV_VERSION=$UV_PIN UV_FAIL="" RUN_PATH="$STUB:$TOOLS"
run() { # run <directory to start in> <script path as typed> [args...]
    local from=$1
    shift
    OUT=$(cd "$from" && env -i PATH="$RUN_PATH" HOME="$WORK/home" STUB_LOG="$WORK/log" \
        STUB_TREE="$TREE" STUB_UV_VERSION="$UV_VERSION" STUB_UV_FAIL="$UV_FAIL" "$@" 2>&1)
    RC=$?
}
# The files that differ from the untouched tree, one per line, sorted.
changed() {
    diff -rq "$PRISTINE" "$TREE" | sed -n "s|^Files $PRISTINE/\(.*\) and .* differ\$|\1|p; /^Only in/p" | LC_ALL=C sort
}
only_changed() { [ "$(changed)" = "$(printf '%s\n' "$@" | LC_ALL=C sort)" ]; }
nothing_changed() { [ -z "$(changed)" ]; }
compiled() { [ "$(cat "$WORK/log")" = "$(printf '%s\n' "$@")" ]; } # the exact uv calls, in order
no_calls() { [ ! -s "$WORK/log" ]; }

GH=.github/requirements
MCP=docker/mcp
LM=loadout-manager
OV=overseer
SCRIPTS=("$GH" "$MCP" "$LM" "$OV")

# Each script's date, so that moving it forward needs no change here.
declare -A DATE
for d in "${SCRIPTS[@]}"; do
    DATE[$d]=$(sed -n 's/^EXCLUDE_NEWER=//p' "$PRISTINE/$d/lock.sh")
    check "$d/lock.sh: EXCLUDE_NEWER is a fixed time" \
        grep -qxE '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z' <<<"${DATE[$d]}"
    check "$d/lock.sh: is executable (CI calls it by path)" test -x "$PRISTINE/$d/lock.sh"
done

tail_of() { echo "--generate-hashes --upgrade --exclude-newer ${DATE[$1]} --custom-compile-command ./lock.sh --quiet"; }
gh=$(tail_of $GH) mcp=$(tail_of $MCP)
lm="--universal --python-version 3.12 --generate-hashes --upgrade --exclude-newer ${DATE[$LM]} --custom-compile-command ./lock.sh --quiet"

CADDY="$GH: pip compile caddy.in $gh --universal --python-version 3.12 -o caddy.txt"
CISCRIPTS="$GH: pip compile ci-scripts.in $gh --universal --python-version 3.12 -o ci-scripts.txt"
FP8="$GH: pip compile fp8-convert.in $gh --only-binary :all: --torch-backend cpu --python-version 3.11 --python-platform x86_64-manylinux_2_39 -o fp8-convert.txt"

# Per script: its uv calls in order, and beside each the lock it writes.
GH_CALLS=("$CADDY" "$CISCRIPTS" "$FP8")
GH_LOCKS=("$GH/caddy.txt" "$GH/ci-scripts.txt" "$GH/fp8-convert.txt")
MCP_CALLS=(
    "$MCP: pip compile code-exec/requirements.in $mcp --only-binary :all: --python-version 3.11 --python-platform x86_64-manylinux_2_36 -o code-exec/requirements.txt"
    "$MCP: pip compile filesystem/requirements.in $mcp --only-binary :all: --python-version 3.14 --python-platform x86_64-unknown-linux-musl -o filesystem/requirements.txt"
    "$MCP: pip compile fetch/requirements.in $mcp --only-binary :all: --python-version 3.12 --python-platform x86_64-manylinux_2_40 -o fetch/requirements.txt"
    "$MCP: pip compile fetch/requirements-proxy.in $mcp --only-binary :all: --python-version 3.12 --python-platform x86_64-manylinux_2_40 -o fetch/requirements-proxy.txt"
    "$MCP: pip compile requirements-ci.in $mcp --universal --python-version 3.12 -o requirements-ci.txt"
)
MCP_LOCKS=("$MCP/code-exec/requirements.txt" "$MCP/filesystem/requirements.txt" "$MCP/fetch/requirements.txt"
           "$MCP/fetch/requirements-proxy.txt" "$MCP/requirements-ci.txt")
LM_CALLS=(
    "$LM: pip compile requirements.in $lm -o requirements.txt"
    "$LM: pip compile requirements-dev.in -c requirements.txt $lm -o requirements-dev.txt"
)
LM_LOCKS=("$LM/requirements.txt" "$LM/requirements-dev.txt")
ov="--universal --python-version 3.12 --generate-hashes --upgrade --exclude-newer ${DATE[$OV]} --custom-compile-command ./lock.sh --quiet"
OV_CALLS=(
    "$OV: pip compile requirements.in $ov -o requirements.txt"
    "$OV: pip compile requirements-dev.in -c requirements.txt $ov -o requirements-dev.txt"
)
OV_LOCKS=("$OV/requirements.txt" "$OV/requirements-dev.txt")

# suite <script dir> <calls array> <locks array>
suite() {
    local dir=$1 i out from how
    local -n calls=$2 locks=$3
    echo "$dir/lock.sh"

    fresh
    run "$TREE/$dir" ./lock.sh
    check "succeeds" rc_is 0
    check "compiles each lock from its .in file, in order, with the promised options" compiled "${calls[@]}"
    check "writes its locks and nothing else" only_changed "${locks[@]}"

    for from in "$TREE" "$WORK/elsewhere"; do
        for how in "$TREE/$dir/lock.sh" "$(realpath --relative-to="$from" "$TREE/$dir/lock.sh")"; do
            fresh
            run "$from" "$how"
            check "from ${from#"$WORK"/} as ${how#"$WORK"/}: same calls, same files" \
                eval 'rc_is 0 && compiled "${calls[@]}" && only_changed "${locks[@]}"'
        done
    done
    check "nothing written in the directory it was started from" test -z "$(ls -A "$WORK/elsewhere")"

    for i in "${!locks[@]}"; do
        out=${calls[i]##* -o }
        fresh
        UV_FAIL=$out
        run "$TREE/$dir" ./lock.sh
        UV_FAIL=""
        check "$out does not resolve: fails" rc_is 1
        check "$out does not resolve: stops there" compiled "${calls[@]:0:i+1}"
        if [ "$i" -eq 0 ]; then
            check "$out does not resolve: every lock is as it was" nothing_changed
        else
            check "$out does not resolve: it and the later locks are as they were" only_changed "${locks[@]:0:i}"
        fi
    done

    for UV_VERSION in 0.0.1 "${UV_PIN}0" ""; do
        fresh
        run "$TREE/$dir" ./lock.sh
        check "uv '${UV_VERSION}': refused, naming the pinned release" \
            eval 'rc_is 1 && says "needs uv $UV_PIN (found ${UV_VERSION:-none})"'
        check "uv '${UV_VERSION}': nothing compiled or changed" eval 'no_calls && nothing_changed'
    done
    UV_VERSION=$UV_PIN

    fresh
    RUN_PATH=$TOOLS
    run "$TREE/$dir" ./lock.sh
    RUN_PATH="$STUB:$TOOLS"
    check "no uv installed: says how to install it, changes nothing" \
        eval 'rc_is 1 && says "(found none)" && says "requirements-uv.txt" && nothing_changed'

    # The pin is read from requirements-uv.txt, not written into the script.
    fresh
    sed -i 's/^uv==[^ ]*/uv==99.0.0/' "$TREE/$LM/requirements-uv.txt"
    UV_VERSION=99.0.0
    run "$TREE/$dir" ./lock.sh
    check "a new pin in requirements-uv.txt is the one accepted" eval 'rc_is 0 && compiled "${calls[@]}"'
    UV_VERSION=$UV_PIN

    fresh
    : > "$TREE/$LM/requirements-uv.txt"
    UV_VERSION=""
    run "$TREE/$dir" ./lock.sh
    UV_VERSION=$UV_PIN
    check "no pin and no uv version: refused, not taken as a match" eval 'rc_is 1 && no_calls'
}

suite $GH GH_CALLS GH_LOCKS
suite $MCP MCP_CALLS MCP_LOCKS
suite $LM LM_CALLS LM_LOCKS
suite $OV OV_CALLS OV_LOCKS

echo "$GH/lock.sh: choosing locks"
for pick in "caddy 0" "ci-scripts 1" "fp8-convert 2"; do
    read -r name i <<<"$pick"
    fresh
    run "$TREE/$GH" ./lock.sh "$name"
    check "$name: only that lock" eval 'rc_is 0 && compiled "${GH_CALLS[i]}" && only_changed "${GH_LOCKS[i]}"'
done
fresh
run "$TREE/$GH" ./lock.sh fp8-convert caddy
check "two names: both, in the order given" \
    eval 'rc_is 0 && compiled "$FP8" "$CADDY" && only_changed $GH/caddy.txt $GH/fp8-convert.txt'
for arg in bogus --help caddy.txt ""; do
    fresh
    run "$TREE/$GH" ./lock.sh "$arg"
    check "unknown argument '$arg': exit 2 naming the locks" \
        eval 'rc_is 2 && says "unknown lock '\''$arg'\'' (caddy, ci-scripts, fp8-convert)"'
    check "unknown argument '$arg': nothing compiled or changed" eval 'no_calls && nothing_changed'
done
fresh
run "$TREE/$GH" ./lock.sh caddy bogus ci-scripts
check "unknown name after a known one: stops at it" \
    eval 'rc_is 2 && compiled "$CADDY" && only_changed $GH/caddy.txt'

# The others take no arguments: refused before uv is run or a file is written.
for d in "$MCP" "$LM" "$OV"; do
    echo "$d/lock.sh: arguments"
    usage="Usage: ./lock.sh [-h|--help]"
    for arg in -h --help; do
        fresh
        run "$TREE/$d" ./lock.sh "$arg"
        check "$arg: exit 0 with a one-line usage" \
            eval 'rc_is 0 && says "$usage" && [ "$(wc -l <<<"$OUT")" -eq 1 ]'
        check "$arg: nothing compiled or changed" eval 'no_calls && nothing_changed'
    done
    for arg in bogus --upgrade requirements.txt ""; do
        fresh
        run "$TREE/$d" ./lock.sh "$arg"
        check "'$arg': exit 2 naming it, with the usage" \
            eval 'rc_is 2 && says "ERROR: unknown argument: $arg" && says "$usage"'
        check "'$arg': nothing compiled or changed" eval 'no_calls && nothing_changed'
    done
    fresh
    run "$TREE/$d" bash -c './lock.sh bogus 2>/dev/null'
    check "a refusal prints nothing on stdout" eval 'rc_is 2 && [ -z "$OUT" ]'
    fresh
    run "$WORK/elsewhere" "$TREE/$d/lock.sh" --help
    check "--help from another directory" eval 'rc_is 0 && says "$usage" && no_calls'
done

echo "what the header comments say about the rest of the repository"
WF="$REPO/.github/workflows"
for name in caddy ci-scripts fp8-convert; do
    check "a CI job runs lock.sh for $name" grep -qE "^ +$GH/lock\.sh $name\$" -r "$WF"
done
check "fp8-convert.in pins torch" grep -qE '^torch==[0-9]' "$REPO/$GH/fp8-convert.in"
check "the fp8-convert job runs Python 3.11" \
    grep -qF 'python-version: "3.11"' <<<"$(sed -n '/^  fp8-convert:/,/lock\.sh fp8-convert/p' "$WF/tests.yml")"
# The base images that decide each --python-version of docker/mcp/lock.sh.
check "mcp-code-exec is Debian bookworm (Python 3.11)" grep -qE '^FROM debian:bookworm-' "$REPO/$MCP/code-exec/Dockerfile"
check "mcp-filesystem is Alpine 3.25 (Python 3.14)" grep -qE '^FROM node:[0-9.]+-alpine3\.25$' "$REPO/$MCP/filesystem/Dockerfile"
check "overseer is python 3.12" grep -qE '^FROM python:3\.12\.' "$REPO/$OV/Dockerfile"
check "mcp-fetch is python 3.12" grep -qE '^FROM python:3\.12\.' "$REPO/$MCP/fetch/Dockerfile"

echo
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
