#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Security hardening audit for Phase 13
# Checks Docker configurations, network segmentation, secrets management

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/security-hardening-audit.sh [-h|--help]

Phase 13 security audit: container settings, secrets written into docker/ and
configs/ (found by key name; values are not printed), OpenHands sandbox ports,
Docker networks, docker/.env, UFW and SSH, Authentik, the Caddyfile, logging and
the Caddy CA. Changes nothing and never asks for a password (sudo -n); run
`sudo -v` first for what needs root.

Environment:
  WORKSTATION_HOST  address in the printed setup link (default: the value in
                    docker/.env, else a built-in one)
  SSHD_CONFIG       sshd configuration to read (default /etc/ssh/sshd_config)

The sandbox ports are compared with OPENHANDS_SANDBOX_BIND_IP in docker/.env
(default: the Docker bridge gateway).

Exit status: 0 no check failed (warnings do not fail), 1 a check failed, 2 a bad
argument.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$REPO_ROOT/scripts/lib/loadout-state.sh"     # container_running (exact name)
source "$REPO_ROOT/scripts/lib/docker-logs.sh"       # log size limits
source "$REPO_ROOT/scripts/lib/env-file.sh"          # env_file_value: docker/.env values
source "$REPO_ROOT/scripts/lib/ssh-access.sh"        # sshd_password_login
# shellcheck source=lib/caddy-ca.sh
source "$REPO_ROOT/scripts/lib/caddy-ca.sh"          # caddy_ca_state
# shellcheck source=lib/phase13-networks.sh
source "$REPO_ROOT/scripts/lib/phase13-networks.sh"  # the networks compose defines
# The checks below read docker/, configs/ and docker/.env relative to the repo.
cd "$REPO_ROOT"

echo "=== Phase 13 Security Audit ==="
echo ""

FAILED=0
PASSED=0

check_pass() {
    echo "✓ $1"
    PASSED=$(( PASSED + 1 ))
}

check_fail() {
    echo "✗ $1"
    FAILED=$(( FAILED + 1 ))
}

check_warn() {
    echo "⊘ $1"
}

# ========== DOCKER SECURITY CHECKS ==========
echo "Docker Security Checks:"
echo ""

# The containers docker/compose.*.yml starts privileged, and why. Fails for any
# other name. scripts/tests/test-phase13-checks.sh compares this with the files.
privileged_on_purpose() {
    case "$1" in
        cadvisor) echo "reads host and container metrics (docker/compose.monitoring.yml, accepted exception #43)" ;;
        *) return 1 ;;
    esac
}

# Of each running container: the user it was started with and whether it is
# privileged. A docker that does not answer gives neither a pass nor a finding.
DOCKER_ANSWERS=1
RUNNING_CONTAINERS=$(docker ps --format "{{.Names}} {{.ID}}" 2>/dev/null) || DOCKER_ANSWERS=0
ROOT_CONTAINERS=0 UNREAD_CONTAINERS=0
PRIV_EXPECTED=() PRIV_OTHER=()
while read -r name id; do
    [ -n "$name" ] || continue
    priv="" user=""
    if info=$(docker inspect --format='{{.HostConfig.Privileged}} {{.Config.User}}' "$id" 2>/dev/null); then
        read -r priv user <<<"$info"
    fi
    case $priv in
        true) if privileged_on_purpose "$name" >/dev/null; then PRIV_EXPECTED+=("$name"); else PRIV_OTHER+=("$name"); fi ;;
        false) ;;
        *) UNREAD_CONTAINERS=$(( UNREAD_CONTAINERS + 1 )); continue ;;
    esac
    # No user at all is root too, and so is root or uid 0 with or without a group.
    case $user in
        ""|root|0|root:*|0:*|:*) ROOT_CONTAINERS=$(( ROOT_CONTAINERS + 1 )) ;;
    esac
done <<<"$RUNNING_CONTAINERS"

# 1. Check for containers running as root
if [ "$DOCKER_ANSWERS" -eq 0 ]; then
    check_warn "Container users not checked: cannot query docker"
else
    if [ "$ROOT_CONTAINERS" -gt 0 ]; then
        check_warn "$ROOT_CONTAINERS container(s) may be running as root"
    fi
    if [ "$UNREAD_CONTAINERS" -gt 0 ]; then
        check_warn "Container users not checked for $UNREAD_CONTAINERS container(s): docker inspect failed"
    elif [ "$ROOT_CONTAINERS" -eq 0 ]; then
        check_pass "No containers running as root"
    fi
fi

# 2. Check for privileged containers
if [ "$DOCKER_ANSWERS" -eq 0 ]; then
    check_warn "Privileged containers not checked: cannot query docker"
else
    if [ "${#PRIV_OTHER[@]}" -gt 0 ]; then
        check_warn "${#PRIV_OTHER[@]} container(s) run privileged that no compose file here makes privileged: ${PRIV_OTHER[*]}"
    fi
    if [ "$UNREAD_CONTAINERS" -gt 0 ]; then
        check_warn "Privileged mode not checked for $UNREAD_CONTAINERS container(s): docker inspect failed"
    elif [ "${#PRIV_OTHER[@]}" -eq 0 ]; then
        check_pass "No running container is privileged without a documented reason"
    fi
    for name in "${PRIV_EXPECTED[@]}"; do
        echo "    $name is privileged on purpose: $(privileged_on_purpose "$name")"
    done
fi

# The checks of compose settings count lines in docker/: fewer lines because a
# compose file cannot be read must not look like a result.
COMPOSE_READABLE=1
for file in docker/compose*.yml; do
    [ -r "$file" ] || COMPOSE_READABLE=0
done

# 3. Check for read-only root filesystems in compose files
# a service's own setting is indented by four; deeper ones are options of a volume
RO_COUNT=$(cat docker/compose*.yml 2>/dev/null | grep -cE '^    read_only: *true' || true)
if [ "$COMPOSE_READABLE" -eq 0 ]; then
    check_warn "Read-only root filesystems not checked: cannot read the compose files in docker/"
elif [ "$RO_COUNT" -gt 5 ]; then
    check_pass "Read-only root filesystems configured ($RO_COUNT services)"
else
    check_warn "Only $RO_COUNT services have read-only root filesystem"
fi

# 4. Check for hardcoded passwords/secrets in compose and config files.
# docker/.env, its copies and the rendered configs hold the generated secrets by design
# (all gitignored, see .gitignore), so they are left out; source code, docs and tests
# too. A finding names the file, line and key, never the value.
# The check goes by NAME only (NAME=value, NAME: value, ${NAME:-value}). It does not find
# a secret under another name, in a URL (user:pass@host, ?token=), after a space
# (--requirepass x, --password x), in SQL (PASSWORD '...') or in source code.
scan_hardcoded_secrets() {
    local dirs=() dir
    for dir in docker configs; do
        if [ -d "$dir" ]; then dirs+=("$dir"); fi
    done
    [ "${#dirs[@]}" -gt 0 ] || return 0
    find "${dirs[@]}" \
        \( -type d \( -name node_modules -o -name tests -o -name __pycache__ \) -prune \) -o \
        -type f \
        \( -name .env.example -o ! \( -name .env -o -name '.env.*' \) \) \
        ! -name '*.bak' ! -name '*.bak[-.]*' ! -name '*.swp' ! -name '*.swo' \
        ! -path configs/postgres/init.sql ! -path 'configs/postgres/.init.sql.*' \
        ! -path configs/searxng/settings.yml ! -path 'configs/searxng/settings.yml.tmp.*' \
        ! -name '*.py' ! -name '*.js' ! -name '*.mjs' ! -name '*.cjs' \
        ! -name '*.md' ! -name '*.txt' ! -name 'requirements*.in' \
        -print0 | LC_ALL=C sort -z | LC_ALL=C xargs -0 -r awk -v sq="'" '
        # A value that is no secret: nothing, a placeholder or a switch.
        function harmless(v) {
            v = tolower(v)
            return v == "" || v ~ /^</ || v ~ /^@[a-z0-9_]+@$/ || v ~ /^empty(;empty)*;?$/ \
                || v ~ /^(replace|change[-_]this|your[-_])/ \
                || v ~ /^(0|1|true|false|null|none|local-llm|\.\.\.|\*\*\*)$/ \
                || v ~ /^enable_community_sharing=unset-[a-z_]+$/ # compose.webui.yml, SSO not set
        }
        # Whether a key of this name holds a secret.
        function secret_name(n) {
            n = tolower(n)
            if (n ~ /(password|passwd|secret|token|credentials|rediscli_auth)$/) return 1
            if (n ~ /(daemon|server|encryption|secret[_-]?access)[_-]?key$/) return 1
            if (n ~ /(^|[_.-])(salt|pass|pwd)$/) return 1
            # Anywhere in the name (INNER_API_KEY_FOR_PLUGIN), unless it only says where to look.
            return n ~ /(api|secret)[_-]?key/ && n !~ /[_.-](file|path|header|name|url|env)$/
        }
        {
            line = $0
            sub(/\r$/, "", line)
            comment = line ~ /^[ \t]*(#|\/\/)/
            rest = line
            done = 0
            # Every NAME followed by = or :
            while (match(rest, "[A-Za-z0-9_.-]+[\"" sq "]?[ \t]*[=:][ \t]*")) {
                before = substr(line, 1, done + RSTART - 1)
                pair = substr(rest, RSTART, RLENGTH)
                done += RSTART + RLENGTH - 1
                rest = substr(rest, RSTART + RLENGTH)
                v = rest

                name = pair
                sub("[\"" sq "]?[ \t]*[=:][ \t]*$", "", name)
                sep = substr(pair, length(name) + 1)
                sub(/^[-.]+/, "", name)
                if (name !~ /^[A-Za-z_][A-Za-z0-9_.-]*$/ || !secret_name(name)) continue
                # Only where a key can stand, so that part of a value (a URL, say) is never
                # taken for a name and printed. "$TOKEN" = x compares a variable.
                if (before != "" && before !~ ("[ \t\"" sq "{,;#(\\[]$") && before !~ /\$\{$/ \
                    && before !~ /(^|[ \t])(Environment|--env|-e)=$/) continue
                if (before ~ /\$\{$/) {
                    # ${NAME:-default}: only the default is written here.
                    if (sep !~ /:$/ || v !~ /^-/) continue
                    v = substr(v, 2)
                }
                sub(/^\[[ \t]*/, "", v)
                sub("^[\"" sq "]", "", v)
                while (v ~ /^\$\{[A-Za-z0-9_]+:?-/) sub(/^\$\{[A-Za-z0-9_]+:?-/, "", v)
                if (v ~ /^\$/ || v ~ /^\{(\{|\})/) continue # a reference, {} or {{ template }}
                tail = v
                sub("[ \t\"" sq ",}\\]].*", "", v)
                if (harmless(v)) continue
                # In a comment, "# NAME: value" alone is a commented-out key; a colon with
                # more words around it is prose.
                if (comment && sep !~ /=/) {
                    tail = substr(tail, length(v) + 1)
                    if (before !~ ("^[ \t]*(#|//)[ \t]*(-[ \t]+)?[\"" sq "]?$") \
                        || tail !~ ("^[\"" sq "]?,?[ \t]*(#.*)?$")) continue
                }
                print FILENAME ":" FNR " " name
                break
            }
        }'
    # An unreadable directory (find) or file (awk) must not pass as clean.
    [[ "${PIPESTATUS[*]}" != *[1-9]* ]]
}
if ! SECRET_HITS=$(scan_hardcoded_secrets); then
    check_fail "Hardcoded secrets not checked: cannot read every file under docker/ and configs/"
elif [ -z "$SECRET_HITS" ]; then
    check_pass "No obvious hardcoded secrets in compose and config files"
else
    check_fail "$(wc -l <<<"$SECRET_HITS") potential hardcoded secrets found (should use Docker secrets or env)"
    while IFS= read -r hit; do echo "    $hit"; done <<<"$SECRET_HITS"
fi

# 5. Check for volume mounts with excessive permissions

# The host mounts of each service, from the `volumes:` lists of the compose files
# given, short and long form (awk: the host has no yaml library to count on). One
# line per mount, "<service><TAB><source><TAB>ro|rw"; a relative source is written
# from the repo root (./ or ../). "?<TAB><file>:<line>" for what it cannot read.
# A ${NAME:-default} source is read as its default; docker/.env is not applied.
compose_host_mounts() {
    awk -v sq="'" '
    function indent(s) { match(s, /^ */); return RLENGTH }
    # A YAML scalar without its quotes or trailing comment.
    function scalar(s,    q, end) {
        sub(/^[ \t]+/, "", s)
        q = substr(s, 1, 1)
        if (q == "\"" || q == sq) {
            s = substr(s, 2)
            end = index(s, q)
            return end ? substr(s, 1, end - 1) : s
        }
        sub(/(^|[ \t]+)#.*$/, "", s)
        sub(/[ \t]+$/, "", s)
        return s
    }
    function defaults(s,    d) {
        gsub(/\$\{HOME\}|\$HOME/, "~", s)
        while (match(s, /\$\{[A-Za-z0-9_]+:?-[^${}]*\}/)) {
            d = substr(s, RSTART + 2, RLENGTH - 3)
            sub(/^[A-Za-z0-9_]+:?-/, "", d)
            s = substr(s, 1, RSTART - 1) d substr(s, RSTART + RLENGTH)
        }
        return s
    }
    # The path with "." and ".." resolved; a relative one is below docker/.
    function normal(p,    absolute, n, part, kept, top, above, i, out) {
        if (p ~ /^~/) { sub(/\/+$/, "", p); return p }
        absolute = (p ~ /^\//)
        n = split(absolute ? p : "docker/" p, part, "/")
        for (i = 1; i <= n; i++) {
            if (part[i] == "" || part[i] == ".") continue
            if (part[i] != "..") kept[++top] = part[i]
            else if (top > 0) top--
            else if (!absolute) above = 1
        }
        for (i = 1; i <= top; i++) out = out (i > 1 ? "/" : "") kept[i]
        return (absolute ? "/" : above ? "../" : "./") out
    }
    function unreadable(where) { print "?\t" where }
    function long_key(s,    key) {
        key = s; sub(/:.*/, "", key)
        sub(/^[^:]*:/, "", s)
        if (key == "type") type = scalar(s)
        else if (key == "source") source = scalar(s)
        else if (key == "read_only") readonly = (tolower(scalar(s)) == "true")
    }
    # Print the volume entry just read.
    function entry_done(    src, n, f, o, m, i, ro) {
        if (!open) return
        open = 0
        if (long) {
            if (type != "" && type != "bind") return
            src = defaults(source)
            if (type == "" && src !~ /^[\/.~$]/) return        # a named volume
            ro = readonly
        } else {
            n = split(defaults(text), f, ":")
            if (n < 2) return                                  # no host side
            src = f[1]
            if (src !~ /^[\/.~$]/) return                      # a named volume
            m = split(f[3], o, ",")
            for (i = 1; i <= m; i++) if (o[i] == "ro") ro = 1
        }
        if (src == "" || index(src, "$")) unreadable(at)
        else print service "\t" normal(src) "\t" (ro ? "ro" : "rw")
    }
    FNR == 1 { entry_done(); section = ""; volumes = 0 }
    { sub(/\r$/, "") }
    /^[ \t]*(#|$)/ { next }
    { ind = indent($0); body = substr($0, ind + 1) }
    ind == 0 && body !~ /^-/ {
        entry_done()
        section = body; sub(/:.*/, "", section)
        volumes = 0; service_indent = -1
        if (section == "include") unreadable(FILENAME ":" FNR)
        next
    }
    # a named volume can be a bind mount in disguise
    section == "volumes" && body ~ /driver_opts/ { unreadable(FILENAME ":" FNR); next }
    section != "services" { next }
    service_indent < 0 { service_indent = ind }
    ind == service_indent {
        entry_done()
        volumes = 0; key_indent = -1
        service = body; sub(/:.*/, "", service); service = scalar(service)
        rest = body; sub(/^[^:]*:/, "", rest); rest = scalar(rest)
        if (rest != "" && rest !~ /^&/) unreadable(FILENAME ":" FNR)
        next
    }
    key_indent < 0 { key_indent = ind }
    volumes && body ~ /^-([ \t]|$)/ && ind >= key_indent && (item_indent < 0 || ind == item_indent) {
        entry_done()
        open = 1; item_indent = ind; at = FILENAME ":" FNR
        long = 0; type = ""; source = ""; readonly = 0
        text = substr(body, 2)
        item_key_indent = ind + 1 + indent(text)
        sub(/^[ \t]+/, "", text)
        if (text == "") { long = 1; item_key_indent = -1 }
        else if (text ~ /^[A-Za-z_]+:([ \t]|$)/) { long = 1; long_key(text) }
        else if (text ~ /^[{[*<&]/) { open = 0; unreadable(at) }
        else text = scalar(text)
        next
    }
    volumes && ind > key_indent {
        if (!open || !long) unreadable(FILENAME ":" FNR)
        else {
            if (item_key_indent < 0) item_key_indent = ind
            if (ind == item_key_indent) long_key(body)         # deeper: bind options
        }
        next
    }
    ind == key_indent {
        entry_done()
        volumes = 0; item_indent = -1
        key = body; sub(/:.*/, "", key); key = scalar(key)
        rest = body; sub(/^[^:]*:/, "", rest); rest = scalar(rest)
        if (key == "volumes") {
            if (rest == "" || rest ~ /^&[^ ]+$/) volumes = 1
            else if (rest != "[]") unreadable(FILENAME ":" FNR)
        }
        if (key == "<<" || key == "extends" || key == "volumes_from") unreadable(FILENAME ":" FNR)
    }
    END { entry_done() }
    ' "$@"
}

# Whether a mount gives its container much of the host.
broad_mount() { # broad_mount <source> <ro|rw>
    case $1 in
        # the Docker socket and what holds it: `:ro` does not stop a connection
        /|/run|/var/run|/run/docker.sock|/var/run/docker.sock) return 0 ;;
        ./docker/.env) return 0 ;;    # every secret: reading it is enough
    esac
    [ "$2" = rw ] || return 1
    case $1 in
        /dev/null|/dev/shm|/dev/shm/*) return 1 ;;
        /etc|/etc/*|/root|/root/*|/boot|/boot/*|/usr|/usr/*|/home|/home/*|/proc|/proc/*|/sys|/sys/*) return 0 ;;
        /dev|/dev/*|/var|/var/lib|/var/lib/docker|/var/lib/docker/*|/data) return 0 ;;
        \~|\~/.ssh*) return 0 ;;    # a literal ~, as the compose file has it
        # the checkout with docker/.env, the scripts the host runs, and above it
        ./|./docker|./scripts|./scripts/*|../*) return 0 ;;
        *) return 1 ;;
    esac
}

# The broad mounts docker/compose.*.yml makes on purpose, and why. Fails for any
# other service, path or mode.
mount_on_purpose() { # mount_on_purpose <service> <source> <ro|rw>
    case "$1:$2:$3" in
        openhands:/var/run/docker.sock:*) echo "Docker socket, to start its sandbox containers (accepted exception #43)" ;;
        loadout-manager:/var/run/docker.sock:*) echo "Docker socket, to start and stop the GPU services; :ro does not limit it (accepted exception #43)" ;;
        loadout-manager:./docker/.env:rw) echo "docker/.env, which the Settings page edits (docker/compose.loadout.yml)" ;;
        cadvisor:/:ro|cadvisor:/var/run:ro) echo "host and container metrics (accepted exception #43)" ;;
        node-exporter:/:ro) echo "host filesystem metrics (docker/compose.monitoring.yml)" ;;
        *) return 1 ;;
    esac
}

if [ "$COMPOSE_READABLE" -eq 0 ]; then
    check_warn "Volume permissions not checked: cannot read the compose files in docker/"
elif ! MOUNTS=$(compose_host_mounts docker/compose*.yml); then
    check_warn "Volume permissions not checked: reading the compose files in docker/ failed"
else
    UNREAD_MOUNTS=() OTHER_MOUNTS=() EXPECTED_MOUNTS=()
    while IFS=$'\t' read -r service src mode; do
        if [ "$service" = "?" ]; then
            UNREAD_MOUNTS+=("$src")
        elif [ -n "$service" ] && broad_mount "$src" "$mode"; then
            if why=$(mount_on_purpose "$service" "$src" "$mode"); then
                EXPECTED_MOUNTS+=("$service mounts $src ($mode): $why")
            else
                OTHER_MOUNTS+=("$service: $src ($mode)")
            fi
        fi
    done <<<"$MOUNTS"
    if [ "${#OTHER_MOUNTS[@]}" -gt 0 ]; then
        check_warn "Volume permissions: ${#OTHER_MOUNTS[@]} mount(s) give a container much of the host without a documented reason"
        for line in "${OTHER_MOUNTS[@]}"; do echo "    $line"; done
    fi
    if [ "${#UNREAD_MOUNTS[@]}" -gt 0 ]; then
        check_warn "Volume permissions not checked for ${#UNREAD_MOUNTS[@]} part(s) of the compose files that cannot be read here:"
        for line in "${UNREAD_MOUNTS[@]}"; do echo "    $line"; done
    elif [ "${#OTHER_MOUNTS[@]}" -eq 0 ]; then
        check_pass "Volume permissions: no compose file mounts the Docker socket or much of the host without a documented reason"
    fi
    for line in "${EXPECTED_MOUNTS[@]}"; do echo "    $line"; done
fi

# 6. Check capability drops
# `cap_drop: [ALL]`, or ALL as an entry of the list below it
CAP_DROP=$(cat docker/compose*.yml 2>/dev/null | awk '
    /^    cap_drop:/ { list = 1; if (/ALL/) { n++; list = 0 }; next }
    list && /^ *- *["\047]?ALL/ { n++; list = 0; next }
    list && !/^ *(-|#|$)/ { list = 0 }
    END { print n + 0 }')
if [ "$COMPOSE_READABLE" -eq 0 ]; then
    check_warn "Capability drops not checked: cannot read the compose files in docker/"
elif [ "$CAP_DROP" -gt 5 ]; then
    check_pass "$CAP_DROP services drop all capabilities"
else
    check_warn "Only $CAP_DROP services drop ALL capabilities"
fi

# 7. Check for no-new-privileges
NO_NEW=$(grep -r "no-new-privileges:true" docker/ 2>/dev/null | wc -l)
if [ "$COMPOSE_READABLE" -eq 0 ]; then
    check_warn "no-new-privileges not checked: cannot read the compose files in docker/"
elif [ "$NO_NEW" -gt 5 ]; then
    check_pass "no-new-privileges enabled on $NO_NEW services"
else
    check_warn "Only $NO_NEW services have no-new-privileges"
fi

# 8. OpenHands sandbox port bindings (#217). A container keeps the bind it was created
# with, so ones from before the fix still publish on every address, and `docker ps`
# shows no ports for a stopped one: read HostConfig.PortBindings. Read-only.
check_openhands_sandbox_ports() {
    local bind_ip names name json ip odd mode count=0 unread=0 other=0
    local bad=()
    bind_ip=$(env_file_value docker/.env OPENHANDS_SANDBOX_BIND_IP)
    bind_ip=${bind_ip:-172.17.0.1}
    if [ -f docker/.env ] && [ ! -r docker/.env ]; then
        check_warn "OpenHands sandbox ports: docker/.env is not readable, so they are compared with the default $bind_ip"
    fi

    if ! names=$(docker ps -a --format '{{.Names}}' 2>/dev/null); then
        check_warn "OpenHands sandbox ports not checked: cannot query docker"
        return 0
    fi

    while IFS= read -r name; do
        case "$name" in
            openhands-runtime-*|openhands-invariant-server) ;;
            *) continue ;;
        esac
        count=$(( count + 1 ))
        if ! json=$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$name" 2>/dev/null); then
            check_warn "OpenHands sandbox ports: cannot inspect $name"
            unread=$(( unread + 1 ))
            continue
        fi
        if ! grep -q '"HostIp":' <<<"$json"; then
            # No bindings: with host networking every port is on the host anyway.
            if ! mode=$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$name" 2>/dev/null); then
                check_warn "OpenHands sandbox ports: cannot inspect $name"
                unread=$(( unread + 1 ))
            elif [ "$mode" = "host" ]; then
                check_warn "OpenHands sandbox ports: $name uses host networking, so its ports are not limited to $bind_ip"
                other=$(( other + 1 ))
            fi
            continue
        fi
        # Read every binding: a wildcard may follow another address. Not through $(...),
        # which would drop an empty HostIp in last place.
        odd=""
        while IFS= read -r ip; do
            case "$ip" in
                ""|0.0.0.0|::) bad+=("$name (HostIp '$ip')"); odd=""; break ;;
                "$bind_ip"|127.*|::1) ;;
                *) odd=${odd:-$ip} ;;
            esac
        done < <(grep -o '"HostIp":"[^"]*"' <<<"$json" | sed 's/^"HostIp":"//; s/"$//')
        if [ -n "$odd" ]; then
            check_warn "OpenHands sandbox ports: $name is bound to $odd, not $bind_ip"
            other=$(( other + 1 ))
        fi
    done <<<"$names"

    if [ "${#bad[@]}" -gt 0 ]; then
        check_fail "${#bad[@]} OpenHands sandbox container(s) publish ports on every address (#217)"
        printf '    %s\n' "${bad[@]}"
        echo "    Remove them by hand (docs/security/access-model.md, \"OpenHands sandbox ports\"):"
        echo "      docker rm -f <name>"
        echo "    This ends a running session and loses anything installed inside the sandbox."
    elif [ "$count" -eq 0 ]; then
        check_pass "No OpenHands sandbox containers"
    elif [ "$unread" -eq 0 ] && [ "$other" -eq 0 ]; then
        check_pass "OpenHands sandbox ports bound to $bind_ip or loopback ($count container(s))"
    fi
}
check_openhands_sandbox_ports

echo ""
echo "Docker Security Checks: $PASSED passed, $FAILED failed"
echo ""

# ========== NETWORK SEGMENTATION CHECKS ==========
echo "Network Segmentation:"
echo ""

if ! NET_NAMES=$(docker network ls --format '{{.Name}}' 2>/dev/null); then
    check_warn "Docker networks not checked: cannot query docker"
else
    for net in "${PHASE13_NETWORKS[@]}"; do
        if network_listed "$net" "$NET_NAMES"; then
            check_pass "Network '$net' exists"
        else
            check_warn "Network '$net' not found"
        fi
    done

    # Isolation: these networks must have no route outside.
    ISOLATED=()
    for net in "${PHASE13_INTERNAL_NETWORKS[@]}"; do
        # A missing one is already reported above.
        if network_listed "$net" "$NET_NAMES"; then ISOLATED+=("$net"); fi
    done
    find_dify_networks
    for key in "${DIFY_UNKNOWN[@]}"; do
        check_warn "Network '$key' not checked: cannot query docker"
    done
    for key in "${DIFY_MISSING[@]}"; do
        if [ "${#DIFY_FOUND[@]}" -eq 0 ]; then
            echo "Network '$key' not present (Dify not deployed): not checked"
        else
            check_warn "Network '$key' missing: Dify is partly deployed (${DIFY_FOUND[*]} exists)"
        fi
    done
    ISOLATED+=("${DIFY_FOUND[@]}")
    find_mcp_network || check_warn "Network '$PHASE13_MCP_NETWORK' not checked: cannot query docker"
    ISOLATED+=("${MCP_FOUND[@]}")
    if [ "${#MCP_FOUND[@]}" -gt 0 ]; then
        _rc=0
        docker_isolates_gateway || _rc=$?
        case $_rc in
            0) check_pass "Docker can keep the host off '$PHASE13_MCP_NETWORK' (28 or newer)" ;;
            1) check_fail "Docker is older than 28: the host is reachable from '$PHASE13_MCP_NETWORK'" ;;
            *) check_warn "Docker did not give its version: not known whether '$PHASE13_MCP_NETWORK' keeps the host off" ;;
        esac
    fi
    for net in "${ISOLATED[@]}"; do
        case $(network_internal "$net") in
            true)  check_pass "Network '$net' is internal" ;;
            false) check_fail "Network '$net' is not internal: its containers have a route outside" ;;
            *)     check_warn "Network '$net' could not be inspected" ;;
        esac
    done
fi
check_warn "No per-tier segmentation: the service stacks share ai-workstation (#68)"

echo ""

# ========== SECRETS MANAGEMENT CHECKS ==========
echo "Secrets Management:"
echo ""

# No Docker (Swarm) secrets check: this host runs plain compose, not Swarm, and its
# secrets live in docker/.env (#291).

# docker/.env holds every generated secret (scripts/init-secrets.sh); compose reads it.
if [ -f "docker/.env" ]; then
    ENV_MODE=$(stat -c %a docker/.env 2>/dev/null || stat -f %Lp docker/.env 2>/dev/null || echo "?")
    if [ "$ENV_MODE" = "600" ]; then
        check_pass "docker/.env exists, mode 600"
    else
        check_fail "docker/.env is mode $ENV_MODE, not 600 (fix: chmod 600 docker/.env)"
    fi
else
    check_fail "docker/.env missing (run: bash scripts/init-secrets.sh)"
fi

# docker/.env must never be committed
if git check-ignore -q docker/.env 2>/dev/null \
   || { [ -f ".gitignore" ] && grep -qxF "docker/.env" .gitignore; }; then
    check_pass "docker/.env is gitignored"
else
    check_fail "docker/.env is not gitignored (secrets at risk!)"
fi

echo ""

# ========== HOST-LEVEL SECURITY ==========
echo "Host Firewall & BMC:"
echo ""

# Check if UFW is enabled
# sudo -n: never stop at a password prompt; "cannot read" is not "not there" (#469).
# Never suggest a bare `ufw enable`: with no SSH allow rule it locks a remote operator out.
UFW_ADVICE="do not enable it by hand, that can cut off SSH; preview the safe setup: bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user"
if ! UFW_STATUS=$(sudo -n ufw status 2>/dev/null); then
    check_warn "UFW status could not be read (sudo refused, or ufw missing; run 'sudo -v' first). If it is not enabled, $UFW_ADVICE"
elif [[ $UFW_STATUS == *"Status: active"* ]]; then
    check_pass "UFW firewall enabled"
else
    check_warn "UFW firewall not enabled ($UFW_ADVICE)"
fi

# Check SSH key-only auth, as sshd reads its whole configuration
read -r SSH_LOGIN SSH_SETTING <<<"$(sshd_password_login)"
case $SSH_LOGIN in
    off)   check_pass "SSH key-only auth configured" ;;
    on)    check_warn "SSH password login is allowed by $SSH_SETTING (consider disabling)" ;;
    match) check_warn "SSH password login is allowed for some connections: a Match block turns $SSH_SETTING on" ;;
    *)     check_warn "SSH password login not checked: cannot tell for certain from sshd's settings (run 'sudo -v' first, or read sshd_config and its Include files)" ;;
esac

echo ""

# ========== AUTHENTIK SERVICE CHECKS ==========
echo "Authentik Identity Provider:"
echo ""

# check_authentik <container> <name>: still a failure when docker does not answer,
# but not one that says the container is down.
check_authentik() {
    if [ "$DOCKER_ANSWERS" -eq 0 ]; then
        check_fail "$2 not checked: cannot query docker"
    elif container_running "$1"; then
        check_pass "$2 running"
    else
        check_fail "$2 not running"
    fi
}
check_authentik authentik "Authentik service"
check_authentik authentik-postgres "Authentik PostgreSQL"
check_authentik authentik-redis "Authentik Redis"

# Check Authentik API responding
if curl -sf --max-time 10 http://localhost:9080/-/health/live/ > /dev/null 2>&1; then
    check_pass "Authentik API responding on :9080"
else
    check_warn "Authentik API not responding on :9080 (might be initializing)"
fi

echo ""

# ========== CADDY CONFIGURATION ==========
echo "Caddy TLS & Forward Auth:"
echo ""

# Check if Caddy config exists
if [ -f "configs/caddy/Caddyfile.security" ]; then
    check_pass "Caddy security configuration file exists"
else
    check_warn "Caddy security configuration not found"
fi

# Check for Authentik forward_auth in Caddy config
# grep: 1 is "not in the file", more than 1 "the file could not be read".
rc=0
grep -q "forward_auth.*authentik" configs/caddy/Caddyfile.security 2>/dev/null || rc=$?
case $rc in
    0) check_pass "Caddy configured with Authentik forward auth" ;;
    1) check_warn "Caddy forward auth not configured" ;;
    *) check_warn "Caddy forward auth not checked: cannot read configs/caddy/Caddyfile.security" ;;
esac

# Check for internal TLS
rc=0
grep -q "tls internal" configs/caddy/Caddyfile.security 2>/dev/null || rc=$?
case $rc in
    0) check_pass "Internal TLS enabled in Caddy" ;;
    1) check_warn "Internal TLS might not be enabled" ;;
    *) check_warn "Internal TLS not checked: cannot read configs/caddy/Caddyfile.security" ;;
esac

echo ""

# ========== AUDIT LOGGING ==========
echo "Audit Logging:"
echo ""

# Check if auditd is installed
if command -v auditctl &> /dev/null; then
    check_pass "auditd installed"
else
    check_warn "auditd not installed (sudo apt install auditd)"
fi

# Check Docker daemon logging config
case "$(docker_log_limit_state /etc/docker/daemon.json)" in
    limited) check_pass "New containers get a log size limit" ;;
    unlimited) check_warn "Container logs have no size limit: no max-size in /etc/docker/daemon.json (deploy-phase02.sh sets it)" ;;
    *) check_warn "Log size limit not checked: /etc/docker/daemon.json could not be read" ;;
esac
if ! NO_LOG_LIMIT=$(containers_without_log_limit); then
    check_warn "Log size limit of the containers not checked: docker did not answer"
elif [ -n "$NO_LOG_LIMIT" ]; then
    check_warn "$(wc -l <<< "$NO_LOG_LIMIT") container(s) have no log size limit: $(paste -sd' ' <<< "$NO_LOG_LIMIT")"
else
    check_pass "Every container has a log size limit"
fi

echo ""

# ========== TLS CERTIFICATES ==========
echo "TLS Certificates:"
echo ""

# Check if Caddy root CA exists (the Caddy container makes it on its first start)
case $(caddy_ca_state "$CADDY_CA_CERT") in
    present) check_pass "Local Caddy CA certificate exists" ;;
    missing) check_warn "Local Caddy CA not found at $CADDY_CA_CERT (is Caddy running? bash scripts/deploy-phase13.sh)" ;;
    *) check_warn "Local Caddy CA not checked: cannot tell, only root can look into its folder (run 'sudo -v' first)" ;;
esac

echo ""

# ========== VALIDATION SUMMARY ==========
echo "================================"
echo "Automated checks: $PASSED passed, $FAILED failed"
echo ""

# This script never asks for a password (sudo -n), so say how to give one.
if command -v sudo >/dev/null 2>&1 && ! sudo -n true 2>/dev/null; then
    echo "sudo needs a password, and this audit does not ask for one: what only root"
    echo "can read was not checked. Run 'sudo -v' first, then run the audit again."
    echo ""
fi

if [ $FAILED -eq 0 ]; then
    echo "✓ Phase 13 Security Audit PASSED"
    echo ""
    echo "Next: Run manual checks (see below)"
else
    echo "⚠ Phase 13 has $FAILED issue(s) to address"
    echo ""
    echo "Top priorities:"
    echo "  1. Remove hardcoded secrets, use Docker secrets or .env"
    echo "  2. Recreate any network reported as not internal (stop its stack, docker network rm, up -d)"
    echo "  3. Enable the firewall with scripts/setup-ufw.sh (docs/runbooks/ufw-setup.md)"
    echo "  4. Audit and drop unnecessary Linux capabilities"
fi

echo ""
echo "================================"
echo "Manual Security Checklist:"
echo "================================"
echo ""
echo "[ ] Authentik Initial Setup:"
echo "    1. Visit http://${WORKSTATION_HOST}:9080/if/flow/initial-setup/"
echo "    2. Create admin account"
echo "    3. Log in with admin credentials"
echo ""
echo "[ ] Set up forward auth in Authentik (one provider for every app, none per app):"
echo "    1. Proxy provider, 'Forward auth (domain level)': https://ai.local, cookie domain ai.local"
echo "    2. An application with that provider"
echo "    3. The application selected in the authentik Embedded Outpost"
echo "    4. The login address moved to HTTPS: docs/runbooks/authentik-https.md"
echo ""
echo "[ ] Set up MFA in Authentik:"
echo "    1. Admin → Groups → Administrator → edit"
echo "    2. Enable TOTP MFA policy"
echo "    3. Test with admin account"
echo ""
echo "[ ] Check the role groups (created by configs/authentik/blueprints/kovati-rbac-groups.yaml):"
echo "    1. Administrator (manages the workstation)"
echo "    2. Developer (dev tooling)"
echo "    3. User (end-user apps)"
echo ""
echo "[ ] Firewall Configuration (docs/runbooks/ufw-setup.md; keep a second SSH session open):"
echo "    1. bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user   # dry run"
echo "    2. sudo bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user --apply"
echo "    3. sudo bash scripts/setup-ufw.sh --check --allow-from <your management CIDR>"
echo "    4. From outside that network, the published ports must not answer"
echo ""
echo "[ ] BMC Hardening:"
echo "    1. Change BMC password. The factory user is ADMIN; newer boards have a unique"
echo "       password on the board or chassis label. Look up the admin user id (often 2, not 1),"
echo "       then set the password (both commands prompt; 16 characters or fewer):"
echo "       ipmitool -I lanplus -H <bmc-ip> -U ADMIN -a user list 1"
echo "       ipmitool -I lanplus -H <bmc-ip> -U ADMIN -a user set password <user-id>"
echo "    2. Verify HTTPS-only in BMC web UI"
echo "    3. Restrict BMC access to management VLAN"
echo ""
echo "[ ] Secrets Rotation:"
echo "    1. Change all default passwords (MinIO, PostgreSQL, Redis, etc)"
echo "    2. Rotate API keys"
echo "    3. Verify old credentials revoked"
echo ""
echo "[ ] Test Forward Auth:"
echo "    1. Visit https://webui.ai.local/"
echo "    2. Should redirect to Authentik login"
echo "    3. Log in with created user"
echo "    4. Should redirect back to Open WebUI"
echo ""
echo "[ ] Audit Logging:"
echo "    1. Check Docker logs: docker logs <container>"
echo "    2. Monitor auditd: sudo ausearch -k docker_socket"
echo "    3. Review any authentication failures in Authentik logs"
echo ""
echo "[ ] Compliance Check:"
echo "    1. Review all services for need-to-have privileges"
echo "    2. Document exceptions (Docker socket, GPU access)"
echo "    3. Ensure least-privilege principle applied"
echo ""

# Non-zero when any automated check failed, so deploy-all --validate and CI see it (#278).
exit $(( FAILED > 0 ? 1 : 0 ))
