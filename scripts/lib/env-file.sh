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
#   - a trailing CR (CRLF file) is removed
# Not interpreted, unlike compose: `$` expansion, backslash escapes (a double-quoted
# value ends at the first `"`), values over several lines and `KEY: value`.
#
# The environment is not looked at: whether an exported variable wins over the file
# is the caller's decision. Never log what this prints; it may be a secret.
#
# Usage: source "$REPO_ROOT/scripts/lib/env-file.sh"
#        value=$(env_file_value "$REPO_ROOT/docker/.env" KEY)

# env_file_key_pattern KEY: extended regex for the start of a line that assigns KEY,
# up to and including the `=`. For the code that rewrites or removes such lines, so
# that it finds the same ones the reader does. KEY is a plain variable name, or, to
# list every assignment, a parenthesised regex for one: it is then the second group.
env_file_key_pattern() { printf '^[[:space:]]*(export[[:space:]]+)?%s[[:space:]]*=' "$1"; }

# env_file_value FILE KEY: prints the value, without a newline. Prints nothing and
# succeeds when the key is missing, or FILE is not a readable regular file (safe under
# `set -e`).
env_file_value() {
    local value quote
    [[ -f "$1" && -r "$1" ]] || return 0
    value=$(sed -nE "s/$(env_file_key_pattern "$2")//p" "$1" | tail -n 1)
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
