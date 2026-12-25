#!/usr/bin/env bash
# Shared helper: read one value from a compose env file (docker/.env) the way compose
# reads it, without sourcing it: the file is not shell (values may hold unquoted
# spaces, `$` or `;`), and sourcing it would override exported variables.
#
# The one reader for the host scripts; do not add another grep/sed/cut of docker/.env.
#   - the last assignment of KEY wins, as in compose
#   - `export KEY=`, indentation and spaces around `=` are accepted
#   - a quoted value is what is between the quotes; anything after them is dropped
#   - an unquoted value ends before a ` # comment` and has no surrounding space. Only a
#     space starts one: `a#b` and `a<TAB>#b` keep their `#`, and so does `KEY= # text`,
#     which has no value before the ` #`
#   - a trailing CR (CRLF file) is removed, and so is a UTF-8 BOM at the start of the file
#   - a line inside another key's quoted value over several lines is not an assignment.
#     Such a value ends at the first quote of its kind that no backslash escapes; a quote
#     that is never closed hides nothing (compose rejects the whole file)
# Not interpreted, unlike compose:
#   - `$` expansion and backslash escapes (a value on one line ends at the first quote of
#     its kind)
#   - a value over several lines: only its first line is returned, opening quote included
#   - `KEY: value`, and a name with a dot or dash (KEY is a plain variable name)
#   - a second assignment on a line (`A="x" B=y`, which compose accepts): B is not found
#
# The environment is not looked at: whether an exported variable wins over the file
# is the caller's decision. Never log what this prints; it may be a secret.
#
# Usage: source "$REPO_ROOT/scripts/lib/env-file.sh"
#        value=$(env_file_value "$REPO_ROOT/docker/.env" KEY)

# env_file_key_pattern KEY: extended regex for the start of a line that assigns KEY,
# up to and including the `=`. For the code that rewrites or removes such lines; with
# env_file_sed_skip in front, sed finds the same ones the reader does. KEY is a plain
# variable name, or, to list every assignment, a parenthesised regex for one: it is then
# the second group.
env_file_key_pattern() { printf '^[[:space:]]*(export[[:space:]]+)?%s[[:space:]]*=' "$1"; }

# _env_file_line LINE: follows the quoted values of an env file over one line. Call it for
# every line in order, under LC_ALL=C and with any BOM removed from the first. The caller
# declares (local) _env_quote="", _env_key="" and _env_chained=0:
#   _env_quote    the quote still open after LINE, "" if none
#   _env_key      the name whose value that quote opened
#   _env_chained  1 if something on the line comes before that name: another quoted value,
#                 or the end of one from an earlier line (compose reads on after it)
_env_file_line() {
    local line=$1 chained=0 opens closes
    # A value that opens with a quote. `KEY: value` and dotted or dashed names are not
    # read, but their inner lines must be passed over too.
    opens='^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_.-]*)[[:space:]]*[=:][[:space:]]*(["'\''])'
    while true; do
        if [[ -z "$_env_quote" ]]; then
            [[ "$line" =~ $opens ]] || return 0
            _env_key=${BASH_REMATCH[2]} _env_quote=${BASH_REMATCH[3]} _env_chained=$chained
            line=${line:${#BASH_REMATCH[0]}}
        fi
        # up to the closing quote: the first one that no backslash escapes
        closes="^[^$_env_quote\\\\]*(\\\\.[^$_env_quote\\\\]*)*$_env_quote"
        [[ "$line" =~ $closes ]] || return 0
        line=${line:${#BASH_REMATCH[0]}}
        _env_quote="" chained=1
    done
}

# env_file_sed_skip FILE: prints sed commands to put in front of a script that reads or
# rewrites FILE, so that it works on the lines env_file_value looks at: a BOM is removed
# from the first line (from a rewritten file too; compose ignores it), and the lines
# inside a quoted value over several lines are passed over (not printed under -n, else
# kept as they are). Run that sed under LC_ALL=C.
env_file_sed_skip() {
    local LC_ALL=C
    local _env_quote="" _env_key="" _env_chained=0
    local line bom=$'\xEF\xBB\xBF' n=0 first=0
    printf '1s/^%s//;' "$bom"
    [[ -f "$1" && -r "$1" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        n=$((n + 1))
        (( n > 1 )) || line=${line#"$bom"}
        _env_file_line "$line"
        # a range is printed only once its quote closes: an unterminated one hides nothing
        if [[ -n "$_env_quote" ]]; then
            (( first )) || first=$((n + 1))
        elif (( first )); then
            printf '%d,%d{b;};' "$first" "$n"
            first=0
        fi
    done < "$1"
}

# env_file_assigns FILE KEY: true if a line the reader looks at assigns KEY, empty or not.
env_file_assigns() {
    [[ -f "$1" && -r "$1" ]] || return 1
    [[ -n "$(LC_ALL=C sed -nE "$(env_file_sed_skip "$1")/$(env_file_key_pattern "$2")/p" "$1")" ]]
}

# env_file_value FILE KEY: prints the value, without a newline. Prints nothing and
# succeeds when the key is missing, or FILE is not a readable regular file (safe under
# `set -e`).
env_file_value() {
    local LC_ALL=C   # bytes: a stray lead byte must not take the next character along
    local value quote
    [[ -f "$1" && -r "$1" ]] || return 0
    value=$(LC_ALL=C sed -nE "$(env_file_sed_skip "$1")s/$(env_file_key_pattern "$2")//p" "$1" | tail -n 1)
    value=${value%$'\r'}
    value=${value#"${value%%[![:space:]]*}"}
    case "$value" in
        \"*\"*|\'*\'*)
            quote=${value:0:1}
            value=${value:1}
            value=${value%%"$quote"*} ;;
        *)
            value=${value%% #*}
            value=${value%"${value##*[![:space:]]}"} ;;
    esac
    printf '%s' "$value"
}
