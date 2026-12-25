#!/usr/bin/env bash
# Shared helper for validate-phase13.sh (#455): the port sshd listens on, and
# whether a ufw rule lets it in. Read-only.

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
