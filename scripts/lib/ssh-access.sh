#!/usr/bin/env bash
# Shared helper for validate-phase13.sh (#455) and security-hardening-audit.sh: the
# port sshd listens on, whether a ufw rule lets it in, and whether sshd takes
# passwords. Read-only.

# _sshd_walk <file> <keywords> <context> <depth>: what the config says about the
# keywords (lower case, space around each), in the order sshd reads it, Include in
# place. The context is global, all (after "Match all") or match (any other Match
# block). Prints "<context> <yes|no>", and "unclear" for every file or line it
# cannot read for certain.
_sshd_walk() {
    local LC_ALL=C   # sshd reads the files of an Include in byte order
    local file=$1 keys=$2 outer=$3 depth=$4 context=$3
    local text line key word dir files f i
    local setting=$'^([A-Za-z0-9]+)([ \t]*=[ \t]*|[ \t]+)(.*)$'
    local -a words
    # 16 is sshd's own limit. Some drop-in files are readable by root only.
    if (( depth > 16 )) \
        || ! text=$(cat -- "$file" 2>/dev/null || sudo -n cat -- "$file" 2>/dev/null); then
        echo unclear
        return 0
    fi
    while IFS= read -r line; do
        while [[ $line == *[$' \t\r\f'] ]]; do line=${line%?}; done
        while [[ $line == [$' \t\r']* ]]; do line=${line#?}; done
        [[ -n $line && $line != '#'* ]] || continue
        # A keyword, blanks or one "=", the rest. sshd takes more (a quoted keyword,
        # a leading "="): not understood here, so not for certain.
        if [[ ! $line =~ $setting ]]; then echo unclear; continue; fi
        key=${BASH_REMATCH[1],,}
        IFS=$' \t' read -r -a words <<<"${BASH_REMATCH[3]}"
        # a "#" starts a comment only at the start of a word
        i=0
        while (( i < ${#words[@]} )) && [[ ${words[i]} != '#'* ]]; do
            word=${words[i]}
            if [[ $word =~ ^\"(.*)\"$ || $word =~ ^\'(.*)\'$ ]]; then words[i]=${BASH_REMATCH[1]}; fi
            i=$(( i + 1 ))
        done
        words=(${words[@]+"${words[@]:0:i}"})
        word=${words[0]:-}
        if [[ $key == match ]]; then
            # only a bare "all" is every connection; anything else may be some of them
            if (( ${#words[@]} == 1 )) && [[ ${word,,} == all ]]; then context=all; else context=match; fi
        elif [[ $key == include ]]; then
            (( ${#words[@]} )) || echo unclear
            for word in ${words[@]+"${words[@]}"}; do
                # quotes, escapes, spaces, "~" and "[...]" are not followed
                if [[ ! $word =~ ^[A-Za-z0-9_./*?#@%+=:,-]+$ ]]; then echo unclear; continue; fi
                [[ $word == /* ]] || word=$(dirname "${SSHD_CONFIG:-/etc/ssh/sshd_config}")/$word
                # A pattern finds nothing in a folder this user cannot look into,
                # just as in one that is not there: see which it is.
                dir=${word%/*}
                if [[ $dir == *[*?]* ]]; then echo unclear; continue; fi
                while [[ -n $dir && ! -d $dir && ! -L $dir ]]; do dir=${dir%/*}; done
                dir=${dir:-/}
                if [[ ! -d $dir || ! -r $dir || ! -x $dir ]]; then echo unclear; continue; fi
                files=$(compgen -G "$word" | LC_ALL=C sort)
                if [[ -z $files && -L $word ]]; then echo unclear; fi
                while IFS= read -r f; do
                    [[ -z $f ]] || _sshd_walk "$f" "$keys" "$context" $(( depth + 1 ))
                done <<<"$files"
            done
        elif [[ $keys == *" $key "* ]]; then
            if (( ${#words[@]} == 1 )) && [[ ${word,,} =~ ^(yes|no)$ ]]; then
                echo "$context ${word,,}"
            else
                echo unclear
            fi
        fi
    done <<<"$text"
}

# sshd_login_state <keyword> [other name...]: a yes/no login setting that sshd has
# on by default. Prints
#   no       off for every connection
#   yes      on
#   match    off, but a Match block turns it on again
#   unknown  cannot tell for certain
# A wrong "no" is the worst answer, so it takes all of these: the first global value
# in the files is "no", every file and line was read and understood, no Match block
# says otherwise, and `sshd -T` (needs root), where it runs, says "no" too.
# A value under "Match all" overrides the global one, and `sshd -T` shows it but no
# other Match block. Either turns the answer to "yes"; where one says "no" against
# the global value, the answer is "unknown".
sshd_login_state() {
    local keys=" ${*,,} " effective found context value
    local global="" all="" in_match=0 unclear=0
    effective=$(sudo -n sshd -T 2>/dev/null | awk -v k="${1,,}" '$1 == k { print $2 }') || true
    found=$(_sshd_walk "${SSHD_CONFIG:-/etc/ssh/sshd_config}" "$keys" global 0)
    while read -r context value; do
        case $context in
            global) # the first one wins; one in an unread part would come before
                    if [[ -z $global ]]; then
                        if (( unclear )); then global=unknown; else global=$value; fi
                    fi ;;
            all)    all=${all:-$value}
                    [[ $value == no ]] || in_match=1 ;;
            match)  [[ $value == no ]] || in_match=1 ;;
            unclear) unclear=1 ;;
        esac
    done <<<"$found"
    if [[ -z $global ]]; then
        if (( unclear )); then global=unknown; else global=yes; fi   # sshd's default
    fi
    for value in "$all" "$effective"; do
        case $value in
            yes) global=yes ;;
            no)  [[ $global == no ]] || global=unknown ;;
        esac
    done
    case $global in
        no)  if (( in_match )); then echo match
             elif (( unclear )); then echo unknown
             else echo no; fi ;;
        yes) echo yes ;;
        *)   echo unknown ;;
    esac
}

# sshd_password_login: may someone log in with a password? Prints
#   "off"                no
#   "on <setting>"       yes
#   "match <setting>"    for the connections a Match block names
#   "unknown"            cannot tell
# Keyboard-interactive counts: with PAM it asks for the password too.
sshd_password_login() {
    local password keyboard
    password=$(sshd_login_state PasswordAuthentication)
    # sshd's two older names for it still work
    keyboard=$(sshd_login_state KbdInteractiveAuthentication ChallengeResponseAuthentication SkeyAuthentication)
    case "$password $keyboard" in
        "yes "*)     echo "on PasswordAuthentication" ;;
        *" yes")     echo "on KbdInteractiveAuthentication" ;;
        "match "*)   echo "match PasswordAuthentication" ;;
        *" match")   echo "match KbdInteractiveAuthentication" ;;
        "no no")     echo "off" ;;
        *)           echo "unknown" ;;
    esac
}

# sshd_ports: one port per line. What sshd listens on now (loopback listeners are
# X11 and agent forwarding, and ufw does not filter them), else its effective
# config, else the config files, else 22.
sshd_ports() {
    local ports config=${SSHD_CONFIG:-/etc/ssh/sshd_config}
    ports=$(sudo -n ss -Hltnp 2>/dev/null \
        | awk '/\("sshd",/ && $4 !~ /^(127\.|\[::1\]|\[::ffff:127\.)/ { n = split($4, a, ":"); print a[n] }') || true
    [[ -n $ports ]] || ports=$(sudo -n sshd -T 2>/dev/null | awk '$1 == "port" { print $2 }') || true
    [[ -n $ports ]] || ports=$(cat "$config" "$config".d/*.conf 2>/dev/null \
        | awk 'tolower($1) == "port" && $2 ~ /^[0-9]+$/ { print $2 }') || true
    printf '%s\n' "${ports:-22}" | LC_ALL=C sort -un
}

# ufw_ssh_rule <port>, with `ufw show added` on stdin, prints:
#   allowed  an allow or limit rule covers the port (by number, range, list, the
#            OpenSSH/ssh name, or all ports from a source)
#   denied   a deny or reject from anywhere comes first (ufw takes the first
#            match), also one for a single interface or address of this host
#            when no allow rule names another interface
#   none     no rule for it
# It is about an IPv4 operator, and prefers a warning to a false pass. Not
# counted: outgoing and route rules, udp, source ports, loopback and Docker
# interfaces, sources that are IPv6 or loopback only, destinations that are not
# an address of this host, and "all ports" from the Docker subnets (setup-ufw.sh
# adds that one; it does not let an operator in).
ufw_ssh_rule() {
    local hosts
    hosts=$(ip -o -4 addr show 2>/dev/null \
        | awk '$2 !~ /^(lo$|docker|br-|veth|virbr)/ { sub(/\/.*/, "", $4); printf "%s ", $4 }') || true
    awk -v port="$1" -v hosts="$hosts" '
        function number(address,    o) {
            split(address, o, ".")
            return ((o[1] * 256 + o[2]) * 256 + o[3]) * 256 + o[4]
        }
        # is the destination of a rule, an address or a network, this host?
        function to_host(spec,    part, size, i) {
            if (spec !~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+(\/[0-9]+)?$/) return 0
            size = split(spec, part, "/") == 2 ? 2 ^ (32 - part[2]) : 1
            for (i = 1; i <= nhosts; i++)
                if (int(number(host[i]) / size) == int(number(part[1]) / size)) return 1
            return 0
        }
        BEGIN { nhosts = split(hosts, host, " ") }
        function has_port(spec,    n, i, list, range) {
            if (spec ~ /\/udp$/) return 0
            sub(/\/tcp$/, "", spec)
            if (spec == "ssh" || spec == "openssh") return port == 22
            n = split(spec, list, ",")
            for (i = 1; i <= n; i++) {
                if (split(list[i], range, ":") == 2) {
                    if (port + 0 >= range[1] + 0 && port + 0 <= range[2] + 0) return 1
                } else if (list[i] == port) return 1
            }
            return 0
        }
        $1 != "ufw" || $2 !~ /^(allow|limit|deny|reject)$/ { next }
        {
            sub(/ comment \047.*$/, "")
            src = "any"; dst = "any"; iface = ""; proto = ""; side = ""
            dport = ""; dapp = ""; target = ""; sport = 0; out = 0
            for (i = 3; i <= NF; i++) {
                word = $i
                if (word == "in") continue
                else if (word == "out") out = 1
                else if (word == "log" || word == "log-all") continue
                else if (word == "on") iface = $(++i)
                else if (word == "from") { side = "from"; src = $(++i) }
                else if (word == "to")   { side = "to";   dst = $(++i) }
                else if (word == "proto") proto = $(++i)
                else if (word == "port") { if (side == "to") dport = $(++i); else { sport = 1; i++ } }
                else {
                    if (word == "app") word = $(++i)
                    # a quoted application name with spaces
                    if (word ~ /^\047/) while (word !~ /\047$/ && i < NF) word = word " " $(++i)
                    gsub(/\047/, "", word)
                    if (side == "from") sport = 1
                    else if (side == "to") dapp = word
                    else target = word
                }
            }
            if (out || iface == "lo" || (proto != "" && proto != "tcp")) next
            portless = 0
            if (target != "") { if (!has_port(tolower(target))) next }
            else if (dapp != "") { if (!has_port(tolower(dapp))) next }
            else if (dport != "") { if (!has_port(dport)) next }
            else if (sport) next
            else portless = 1

            if (iface ~ /^(docker|br-)/) next
            if (dst != "any" && !to_host(dst)) next       # for some other address
            if ($2 == "deny" || $2 == "reject") {
                if (src != "any") denied[src] = 1
                else if (iface == "" && dst == "any") { result = "denied"; exit }
                else { scoped = 1; if (iface != "") closed[iface] = 1 }
                next
            }
            if (src in denied) next
            if (src ~ /:/ || src ~ /^127\./) next          # IPv6 or this host only
            if (portless && src ~ /^172\.(1[6-9]|2[0-9]|3[01])\./) next
            # after a deny for one way in, only a rule for another interface counts
            if (scoped && (iface == "" || iface in closed)) next
            result = "allowed"; exit
        }
        END { print (result != "" ? result : scoped ? "denied" : "none") }
    '
}
