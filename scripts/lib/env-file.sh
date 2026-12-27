#!/usr/bin/env bash
# Shared helper: read one value from a compose env file (docker/.env) the way compose
# reads it, without sourcing it: the file is not shell (values may hold unquoted
# spaces, `$` or `;`), and sourcing it would override exported variables.
#
# The one reader for the host scripts; do not add another grep/sed/cut of docker/.env.
#   - the last assignment of KEY wins, as in compose
#   - `export KEY=`, indentation and spaces around `=` are accepted
#   - a quoted value is what is between the quotes; anything after them is dropped
#   - whitespace is what compose skips, NEL, NBSP and other Unicode spaces too (_ENV_SPACE)
#   - an unquoted value ends before a ` # comment` and has no surrounding space. Only a
#     space starts one: `a#b` and `a<TAB>#b` keep their `#`, and so does `KEY= # text`,
#     which has no value before the ` #`
#   - a trailing CR (CRLF file) is removed, and so is a UTF-8 BOM at the start of the file
#   - a line inside another key's quoted value over several lines is not an assignment.
#     Such a value ends at the first quote of its kind that no backslash escapes; a quote
#     that is never closed hides nothing (compose rejects the whole file)
# Not interpreted by env_file_value, unlike compose (env_file_compose, below, tells what
# compose itself reads):
#   - `$` expansion and backslash escapes (a value on one line ends at the first quote of
#     its kind)
#   - a value over several lines: only its first line is returned, opening quote included
#   - `KEY: value`, and a name with a dot, a dash, whitespace or a letter outside ASCII (KEY
#     is a plain variable name); their quoted values are followed all the same
#   - a second assignment on a line (`A="x" B=y`, which compose accepts): B is not read.
#     env_file_value warns on stderr, naming only the key, when compose would take that
#     one for the key asked for
#
# env_file_value does not look at the environment: whether an exported variable wins over
# the file is the caller's decision. Never log what this prints; it may be a secret.
#
# Usage: source "$REPO_ROOT/scripts/lib/env-file.sh"
#        value=$(env_file_value "$REPO_ROOT/docker/.env" KEY)

# REPO_ROOT, WORKSTATION_HOST and OLDPWD are exported by these scripts (or their `cd`)
# too: _env_lookup counts one only if the caller passed it in. The first script of a run
# that sources this file notes which those are, so source it before exporting one of
# them or changing directory; the scripts it runs inherit the note. An empty
# WORKSTATION_HOST is not noted: workstation-host.sh replaces it. An interactive shell does not export the note.
if [[ -z "${_ENV_CALLER_HAS+x}" ]]; then
    _ENV_CALLER_HAS=" "
    for _env_name in REPO_ROOT WORKSTATION_HOST OLDPWD; do
        [[ -z "$(printenv "$_env_name")" ]] || _ENV_CALLER_HAS+="$_env_name "
    done
    unset _env_name
    [[ $- == *i* ]] || export _ENV_CALLER_HAS
fi

# The whitespace compose skips, as alternatives of an extended regex, in whole UTF-8
# characters (for sed and bash under LC_ALL=C). _ENV_GAP: before and after a separator
# and at the end of a name (ASCII, NEL, NBSP). _ENV_SPACE: before a statement and at the
# end of an unquoted value, where the other Unicode spaces count too.
_ENV_GAP=$'[[:space:]]|\xc2\x85|\xc2\xa0'
_ENV_SPACE=$_ENV_GAP$'|\xe1\x9a\x80|\xe2\x80[\x80\x81\x82\x83\x84\x85\x86\x87\x88\x89\x8a\xa8\xa9\xaf]|\xe2\x81\x9f|\xe3\x80\x80'

# env_file_key_pattern KEY: extended regex for the start of a line that assigns KEY,
# up to and including the `=`. For the code that rewrites or removes such lines; with
# env_file_sed_skip in front, sed finds the same ones the reader does. KEY is a plain
# variable name, or, to list every assignment, a parenthesised regex for one: it is then
# the fourth group. It holds `|`, so it cannot go inside a `s|...|`.
env_file_key_pattern() {
    # compose takes a \v right after `export` as part of the name
    printf '^(%s)*(export[ \t\f\r]+(%s)*)?%s(%s)*=' "$_ENV_SPACE" "$_ENV_GAP" "$1" "$_ENV_GAP"
}

# _env_file_line LINE: follows the assignments of an env file over one line. Call it for
# every line in order, under LC_ALL=C and with any BOM removed from the first. The caller
# declares (local) _env_quote="", _env_key="" and _env_names="":
#   _env_quote  the quote still open after LINE, "" if none
#   _env_key    the name whose value that quote opened
#   _env_names  the names LINE assigns, in order, led by the one whose value it goes on
#               with. There is more than one only after a closing quote, where compose
#               reads on; an unquoted value takes the rest of its line
# A caller that also declares _env_collect=1 and the array _env_pairs gets appended to it,
# for each assignment LINE makes, the name and what follows its separator.
_env_file_line() {
    local line=$1 assign exported closes name c inner sep rest
    # `KEY: value` and dotted, dashed or bracketed names (`a.b`, `A[0]`, `1A`) are not
    # read, but compose takes them: their quoted values must be followed too. So must
    # those of a name with a letter outside ASCII (here: any character above it but NEL
    # and NBSP) or a tab or other whitespace but a space inside. `export` is tried first,
    # as a part of its own.
    c=$'([][A-Za-z0-9_.-]|[\x80-\xc1\xc3-\xff]|\xc2[\x80-\x84\x86-\x9f\xa1-\xff])'
    inner=$'([\t\v\f\r]|\xc2\x85|\xc2\xa0)'
    sep=$'[ \t\f\r]'       # after `export`
    rest="($c+($inner+$c+)*)($_ENV_GAP)*[=:]($_ENV_GAP)*"
    exported="^export$sep+($_ENV_GAP)*$rest"
    assign="^($_ENV_GAP)*$rest"      # a first group too: the name is the second in both
    _env_names=${_env_quote:+$_env_key}
    while true; do
        if [[ -z "$_env_quote" ]]; then
            [[ ! "$line" =~ ^($_ENV_SPACE)+ ]] || line=${line:${#BASH_REMATCH[0]}}
            [[ "$line" =~ $exported || "$line" =~ $assign ]] || return 0
            name=${BASH_REMATCH[2]}
            line=${line:${#BASH_REMATCH[0]}}
            _env_names+=${_env_names:+ }$name
            [[ -z "${_env_collect:-}" ]] || _env_pairs+=("$name" "$line")
            [[ "$line" == \"* || "$line" == \'* ]] || return 0
            _env_key=$name _env_quote=${line:0:1}
            line=${line:1}
        fi
        # up to the closing quote: the first one that no backslash escapes
        closes="^[^$_env_quote\\\\]*(\\\\.[^$_env_quote\\\\]*)*$_env_quote"
        [[ "$line" =~ $closes ]] || return 0
        line=${line:${#BASH_REMATCH[0]}}
        _env_quote=""
    done
}

# env_file_sed_skip FILE [KEY]: prints sed commands to put before a script that reads or
# rewrites FILE, so that it works on the lines env_file_value looks at: a BOM is removed
# from the first line (from a rewritten file too; compose ignores it), and the lines
# inside a quoted value over several lines are passed over (not printed under -n, else
# kept as they are). Run that sed under LC_ALL=C. With KEY, also warns on stderr if the
# last assignment of KEY is not the first on its line, so that such a sed misses it.
env_file_sed_skip() {
    local LC_ALL=C
    local _env_quote="" _env_key="" _env_names=""
    local line bom=$'\xEF\xBB\xBF' n=0 first=0 own="" hidden=0
    [[ -z "${2:-}" ]] || own=$(env_file_key_pattern "$2")
    printf '1s/^%s//;' "$bom"
    [[ -f "$1" && -r "$1" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        n=$((n + 1))
        (( n > 1 )) || line=${line#"$bom"}
        # a line the reader takes for KEY supersedes a second assignment further up
        [[ -z "$own" || -n "$_env_quote" || ! "$line" =~ $own ]] || hidden=0
        _env_file_line "$line"
        [[ -z "$own" || "$_env_names" != *" "* || " ${_env_names#* } " != *" $2 "* ]] || hidden=1
        # a range is printed only once its quote closes: an unterminated one hides nothing
        if [[ -n "$_env_quote" ]]; then
            (( first )) || first=$((n + 1))
        elif (( first )); then
            printf '%d,%d{b;};' "$first" "$n"
            first=0
        fi
    done < "$1"
    (( ! hidden )) || printf '[!] %s: %s is assigned after another value on the same line, which is not read - put each KEY=value on its own line\n' "$1" "$2" >&2
}

# env_file_names FILE: prints, one per line, every name compose takes an assignment of, the
# ones the reader does not read too (a second one on a line, `KEY: value`); a name can come
# more than once. For telling which keys are there. Do not print the list: after an
# unescaped quote in a secret, a piece of it looks like a name.
env_file_names() {
    local LC_ALL=C
    local _env_quote="" _env_key="" _env_names=""
    local line bom=$'\xEF\xBB\xBF'
    [[ -f "$1" && -r "$1" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        line=${line#"$bom"} bom=""   # the first line only
        _env_file_line "$line"
        # not left to word splitting: `A[0]` would be taken for a file name pattern
        [[ -z "$_env_names" ]] || printf '%s\n' "${_env_names// /$'\n'}"
    done < "$1"
}

# _env_expand TEXT DQ: prints TEXT with `$` interpolated as compose does it in an env
# file: `$$`, `$NAME`, `${NAME}`, and `${NAME<op>word}` with op `-`, `:-`, `+`, `:+`, `?`
# or `:?` (word is interpolated too). DQ=1 for a double-quoted value, where `\$` is a
# literal `$`. Fails where compose rejects the file (a broken `${`, a `?` with nothing to
# give). For env_file_compose, whose _env_seen it reads; the caller sets LC_ALL=C.
_env_expand() {
    local text=$1 dq=$2 out="" rest mark name op word value isset use depth i
    while [[ "$text" == *[\$\\]* ]]; do
        rest=${text#*[\$\\]}
        out+=${text:0:${#text}-${#rest}-1}
        mark=${text:${#text}-${#rest}-1:1}
        text=$rest
        if [[ "$mark" == \\ ]]; then
            if (( dq )) && [[ "$text" == [\$\\]* ]]; then
                out+=${text:0:1} text=${text:1}
            else
                out+=$mark
            fi
        elif [[ "$text" == \$* ]]; then
            out+='$' text=${text:1}
        elif [[ "$text" =~ ^[A-Za-z_][A-Za-z0-9_]* ]]; then
            name=${BASH_REMATCH[0]}
            text=${text:${#name}}
            out+=$(_env_lookup "$name")
        elif [[ "$text" =~ ^\{([A-Za-z_][A-Za-z0-9_]*)(:?[-+?]|\}) ]]; then
            name=${BASH_REMATCH[1]} op=${BASH_REMATCH[2]}
            text=${text:${#BASH_REMATCH[0]}}
            isset=1 use=0 word=""
            value=$(_env_lookup "$name") || isset=0
            if [[ "$op" != '}' ]]; then
                # word goes up to the `}` that closes this `${`; with braces that do not
                # balance, compose takes it up to the last `}`
                depth=1 i=0
                while (( i < ${#text} )); do
                    if [[ "${text:i:2}" == '${' ]]; then
                        depth=$((depth + 1)) i=$((i + 2))
                        continue
                    fi
                    [[ "${text:i:1}" != '}' ]] || depth=$((depth - 1))
                    (( depth )) || break
                    i=$((i + 1))
                done
                if (( ! depth )); then
                    word=${text:0:i} text=${text:i+1}
                elif [[ "$text" == *\}* ]]; then
                    word=${text%\}*} text=${text##*\}}
                else
                    return 1
                fi
            fi
            case "$op" in
                '-')  (( isset )) || use=1 ;;
                ':-') [[ -n "$value" ]] || use=1 ;;
                '+')  value=""; (( ! isset )) || use=1 ;;
                ':+') [[ -z "$value" ]] || use=1; value="" ;;
                '?')  (( isset )) || return 1 ;;
                ':?') [[ -n "$value" ]] || return 1 ;;
            esac
            (( ! use )) || value=$(_env_expand "$word" "$dq") || return 1
            out+=$value
        elif [[ "$text" == \{* ]]; then
            return 1
        else
            out+=$mark
        fi
    done
    printf '%s' "$out$text"
}

# _env_lookup NAME: prints what `$NAME` stands for at this point of the env file; fails if
# it is not set. The environment wins, set and empty too; else an earlier line of the file.
# A compose started another way than by these scripts (by hand, loadout-manager) does not
# have what only they set, so these do not count: SHLVL and `_`, which bash sets itself,
# and REPO_ROOT, WORKSTATION_HOST (also as a fallback that is in no file) and OLDPWD when
# the caller did not pass them in (_ENV_CALLER_HAS). PWD counts, although bash sets it
# too: compose fills in its working directory when it has none, so no compose reads it
# as empty.
_env_lookup() {
    case "$1" in
        SHLVL|_) ;;
        REPO_ROOT|WORKSTATION_HOST|OLDPWD)
            [[ "$_ENV_CALLER_HAS" != *" $1 "* ]] || { printenv "$1" && return 0; } ;;
        *) printenv "$1" && return 0 ;;
    esac
    [[ -n "${_env_seen[$1]+x}" ]] || return 1
    _env_seen_value "${_env_seen[$1]}"
}

# _env_seen_value ENTRY: prints the value of an _env_seen entry: `=VALUE` is already
# interpolated, `:TEXT` is what follows a separator and has nothing to interpolate.
_env_seen_value() {
    if [[ "$1" == =* ]]; then
        printf '%s' "${1#=}"
    else
        _env_file_parse "${1#:}"
    fi
}

# env_file_compose FILE KEY: true if compose reads a non-empty value for KEY. Then
# ENV_FILE_LINE is the number of the line that gives it and ENV_FILE_VALUE the value: the
# last assignment of KEY in any form, a second one on a line and `KEY: value` too, which
# env_file_value does not read, with `$` interpolated (_env_expand; so this one does look
# at the environment, for the names a value refers to). False if compose gets nothing for
# KEY, also through a reference that gives nothing, or cannot read the file (a quote is
# never closed). Of a value over several lines only the first line is looked at: compose
# never reads such a value as empty (it holds a newline, and compose rejects one inside
# `${...}`), and the opening quote left in ENV_FILE_VALUE keeps this one non-empty too.
# Never log ENV_FILE_VALUE.
env_file_compose() {
    local LC_ALL=C
    local _env_quote="" _env_key="" _env_names="" _env_collect=1
    local -a _env_pairs=()
    local -A _env_seen=()   # what compose has for each name so far, for _env_seen_value
    local line name raw value dq bom=$'\xEF\xBB\xBF' n=0 at=0 i
    ENV_FILE_LINE="" ENV_FILE_VALUE=""
    [[ -f "$1" && -r "$1" ]] || return 1
    while IFS= read -r line || [[ -n "$line" ]]; do
        n=$((n + 1))
        (( n > 1 )) || line=${line#"$bom"}
        _env_pairs=()
        _env_file_line "$line"
        for (( i = 0; i < ${#_env_pairs[@]}; i += 2 )); do
            name=${_env_pairs[i]} raw=${_env_pairs[i+1]}
            if [[ "$raw" == *\$* && "$raw" != \'* ]]; then
                dq=0
                [[ "$raw" != \"* ]] || dq=1
                value=$(_env_expand "$(_env_file_parse "$raw")" "$dq") || value=""
                _env_seen[$name]="=$value"
            else
                _env_seen[$name]=":$raw"
            fi
            [[ "$name" != "$2" ]] || at=$n
        done
    done < "$1"
    (( at )) && [[ -z "$_env_quote" ]] || return 1
    ENV_FILE_VALUE=$(_env_seen_value "${_env_seen[$2]}")
    [[ -n "$ENV_FILE_VALUE" ]] || return 1
    ENV_FILE_LINE=$at
}

# env_file_can_edit FILE KEY: may the KEY= lines of FILE be rewritten or removed? For the
# code that edits docker/.env, which works on whole lines. Returns 0 if so (also when there
# is none). ENV_FILE_UNREAD gets the number of the line compose takes KEY from if that is
# not a line the reader takes, else "" (also when it returns 4). Else the reason goes to
# stderr (KEY and line numbers only), the line to look at to ENV_FILE_BAD_LINE, and it
# returns
#   4 when a quote is never closed: compose cannot read the file
#   3 when such an edit would not do what it says:
#   - the last assignment of KEY is one the reader does not take (a second one on a line,
#     or `KEY: value`): compose reads it, so rewriting the KEY= lines changes nothing
#   - a `KEY=` line also assigns something else, or starts a value over several lines:
#     rewriting or removing it would lose or cut off the rest
env_file_can_edit() {
    local LC_ALL=C
    local _env_quote="" _env_key="" _env_names=""
    local file=$1 key=$2 line started later own bom=$'\xEF\xBB\xBF'
    local n=0 opened=0 unread=0 shared=0 block=0
    ENV_FILE_BAD_LINE="" ENV_FILE_UNREAD=""
    [[ -f "$file" && -r "$file" ]] || return 0
    own=$(env_file_key_pattern "$key")
    while IFS= read -r line || [[ -n "$line" ]]; do
        n=$((n + 1))
        (( n > 1 )) || line=${line#"$bom"}
        started=$_env_quote
        _env_file_line "$line"
        later=""   # the names after the first one, or after the value the line goes on with
        [[ "$_env_names" != *" "* ]] || later=" ${_env_names#* } "
        [[ -z "$_env_quote" || ( -n "$started" && -z "$later" ) ]] || opened=$n
        if [[ -z "$started" && "$line" =~ $own ]]; then
            unread=0
            [[ -z "$later" ]] || shared=$n
            [[ -z "$_env_quote" || -n "$later" ]] || block=$n
        elif [[ -z "$started" && "${_env_names%% *}" == "$key" ]]; then
            unread=$n
        fi
        [[ "$later" != *" $key "* ]] || unread=$n
    done < "$file"

    if [[ -n "$_env_quote" ]]; then
        printf '[!] %s: the quoted value opened on line %s has no closing quote - %s not changed. Compose cannot read such a file either: fix that line and run this again.\n' \
            "$file" "$opened" "$key" >&2
        ENV_FILE_BAD_LINE=$opened
        return 4
    elif (( unread )); then
        ENV_FILE_UNREAD=$unread
        printf '[!] %s: compose reads %s from line %s, where it is not on a KEY=value line of its own - %s not changed. Put it on its own line and run this again.\n' \
            "$file" "$key" "$unread" "$key" >&2
        ENV_FILE_BAD_LINE=$unread
    elif (( shared )); then
        printf '[!] %s: line %s assigns %s and another key, which an edit would lose - %s not changed. Put each KEY=value on its own line and run this again.\n' \
            "$file" "$shared" "$key" "$key" >&2
        ENV_FILE_BAD_LINE=$shared
    elif (( block )); then
        printf '[!] %s: the value of %s from line %s runs over several lines - %s not changed. Put it on one line and run this again.\n' \
            "$file" "$key" "$block" "$key" >&2
        ENV_FILE_BAD_LINE=$block
    else
        return 0
    fi
    return 3
}

# env_file_unclosed_hint FILE KEY: for the caller of an --ensure-* that returned 4 (a quote
# is never closed): says which line to fix.
env_file_unclosed_hint() {
    env_file_can_edit "$1" "$2" 2>/dev/null || true
    printf 'ERROR: %s was not added to %s: the quote opened on line %s is never closed, so compose cannot read the file.\n  Edit that line by hand, then run this again.\n' \
        "$2" "$1" "${ENV_FILE_BAD_LINE:-named above}" >&2
}

# env_file_assigns FILE KEY: true if a line the reader looks at assigns KEY, empty or not.
# Returns 1 if none does, 2 if FILE could not be searched (sed failed): a caller about to
# write must not take that for a missing key.
env_file_assigns() {
    [[ -f "$1" && -r "$1" ]] || return 1
    local skip found
    skip=$(env_file_sed_skip "$1") || return 2
    found=$(LC_ALL=C sed -nE "$skip/$(env_file_key_pattern "$2")/p" "$1") || return 2
    [[ -n "$found" ]]
}

# _env_file_restore COPY FILE: the command that finishes a write from the copy kept of it.
# `test -s` first: run a second time, after COPY is gone, a bare `cat COPY > FILE` would
# empty FILE, which the shell opens before cat finds nothing to read.
_env_file_restore() { printf 'test -s %q && cat %q > %q && rm %q' "$1" "$1" "$2" "$1"; }

# _env_file_pending_dir FILE: prints the directory beside FILE where loadout-manager keeps
# its copy of a write in progress (PENDING_DIR in loadout-manager/api/envfile.py): in its
# container docker/ is read-only, so compose.loadout.yml mounts this one read-write.
_env_file_pending_dir() {
    local dir=.
    [[ "$1" != */* ]] || dir=${1%/*}
    printf '%s/env-pending' "$dir"
}

# env_file_pending FILE: true while a write of FILE is unfinished: a FILE.bak-write-*, here
# (env_file_write) or in _env_file_pending_dir (loadout-manager), that differs from FILE.
# ENV_FILE_PENDING then gets every copy, oldest first, one equal to FILE too (restored by
# hand while the others are still there); else it is empty. Changes and prints nothing, so
# the read-only checks can use it.
env_file_pending() {
    local file=$1 copy i differs=0 other
    other=$(_env_file_pending_dir "$1")/${1##*/}
    ENV_FILE_PENDING=()
    for copy in "$file".bak-write-* "$other".bak-write-*; do
        [[ -f "$copy" ]] || continue
        cmp -s "$copy" "$file" || differs=1
        for (( i = ${#ENV_FILE_PENDING[@]}; i > 0; i-- )); do
            [[ "$copy" -ot "${ENV_FILE_PENDING[i-1]}" ]] || break
            ENV_FILE_PENDING[i]=${ENV_FILE_PENDING[i-1]}
        done
        ENV_FILE_PENDING[i]=$copy
    done
    (( differs )) || ENV_FILE_PENDING=()
    (( differs ))
}

# env_file_complete FILE: fails, saying what to do, while a write of FILE is unfinished
# (env_file_pending). FILE may then be cut short, so nothing may be added to it or applied
# from it. Every script that does either calls this first; read-only status checks use
# env_file_pending instead. With one copy it prints the command that finishes the write.
# With several it prints none for a given copy: any but the first may have been made from
# the cut file. Copies that all equal FILE are left over from a write stopped after the
# copy (or restored by hand): they are removed. So are the temporary files a killed run
# left (below). Never prints a content.
env_file_complete() {
    local file=$1 copy restore api_dir
    [[ "$file" == /* ]] || file=$PWD/$file
    api_dir=$(_env_file_pending_dir "$file")
    # FILE.bak-new-* (env_file_write, loadout-manager) and .bak-n8n-* (n8n-key.sh) hold
    # secrets and are never a recovery source. Another run may be writing one right now;
    # that takes moments, so only one older than 10 minutes goes. Removing a live one would
    # only make that run fail with FILE untouched.
    find "${file%/*}" "$api_dir" -maxdepth 1 -type f -mmin +10 \
        \( -name "${file##*/}.bak-new-*" -o -name "${file##*/}.bak-n8n-*" \) \
        -exec rm -f {} + 2>/dev/null || true
    if ! env_file_pending "$file"; then
        for copy in "$file".bak-write-* "$api_dir/${file##*/}".bak-write-*; do
            [[ -f "$copy" ]] && cmp -s "$copy" "$file" && rm -f "$copy" 2>/dev/null || true
        done
        return 0
    fi
    if (( ${#ENV_FILE_PENDING[@]} > 1 )); then
        _env_file_choose "$file" "${ENV_FILE_PENDING[@]}" >&2
        return 1
    fi
    copy=${ENV_FILE_PENDING[0]}
    restore=$(_env_file_restore "$copy" "$file")
    # a file that is gone is created by the command: not readable by others
    [[ -e "$file" ]] || restore="(umask 077; $restore)"
    printf '[!] %s: a write of it did not finish, so it may be cut short or empty.\n    The content that was being written is kept in %s (mode 600).\n    (After a write that loadout-manager reported as failed, it holds the content from before.)\n    Nothing is added to it or started from it until this is resolved. Compare the two\n    (both hold secrets). To finish that write:\n      %s\n    If %s is already as you want it (repaired or edited since), remove the copy instead:\n      rm %q\n' \
        "$file" "$copy" "$restore" "$file" "$copy" >&2
    # A failed env_file_write leaves FILE as the start of its copy. loadout-manager does not
    # empty FILE first, so one of its writes, stopped part-way, can leave the old end there.
    [[ ! -e "$file" ]] || head -c "$(wc -c < "$file")" "$copy" | cmp -s - "$file" \
        || printf '    CAUTION: %s is not the start of that copy, so it is not just cut short: loadout-manager\n    stopped part-way through writing it, or it was changed after the write failed, or the\n    copy is not complete. In the last two cases finishing the write may lose content.\n' "$file" >&2
    return 1
}

# _env_file_choose FILE COPY...: what env_file_complete says when there are several copies
# (oldest first): names, sizes and times, no contents, and how to go on from them. The
# names are quoted (%q) as in the commands, so that one can be pasted after `chosen=`.
_env_file_choose() {
    local file=$1 copy same size when pick keep here="" there="" other
    shift
    # only the patterns that match one of the copies: mv fails on one that matches nothing
    other=$(_env_file_pending_dir "$file")/${file##*/}
    for copy; do
        if [[ "$copy" == "$file".bak-write-* ]]; then
            printf -v here '%q.bak-write-*' "$file"
        else
            printf -v there '%q.bak-write-*' "$other"
        fi
    done
    printf '[!] %s: writes of it did not finish, so it may be cut short or empty.\n    Content that was being written is kept in these copies (mode 600), oldest first:\n' "$file"
    for copy; do
        same=""
        ! cmp -s "$copy" "$file" || same="  <- same content as $file now"
        size=$(wc -c < "$copy") || size="?"
        when=$(date -r "$copy" '+%Y-%m-%d %H:%M:%S') || when="?"
        printf '      %q  %s bytes, written %s%s\n' "$copy" "$size" "$when" "$same"
    done
    printf -v keep 'for c in %s; do mv "$c" "${c/.bak-write-/.bak-kept-}"; done' \
        "$here${here:+${there:+ }}$there"
    pick="test -s \"\$chosen\" && cat \"\$chosen\" > $(printf '%q' "$file") && $keep"
    [[ -e "$file" ]] || pick="(umask 077; $pick)"
    printf '    Nothing is added to it or started from it until this is resolved. No command is given\n    for one of them: usually the oldest is the complete one, and later ones were made from\n    the cut file, so they are shorter or lack keys. Check that in an editor (all hold\n    secrets). Then set chosen to the complete copy and run the second line, which also\n    renames every copy so that none is offered again:\n      chosen=<one of the paths above>\n      %s\n    If %s is already as you want it, only rename the copies:\n      %s\n    Delete the .bak-kept-* files once nothing needs them.\n' \
        "$pick" "$file" "$keep"
}

# env_file_pending_note FILE: one line for the read-only checks, after env_file_pending
# found FILE's write unfinished.
env_file_pending_note() {
    local lib=${BASH_SOURCE[0]} file=$1 where=${1##*/}
    [[ "$lib" == /* ]] || lib=$PWD/$lib
    [[ "$file" == /* ]] || file=$PWD/$file
    # where the oldest copy is: beside FILE, or in loadout-manager's directory
    [[ "${ENV_FILE_PENDING[0]:-}" != */env-pending/* ]] || where=env-pending/$where
    printf '%s: a write of it did not finish (%d cop%s, %s.bak-write-*). start-all.sh (also at boot), the deploy scripts and update.sh start nothing until it is resolved. For the steps, run: bash -c '\''source "$1"; env_file_complete "$2"'\'' _ %q %q' \
        "$1" "${#ENV_FILE_PENDING[@]}" "$( (( ${#ENV_FILE_PENDING[@]} > 1 )) && echo ies || echo y)" \
        "$where" "$lib" "$file"
}

# env_file_write FILE CONTENT: replaces what FILE holds with CONTENT (no newline added),
# through the same inode (docker/.env is bind-mounted as a single file, so no mv). CONTENT
# is first written to a mode 600 FILE.bak-new-*; if that fails (disk full), FILE is not
# touched. Only the complete file is renamed to FILE.bak-write-*, so a run that is killed
# never leaves a partial one under that name. If the copy over FILE then fails, it is kept,
# its path and the command to restore it are printed, ENV_FILE_DAMAGED is set and it
# returns 1. It is removed on success. Refused while an earlier write is unfinished
# (env_file_complete). The .bak-* names are gitignored and not synced. Never prints CONTENT.
env_file_write() {
    local file=$1 new tmp
    # checked first: a copy over an unwritable file fails with nothing lost
    [[ -f "$file" && -w "$file" ]] \
        || { printf '[!] %s: not a writable file - not written\n' "$file" >&2; return 1; }
    env_file_complete "$file" || return 1
    new=$(umask 077; mktemp "$file.bak-new-XXXXXX") \
        || { printf '[!] %s: cannot create a file next to it - not written\n' "$file" >&2; return 1; }
    tmp=$file.bak-write-${new##*.bak-new-}
    if ! { printf '%s' "$2" > "$new" && mv -f "$new" "$tmp"; }; then
        rm -f "$new"
        printf '[!] %s: could not write the new content next to it (disk full?) - not written\n' "$file" >&2
        return 1
    fi
    if ! cat "$tmp" > "$file"; then
        ENV_FILE_DAMAGED=1
        [[ "$file" == /* ]] || file=$PWD/$file tmp=$PWD/$tmp
        printf '[!] %s: writing it failed; it may now be cut short or empty.\n    The complete new content is kept in %s (mode 600).\n    Fix the cause (disk full?), then restore it with:\n      %s\n' \
            "$file" "$tmp" "$(_env_file_restore "$tmp" "$file")" >&2
        return 1
    fi
    rm -f "$tmp"
}

# env_file_value FILE KEY: prints the value, without a newline. Prints nothing and
# succeeds when the key is missing, or FILE is not a readable regular file (safe under
# `set -e`). Returns 2, with a message, if sed failed: not the same as a missing key, and
# a caller about to write must not take it for one.
env_file_value() {
    local LC_ALL=C   # bytes: a stray lead byte must not take the next character along
    local skip value="" line
    [[ -f "$1" && -r "$1" ]] || return 0
    # The last assignment. Each match starts with a "=": else an empty last line would be
    # lost with the trailing newlines of $(...). Line by line, as ${value##*$'\n'} takes
    # quadratic time on a long value.
    skip=$(env_file_sed_skip "$1" "$2") \
        && value=$(LC_ALL=C sed -nE "${skip}s/$(env_file_key_pattern "$2")/=/p" "$1" \
                       | { while IFS= read -r line || [[ -n "$line" ]]; do value=$line; done
                           printf '%s' "$value"; }
                   exit "${PIPESTATUS[0]}") || {
        printf '[!] %s: could not read %s from it (sed failed)\n' "$1" "$2" >&2
        return 2
    }
    value=${value#=}
    _env_file_parse "$value"
}

# _env_file_parse TEXT: prints the value of an assignment from what follows its `=`. The
# caller sets LC_ALL=C.
_env_file_parse() {
    local value=$1 quote tail end
    value=${value%$'\r'}
    [[ ! "$value" =~ ^($_ENV_GAP)+ ]] || value=${value:${#BASH_REMATCH[0]}}
    case "$value" in
        \"*\"*|\'*\'*)
            quote=${value:0:1}
            value=${value:1}
            value=${value%%"$quote"*} ;;
        *)
            value=${value%% #*}
            # on the last bytes only: over a whole value the regex is tried from every
            # position, which takes quadratic time on a long run of spaces. The value is
            # cut once, at the end: a copy of it per step is quadratic too.
            end=${#value}
            while tail=${value:end>64?end-64:0:end>64?64:end}; [[ "$tail" =~ ($_ENV_SPACE)+$ ]]; do
                end=$((end - ${#BASH_REMATCH[0]}))
            done
            value=${value:0:end} ;;
    esac
    printf '%s' "$value"
}
