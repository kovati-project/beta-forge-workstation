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
export -n _ENV_CALLER_HAS   # each script run below notes its own caller's names

echo "env_file_value"
# description | file content (printf format) | expected value of KEY
table=(
    'plain|KEY=abc\n|abc'
    'inside the block of a bracketed name|A[0]="\nKEY=in\n"\n|'
    'inside the block of a name starting with a digit|1A: "\nKEY=in\n"\n|'
    'inside the block of a dashed or dotted first character|.b="\nKEY=in\n"\n-a="\nKEY=in\n"\n|'
    'after the block of a bracketed name|A="x" [b]="\nKEY=in\n"\nKEY=out\n|out'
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
    'inside the block of a non-ASCII name|\xc3\xa9="\nKEY=in\n"\n|'
    'inside the block of a name with a tab or other whitespace in it|A\tB="\nKEY=in\n"\nA\vB="\nKEY=in\n"\nA\fB="\nKEY=in\n"\n|'
    'inside the block of an exported such name|export\t\xc3\xa9\tB="\nKEY=in\n"\n|'
    'inside a block that opens after a non-breaking space|A=\xc2\xa0"\nKEY=in\n"\nB=\xc2\x85"\nKEY=in\n"\n|'
    'after the block of a non-ASCII name|\xc3\xa9="\nKEY=in\n"\nKEY=out\n|out'
)
for row in "${table[@]}"; do
    name=${row%%|*}; rest=${row#*|}; content=${rest%|*}; want=${rest##*|}
    # shellcheck disable=SC2059  # the table holds printf formats (\n, \r, \t)
    printf "$content" > "$TMP/env"
    is "$name" "$want" "$(env_file_value "$TMP/env" KEY)"
done
printf 'KEY=abc\x1c\n' > "$TMP/env"
is "a trailing control character is kept" $'abc\x1c' "$(env_file_value "$TMP/env" KEY)"
# whitespace compose skips that [[:space:]] does not have (NEL, NBSP, U+2003, U+3000)
nbsp=$'\xc2\xa0' nel=$'\xc2\x85' em=$'\xe2\x80\x83' wide=$'\xe3\x80\x80'
for line in "KEY$nbsp=v" "${nbsp}KEY=v" "KEY$nel=v" "$nel${em}export ${nbsp}KEY=$nbsp'v'" \
            "$wide KEY = v$em$wide" "KEY=${nbsp}v$nbsp # c"; do
    printf '%s\n' "$line" > "$TMP/env"
    is "unicode space: $(printf %q "$line")" "v" "$(env_file_value "$TMP/env" KEY)"
    is "...and for env_file_compose" "1:v" \
        "$(env_file_compose "$TMP/env" KEY && echo "$ENV_FILE_LINE:$ENV_FILE_VALUE")"
    is "...and it is a KEY= line that can be edited" "0:" \
        "$(env_file_can_edit "$TMP/env" KEY; echo "$?:$ENV_FILE_UNREAD")"
done
printf 'KEY=%sv\n' "$em" > "$TMP/env"
is "a U+2003 after = is part of the value, as in compose" "${em}v" "$(env_file_value "$TMP/env" KEY)"
printf '\xc3\xa0=1\nKEY\xc3\xa0=no\nKEY=v\xc3\xa0\n' > "$TMP/env"
is "a letter ending in the byte of a NBSP is no space" $'v\xc3\xa0' "$(env_file_value "$TMP/env" KEY)"
is "...in a name neither" $'\xc3\xa0 KEY\xc3\xa0 KEY' "$(env_file_names "$TMP/env" | tr '\n' ' ' | sed 's/ $//')"
run=""
for _ in {1..40}; do run+=" $nbsp$wide$nel"; done   # longer than the window the trim looks at
printf 'KEY=v%s\n' "$run" > "$TMP/env"
is "a long run of mixed whitespace at the end is trimmed" "v" "$(env_file_value "$TMP/env" KEY)"
printf 'KEY=a%20000s\n' "" > "$TMP/env"
is "20000 spaces at the end are trimmed in under 5 s" "a" \
    "$(timeout 5 bash -c 'source "$1/env-file.sh"; env_file_value "$2" KEY' _ "$LIB" "$TMP/env")"
# Long values: the reader copied the whole value once per step, so these took far longer.
{ printf 'KEY=first\nKEY='; head -c 100000 /dev/zero | tr '\0' a; printf '\nB=x\n'; } > "$TMP/env"
is "a 100000 character value is read in under 2 s" "100000" \
    "$(timeout 2 bash -c 'source "$1/env-file.sh"; env_file_value "$2" KEY' _ "$LIB" "$TMP/env" | wc -c)"
{ printf 'KEY=v'; head -c 60000 /dev/zero | sed 's/\x00/\xe3\x80\x80/g'; echo; } > "$TMP/env"
is "60000 wide spaces at the end are trimmed in under 5 s" "v" \
    "$(timeout 5 bash -c 'source "$1/env-file.sh"; env_file_value "$2" KEY' _ "$LIB" "$TMP/env")"
printf 'KEY=1\nKEY=\n' > "$TMP/env"
is "an empty last assignment wins" "" "$(env_file_value "$TMP/env" KEY)"
# compose reads `export<VT>KEY` as the name; after another space the VT is only space
printf 'KEY=1\nexport\vKEY=2\n' > "$TMP/env"
is "a vertical tab right after export is part of the name" "1" "$(env_file_value "$TMP/env" KEY)"
printf 'KEY=1\nexport \vKEY=2\n' > "$TMP/env"
is "...but not after a space" "2" "$(env_file_value "$TMP/env" KEY)"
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
# and answers the listing of the lifecycle rules
cat > "$BIN/docker" <<'STUB'
#!/usr/bin/env bash
case "$1" in
  inspect) echo true ;;
  exec)
    case "$*" in
      *" sh -c "*) printf '%s' "$MINIO_ROOT_PASSWORD" > "$STUB_OUT" ;;
      *" ilm rule ls "*) echo '{"status":"success","config":{"Rules":[{"Expiration":{"Days":90},"ID":"x","Status":"Enabled"}]}}' ;;
    esac ;;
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

# The writers edit whole lines. Where an edit would lose or change something else, the
# earlier lines are left byte-identical: a new last line is appended, which compose takes,
# or, for a value compose already reads, nothing is written. Only an unclosed quote (a
# file compose cannot read) is refused, naming the key and the line only.
echo "edits that would touch more than the key"
refuses() { # <description> <KEY> <file content, printf format> <command...>
    local what=$1 key=$2 rc=0
    # shellcheck disable=SC2059
    printf "$3" > "$E"; shift 3
    cp "$E" "$TMP/before"
    rm -f "$E".bak-*
    "$@" > "$TMP/out" 2>&1 || rc=$?
    is "$what: the file is byte-identical" "yes" "$(cmp -s "$TMP/before" "$E" && echo yes || cat "$E")"
    is "$what: says which key is not changed" "yes" "$(grep -Eq "$key (is )?not changed|Leaving $key" "$TMP/out" && echo yes || cat "$TMP/out")"
    is "$what: no value is printed" "0" "$(grep -c fake "$TMP/out")"
    REFUSED_RC=$rc
}
init() { bash "$R/scripts/init-secrets.sh" "$1"; }
# what compose reads for KEY, as line:value
composed() { if env_file_compose "$E" "$1"; then echo "$ENV_FILE_LINE:$ENV_FILE_VALUE"; else echo unset; fi; }
# kept_then_appended <description> <KEY>: the file of before the run is still there byte for
# byte, the line after it assigns KEY a new hex value, and that is what compose and the
# reader get.
kept_then_appended() {
    local what=$1 key=$2 size lines new
    size=$(stat -c %s "$TMP/before")
    is "$what: the earlier lines are byte-identical" "yes" "$(head -c "$size" "$E" | cmp -s - "$TMP/before" && echo yes || cat "$E")"
    lines=$(awk 'END { print NR }' "$TMP/before")
    new=$(sed -n "$((lines + 1))p" "$E")
    is "$what: a new line for the key is next" "yes" "$([[ "$new" =~ ^$key=[0-9a-f]{30,}$ ]] && echo yes || cat "$E")"
    is "$what: compose takes the new value" "$((lines + 1)):${new#*=}" "$(composed "$key")"
    is "$what: the host scripts read it" "${new#*=}" "$(env_file_value "$E" "$key")"
    is "$what: no value is printed" "0" "$(grep -Ec 'fake|[0-9a-f]{30}' "$TMP/out")"
}
for flag_key in jupyter-token:JUPYTER_TOKEN mcp-token:MCP_AUTH_TOKEN langfuse-salt:LANGFUSE_SALT \
                webui-admin:WEBUI_ADMIN_PASSWORD webhook-token:ALERTMANAGER_WEBHOOK_TOKEN; do
    flag=${flag_key%:*}; k=${flag_key#*:}
    for form in \
        "an unclosed quote, key missing|A=\"fake-multi\n" \
        "an unclosed quote, key empty|$k=\nA=\"fake-multi\n" \
        "an unclosed quote after a second assignment|A=\"x\" $k=fake-old\nB=\"fake-multi\n"; do
        refuses "ensure-$flag, ${form%%|*}" "$k" "${form#*|}" init "--ensure-$flag"
        is "ensure-$flag, ${form%%|*}: exit status" "4" "$REFUSED_RC"
    done
    # compose reads no value, and rewriting a line would lose or cut off something (or
    # would not reach the line compose reads): a new last line, the others left alone
    for form in \
        "an empty second assignment|FOO=\"a\" $k=\n" \
        "an empty KEY: line|$k:\n" \
        "an empty value before a second key|$k=\"\" OTHER=\"fake-v\"\n" \
        "an empty value before a block|$k=\"\" X=\"fake-multi\nfake-more\"\n" \
        "a later empty second assignment|$k=\nA=\"x\" $k=\"\" # fake\n" \
        "its own earlier value spans lines|$k=\"fake-multi\nfake-more\"\n$k=\n" \
        "an empty KEY: line without a newline|A=1\n$k: \"\""; do
        name=${form%%|*}
        # shellcheck disable=SC2059
        printf "${form#*|}" > "$E"
        cp "$E" "$TMP/before"
        others="$(composed OTHER) $(composed X) $(composed FOO) $(composed A)"
        rc=0; init "--ensure-$flag" > "$TMP/out" 2>&1 || rc=$?
        is "ensure-$flag, $name: exits 0" "0" "$rc"
        [[ "$name" != *"without a newline" ]] || printf '\n' >> "$TMP/before"
        kept_then_appended "ensure-$flag, $name" "$k"
        is "ensure-$flag, $name: compose reads the other keys as before" "$others" \
            "$(composed OTHER) $(composed X) $(composed FOO) $(composed A)"
        cp "$E" "$TMP/before"
        init "--ensure-$flag" > "$TMP/out" 2>&1
        is "ensure-$flag, $name: a second run changes nothing" "yes" "$(cmp -s "$TMP/before" "$E" && echo yes)"
    done
    # compose reads a value where the scripts do not: it is set, so nothing is written.
    # The webhook token is the exception: loadout-manager does not read it there either.
    for form in \
        "1|a second assignment|A=\"x\" $k=fake-old\n" \
        "2|on the closing line of a block|A=\"fake\nfake\" $k=\"fake-old\"\n" \
        "1|a KEY: line|$k: fake-old\n" \
        "2|a later second assignment|$k=\nA=\"x\" $k=fake-old B=fake\n" \
        "1|twice on one line|$k=\"\" $k=fake-old\n"; do
        IFS='|' read -r at name content <<<"$form"
        # shellcheck disable=SC2059
        printf "$content" > "$E"
        cp "$E" "$TMP/before"
        seen=$(composed "$k")
        rc=0; init "--ensure-$flag" > "$TMP/out" 2>&1 || rc=$?
        is "ensure-$flag, $name: exits 0" "0" "$rc"
        case "$flag" in
            webhook-token)
                kept_then_appended "ensure-$flag, $name" "$k"
                is "ensure-$flag, $name: warns that the manager did not read it" "1" \
                    "$(grep -c "$k is on line $at of .*webhook would stay unauthenticated" "$TMP/out")" ;;
            *)
                if [[ "$flag" == mcp-token ]]; then   # the other MCP and Dify keys are added after it
                    is "ensure-$flag, $name: compose reads the same token" "$seen" "$(composed "$k")"
                else
                    is "ensure-$flag, $name: the file is byte-identical" "yes" "$(cmp -s "$TMP/before" "$E" && echo yes || cat "$E")"
                fi
                is "ensure-$flag, $name: warns with the line number" "1" "$(grep -c "$k is set for compose on line $at of" "$TMP/out")"
                is "ensure-$flag, $name: no value is printed" "0" "$(grep -c fake "$TMP/out")" ;;
        esac
    done
    # other keys' lines of those forms are not in the way, nor is a form compose reads over
    keep=$'A="x" B=y\nC="multi\nline" D="z"\nE: f'
    printf '%s\n' "$keep" > "$E"
    ensure "--ensure-$flag"
    is "ensure-$flag: added beside other keys' combined lines" "$keep" "$(head -n 4 "$E")"
    is "ensure-$flag: ...after them" "1" "$(tail -n +5 "$E" | grep -Ec "^$k=[0-9a-f]{32,}\$")"
    printf '%s\nA="x" %s=old\n%s="" # c\n' "$keep" "$k" "$k" > "$E"
    ensure "--ensure-$flag"
    is "ensure-$flag: its own later line wins and is filled" "1" "$(sed -n 6p "$E" | grep -Ec "^$k=[0-9a-f]{32,}\$")"
    is "ensure-$flag: ...the earlier combined line is kept" "$keep"$'\n'"A=\"x\" $k=old" "$(head -n 5 "$E")"
done

# The groups: a key in the way is appended, one compose reads is left, the rest are added.
printf 'A=1\nB="x" DIFY_INIT_PASSWORD=\nDIFY_PLUGIN_DAEMON_KEY="" C=fake-v\n' > "$E"
cp "$E" "$TMP/before"
rc=0; init --ensure-dify-keys > "$TMP/out" 2>&1 || rc=$?
is "ensure-dify-keys, two keys in the way: exits 0" "0" "$rc"
is "...the earlier lines are byte-identical" "yes" "$(head -c "$(stat -c %s "$TMP/before")" "$E" | cmp -s - "$TMP/before" && echo yes)"
is "...all five keys have a value for compose" "0" "$(for n in DIFY_INNER_API_KEY DIFY_PLUGIN_DAEMON_KEY DIFY_SANDBOX_API_KEY DIFY_REDIS_PASSWORD DIFY_INIT_PASSWORD; do composed "$n"; done | grep -c unset)"
is "...and C is as it was" "3:fake-v" "$(composed C)"
printf 'B="x" DIFY_INIT_PASSWORD=fake-old\n' > "$E"
ensure --ensure-dify-keys
is "ensure-dify-keys, one key set for compose only: the others are added" "4 0" \
    "$(grep -Ec '^DIFY_(INNER_API|PLUGIN_DAEMON|SANDBOX_API|REDIS)' "$E") $(grep -c '^DIFY_INIT_PASSWORD=' "$E")"
refuses "ensure-dify-keys, an unclosed quote" DIFY_INNER_API_KEY 'A="fake-multi\n' init --ensure-dify-keys
is "ensure-dify-keys, an unclosed quote: exit status" "4" "$REFUSED_RC"
printf 'MCP_BROWSER_TOKEN="" B="fake-v"\n' > "$E"
rc=0; init --ensure-mcp-token > "$TMP/out" 2>&1 || rc=$?
is "ensure-mcp-token, a server token in the way: exits 0" "0" "$rc"
is "...the line is as it was" 'MCP_BROWSER_TOKEN="" B="fake-v"' "$(head -n 1 "$E")"
is "...every MCP token has a value for compose" "0" "$(for n in MCP_AUTH_TOKEN MCP_{FILESYSTEM,BROWSER,CODE_EXEC,FETCH}_TOKEN; do composed "$n"; done | grep -c unset)"
is "...and B is as it was" "1:fake-v" "$(composed B)"
is "...no value is printed" "0" "$(grep -c fake "$TMP/out")"

# A compose-only value that refers to a variable is set only if it expands to something:
# else compose reads it empty, and the key is added.
unset NOPE NOPE2 SRC
for flag_key in jupyter-token:JUPYTER_TOKEN mcp-token:MCP_AUTH_TOKEN langfuse-salt:LANGFUSE_SALT \
                webui-admin:WEBUI_ADMIN_PASSWORD webhook-token:ALERTMANAGER_WEBHOOK_TOKEN; do
    flag=${flag_key%:*}; k=${flag_key#*:}
    for form in \
        "KEY: \${UNSET}|$k: \${NOPE}\n" \
        "KEY: \$UNSET|$k: \$NOPE\n" \
        "KEY: quoted \${UNSET}|$k: \"\${NOPE}\"\n" \
        "a second assignment of \${UNSET}|A=\"x\" $k=\${NOPE}\n" \
        "a variable that is itself empty|SRC=\${NOPE}\n$k: \${SRC}\n" \
        "a variable assigned further down|$k: \$SRC\nSRC=fake-src\n"; do
        # shellcheck disable=SC2059
        printf "${form#*|}" > "$E"
        cp "$E" "$TMP/before"
        rc=0; init "--ensure-$flag" > "$TMP/out" 2>&1 || rc=$?
        is "ensure-$flag, ${form%%|*}: exits 0" "0" "$rc"
        kept_then_appended "ensure-$flag, ${form%%|*}" "$k"
    done
    # compose does read something through the reference: writing a value would replace it
    [[ "$flag" != webhook-token ]] || continue
    for form in \
        "a variable from the file|SRC=fake-src\n$k: \${SRC}\n|" \
        "a variable from earlier on the line|SRC=\"fake-src\" $k=\$SRC\n|" \
        "a variable from the environment|$k: \${SRC}\n|fake-env" \
        "a default|$k: \${NOPE:-fake-default}\n|"; do
        IFS='|' read -r name content exported <<<"$form"
        # shellcheck disable=SC2059
        printf "$content" > "$E"
        cp "$E" "$TMP/before"
        rc=0
        if [[ -n "$exported" ]]; then
            SRC=$exported init "--ensure-$flag" > "$TMP/out" 2>&1 || rc=$?
        else
            init "--ensure-$flag" > "$TMP/out" 2>&1 || rc=$?
        fi
        is "ensure-$flag, $name: exits 0" "0" "$rc"
        # the other MCP tokens are added after it
        is "ensure-$flag, $name: the earlier lines are all that names the key" "0" "$(grep -c "^$k=" "$E")"
        is "ensure-$flag, $name: the earlier lines are byte-identical" "yes" "$(head -c "$(stat -c %s "$TMP/before")" "$E" | cmp -s - "$TMP/before" && echo yes || cat "$E")"
        is "ensure-$flag, $name: says it is set" "1" "$(grep -c "$k is set for compose on line" "$TMP/out")"
        is "ensure-$flag, $name: no value is printed" "0" "$(grep -c fake "$TMP/out")"
    done
done
printf 'DIFY_INIT_PASSWORD: ${NOPE}\nDIFY_REDIS_PASSWORD: $NOPE\n' > "$E"
rc=0; init --ensure-dify-keys > "$TMP/out" 2>&1 || rc=$?
is "ensure-dify-keys, two keys that expand to nothing: exits 0" "0" "$rc"
is "...all five keys are added" "5" "$(grep -Ec '^DIFY_[A-Z_]+=[0-9a-f]{30,}$' "$E")"

# The wrappers the deploy and start scripts use: with an unclosed quote they name the line,
# not a missing file or openssl, and do not say to run the flag again.
for row in jupyter-token.sh:ensure_jupyter_token:JUPYTER_TOKEN mcp-token.sh:ensure_mcp_token:MCP_AUTH_TOKEN \
           langfuse-salt.sh:ensure_langfuse_salt:LANGFUSE_SALT webui-admin.sh:ensure_webui_admin:WEBUI_ADMIN_PASSWORD; do
    IFS=: read -r lib fn k <<<"$row"
    out=$(in_lib 'A=1\nB="fake-open\n' "$lib" "rc=0; $fn || rc=\$?; echo rc=\$rc" 2>&1)
    is "$fn, unclosed quote: returns 4" "rc=4" "$(tail -n 1 <<<"$out")"
    is "$fn: names the line" "1" "$(grep -c "$k was not added to .*: the quote opened on line 2 is never closed" <<<"$out")"
    is "$fn: blames nothing else, asks for no rerun of the flag" "0" "$(grep -Ec 'openssl|writable|--ensure-|fake' <<<"$out")"
done

n8n_refuses() { # <description> <content>
    refuses "n8n, $1" N8N_ENCRYPTION_KEY "$2" retire
    is "n8n, $1: the caller goes on" "0" "$REFUSED_RC"
    is "n8n, $1: no backup is made" "" "$(find "$R/docker" -name '.env.bak-*')"
}
printf '{"encryptionKey": "fake-n8n"}\n' > "$TMP/n8n-config"
n8n_refuses "a second key on its line"    'N8N_ENCRYPTION_KEY="fake-n8n" OTHER="fake-v"\n'
n8n_refuses "a block opens on its line"   'N8N_ENCRYPTION_KEY="fake-n8n" X="fake-multi\nfake-more"\n'
n8n_refuses "its value spans lines"       'A=1\nN8N_ENCRYPTION_KEY="fake-n8n\nfake-more"\n'
n8n_refuses "an unclosed quote"           'N8N_ENCRYPTION_KEY=fake-n8n\nA="fake-multi\n'
n8n_refuses "also a second assignment"    'N8N_ENCRYPTION_KEY=fake-n8n\nA="x" N8N_ENCRYPTION_KEY=fake-b\n'
n8n_refuses "also a KEY: line above"      'N8N_ENCRYPTION_KEY: fake-x\nN8N_ENCRYPTION_KEY=fake-n8n\n'
n8n_refuses "also a second one above"     'A="x" N8N_ENCRYPTION_KEY=fake-x\nN8N_ENCRYPTION_KEY=fake-n8n\n'
n8n_refuses "also after a block above"    'A="fake\nfake" N8N_ENCRYPTION_KEY=fake-x\nN8N_ENCRYPTION_KEY=fake-n8n\n'
# shellcheck disable=SC2059
printf 'N8N_ENCRYPTION_KEY: fake-x\nN8N_ENCRYPTION_KEY=fake-n8n\n' > "$E"
is "n8n: ...also for a caller with pipefail, which goes on" "0 2" \
    "$(N8N_CONFIG_FILE="$TMP/n8n-config" bash -c 'set -euo pipefail; source "$1/n8n-key.sh"; n8n_retire_env_key "$2"' _ "$LIB" "$E" >/dev/null 2>&1; echo "$? $(grep -c N8N_ "$E")")"
# shellcheck disable=SC2016
printf 'A="x" B=y\nN8N_ENCRYPTION_KEY="fake-n8n" # c\nC="multi\nline"\n' > "$E"
retire >/dev/null
is "n8n: other keys' combined lines are not in the way" $'A="x" B=y\nC="multi\nline"' "$(cat "$E")"

echo "env_file_compose"
compose_line() { # <file content, printf format>: status and line for KEY
    # shellcheck disable=SC2059
    printf "$1" > "$TMP/env"
    local rc=0
    env_file_compose "$TMP/env" KEY || rc=$?
    echo "$rc [$ENV_FILE_LINE]"
}
is "own line"                       "0 [1]" "$(compose_line 'KEY=a\n')"
is "BOM, export, CRLF"              "0 [1]" "$(compose_line '\xEF\xBB\xBFexport KEY="a"\r\n')"
is "the last assignment counts"     "1 []"  "$(compose_line 'KEY=a\nA="x" KEY=\n')"
is "...and here it has a value"     "0 [2]" "$(compose_line 'KEY=\nA="x" KEY=b\n')"
is "empty quotes before a second"   "1 []"  "$(compose_line 'KEY="" B=y\n')"
is "CRLF, empty"                    "1 []"  "$(compose_line 'KEY: \r\n')"
is "a value over several lines"     "0 [1]" "$(compose_line 'A="x" KEY="\nabc"\n')"
is "inside another value: not set"  "1 []"  "$(compose_line 'A="\nKEY=a\n"\n')"
is "part of an unquoted value"      "1 []"  "$(compose_line 'A=x KEY=a\n')"
is "unclosed quote: compose fails"  "1 []"  "$(compose_line 'KEY=a\nA="x\n')"
is "missing key"                    "1 []"  "$(compose_line 'A=a\n')"
is "after a non-ASCII name"         "0 [2]" "$(compose_line 'A=x\n\xc3\xa9=\x27\x27KEY=b\n')"
is "after a name with a tab in it"  "0 [1]" "$(compose_line 'A\tB=\x27\x27KEY=b\n')"
is "inside a non-ASCII name's value" "1 []" "$(compose_line '\xc3\xa9="\nKEY=b"\n')"
printf 'A="x" KEY="a b" # c\n' > "$TMP/env"
env_file_compose "$TMP/env" KEY
is "the value is parsed like the reader's" "a b" "$ENV_FILE_VALUE"

# `$` as compose 2 interpolates it (checked against `docker compose config`)
# description | file content (printf format) | line:value compose reads, or unset
unset NOPE NOPE2 SRC
table=(
    'unset, braces|KEY: ${NOPE}\n|unset'
    'unset, bare|KEY: $NOPE\n|unset'
    'unset, second assignment|A="x" KEY=${NOPE}\n|unset'
    'unset in double quotes|KEY: "${NOPE}"\n|unset'
    'single quotes keep it|KEY: '\''${NOPE}'\''\n|1:${NOPE}'
    'unset, then a comment|KEY: ${NOPE} # c\n|unset'
    'CRLF|KEY: ${NOPE}\r\n|unset'
    'two unset|KEY: ${NOPE}$NOPE2\n|unset'
    'text around it|KEY: a-${NOPE}-b\n|1:a--b'
    'from an earlier line|SRC=abc\nKEY: ${SRC}\n|2:abc'
    'from a later line: nothing|KEY: ${SRC}\nSRC=abc\n|unset'
    'from earlier on the line|SRC="abc" KEY=$SRC\n|1:abc'
    'from a KEY: line|SRC: abc\nKEY: $SRC\n|2:abc'
    'from a value that expands to nothing|SRC=${NOPE}\nKEY: ${SRC}\n|unset'
    'from a single-quoted value|SRC='\''$x'\''\nKEY: ${SRC}\n|2:$x'
    'redefined from itself|SRC=abc\nSRC=${SRC}\nKEY: $SRC\n|3:abc'
    'default for unset|KEY: ${NOPE:-d}\n|1:d'
    'default that is unset too|KEY: ${NOPE:-${NOPE2}}\n|unset'
    'nested default|KEY: ${NOPE-${NOPE2:-d}}x\n|1:dx'
    '- keeps a set empty value|SRC=\nKEY: ${SRC-d}\n|unset'
    ':- replaces it|SRC=\nKEY: ${SRC:-d}\n|2:d'
    ':+ for a set value|SRC=a\nKEY: ${SRC:+d}\n|2:d'
    ':+ for unset|KEY: ${NOPE:+d}\n|unset'
    '+ for a set empty value|SRC=\nKEY: ${SRC+d}\n|2:d'
    'required and missing: compose fails|KEY: ${NOPE:?m}\n|unset'
    'broken reference: compose fails|KEY: ${NOPE\n|unset'
    'dollar dollar is a dollar|KEY: $$NOPE\n|1:$NOPE'
    'escaped in double quotes|KEY: "\\$NOPE"\n|1:$NOPE'
    'not escaped outside quotes|KEY: \\$NOPE\n|1:\'
    'a dollar before no name|KEY: $1\n|1:$1'
)
for row in "${table[@]}"; do
    IFS='|' read -r name content want <<<"$row"
    # shellcheck disable=SC2059
    printf "$content" > "$E"
    is "env_file_compose: $name" "$want" "$(composed KEY)"
done
printf 'SRC=abc\nKEY: ${SRC}\n' > "$E"
is "env_file_compose: the environment wins over the file" "2:from-env" "$(SRC=from-env composed KEY)"
is "env_file_compose: ...set and empty too" "unset" "$(SRC='' composed KEY)"
is "env_file_compose: no strict-mode error" "abc" \
    "$(bash -c 'set -euo pipefail; source "$1"; env_file_compose "$2" KEY; echo "$ENV_FILE_VALUE"' _ "$LIB/env-file.sh" "$E" 2>&1)"

# compose never reads a quoted value over several lines as empty: it holds a newline
for content in 'KEY="\n"\n' 'KEY: "\n\n"\n' "KEY='\n'\n" 'KEY="\r\n"\r\n' 'KEY="${NOPE}\n${NOPE}"\n' \
               'KEY="$NOPE\n"\n' 'A="\n"\nKEY: ${A}\n' 'A="$NOPE\n"\nKEY: ${A}\n'; do
    # shellcheck disable=SC2059
    printf "$content" > "$E"
    is "env_file_compose: a value over several lines is one ($(printf %q "$content"))" "0" \
        "$(env_file_compose "$E" KEY; echo $?)"
done
# A variable bash sets, or one these scripts export, is not there for every compose:
# only the file counts for it.
for name in SHLVL _ OLDPWD REPO_ROOT WORKSTATION_HOST; do
    printf 'KEY: ${%s}\n' "$name" > "$E"
    is "env_file_compose: \$$name of the script's own shell is not a value" "unset" \
        "$(_ENV_CALLER_HAS=" "; export OLDPWD=/fake REPO_ROOT=/fake WORKSTATION_HOST=fake.lan; composed KEY)"
    [[ "$name" != _ ]] || continue
    printf '%s=fake-file\nKEY: ${%s}\n' "$name" "$name" > "$E"
    is "env_file_compose: ...\$$name from the file is" "2:fake-file" \
        "$(_ENV_CALLER_HAS=" "; export OLDPWD=/fake REPO_ROOT=/fake WORKSTATION_HOST=fake.lan; composed KEY)"
done
# What the caller of the script passed in does count, also for a script run by another
# that has sourced env-file.sh; what only these scripts set does not.
for name in REPO_ROOT WORKSTATION_HOST OLDPWD; do
    printf 'LANGFUSE_SALT: ${%s}\n' "$name" > "$E"
    cp "$E" "$TMP/before"
    env -u _ENV_CALLER_HAS "$name=$TMP" bash "$R/scripts/init-secrets.sh" --ensure-langfuse-salt > "$TMP/out" 2>&1
    is "ensure: the caller's \$$name is a value" "yes" "$(cmp -s "$TMP/before" "$E" && echo yes || cat "$E")"
    env -u _ENV_CALLER_HAS "$name=$TMP" LIB="$LIB" R="$R" bash -c 'source "$LIB/env-file.sh"
        bash "$R/scripts/init-secrets.sh" --ensure-langfuse-salt' > "$TMP/out" 2>&1
    is "ensure: ...also through a script that runs it (\$$name)" "yes" "$(cmp -s "$TMP/before" "$E" && echo yes || cat "$E")"
    # an empty one is replaced by the scripts, so it is not the caller's value
    # (REPO_ROOT apart: each script assigns it itself)
    [[ "$name" != REPO_ROOT ]] || continue
    env -u _ENV_CALLER_HAS "$name=" bash "$R/scripts/init-secrets.sh" --ensure-langfuse-salt > "$TMP/out" 2>&1
    is "ensure: no \$$name of the caller: a value is added" "1" "$(grep -Ec '^LANGFUSE_SALT=[0-9a-f]{64}$' "$E")"
done
# as the deploy scripts do it: source, then export, then run init-secrets.sh
for row in 'WORKSTATION_HOST|source "$R/scripts/lib/workstation-host.sh"' \
           'REPO_ROOT|REPO_ROOT=$R; source "$R/scripts/lib/env-file.sh"; export REPO_ROOT' \
           'OLDPWD|source "$R/scripts/lib/env-file.sh"; cd /; cd "$R"'; do
    name=${row%%|*}
    printf 'LANGFUSE_SALT: ${%s}\n' "$name" > "$E"
    env -u _ENV_CALLER_HAS -u REPO_ROOT -u WORKSTATION_HOST -u OLDPWD R="$R" \
        bash -c "${row#*|}"'; bash "$R/scripts/init-secrets.sh" --ensure-langfuse-salt' > "$TMP/out" 2>&1
    is "ensure: a \$$name a calling script set is not a value" "1" "$(grep -Ec '^LANGFUSE_SALT=[0-9a-f]{64}$' "$E")"
done
is "start-all.sh exports REPO_ROOT only after env-file.sh is sourced" "yes" \
    "$(awk '/^source .*lib\/env-file\.sh/{s=NR} /^export REPO_ROOT/{e=NR} END{print (s && e > s) ? "yes" : "no"}' "$REAL/scripts/start-all.sh")"
# compose fills PWD in when it has none, so it counts
printf 'LANGFUSE_SALT: ${PWD}\n' > "$E"
cp "$E" "$TMP/before"
ensure --ensure-langfuse-salt
is "ensure: \$PWD is a value" "yes" "$(cmp -s "$TMP/before" "$E" && echo yes || cat "$E")"

# A write that fails is a failure, also for a caller under `||`, where set -e is off.
if (( EUID )); then
    for row in mcp-token.sh:ensure_mcp_token:MCP_AUTH_TOKEN jupyter-token.sh:ensure_jupyter_token:JUPYTER_TOKEN \
               langfuse-salt.sh:ensure_langfuse_salt:LANGFUSE_SALT webui-admin.sh:ensure_webui_admin:WEBUI_ADMIN_PASSWORD \
               ::ALERTMANAGER_WEBHOOK_TOKEN; do
        IFS=: read -r lib fn k <<<"$row"
        for content in 'A=1\n' "$k=\n"; do
            # shellcheck disable=SC2059
            printf "$content" > "$E"
            cp "$E" "$TMP/before"
            chmod 444 "$E"
            if [[ -n "$lib" ]]; then
                out=$(env REPO_ROOT="$R" bash -c 'set -euo pipefail; source "$1/$2"; rc=0; "$3" || rc=$?; echo rc=$rc' _ "$LIB" "$lib" "$fn" 2>&1)
            else
                out=$(rc=0; init --ensure-webhook-token 2>&1 || rc=$?; echo "rc=$rc")
            fi
            chmod 644 "$E"
            is "unwritable docker/.env, $k ($content): returns 1" "rc=1" "$(tail -n 1 <<<"$out")"
            is "...the file is as it was" "yes" "$(cmp -s "$TMP/before" "$E" && echo yes)"
            is "...nothing is reported as written" "0" "$(grep -c 'generated and written' <<<"$out")"
        done
    done
    for flag in mcp-token dify-keys; do
        printf 'A=1\n' > "$E"
        chmod 444 "$E"
        rc=0; init "--ensure-$flag" > "$TMP/out" 2>&1 || rc=$?
        chmod 644 "$E"
        is "unwritable docker/.env, --ensure-$flag: exits 1" "1 0" "$rc $(grep -c 'generated and written' "$TMP/out")"
    done
else
    echo "  (skipped: root writes a mode 444 file)"
fi

# A sed that fails, prints nothing or prints part of the file: docker/.env stays byte for
# byte as it was and the step returns 1, also under `||`, where set -e is off (#549).
# `fail` breaks every call, `value-fail` only the value read; the others only the rewrite (its script has `s|(`).
mkdir -p "$TMP/badsed"
cat > "$TMP/badsed/sed" <<'FAKE'
#!/usr/bin/env bash
[[ "$SED_BREAKS" != fail ]] || exit 1
[[ "$SED_BREAKS" != value-fail || "$*" != *'/=/p'* ]] || exit 1
[[ "$SED_BREAKS" != accept-fail || "$*" != *MCP_ACCEPT_LEGACY_TOKEN* ]] || exit 1
[[ "$*" == *'s|('* ]] || exec "$REAL_SED" "$@"
case "$SED_BREAKS" in
    rewrite-fail)    exit 1 ;;
    rewrite-partial) "$REAL_SED" "$@" | head -n 1; exit 1 ;;
    rewrite-empty)   exit 0 ;;
    rewrite-short)   "$REAL_SED" "$@" | head -n 2 ;;
esac
FAKE
chmod +x "$TMP/badsed/sed"
REAL_SED=$(command -v sed)
badsed() { # <mode> <command...>: prints its output, then rc=<status>
    local mode=$1 rc=0
    shift
    env PATH="$TMP/badsed:$PATH" REAL_SED="$REAL_SED" SED_BREAKS="$mode" WORKSTATION_HOST=fake.lan \
        "$@" 2>&1 || rc=$?
    echo "rc=$rc"
}
unchanged() { cmp -s "$TMP/before" "$E" && echo yes || echo no; }
for row in webhook-token:ALERTMANAGER_WEBHOOK_TOKEN langfuse-salt:LANGFUSE_SALT mcp-token:MCP_AUTH_TOKEN \
           jupyter-token:JUPYTER_TOKEN webui-admin:WEBUI_ADMIN_PASSWORD dify-keys:DIFY_INNER_API_KEY; do
    IFS=: read -r flag k <<<"$row"
    for mode in fail rewrite-fail rewrite-partial rewrite-empty rewrite-short; do
        printf 'A=fake-a\n%s=\nZ=fake-z\n' "$k" > "$E"
        cp "$E" "$TMP/before"
        out=$(badsed "$mode" bash "$R/scripts/init-secrets.sh" "--ensure-$flag")
        is "sed $mode, --ensure-$flag: returns 1, file as it was" "rc=1 yes" "$(tail -n 1 <<<"$out") $(unchanged)"
        is "...nothing is reported as written, no value printed" "0 0" \
            "$(grep -c 'generated and written' <<<"$out") $(grep -cE '[0-9a-f]{32}' <<<"$out")"
    done
    # a key that is there with a value is not taken for missing, and not added again
    printf '%s=fake-kept\n' "$k" > "$E"
    cp "$E" "$TMP/before"
    out=$(badsed fail bash "$R/scripts/init-secrets.sh" "--ensure-$flag")
    is "sed fail, --ensure-$flag over a set key: returns 1, file as it was" "rc=1 yes" "$(tail -n 1 <<<"$out") $(unchanged)"
done
# the per-server MCP tokens are optional (exit 0, a warning), the file still is not touched
for mode in rewrite-fail rewrite-empty rewrite-short; do
    printf 'MCP_AUTH_TOKEN=fake-shared\nMCP_FILESYSTEM_TOKEN=\nDIFY_INNER_API_KEY=fake-a\nDIFY_PLUGIN_DAEMON_KEY=fake-b\nDIFY_SANDBOX_API_KEY=fake-c\nDIFY_REDIS_PASSWORD=fake-d\nDIFY_INIT_PASSWORD=fake-e\n' > "$E"
    cp "$E" "$TMP/before"
    out=$(badsed "$mode" bash "$R/scripts/init-secrets.sh" --ensure-mcp-token)
    is "sed $mode, per-server MCP tokens: warned, file as it was" "rc=0 yes 1" \
        "$(tail -n 1 <<<"$out") $(unchanged) $(grep -c 'per-server MCP tokens could not be added' <<<"$out")"
done
for row in mcp-token.sh:ensure_mcp_token:MCP_AUTH_TOKEN jupyter-token.sh:ensure_jupyter_token:JUPYTER_TOKEN \
           langfuse-salt.sh:ensure_langfuse_salt:LANGFUSE_SALT webui-admin.sh:ensure_webui_admin:WEBUI_ADMIN_PASSWORD; do
    IFS=: read -r lib fn k <<<"$row"
    printf 'A=fake-a\n%s=\nZ=fake-z\n' "$k" > "$E"
    cp "$E" "$TMP/before"
    out=$(badsed rewrite-empty env REPO_ROOT="$R" bash -c 'set -euo pipefail; source "$1/$2"; rc=0; "$3" || rc=$?; exit $rc' _ "$LIB" "$lib" "$fn")
    is "sed rewrite-empty, $fn under ||: returns 1, file as it was" "rc=1 yes" "$(tail -n 1 <<<"$out") $(unchanged)"
done
# a last line without a newline stays one, and the fill still works with the real sed
printf 'A=fake-a\nJUPYTER_TOKEN=' > "$E"
ensure --ensure-jupyter-token
is "fill: last line without a newline" "1 1" "$(grep -Ec '^JUPYTER_TOKEN=[0-9a-f]{32}$' "$E") $(wc -l < "$E")"

printf 'A[0]="x" KEY=two\n' > "$E"
is "env_file_compose: an assignment after a bracketed name" "1:two" "$(composed KEY)"
printf 'MCP_AUTH_TOKEN=""\nA[0]="\nMCP_AUTH_TOKEN=fake-inside\n"\n' > "$E"
cp "$E" "$TMP/before"
ensure --ensure-mcp-token
is "ensure: a line inside a bracketed name's block is left" "MCP_AUTH_TOKEN=fake-inside" "$(sed -n 3p "$E")"
printf 'A[0]="\nMCP_AUTH_TOKEN=fake-inside\n"\n' > "$E"
cp "$E" "$TMP/before"
ensure --ensure-mcp-token
is "ensure: ...and is not taken for the token" "yes" \
    "$([[ "$(composed MCP_AUTH_TOKEN)" =~ ^4:[0-9a-f]{64}$ ]] && echo yes || cat "$E")"

# A later assignment that only compose reads, and reads as empty, leaves it without the
# value on the KEY= line: --ensure-* adds one. A later one with a value, or a reference on
# the KEY= line itself, is left alone.
for flag_key in jupyter-token:JUPYTER_TOKEN mcp-token:MCP_AUTH_TOKEN langfuse-salt:LANGFUSE_SALT \
                webui-admin:WEBUI_ADMIN_PASSWORD webhook-token:ALERTMANAGER_WEBHOOK_TOKEN; do
    flag=${flag_key%:*}; k=${flag_key#*:}
    for form in \
        "an empty KEY: line|$k=fake-old\n$k: \"\"\n" \
        "an empty second assignment|$k=fake-old\nA=\"x\" $k=\n" \
        "empty again on its own line|$k=\"fake-old\" $k=\"\"\n" \
        "a reference to nothing|$k=fake-old\n$k: \${NOPE}\n" \
        "a shell variable|export $k=fake-old\n$k: \$SHLVL\n"; do
        name="ensure-$flag, a value then ${form%%|*}"
        # shellcheck disable=SC2059
        printf "${form#*|}" > "$E"
        cp "$E" "$TMP/before"
        rc=0; init "--ensure-$flag" > "$TMP/out" 2>&1 || rc=$?
        is "$name: exits 0" "0" "$rc"
        kept_then_appended "$name" "$k"
        cp "$E" "$TMP/before"
        init "--ensure-$flag" > "$TMP/out" 2>&1
        is "$name: a second run changes nothing" "yes" "$(cmp -s "$TMP/before" "$E" && echo yes)"
    done
    for form in \
        "a later KEY: line with a value|$k=fake-old\n$k: fake-new\n" \
        "a later second assignment with a value|$k=fake-old\nA=\"x\" $k=fake-new\n" \
        "a reference on its own line|$k=\${NOPE}\n" \
        "an empty one that a KEY= line follows|A=\"x\" $k=\n$k=fake-new\n" \
        "a KEY: line in a file compose cannot read|$k=fake-old\n$k: \"\"\nA=\"fake-open\n"; do
        name="ensure-$flag, ${form%%|*}"
        # shellcheck disable=SC2059
        printf "${form#*|}" > "$E"
        cp "$E" "$TMP/before"
        rc=0; init "--ensure-$flag" > "$TMP/out" 2>&1 || rc=$?
        is "$name: exits 0" "0" "$rc"
        is "$name: the lines are kept" "yes" "$(head -c "$(stat -c %s "$TMP/before")" "$E" | cmp -s - "$TMP/before" && echo yes || cat "$E")"
        is "$name: no line is added for the key" "$(grep -c "$k" "$TMP/before")" "$(grep -c "$k" "$E")"
    done
done

# Writes go through env_file_write and env_append (follow-up to #553): a failed read, a
# failed tail or a full disk must not damage docker/.env. All values are fake.
echo "failed reads and writes"
mkdir -p "$R/configs/postgres" "$TMP/badtail" "$TMP/badcat" "$TMP/badcopy"
cp "$REAL/configs/postgres/init.sql.template" "$R/configs/postgres/"
printf '#!/bin/sh\nexit 1\n' > "$TMP/badtail/tail"
# fails on reading docker/.env
cat > "$TMP/badcat/cat" <<'FAKE'
#!/usr/bin/env bash
[[ "$*" != docker/.env ]] || exit 1
exec "$REAL_CAT" "$@"
FAKE
# fails part-way through the copy over docker/.env
cat > "$TMP/badcopy/cat" <<'FAKE'
#!/usr/bin/env bash
[[ "$*" == *.bak-write-* ]] || exec "$REAL_CAT" "$@"
head -c 5 "$1"
exit 1
FAKE
chmod +x "$TMP/badtail/tail" "$TMP/badcat/cat" "$TMP/badcopy/cat"
REAL_CAT=$(command -v cat)
faked() { # <fake dir> <flag>: prints the script's output, then rc=<status>
    local rc=0
    env PATH="$TMP/$1:$PATH" REAL_CAT="$REAL_CAT" WORKSTATION_HOST=fake.lan \
        bash "$R/scripts/init-secrets.sh" "$2" 2>&1 || rc=$?
    echo "rc=$rc"
}
leftovers() { compgen -G "$E.bak-*" | wc -l; }
dbpw="LANGFUSE_DB_PASSWORD=fake0000fake0000\nDIFY_DB_PASSWORD=fake1111fake1111\n"
rm -f "$E".bak-*

printf 'A=1\nZ=2' > "$E"
out=$(faked badtail --ensure-webhook-token)
is "failing tail: the last line is not joined" "rc=0 Z=2 1" \
    "$(tail -n 1 <<<"$out") $(sed -n 2p "$E") $(grep -Ec '^ALERTMANAGER_WEBHOOK_TOKEN=[0-9a-f]{32}$' "$E")"
rm -f "$R/configs/postgres/init.sql"
printf "${dbpw}Z=2" > "$E"
out=$(faked badtail --render-postgres-init)
is "failing tail: nor by the N8N_DB_PASSWORD append" "rc=0 Z=2 1" \
    "$(tail -n 1 <<<"$out") $(sed -n 3p "$E") $(grep -Ec '^N8N_DB_PASSWORD=[0-9a-f]{32}$' "$E")"

# fill and append, for each way a step writes
writes=(--ensure-webhook-token:ALERTMANAGER_WEBHOOK_TOKEN --ensure-langfuse-salt:LANGFUSE_SALT
        --ensure-mcp-token:MCP_AUTH_TOKEN --ensure-jupyter-token:JUPYTER_TOKEN
        --ensure-webui-admin:WEBUI_ADMIN_PASSWORD --ensure-dify-keys:DIFY_INNER_API_KEY
        --render-postgres-init:N8N_DB_PASSWORD)
pad=$(printf 'x%.0s' {1..1500})
for row in "${writes[@]}"; do
    IFS=: read -r flag k <<<"$row"
    for content in "${dbpw}PAD=$pad\nZ=2" "${dbpw}$k=\nPAD=$pad\n"; do
        rm -f "$R/configs/postgres/init.sql"
        # shellcheck disable=SC2059
        printf "$content" > "$E"
        cp "$E" "$TMP/before"

        out=$(faked badcat "$flag")
        is "$flag, unreadable: rc=1, file unchanged" "rc=1 yes 0" "$(tail -n 1 <<<"$out") $(unchanged) $(leftovers)"

        # a full disk: nothing may grow past 1024 bytes
        rc=0; (trap '' XFSZ; ulimit -f 1; WORKSTATION_HOST=fake.lan bash "$R/scripts/init-secrets.sh" "$flag") > "$TMP/out" 2>&1 || rc=$?
        is "$flag, full disk: rc=1, file unchanged, no copy left" "1 yes 0" "$rc $(unchanged) $(leftovers)"

        out=$(faked badcopy "$flag")
        copy=$(compgen -G "$E.bak-write-*")
        is "$flag, failed copy: rc=1 and one recovery copy" "rc=1 1" "$(tail -n 1 <<<"$out") $(leftovers)"
        is "...mode 600, the old lines and the new value" "600 yes 1" \
            "$(stat -c %a "$copy") $(grep -q '^PAD=x' "$copy" && echo yes) $(grep -Ec "^$k=[0-9a-f]+\$" "$copy")"
        is "...its path is printed, no contents" "yes 0" \
            "$(grep -qF "$copy" <<<"$out" && echo yes) $(grep -cF -e "$pad" -e "$(sed -n "s/^$k=\(..*\)/\1/p" "$copy")" <<<"$out")"
        restore=$(grep -E '^ +test -s .* && rm ' <<<"$out")
        eval "$restore"
        is "...the printed command restores it" "1 0" "$(grep -Ec "^$k=[0-9a-f]+\$" "$E") $(leftovers)"
        cp "$E" "$TMP/restored"
        eval "$restore" 2>/dev/null
        is "...run a second time it leaves docker/.env alone" "yes" "$(cmp -s "$TMP/restored" "$E" && echo yes)"
        rm -f "$E".bak-*
    done
done

# --ensure-mcp-token goes on past a failed step, but not past a damaged file
printf 'MCP_AUTH_TOKEN=fake-mcp\n' > "$E"
out=$(faked badcopy --ensure-mcp-token)
is "--ensure-mcp-token, failed copy of a later key: exits 1, writes no more" "rc=1 1" "$(tail -n 1 <<<"$out") $(leftovers)"
rm -f "$E".bak-*

printf 'A=1\nJUPYTER_TOKEN=\n' > "$E"
ensure --ensure-jupyter-token
is "a successful write leaves no copy" "0" "$(leftovers)"
is "the copy's name is gitignored" "0" "$(git -C "$REAL" check-ignore -q docker/.env.bak-write-abc123; echo $?)"

# the value read fails on its own: the key is set, and must not be replaced
for row in "${writes[@]}"; do
    IFS=: read -r flag k <<<"$row"
    rm -f "$R/configs/postgres/init.sql"
    printf "${dbpw}$k=fake2222fake2222\n" > "$E"
    cp "$E" "$TMP/before"
    out=$(badsed value-fail bash "$R/scripts/init-secrets.sh" "$flag")
    is "$flag, the value read fails: rc=1, not rotated" "rc=1 yes" "$(tail -n 1 <<<"$out") $(unchanged)"
done
is "env_file_value: a failing sed is not a missing key" "rc=2" \
    "$(badsed value-fail bash -c 'source "$1/env-file.sh"; env_file_value "$2" A' _ "$LIB" "$E" | tail -n 1)"

# n8n-key.sh: the same write
printf '{"encryptionKey": "fake-key"}' > "$TMP/n8n-config"
printf 'A=1\nN8N_ENCRYPTION_KEY=fake-key\n' > "$E"
cp "$E" "$TMP/before"
rc=0; out=$(env PATH="$TMP/badcopy:$PATH" REAL_CAT="$REAL_CAT" N8N_CONFIG_FILE="$TMP/n8n-config" \
    bash -c 'source "$1/n8n-key.sh"; n8n_retire_env_key "$2"' _ "$LIB" "$E" 2>&1) || rc=$?
copy=$(compgen -G "$E.bak-write-*")
is "n8n key, failed copy: returns 1, recovery copy kept" "1 A=1" "$rc $(cat "$copy")"
is "...no other copy of the secrets left than it and the backup" "2" "$(leftovers)"
rm -f "$E".bak-*
printf 'A=1\nN8N_ENCRYPTION_KEY=fake-key\n' > "$E"
retire > /dev/null
is "n8n key: only the backup is left" "A=1 1" "$(cat "$E") $(leftovers)"
rm -f "$E".bak-*

# A write that did not finish leaves docker/.env.bak-write-*: until that is resolved nothing
# is added to docker/.env or applied from it, also by a later process (follow-up to #555).
echo "an unfinished write"
rm -f "$E".bak-*
sed 's#/dev/tty#/nonexistent/tty#g' "$R/scripts/init-secrets.sh" > "$R/scripts/init-secrets-notty.sh"
# "y" only when there is a docker/.env to confirm; then a blank GitHub username and PAT
full_run() { { [[ ! -e "$E" ]] || echo y; printf '\n\n'; } | WORKSTATION_HOST=fake.lan bash "$R/scripts/init-secrets-notty.sh"; }
stale=$E.bak-write-abc123
complete="${dbpw}MCP_AUTH_TOKEN=fake-mcp\nHUGGINGFACE_TOKEN=fake-hf\nZ=fake-z\n"
cut_short() { # docker/.env cut inside its second line, the complete content beside it
    # shellcheck disable=SC2059
    printf "$complete" > "$stale"; chmod 600 "$stale"
    head -c 50 "$stale" > "$E"
    cp "$E" "$TMP/before"; cp "$stale" "$TMP/kept"
}
refused() { # <description> <status>: $TMP/out is what the run said
    is "$1: rc=1, file and copy as they were" "1 yes yes 1" \
        "$2 $(unchanged) $(cmp -s "$TMP/kept" "$stale" && echo yes) $(leftovers)"
    is "$1: names the copy, how to restore it and how to drop it" "1 1 1" \
        "$(grep -c "is kept in $stale " "$TMP/out") $(grep -Fxc "      test -s $stale && cat $stale > $E && rm $stale" "$TMP/out") $(grep -Fxc "      rm $stale" "$TMP/out")"
    is "$1: prints no value, reports nothing written" "0 0" \
        "$(grep -c -e fake -e '[0-9a-f]\{32\}' "$TMP/out") $(grep -c 'generated and written' "$TMP/out")"
}
for row in "${writes[@]}"; do
    flag=${row%%:*}
    cut_short
    rm -f "$R/configs/postgres/init.sql"
    rc=0; init "$flag" > "$TMP/out" 2>&1 || rc=$?
    refused "$flag over a cut-short file" "$rc"
done
is "--render-postgres-init: no init.sql from a cut-short file" "no" "$([[ -e "$R/configs/postgres/init.sql" ]] && echo yes || echo no)"
cut_short
rc=0; full_run > "$TMP/out" 2>&1 || rc=$?
refused "full run over a cut-short file" "$rc"
cut_short
rc=0; bash -c 'source "$1/env-file.sh"; env_file_write "$2" NEW' _ "$LIB" "$E" > "$TMP/out" 2>&1 || rc=$?
refused "env_file_write over a cut-short file" "$rc"
cut_short
printf 'N8N_ENCRYPTION_KEY=fake-key\n' >> "$E"; cp "$E" "$TMP/before"
rc=0; retire > "$TMP/out" || rc=$?
refused "n8n key over a cut-short file" "$rc"
cut_short
rc=0; retire > "$TMP/out" || rc=$?
refused "n8n key, its line lost with the cut" "$rc"

for row in mcp-token.sh:ensure_mcp_token jupyter-token.sh:ensure_jupyter_token \
           langfuse-salt.sh:ensure_langfuse_salt webui-admin.sh:ensure_webui_admin; do
    IFS=: read -r lib fn <<<"$row"
    cut_short
    rc=0; env REPO_ROOT="$R" bash -c 'source "$1/$2"; "$3"' _ "$LIB" "$lib" "$fn" > "$TMP/out" 2>&1 || rc=$?
    refused "$fn" "$rc"
    is "$fn: gives no other cause or remedy" "0" "$(grep -Ec 'openssl|not writable|--ensure-' "$TMP/out")"
done

cut_short
init --ensure-jupyter-token > "$TMP/out" 2>&1
eval "$(grep -E '^ +test -s .* && rm ' "$TMP/out")"
is "the printed command completes the write" "yes 0" "$(cmp -s "$TMP/kept" "$E" && echo yes) $(leftovers)"
ensure --ensure-jupyter-token
is "...and the next run goes on" "1" "$(grep -Ec '^JUPYTER_TOKEN=[0-9a-f]{32}$' "$E")"

# the file is gone: the printed command must not create it readable by others
printf 'A=fake-a\n' > "$stale"; rm -f "$E"
rc=0; full_run > "$TMP/out" 2>&1 || rc=$?
is "no docker/.env but a copy: the full run refuses" "1 no" "$rc $([[ -e "$E" ]] && echo yes || echo no)"
( umask 022; eval "$(grep -E '^ +\(umask 077; test -s .* && rm ' "$TMP/out")" )
is "...its command restores it mode 600" "600 A=fake-a 0" "$(stat -c %a "$E" 2>/dev/null) $(cat "$E" 2>/dev/null) $(leftovers)"

# left by a run stopped after the copy: nothing to restore, so it does not block
printf 'A=fake-a\n' > "$E"; cp "$E" "$stale"
rc=0; init --ensure-jupyter-token > "$TMP/out" 2>&1 || rc=$?
is "a copy equal to docker/.env: removed, the run goes on" "0 1 0" \
    "$rc $(grep -c '^JUPYTER_TOKEN=' "$E") $(leftovers)"

# killed while writing the new content (SIGXFSZ, not caught): nothing to restore either
printf 'PAD=%s\n' "$pad" > "$E"; cp "$E" "$TMP/before"
# (the braces: bash reports the signal on the stderr of the shell that waits)
{ ( ulimit -c 0; ulimit -f 1; exec bash "$R/scripts/init-secrets.sh" --ensure-jupyter-token ) > "$TMP/out" 2>&1; } 2>/dev/null
is "killed mid-write: file unchanged, no partial copy under the restore name" "yes 0" \
    "$(unchanged) $(compgen -G "$E.bak-write-*" | wc -l)"
rc=0; init --ensure-jupyter-token > "$TMP/out" 2>&1 || rc=$?
is "...and the next run is not blocked" "0 1" "$rc $(grep -c '^JUPYTER_TOKEN=' "$E")"
rm -f "$E".bak-*

# The full run writes the same checked way
old='A=fake-a\nHUGGINGFACE_TOKEN=fake-hf\n'
# shellcheck disable=SC2059
printf "$old" > "$E"; cp "$E" "$TMP/before"
rc=0; (trap '' XFSZ; ulimit -f 1; full_run) > "$TMP/out" 2>&1 || rc=$?
is "full run, full disk: rc=1, file unchanged" "1 yes" "$rc $(unchanged)"
is "...only the backup beside it" "0 1" "$(compgen -G "$E.bak-write-*" | wc -l) $(leftovers)"
rm -f "$E".bak-* "$E"
rc=0; (trap '' XFSZ; ulimit -f 1; full_run) > "$TMP/out" 2>&1 || rc=$?
is "full run, first install, full disk: rc=1, no docker/.env left" "1 no 0" \
    "$rc $([[ -e "$E" ]] && echo yes || echo no) $(leftovers)"
# shellcheck disable=SC2059
printf "$old" > "$E"
rc=0; printf 'y\n\n\n' | env PATH="$TMP/badcopy:$PATH" REAL_CAT="$REAL_CAT" WORKSTATION_HOST=fake.lan \
    bash "$R/scripts/init-secrets-notty.sh" > "$TMP/out" 2>&1 || rc=$?
copy=$(compgen -G "$E.bak-write-*")
is "full run, failed copy: rc=1, one complete copy, mode 600" "1 600 1 1" \
    "$rc $(stat -c %a "$copy") $(grep -c '^HUGGINGFACE_TOKEN=fake-hf$' "$copy") $(grep -c '^WORKSTATION_HOST=fake.lan$' "$copy")"
is "...no value is printed" "0" "$(grep -c -e fake-hf -e '[0-9a-f]\{32\}' "$TMP/out")"
eval "$(grep -E '^ +test -s .* && rm ' "$TMP/out")"
is "...the printed command completes it" "1 0" \
    "$(grep -Ec '^WEBUI_SECRET_KEY=[0-9a-f]{64}$' "$E") $(compgen -G "$E.bak-write-*" | wc -l)"
rm -f "$E".bak-* "$E"
rc=0; full_run > "$TMP/out" 2>&1 || rc=$?
is "full run, first install: written mode 600, no copy left" "0 600 1 0" \
    "$rc $(stat -c %a "$E") $(grep -Ec '^WEBUI_SECRET_KEY=[0-9a-f]{64}$' "$E") $(leftovers)"
rm -f "$E".bak-* "$R/configs/postgres/init.sql"

# MCP_ACCEPT_LEGACY_TOKEN that cannot be read is not the same as unset
printf 'MCP_AUTH_TOKEN=fake-mcp\nMCP_ACCEPT_LEGACY_TOKEN=0\n' > "$E"
out=$(badsed accept-fail bash "$R/scripts/init-secrets.sh" --ensure-mcp-token)
is "unreadable MCP_ACCEPT_LEGACY_TOKEN: said so, not taken for unset" "rc=0 1 0" \
    "$(tail -n 1 <<<"$out") $(grep -c 'Could not read MCP_ACCEPT_LEGACY_TOKEN' <<<"$out") $(grep -c 'existing clients keep working' <<<"$out")"

# n8n-key.sh: no file can be made next to docker/.env (directory not writable)
mkdir -p "$TMP/badmktemp"
printf '#!/bin/sh\necho "mktemp: failed to create file" >&2\nexit 1\n' > "$TMP/badmktemp/mktemp"
chmod +x "$TMP/badmktemp/mktemp"
printf 'A=1\nN8N_ENCRYPTION_KEY=fake-key\n' > "$E"; cp "$E" "$TMP/before"
rc=0; PATH="$TMP/badmktemp:$PATH" retire > "$TMP/out" || rc=$?
is "n8n key, mktemp fails: status 2, file unchanged, said so" "2 yes 1 0" \
    "$rc $(unchanged) $(grep -c 'N8N_ENCRYPTION_KEY was not removed' "$TMP/out") $(grep -c fake "$TMP/out")"

# Several copies: on a host where a write already failed before the check existed, later
# runs added to the cut file, so only the oldest copy is complete. No copy is offered.
echo "several unfinished writes"
good=$E.bak-write-zzz111   # not first by name: the order is by time
bad=$E.bak-write-aaa222
two_copies() {
    rm -f "$E".bak-*
    # shellcheck disable=SC2059
    printf "$complete" > "$good"; chmod 600 "$good"; touch -d '2 hours ago' "$good"
    printf '%s' "${dbpw:0:9}JUPYTER_TOKEN=fake-new" > "$bad"; chmod 600 "$bad"; touch -d '1 hour ago' "$bad"
    head -c 9 "$good" > "$E"
    cp "$E" "$TMP/before"
}
size_of() { wc -c < "$1"; }
listed()  { grep -E "^      $E\.bak-write-" "$TMP/out" | sed "s#^ *$E\.bak-write-##; s#  .*##" | tr '\n' ' '; }
two_copies
rc=0; init --ensure-jupyter-token > "$TMP/out" 2>&1 || rc=$?
is "two copies: rc=1, nothing written, both kept" "1 yes 2" "$rc $(unchanged) $(leftovers)"
is "...both are listed, oldest first" "zzz111 aaa222 " "$(listed)"
is "...with size and time" "1 1" \
    "$(grep -Ec "^      $good  $(size_of "$good") bytes, written [0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8}\$" "$TMP/out") $(grep -Ec "^      $bad  $(size_of "$bad") bytes, written " "$TMP/out")"
is "...no command restores or removes a given copy" "0" "$(grep -Ec '(cat|cp|rm|mv) +[^ ]*\.bak-write-(zzz111|aaa222)' "$TMP/out")"
is "...says how to choose" "1 1" "$(grep -c 'usually the oldest' "$TMP/out") $(grep -Fxc '      chosen=<one of the paths above>' "$TMP/out")"
is "...no value is printed" "0" "$(grep -c -e fake -e '[0-9a-f]\{32\}' "$TMP/out")"
pick=$(grep -E '^      test -s "\$chosen" ' "$TMP/out")
( unset chosen; eval "$pick" ) 2>/dev/null
is "...the command does nothing before a copy is chosen" "yes 2" "$(unchanged) $(leftovers)"
( chosen=$good; eval "$pick" )
is "...with the chosen copy it restores it" "yes" "$(cmp -s "$E.bak-kept-zzz111" "$E" && echo yes)"
is "...and renames every copy, none deleted" "0 2" \
    "$(compgen -G "$E.bak-write-*" | wc -l) $(compgen -G "$E.bak-kept-*" | wc -l)"
rc=0; init --ensure-jupyter-token > "$TMP/out" 2>&1 || rc=$?
is "...and the next run goes on" "0 1" "$rc $(grep -c '^JUPYTER_TOKEN=' "$E")"

# restored by hand while the other copy is still there: that one must not be offered next
two_copies; cp "$good" "$E"; cp "$E" "$TMP/before"
rc=0; init --ensure-jupyter-token > "$TMP/out" 2>&1 || rc=$?
is "one of two copies restored: still refused, both kept" "1 yes 2" "$rc $(unchanged) $(leftovers)"
is "...the matching one is marked" "1 0" \
    "$(grep -c "^      $good .*<- same content as $E now\$" "$TMP/out") $(grep -c "^      $bad .*same content" "$TMP/out")"
is "...no command writes the other over docker/.env" "0" "$(grep -Ec 'cat [^ ]*aaa222' "$TMP/out")"

# the file is gone: the command must not create it readable by others
two_copies; rm -f "$E"
rc=0; bash -c 'source "$1/env-file.sh"; env_file_complete "$2"' _ "$LIB" "$E" > "$TMP/out" 2>&1 || rc=$?
( umask 022; chosen=$good; eval "$(grep -E '^      \(umask 077; test -s ' "$TMP/out")" )
is "no docker/.env, two copies: restored mode 600" "1 600 0" \
    "$rc $(stat -c %a "$E" 2>/dev/null) $(compgen -G "$E.bak-write-*" | wc -l)"
rm -f "$E".bak-* "$E"

# a checkout path with a space: the listed path has to work after `chosen=` too
spaced="$TMP/check out/docker"; mkdir -p "$spaced"
printf 'A=fake-a\nB=fake-b\n' > "$spaced/.env.bak-write-zzz111"; touch -d '2 hours ago' "$spaced/.env.bak-write-zzz111"
printf 'A=fake-a\nC=fake-c\n' > "$spaced/.env.bak-write-aaa222"
printf 'A=fake' > "$spaced/.env"
rc=0; bash -c 'source "$1/env-file.sh"; env_file_complete "$2"' _ "$LIB" "$spaced/.env" > "$TMP/out" 2>&1 || rc=$?
pasted=$(sed -nE 's/^      (.*)  [0-9]+ bytes, written .*/\1/p' "$TMP/out" | head -n 1)
pick=$(grep -E '^      test -s "\$chosen" ' "$TMP/out")
( unset chosen; eval "chosen=$pasted"; eval "$pick" ) > /dev/null 2>&1
is "space in the path: the listed path, pasted after chosen=, restores that copy" "1 yes 0 2" \
    "$rc $(cmp -s "$spaced/.env.bak-kept-zzz111" "$spaced/.env" && echo yes) $(compgen -G "$spaced/.env.bak-write-*" | wc -l) $(compgen -G "$spaced/.env.bak-kept-*" | wc -l)"

# one copy, and docker/.env is not what a failed write leaves of it
printf 'A=fake-a\nB=fake-b\n' > "$E.bak-write-abc123"; printf 'A=fake-a\nC=fake-c\n' > "$E"
rc=0; bash -c 'source "$1/env-file.sh"; env_file_complete "$2"' _ "$LIB" "$E" > "$TMP/out" 2>&1 || rc=$?
is "one copy, docker/.env changed since: caution" "1 1" "$rc $(grep -c 'CAUTION: .* is not the start of that copy' "$TMP/out")"
for cut in 'A=fake' ''; do
    printf '%s' "$cut" > "$E"
    bash -c 'source "$1/env-file.sh"; env_file_complete "$2"' _ "$LIB" "$E" > "$TMP/out" 2>&1
    is "one copy, docker/.env only cut short ($(wc -c < "$E") bytes): no caution" "0" "$(grep -c CAUTION "$TMP/out")"
done

# loadout-manager cannot write beside docker/.env: its copies are in docker/env-pending/
mine=$TMP/lm/docker; api=$mine/env-pending; mkdir -p "$api"
lib() { rc=0; bash -c 'source "$1/env-file.sh"; "$2" "$3"' _ "$LIB" "$1" "$mine/.env" > "$TMP/out" 2>&1 || rc=$?; }
printf 'A=fake-a\nB=fake-b\n' > "$api/.env.bak-write-api111"; printf 'A=fake' > "$mine/.env"
lib env_file_complete
is "a loadout-manager copy: refused, with the command for it" "1 1" \
    "$rc $(grep -Fc "test -s $api/.env.bak-write-api111 && cat $api/.env.bak-write-api111 > $mine/.env && rm $api/.env.bak-write-api111" "$TMP/out")"
eval "$(grep -E '^      test -s ' "$TMP/out")"
is "...which restores it" "A=fake-a B=fake-b 0" "$(tr '\n' ' ' < "$mine/.env")$(compgen -G "$api/.env.bak-write-*" | wc -l)"
# two copies, one in each place, or both in loadout-manager's: the command renames all
for first in "$mine/.env.bak-write-host11" "$api/.env.bak-write-api000"; do
    rm -f "$mine"/.env.bak-* "$api"/.env.bak-*
    printf 'A=fake-a\nB=fake-b\n' > "$first"; touch -d '2 hours ago' "$first"
    printf 'A=fake-a\nC=fake-c\n' > "$api/.env.bak-write-api222"
    printf 'A=fake' > "$mine/.env"
    lib env_file_complete
    pick=$(grep -E '^      test -s "\$chosen" ' "$TMP/out")
    ( chosen=$first; eval "$pick" ) > "$TMP/picked" 2>&1
    is "copies ${first#"$mine/"} and env-pending/: both listed, restored, renamed" "1 0 yes 0 2" \
        "$rc $(size_of "$TMP/picked") $(cmp -s "${first/.bak-write-/.bak-kept-}" "$mine/.env" && echo yes) $(compgen -G "$mine/.env.bak-write-*"  "$api/.env.bak-write-*" | wc -l) $({ compgen -G "$mine/.env.bak-kept-*"; compgen -G "$api/.env.bak-kept-*"; } | wc -l)"
done
rm -f "$mine"/.env.bak-* "$api"/.env.bak-*
# left over once finished: removed, with the temporary files a killed write left
printf 'A=fake-a\n' > "$mine/.env"; cp "$mine/.env" "$api/.env.bak-write-api333"
printf 'x' > "$api/.env.bak-new-old222"; touch -d '1 hour ago' "$api/.env.bak-new-old222"
lib env_file_complete
is "an equal loadout-manager copy and an old temporary file are removed" "0 0" \
    "$rc $(find "$api" -type f | wc -l)"

# the read-only predicate changes nothing
printf 'A=fake-a\n' > "$E"; cp "$E" "$E.bak-write-abc123"
printf 'x' > "$E.bak-new-old111"; touch -d '1 hour ago' "$E.bak-new-old111"
rc=0; bash -c 'source "$1/env-file.sh"; env_file_pending "$2"' _ "$LIB" "$E" > "$TMP/out" 2>&1 || rc=$?
is "env_file_pending: an equal copy is not pending, nothing removed, silent" "1 2 0" "$rc $(leftovers) $(size_of "$TMP/out")"

# a last line that is only `export`, with no line break: compose takes the file as it is,
# but rejects it once a line follows ("key cannot be empty")
rm -f "$E".bak-*
want=$'A=1\nLANGFUSE_SALT=<new>\nx'
for row in 'A=1\nexport' 'A=1\n  export' 'A=1\n\xc2\xa0\xe3\x80\x80export'; do
    # shellcheck disable=SC2059
    printf "$row" > "$E"
    init --ensure-langfuse-salt > "$TMP/out" 2>&1
    is "a bare export at the end ($row) is dropped when a line is added" "$want" \
        "$(sed -E 's/[0-9a-f]{64}/<new>/' "$E"; printf x)"
done
want=$'LANGFUSE_SALT=<new>\nx'
for row in 'export' '\xEF\xBB\xBFexport'; do
    # shellcheck disable=SC2059
    printf "$row" > "$E"
    init --ensure-langfuse-salt > "$TMP/out" 2>&1
    is "...also when it is all there is ($row)" "$want" "$(sed -E 's/[0-9a-f]{64}/<new>/' "$E"; printf x)"
done
for row in 'A=my export' 'A=1\n# export' 'A=1\nexport B' 'A=1\nreexport'; do
    # shellcheck disable=SC2059
    printf "$row" > "$E"
    want=$(cat "$E")$'\nLANGFUSE_SALT=<new>\nx'
    init --ensure-langfuse-salt > "$TMP/out" 2>&1
    is "a last line that is more than export ($row) is kept" "$want" "$(sed -E 's/[0-9a-f]{64}/<new>/' "$E"; printf x)"
done

# an empty key after a non-breaking or other Unicode space is filled, not added again
for space in "$nbsp" "$wide" "export $nbsp"; do
    printf 'A=1\n%sLANGFUSE_SALT=\n' "$space" > "$E"
    want=$(printf 'A=1\n%sLANGFUSE_SALT=<new>\n' "$space")
    init --ensure-langfuse-salt > "$TMP/out" 2>&1
    is "an empty key after a Unicode space is filled in place" "$want" "$(sed -E 's/[0-9a-f]{64}/<new>/' "$E")"
done

# a killed run leaves temporary files with secrets; no run can restore from them
rm -f "$E".bak-*
printf 'A=fake-a\n' > "$E"
for f in new-old111 n8n-old222; do printf 'S=fake\n' > "$E.bak-$f"; touch -d '1 hour ago' "$E.bak-$f"; done
printf 'S=fake\n' > "$E.bak-new-live33"        # another run may be writing it
printf 'S=fake\n' > "$E.bak-20200101-000000"; touch -d '1 year ago' "$E.bak-20200101-000000"
left() { (cd "$R/docker" && compgen -G '.env.bak-*' | sort | tr '\n' ' '); }
init --ensure-jupyter-token > "$TMP/out" 2>&1
is "stale temporary files are removed by the next write; a fresh one and backups stay" \
    ".env.bak-20200101-000000 .env.bak-new-live33 " "$(left)"
printf 'S=fake\n' > "$E.bak-new-old111"; touch -d '1 hour ago' "$E.bak-new-old111"
bash -c 'source "$1/env-file.sh"; env_file_complete "$2"' _ "$LIB" "$E"
is "...and by env_file_complete, which the scripts that start stacks call" \
    ".env.bak-20200101-000000 .env.bak-new-live33 " "$(left)"
rm -f "$E".bak-*

echo "env_file_names"
printf '\xEF\xBB\xBFA="1" B=2\nC: "x\nIN=no\n" D=fake E=no\n# F=no\n export G=\nH=x I=no\n' > "$TMP/env"
is "every name compose assigns, none from inside a value" "A B C D G H" "$(env_file_names "$TMP/env" | LC_ALL=C sort -u | tr '\n' ' ' | sed 's/ $//')"
mkdir "$TMP/glob"; : > "$TMP/glob/A0"   # a file that `A[0]`, as a pattern, would match
printf 'A[0]=1\n1B="x" [c]=2\n' > "$TMP/env"
is "bracketed names are printed as they are" "A[0] 1B [c] " "$(cd "$TMP/glob" && env_file_names "$TMP/env" | tr '\n' ' ')"

echo
echo "passed $PASS, failed $FAIL"
(( FAIL == 0 ))
