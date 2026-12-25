#!/usr/bin/env bash
# The one docker/.env reader (scripts/lib/env-file.sh) and the scripts that use it:
# a table of line forms, then the bugs found after #493 (an `export ` or indented
# DISABLED_SERVICES ignored, `WORKSTATION_HOST=h # c` read as `h#c`, a quoted or CRLF
# MINIO_ROOT_PASSWORD passed on with its quotes / CR). Runs copies of the real
# scripts in a scratch repo, with a fake `docker` and `openssl` left as it is.
#
# Usage: bash scripts/tests/test-env-file.sh   (exit 0 = all passed)
set -uo pipefail
REAL="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)" || exit 1
trap 'rm -rf "$TMP"' EXIT
PASS=0; FAIL=0
is() { # is <description> <expected> <actual>
    if [[ "$2" == "$3" ]]; then PASS=$((PASS+1))
    else FAIL=$((FAIL+1)); printf 'FAIL: %s\n  expected: %q\n  got:      %q\n' "$1" "$2" "$3"; fi
}

R="$TMP/repo"; BIN="$TMP/bin"; E="$R/docker/.env"
mkdir -p "$R/scripts" "$R/docker" "$BIN"
cp -R "$REAL/scripts/lib" "$R/scripts/"
cp "$REAL"/scripts/{init-secrets,setup-minio-buckets}.sh "$R/scripts/"
LIB="$R/scripts/lib"

# shellcheck source=../lib/env-file.sh
source "$REAL/scripts/lib/env-file.sh"

echo "env_file_value"
# description | file content (printf format) | expected value of KEY
table=(
    'plain|KEY=abc\n|abc'
    'no newline at the end|KEY=abc|abc'
    'export prefix|export KEY=abc\n|abc'
    'indented|   KEY=abc\n|abc'
    'indented with tab and export|\texport   KEY=abc\n|abc'
    'spaces around =|KEY = abc\n|abc'
    'surrounding spaces|KEY=  abc   \n|abc'
    'spaces inside|KEY=a b  c\n|a b  c'
    'equals inside|KEY=a=b==\n|a=b=='
    'hash inside a word|KEY=a#b\n|a#b'
    'inline comment|KEY=abc # note\n|abc'
    $'a tab before # is not a comment|KEY=abc\\t#d\\n|abc\t#d'
    'a space after the tab is|KEY=abc\t # note\n|abc'
    'double quotes|KEY="abc"\n|abc'
    'single quotes|KEY='\''abc'\''\n|abc'
    'quoted spaces kept|KEY=" a b "\n| a b '
    'quoted hash kept|KEY="a # b"\n|a # b'
    'comment after quotes|KEY="abc" # note\n|abc'
    'other quote inside quotes|KEY="it'\''s"\n|it'\''s'
    'unterminated quote left as is|KEY="abc\n|"abc'
    'CRLF|KEY=abc\r\n|abc'
    'CRLF quoted|KEY="abc"\r\n|abc'
    'CRLF comment|KEY=abc # note\r\n|abc'
    'last assignment wins|KEY=one\nKEY=two\n|two'
    'a later export line wins|KEY=one\nexport KEY=two\n|two'
    'a later empty line wins|KEY=one\nKEY=\n|'
    'so does one without a final newline|KEY=one\nKEY=|'
    'and an empty export line without one|KEY=one\nexport KEY =|'
    'a value starting with = keeps it|KEY==abc|=abc'
    'commented line ignored|KEY=abc\n# KEY=no\n  #KEY=no\n|abc'
    'longer key is another key|KEY_2=no\nMYKEY=no\nKEY=abc\n|abc'
    'missing key|OTHER=1\n|'
    'empty value|KEY=\n|'
    'empty quotes|KEY=""\n|'
    'nothing is expanded or run|KEY=$HOME $(echo x) `id` ;\n|$HOME $(echo x) `id` ;'
    'backslashes kept|KEY=a\\\\nb\n|a\\nb'
    'a BOM before the first key|\xEF\xBB\xBFKEY=abc\n|abc'
    'a BOM before an export line|\xEF\xBB\xBFexport KEY="abc"\r\n|abc'
    'a line inside a quoted block is not an assignment|KEY=real\nA="x\nKEY=inner\ny"\n|real'
    'a key only inside a block is not set|A="x\nKEY=inner\n"\n|'
    'single-quoted block|KEY=real\nA='\''x\nKEY=inner\n'\''\n|real'
    'an escaped quote does not close a block|KEY=real\nA="x\\"\nKEY=inner\n"\n|real'
    'CRLF block|KEY=real\r\nA="x\r\nKEY=inner\r\n"\r\n|real'
    'KEY: and dotted blocks are skipped too|A: "x\nKEY=in\n"\nb.c="y\nKEY=in\n"\n|'
    'the assignment after a block is read|A="x\nKEY=no\n" # c\nKEY=abc\n|abc'
    'a second quoted value on a line opens a block|KEY=real\nA="1" B="x\nKEY=inner\n"\n|real'
    'so does one after the end of a block|KEY=real\nA="x\n" B="y\nKEY=inner\n"\n|real'
    'an unquoted second value takes the rest of the line|A="1" B=2 C="x\nKEY=abc\n|abc'
    'an unterminated quote hides nothing|A="x\nKEY=abc\n|abc'
    'a commented quote opens nothing|# A="x\nKEY=abc\n# "\n|abc'
)
for row in "${table[@]}"; do
    name=${row%%|*}; rest=${row#*|}; content=${rest%|*}; want=${rest##*|}
    # shellcheck disable=SC2059  # the table holds printf formats (\n, \r, \t)
    printf "$content" > "$TMP/env"
    is "$name" "$want" "$(env_file_value "$TMP/env" KEY)"
done
# A UTF-8 locale must not let a stray lead byte join a line with the next one.
printf 'KEY=real\nA=y\xc3\nB="x\nKEY=inner\n"\n' > "$TMP/env"
is "utf8: a lead byte at a line end does not hide a block" "real" \
    "$(LC_ALL=C.UTF-8 bash -c 'source "$1/env-file.sh"; env_file_value "$2" KEY' _ "$LIB" "$TMP/env")"
is "the caller's locale is left alone" "1" \
    "$(LC_ALL=C.UTF-8 bash -c 'source "$1/env-file.sh"; env_file_value "$2" KEY >/dev/null; x=$(printf "\303\251"); echo "${#x}"' _ "$LIB" "$TMP/env")"
# A second assignment on a line (after a quoted value; compose reads it) is not read. When
# it is the one compose would take for KEY, say so on stderr, naming the key only.
second() { # <file content, printf format>: what KEY reads as, and the warnings
    # shellcheck disable=SC2059
    printf "$1" > "$TMP/env"
    local v
    v=$(env_file_value "$TMP/env" KEY 2>"$TMP/err")
    echo "rc=$? [$v] warned=$(grep -c 'KEY is assigned after another value' "$TMP/err") leaked=$(grep -c fake "$TMP/err")"
}
is "only a second assignment: warns"  "rc=0 [] warned=1 leaked=0"           "$(second 'A="x" KEY="fake-2"\n')"
is "a later second one: warns"        "rc=0 [fake-1] warned=1 leaked=0"     "$(second 'KEY=fake-1\nA="x" KEY=fake-2\n')"
is "twice on one line: warns"         "rc=0 [fake-1] warned=1 leaked=0"     "$(second 'KEY="fake-1" KEY="fake-2"\n')"
is "after the end of a block: warns"  "rc=0 [] warned=1 leaked=0"           "$(second 'A="x\ny" export KEY=fake-2\n')"
is "third on a line, KEY: form"       "rc=0 [] warned=1 leaked=0"           "$(second 'A="x" B="y"KEY: fake-2\n')"
is "a later line of its own wins"     "rc=0 [fake-3] warned=0 leaked=0"     "$(second 'A="x" KEY=fake-2\nKEY=fake-3\n')"
is "a comment after a quote"          "rc=0 [] warned=0 leaked=0"           "$(second 'A="x" # KEY=fake\n')"
is "part of an unquoted value"        "rc=0 [] warned=0 leaked=0"           "$(second 'A=x KEY=fake\n')"
is "part of an unquoted second value" "rc=0 [] warned=0 leaked=0"           "$(second 'A="x" B=y KEY=fake\n')"
is "inside a quoted value"            "rc=0 [] warned=0 leaked=0"           "$(second 'A="x" B="y\nC=\"z\" KEY=fake\n"\n')"
is "missing file" "rc=0 []" "$(set -e; v=$(env_file_value "$TMP/nope" KEY); echo "rc=$? [$v]")"
mkdir "$TMP/dir"
is "a directory: nothing, no error, set -e goes on" "rc=0" \
    "$(set -euo pipefail; env_file_value "$TMP/dir" KEY 2>&1; echo "rc=$?")"
is "missing key under set -euo pipefail" "rc=0 []" \
    "$(set -euo pipefail; printf 'A=1\n' > "$TMP/env"; v=$(env_file_value "$TMP/env" KEY); echo "rc=$? [$v]")"

echo "DISABLED_SERVICES (optional-services.sh)"
disabled() { # <file content, printf format> [VAR=value...]: the listed services
    # shellcheck disable=SC2059
    printf "$1" > "$E"; shift
    env -u DISABLED_SERVICES "$@" bash -c 'source "$1/optional-services.sh"; read -ra l <<< "$DISABLED_SERVICES_LIST"; echo "${l[*]-}"' _ "$LIB"
}
is "export line is honoured"       "langfuse" "$(disabled 'export DISABLED_SERVICES=langfuse\n')"
is "indented line is honoured"     "langfuse" "$(disabled '  DISABLED_SERVICES=langfuse\n')"
is "quoted list, commas, comment, CRLF" "langfuse openhands" \
    "$(disabled 'DISABLED_SERVICES="langfuse, openhands" # not here\r\n')"
is "a comment is not a name"       "" "$(disabled 'DISABLED_SERVICES= # langfuse\n')"
is "an exported variable wins"     "openhands" "$(disabled 'DISABLED_SERVICES=langfuse\n' DISABLED_SERVICES=openhands)"
is "an exported empty one wins"    "" "$(disabled 'DISABLED_SERVICES=langfuse\n' DISABLED_SERVICES=)"
is "an empty last line without a newline wins" "" "$(disabled 'DISABLED_SERVICES=langfuse\nDISABLED_SERVICES=')"

echo "WORKSTATION_HOST (workstation-host.sh)"
host() { # <file content> [VAR=value...]
    # shellcheck disable=SC2059
    printf "$1" > "$E"; shift
    env -u WORKSTATION_HOST "$@" bash -c 'set -euo pipefail; source "$1/workstation-host.sh"; echo "$WORKSTATION_HOST"' _ "$LIB"
}
is "inline comment is not part of the host" "h.lan" "$(host 'WORKSTATION_HOST=h.lan # c\n')"
is "export line is honoured"       "h.lan" "$(host 'export WORKSTATION_HOST=h.lan\n')"
is "quoted CRLF line"              "h.lan" "$(host 'WORKSTATION_HOST="h.lan"\r\n')"
is "missing: the default"          "10.10.10.2" "$(host 'A=1\n')"
is "an exported variable wins"     "other" "$(host 'WORKSTATION_HOST=h.lan\n' WORKSTATION_HOST=other)"

echo "MINIO_ROOT_PASSWORD (setup-minio-buckets.sh)"
# docker: records what `exec -e MINIO_ROOT_PASSWORD` would hand to the container
cat > "$BIN/docker" <<'STUB'
#!/usr/bin/env bash
case "$1" in
  inspect) echo true ;;
  exec) printf '%s' "$MINIO_ROOT_PASSWORD" > "$STUB_OUT" ;;
esac
STUB
chmod +x "$BIN/docker"
minio() { # <file content> [VAR=value...]: the password the container gets
    # shellcheck disable=SC2059
    printf "$1" > "$E"; shift
    : > "$TMP/pw"
    env -u MINIO_ROOT_PASSWORD "$@" PATH="$BIN:$PATH" STUB_OUT="$TMP/pw" \
        bash "$R/scripts/setup-minio-buckets.sh" > "$TMP/out" 2>&1
    echo "rc=$? [$(cat "$TMP/pw")]"
}
is "double quotes are removed"  "rc=0 [s3cret-pw]" "$(minio 'MINIO_ROOT_PASSWORD="s3cret-pw"\n')"
is "single quotes are removed"  "rc=0 [s3cret-pw]" "$(minio "MINIO_ROOT_PASSWORD='s3cret-pw'\n")"
is "CRLF line"                  "rc=0 [s3cret-pw]" "$(minio 'MINIO_ROOT_PASSWORD=s3cret-pw\r\n')"
is "export line with a comment" "rc=0 [s3cret-pw]" "$(minio 'export MINIO_ROOT_PASSWORD=s3cret-pw # c\n')"
is "an exported variable wins"  "rc=0 [from-env]" "$(minio 'MINIO_ROOT_PASSWORD=s3cret-pw\n' MINIO_ROOT_PASSWORD=from-env)"
is "not set: refused"           "rc=1 []" "$(minio 'A=1\n')"
minio 'MINIO_ROOT_PASSWORD="s3cret-pw"\n' >/dev/null
is "the password is not printed" "0" "$(grep -c s3cret "$TMP/out")"

echo "other callers"
in_lib() { # <file content> <lib> <command>: run with the lib sourced, REPO_ROOT = scratch repo
    # shellcheck disable=SC2059
    printf "$1" > "$E"
    env -u LOADOUT_API_KEY -u JUPYTER_TOKEN -u LOADOUT_NET_SUBNET REPO_ROOT="$R" \
        bash -c 'set -euo pipefail; source "$1/$2"; eval "$3"' _ "$LIB" "$2" "$3"
}
is "caddy_disabled: export line with a comment" "off" \
    "$(in_lib 'export CADDY_ENABLED="False" # no https here\r\n' boot-services.sh 'caddy_disabled && echo off || echo on')"
is "jupyter_token_usable: a quoted 'changeme' line with export is refused" "no" \
    "$(in_lib 'export JUPYTER_TOKEN="changeme" # old\r\n' jupyter-token.sh 'jupyter_token_usable && echo yes || echo no')"
is "loadout_load_api_key: export line with a comment" "k3y" \
    "$(in_lib "export LOADOUT_API_KEY='k3y' # manager\r\n" loadout-state.sh 'loadout_load_api_key; echo "${LOADOUT_API_KEY:-}"')"

# init-secrets.sh --ensure-*: an `export `/indented line counts as set (it was
# doubled by a new line, which rotated the value), and an empty one is filled in place.
ensure() { bash "$R/scripts/init-secrets.sh" "$1" > "$TMP/out" 2>&1 || cat "$TMP/out"; }
printf 'export JUPYTER_TOKEN=keep-me\n' > "$E"
ensure --ensure-jupyter-token
is "ensure: an export line is not replaced" "export JUPYTER_TOKEN=keep-me" "$(cat "$E")"
for flag_key in jupyter-token:JUPYTER_TOKEN mcp-token:MCP_AUTH_TOKEN langfuse-salt:LANGFUSE_SALT \
                webui-admin:WEBUI_ADMIN_PASSWORD webhook-token:ALERTMANAGER_WEBHOOK_TOKEN; do
    flag=${flag_key%:*}; key=${flag_key#*:}
    printf '%s=old\n  export %s=\n' "$key" "$key" > "$E"
    ensure "--ensure-$flag"
    value=$(env_file_value "$E" "$key")
    is "ensure-$flag: an empty export line gets the value" "yes" "$([[ "$value" =~ ^[0-9a-f]{32,}$ ]] && echo yes)"
    is "ensure-$flag: filled in place, prefix kept" "1" "$(grep -c "^  export $key=$value\$" "$E")"
done

# A line inside a quoted block is not the key's line: it is neither filled nor counted,
# and a BOM does not hide the first line.
block=$'NOTES="first\nJUPYTER_TOKEN=\nMCP_AUTH_TOKEN=\nLANGFUSE_SALT=\nWEBUI_ADMIN_PASSWORD=\nALERTMANAGER_WEBHOOK_TOKEN=\nlast"'
for flag_key in jupyter-token:JUPYTER_TOKEN mcp-token:MCP_AUTH_TOKEN langfuse-salt:LANGFUSE_SALT \
                webui-admin:WEBUI_ADMIN_PASSWORD webhook-token:ALERTMANAGER_WEBHOOK_TOKEN; do
    flag=${flag_key%:*}; key=${flag_key#*:}
    printf '%s\n' "$block" > "$E"
    ensure "--ensure-$flag"
    is "ensure-$flag: a quoted block is left as it was" "$block" "$(head -n 7 "$E")"
    is "ensure-$flag: the key is added after it" "1" "$(tail -n +8 "$E" | grep -Ec "^$key=[0-9a-f]{32,}\$")"
    printf '\xEF\xBB\xBF%s=keep-me\n' "$key" > "$E"
    ensure "--ensure-$flag"
    is "ensure-$flag: a value on a BOM line is not replaced" "keep-me" "$(env_file_value "$E" "$key")"
    printf '\xEF\xBB\xBF%s=\n' "$key" > "$E"
    ensure "--ensure-$flag"
    is "ensure-$flag: an empty BOM line is filled, not doubled" "1" "$(grep -c "$key=" "$E")"
done

echo "n8n key (n8n-key.sh)"
printf '{"encryptionKey": "abc123"}\n' > "$TMP/n8n-config"
printf "A=1\nexport N8N_ENCRYPTION_KEY='abc123' # old\r\n" > "$E"
out=$(N8N_CONFIG_FILE="$TMP/n8n-config" bash -c 'source "$1/n8n-key.sh"; n8n_retire_env_key "$2"' _ "$LIB" "$E" 2>&1)
is "export line removed" "A=1" "$(cat "$E")"
is "same key: no 'DIFFERS' warning" "0" "$(grep -c DIFFERS <<<"$out")"
n8n_block=$'NOTES="x\nN8N_ENCRYPTION_KEY=inner\ny"'
retire() { N8N_CONFIG_FILE="$TMP/n8n-config" bash -c 'source "$1/n8n-key.sh"; n8n_retire_env_key "$2"' _ "$LIB" "$E" 2>&1; }
printf '%s\nN8N_ENCRYPTION_KEY=abc123\n' "$n8n_block" > "$E"
retire >/dev/null
is "the key's line is removed, a quoted block is left" "$n8n_block" "$(cat "$E")"
printf '%s\n' "$n8n_block" > "$E"
is "only inside a block: nothing to retire" "" "$(retire)"
is "only inside a block: the file is unchanged" "$n8n_block" "$(cat "$E")"

echo
echo "passed $PASS, failed $FAIL"
(( FAIL == 0 ))
