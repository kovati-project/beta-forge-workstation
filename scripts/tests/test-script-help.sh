#!/usr/bin/env bash
# Test harness: every scripts/*.sh answers -h/--help with a usage text and exit 0,
# and refuses an argument it does not know, before it does anything. A script that
# ignores its arguments turns `deploy-phaseNN.sh --help` into a deploy.
#
# The scripts are found at run time, so a new one is covered. A script that is in
# neither list below must start as scripts/lib/args.sh describes: set, usage(),
# source args.sh, then no_args or help_arg with the argument checks. That is read
# from the file first, and a script that does not match is reported and NOT run.
#
# What is run is a copy, with /data, /etc, /var, /opt, /srv, /tmp, /usr, /bin and
# /sbin paths pointed into a temp directory (so /usr/bin/docker does not exist), no
# docker/.env, and a PATH that holds a few read-only tools. Every other command
# (docker, sudo, systemctl, curl, apt, git, mkdir, ...) is a stub or unknown: either
# way it is recorded and fails the test.
#
# Usage: bash scripts/tests/test-script-help.sh      (exit 0 = all passed)

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# As root a script's own root check would not stop it, nor would /etc be read-only.
[ "$(id -u)" -ne 0 ] || { echo "test-script-help.sh: do not run this as root" >&2; exit 1; }

# No --help yet: never run. Take a script off when it gets one.
NOT_DONE="
deploy-phase08.sh deploy-phase11.sh deploy-phase13.sh
validate-phase03.sh validate-phase08.sh validate-phase10.sh validate-phase11.sh
validate-phase13.sh
healthcheck.sh start-all.sh reset-secrets.sh security-hardening-audit.sh
"
# Scripts with an argument parser of their own, read and found to act on -h/--help
# before changing anything. Their messages and exit codes for a bad argument differ.
OWN_PARSER="
backup.sh check-nvlink.sh convert-fp8-block.sh deploy-all.sh deploy-phase02.sh
deploy-ui.sh enable-gpu-persistence.sh host-consolidate-checkouts.sh init-secrets.sh
predeploy-check.sh release.sh setup-minio-buckets.sh setup-ufw.sh sync-checkpoints.sh
update-system.sh update.sh
"
# Of those: the help is the header comment and has no "Usage" line.
NO_USAGE_WORD="check-nvlink.sh convert-fp8-block.sh enable-gpu-persistence.sh host-consolidate-checkouts.sh"

listed() { [[ " ${1//$'\n'/ } " == *" $2 "* ]]; }

WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); }
fail() {
    FAILS=$((FAILS + 1))
    echo "  FAIL $1"
    [ -z "${2:-}" ] || sed 's/^/       /' <<<"$2" | head -8
}

TREE="$WORK/tree"
FAKE="$WORK/root"
BIN="$WORK/bin"
LOG="$WORK/calls"
# /usr, /bin and /sbin only where a path starts, not in "$VENV/bin/python"
localised() {
    sed -E "s#(/data|/etc|/var|/opt|/srv|/tmp)/#$FAKE\1/#g; s#(^|[^A-Za-z0-9_}./-])(/usr|/bin|/sbin)/#\1$FAKE\2/#g" "$1"
}
mkdir -p "$TREE/scripts/lib" "$TREE/docker" "$FAKE" "$BIN" "$WORK/home" "$WORK/elsewhere" "$WORK/tmp"
for f in "$ROOT"/scripts/*.sh "$ROOT"/scripts/lib/*.sh; do
    localised "$f" > "$TREE/scripts/${f#"$ROOT"/scripts/}"
done

SHELL_BIN=$(type -P bash)
for tool in bash cat sed awk grep dirname basename readlink head tail tr cut sort id uname date printenv nproc; do
    ln -s "$(type -P "$tool")" "$BIN/$tool"
done
for tool in docker sudo systemctl systemd-analyze curl wget apt apt-get dpkg git mkdir mktemp rm \
    rmdir mv cp chmod chown ln tee touch install find python3 pip3 nvidia-smi ufw npm node ss \
    ip getent huggingface-cli sleep; do
    printf '#!%s\necho "%s $*" >> "$STUB_LOG"\nexit 97\n' "$SHELL_BIN" "$tool" > "$BIN/$tool"
    chmod +x "$BIN/$tool"
done
# whatever has no stub is recorded too
echo 'command_not_found_handle() { echo "(not stubbed) $*" >> "$STUB_LOG"; return 127; }' > "$WORK/bash_env"

# run <cwd> <script> <args...>: sets RC, OUT, ERR
run() {
    local dir=$1
    shift
    : > "$LOG"
    (cd "$dir" && timeout 5 env -i PATH="$BIN" HOME="$WORK/home" TMPDIR="$WORK/tmp" LC_ALL=C \
        BASH_ENV="$WORK/bash_env" STUB_LOG="$LOG" "$SHELL_BIN" "$@" </dev/null >"$WORK/out" 2>"$WORK/err")
    RC=$?
    OUT=$(<"$WORK/out")
    ERR=$(<"$WORK/err")
}
snapshot() { find "$TREE" "$FAKE" "$WORK/home" "$WORK/elsewhere" "$WORK/tmp" -printf '%p %y %s %T@\n' | sort; }
# unchanged <snapshot before> <what ran>
unchanged() { [ "$1" = "$(snapshot)" ] || fail "$2: a file was created or changed"; }
quiet() { [ ! -s "$LOG" ]; }
report() { echo "exit $RC"; echo "calls: $(<"$LOG")"; echo "stdout: $OUT"; echo "stderr: $ERR"; }

# expect_help <script> <text the output must hold> <cwd> <path to run> <args...>
expect_help() {
    local name=$1 text=$2 dir=$3 path=$4
    shift 4
    run "$dir" "$path" "$@"
    if [ "$RC" -eq 0 ] && [[ "$OUT" == *"$text"* ]] && quiet; then pass
    else fail "$name $*: wants exit 0 and '$text' on stdout, and nothing run" "$(report)"; fi
}
# expect_refused <script> <args...>: an own parser, any non-zero exit with a message
expect_refused() {
    local name=$1
    shift
    run "$WORK/elsewhere" "$TREE/scripts/$name" "$@"
    if [ "$RC" -ne 0 ] && [ "$RC" -ne 124 ] && [ -n "$OUT$ERR" ] && quiet; then pass
    else fail "$name $*: wants a refusal, and nothing run" "$(report)"; fi
}
# expect_usage_error <script> <args...>: exit 2, the error and the usage on stderr only
expect_usage_error() {
    local name=$1
    shift
    run "$WORK/elsewhere" "$TREE/scripts/$name" "$@"
    if [ "$RC" -eq 2 ] && [ -z "$OUT" ] && [[ "$ERR" == *"Usage"* ]] \
        && grep -qE '^(ERROR|release\.sh): ' <<<"$ERR" && quiet; then pass
    else fail "$name $*: wants exit 2, an error and the usage on stderr, and nothing run" "$(report)"; fi
}

# Is the argument handling the first thing the script does? Prints "none" (no_args),
# "options" (help_arg and then the argument checks, down to the one on their number),
# or nothing. Where arguments are allowed, one that starts with "-" must be refused
# too: --no-such-option would otherwise get past the count and run the script.
preamble() {
    awk '
        state == "heredoc" { if ($0 == "USAGE") state = "close"; next }
        /^[[:space:]]*(#|$)/ { next }
        state == "args" && /\$\(|`|>/ { exit }
        state == "" && /^\[ -n "\$\{BASH_VERSION:-\}" \] \|\| \{ echo "[^"`]*" >&2; exit 1; \}$/ { next }
        state == "" && /^set -[A-Za-z]+( pipefail)?$/ { next }
        state == "" && $0 == "usage() {" { state = "cat"; next }
        state == "cat" && $0 == "    cat <<\047USAGE\047" { state = "heredoc"; next }
        state == "close" && $0 == "}" { state = "source"; next }
        state == "source" && $0 == "source \"$(dirname \"${BASH_SOURCE[0]}\")/lib/args.sh\"" { state = "call"; next }
        state == "call" && $0 == "no_args \"$@\"" { print "none"; exit }
        state == "call" && $0 == "help_arg \"$@\"" { state = "args"; next }
        state == "args" && /^\[ \$# -(eq|le) [0-9]+ \] \|\| usage_error "[^"]*"$/ {
            if (dash || /-eq 0 /) print "options"
            exit
        }
        state == "args" && /^[A-Z_]+=(true|false)$/ { next }
        state == "args" && /^if \[\[ "\$\{1-\}" == --[a-z-]+ \]\]; then [A-Z_]+=true; shift; fi$/ { next }
        state == "args" && /^\[\[ "\$\{1-\}" != -\* \]\] \|\| usage_error "[^"]*"$/ { dash = 1; next }
        state == "args" && /^for arg in "\$@"; do \[\[ "\$arg" != -\* \]\] \|\| usage_error "[^"]*"; done$/ { dash = 1; next }
        { exit }
    ' "$1"
}
has_help() { grep -qE -- '-h\|--help|--help\|-h|== --help' "$1"; }

echo "scripts/lib/args.sh"
cat > "$TREE/scripts/probe.sh" <<'PROBE'
set -euo pipefail
usage() { echo "Usage: probe"; }
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"
echo "went on"
PROBE
run "$WORK/elsewhere" "$TREE/scripts/probe.sh"
if [ "$RC" -eq 0 ] && [ "$OUT" = "went on" ]; then pass; else fail "no argument: goes on" "$(report)"; fi
expect_help probe.sh "Usage: probe" "$WORK/elsewhere" "$TREE/scripts/probe.sh" --help
expect_help probe.sh "Usage: probe" "$WORK/elsewhere" "$TREE/scripts/probe.sh" -h
expect_usage_error probe.sh --no-such-option
expect_usage_error probe.sh ""
rm "$TREE/scripts/probe.sh"

# The two safeguards against running a script for real.
sample() { # <argument checks>: a script that has them, and then a command
    printf '%s\n' 'set -eu' 'usage() {' "    cat <<'USAGE'" 'Usage: x' USAGE '}' \
        'source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"' "$@" 'docker ps' > "$WORK/sample.sh"
    preamble "$WORK/sample.sh"
}
DASH='[[ "${1-}" != -* ]] || usage_error "x"'
is() { if [ "$1" = "$2" ]; then pass; else fail "$3: wants '$2', got '$1'"; fi; }
is "$(sample 'no_args "$@"')" none "no arguments"
is "$(sample 'help_arg "$@"' '[ $# -eq 0 ] || usage_error "x"')" options "options, none left over"
is "$(sample 'help_arg "$@"' "$DASH" '[ $# -le 1 ] || usage_error "x"')" options "one argument, no option"
is "$(sample 'help_arg "$@"' '[ $# -le 1 ] || usage_error "x"')" "" "one argument, options not refused: not run"
is "$(sample 'help_arg "$@"')" "" "no check on the arguments: not run"
is "$(sample 'docker ps' 'no_args "$@"')" "" "a command before the check: not run"
printf '%s\n' '/usr/bin/docker ps' 'x=$(/bin/rm a)' '"$VENV/bin/python" /sbin/ip' > "$WORK/sample.sh"
is "$(localised "$WORK/sample.sh")" "$(printf '%s\n' "$FAKE/usr/bin/docker ps" "x=\$($FAKE/bin/rm a)" "\"\$VENV/bin/python\" $FAKE/sbin/ip")" \
    "a command by absolute path is pointed away"
# with a broken helper, no script that relies on it is run
ARGS_LIB_OK=$(( FAILS == 0 ))

for name in $NOT_DONE $OWN_PARSER; do
    [ -f "$ROOT/scripts/$name" ] || fail "$name is listed in this test and does not exist"
done

# checked <script>: may this one be run with arguments it should refuse?
checked() {
    if [[ "$1" == release.sh || "$1" == sync-checkpoints.sh ]]; then has_help "$ROOT/scripts/$1"
    else [ "$ARGS_LIB_OK" -eq 1 ] && [ -n "$(preamble "$ROOT/scripts/$1")" ]; fi
}

echo "every scripts/*.sh"
scanned=0 ran=0 skipped=0
for f in "$ROOT"/scripts/*.sh; do
    name=${f##*/}
    copy="$TREE/scripts/$name"
    scanned=$((scanned + 1))
    if listed "$NOT_DONE" "$name"; then
        skipped=$((skipped + 1))
        ! has_help "$f" || echo "  note $name seems to answer --help now: take it off NOT_DONE in this test"
        continue
    fi
    before=$(snapshot)
    if listed "$OWN_PARSER" "$name"; then
        if ! has_help "$f"; then
            fail "$name: no -h|--help in it; not run"
            continue
        fi
        ran=$((ran + 1))
        text=Usage
        ! listed "$NO_USAGE_WORD" "$name" || text=${name%.sh}
        for flag in --help -h; do expect_help "$name" "$text" "$WORK/elsewhere" "$copy" "$flag"; done
        if [ "$name" = release.sh ]; then
            expect_usage_error "$name" --no-such-option
        else
            expect_refused "$name" --no-such-option
        fi
    else
        kind=$(preamble "$f")
        if [ -z "$kind" ] || [ "$ARGS_LIB_OK" -eq 0 ]; then
            fail "$name: the argument handling is not the first thing it does (scripts/lib/args.sh); not run"
            continue
        fi
        ran=$((ran + 1))
        expect_help "$name" "scripts/$name" "$WORK/elsewhere" "$copy" --help
        [[ "$OUT" == "Usage: "* ]] || fail "$name --help: does not start with \"Usage: \""
        # from its own directory, by bare file name
        expect_help "$name" "scripts/$name" "$TREE/scripts" "$name" -h
        expect_usage_error "$name" --no-such-option
        [ "$kind" != none ] || expect_usage_error "$name" no-such-argument
    fi
    unchanged "$before" "$name"
done

# One argument too many, or a good one followed by a bad one.
echo "surplus arguments"
surplus() { # <script> <args...>
    local before
    checked "$1" || { fail "$*: not run, see above"; return; }
    before=$(snapshot)
    expect_usage_error "$@"
    unchanged "$before" "$*"
}
surplus install-backup-timer.sh --remove extra
surplus install-backup-timer.sh extra --remove
surplus migrate-network.sh --check extra
surplus migrate-network.sh --check --check
surplus sync-checkpoints.sh a-profile extra
surplus stage-hf-upload.sh model org/repo card.md
surplus stage-hf-upload.sh model org/repo card.md org/src@rev extra
surplus stage-hf-upload.sh model org/repo card.md --no-such-option
surplus release.sh check --release extra
surplus release.sh check extra
surplus release.sh changelog extra
surplus release.sh tag extra
surplus release.sh bump 1.2.3 extra
surplus release.sh bump --no-such-option
surplus release.sh notes 1.2.3 extra

# --help after a command must not run the command.
if checked release.sh; then
    for cmd in "tag --help" "changelog -h" "bump --help" "check --release --help"; do
        before=$(snapshot)
        # shellcheck disable=SC2086  # the words of $cmd are the arguments
        expect_help release.sh Usage "$WORK/elsewhere" "$TREE/scripts/release.sh" $cmd
        unchanged "$before" "release.sh $cmd"
    done
fi

# The one argument sync-checkpoints.sh takes and ignores still gets past the check:
# the script goes on to look for mc, which the PATH here does not have.
if checked sync-checkpoints.sh; then
    run "$WORK/elsewhere" "$TREE/scripts/sync-checkpoints.sh" a-profile
    if [ "$RC" -eq 1 ] && [[ "$OUT" == *"mc (MinIO client) not found"* && "$ERR" == *"'a-profile' is ignored"* ]]; then
        pass
    else
        fail "sync-checkpoints.sh a-profile: accepted, and said to be ignored" "$(report)"
    fi
fi

echo ""
echo "$scanned scripts: $ran run, $skipped without --help yet (not run)"
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
