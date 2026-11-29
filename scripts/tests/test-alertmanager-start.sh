#!/usr/bin/env bash
# Test harness for configs/prometheus/alertmanager-start.sh (the Alertmanager
# container entrypoint) against the real alertmanager.yml and a stub binary that
# records its arguments. No Docker, no network.
#
# Usage: bash scripts/tests/test-alertmanager-start.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SCRIPT="$ROOT/configs/prometheus/alertmanager-start.sh"
CONFIG="$ROOT/configs/prometheus/alertmanager.yml"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
check() {
    local desc=$1
    shift
    if "$@"; then PASSES=$((PASSES + 1)); echo "  ok   $desc"
    else FAILS=$((FAILS + 1)); echo "  FAIL $desc"; fi
}

cat > "$WORK/alertmanager" <<'EOF'
#!/bin/sh
echo "$@" > "$AM_ARGS_FILE"
EOF
chmod +x "$WORK/alertmanager"

# run_start <url-or-@unset>  -> sets OUT/URL_FILE/ARGS/STDERR for that run
run_start() {
    rm -f "$WORK/out.yml" "$WORK/url" "$WORK/args" "$WORK/err"
    if [ "$1" = "@unset" ]; then
        env -u ALERTMANAGER_EXTERNAL_WEBHOOK_URL \
            AM_BIN="$WORK/alertmanager" AM_CONFIG_SRC="$CONFIG" AM_CONFIG_OUT="$WORK/out.yml" \
            AM_URL_FILE="$WORK/url" AM_ARGS_FILE="$WORK/args" \
            sh "$SCRIPT" --storage.path=/alertmanager --web.listen-address=:9093 2> "$WORK/err"
    else
        ALERTMANAGER_EXTERNAL_WEBHOOK_URL="$1" \
            AM_BIN="$WORK/alertmanager" AM_CONFIG_SRC="$CONFIG" AM_CONFIG_OUT="$WORK/out.yml" \
            AM_URL_FILE="$WORK/url" AM_ARGS_FILE="$WORK/args" \
            sh "$SCRIPT" --storage.path=/alertmanager --web.listen-address=:9093 2> "$WORK/err"
    fi
}

has_external() { grep -q 'receiver: external' "$WORK/out.yml" && grep -q 'name: external' "$WORK/out.yml"; }
no_external() { ! grep -q 'receiver: external' "$WORK/out.yml" && ! grep -q 'name: external' "$WORK/out.yml" \
                && ! grep -q '# >>> external-receiver' "$WORK/out.yml" && ! grep -q '^ *- url_file' "$WORK/out.yml"; }
args_ok() { [ "$(cat "$WORK/args")" = "--config.file=$WORK/out.yml --storage.path=/alertmanager --web.listen-address=:9093" ]; }
mode_of() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }

echo "unset"
run_start @unset
check "exits 0"                          test $? -eq 0
check "no external receiver or route"   no_external
check "no url file"                      test ! -e "$WORK/url"
check "execs alertmanager with the rendered config plus the given flags" args_ok
check "says log-only"                    grep -q "log-only" "$WORK/err"

echo "empty / whitespace"
run_start "   "
check "treated as unset"                 no_external
check "no url file"                      test ! -e "$WORK/url"

echo "valid https URL"
run_start "https://ntfy.example.invalid/some-long-topic"
check "exits 0"                          test $? -eq 0
check "external route and receiver kept" has_external
check "url file holds the URL, no newline" test "$(cat "$WORK/url")" = "https://ntfy.example.invalid/some-long-topic" -a "$(wc -c < "$WORK/url")" -eq 44
check "url file is 0600"                 test "$(mode_of "$WORK/url")" = 600
check "config copied unchanged"          cmp -s "$CONFIG" "$WORK/out.yml"
check "execs alertmanager"               args_ok
check "the URL is not printed"           test ! -s "$WORK/err" -o -z "$(grep -F some-long-topic "$WORK/err")"

echo "surrounding whitespace is trimmed"
run_start " http://ntfy.local:8080/topic
"
check "url trimmed"                      test "$(cat "$WORK/url")" = "http://ntfy.local:8080/topic"
check "external kept"                    has_external

echo "not an http(s) URL"
for bad in "ntfy.sh/topic" "ftp://x/y" "https://" "just text"; do
    run_start "$bad"
    check "ignored: '$bad'"              no_external
    check "warns, still starts: '$bad'"  grep -q "WARNING" "$WORK/err"
    check "no url file: '$bad'"          test ! -e "$WORK/url"
done

echo "a stale url file is removed when the variable is unset"
printf 'old' > "$WORK/url"
run_start @unset
check "removed"                          test ! -e "$WORK/url"

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
