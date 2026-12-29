#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# ============================================================================
# setup-ufw.sh - configure the host firewall (UFW) for the beta workstation
#
# Tracks: TASK-071 / issue #33 (UFW was never enabled; every listening port was
# reachable from anything that could route to the host).
#
# SAFE BY DEFAULT
#   * DRY RUN unless --apply is given: prints the exact commands it would run
#     and changes nothing. Only --apply needs root.
#   * LOCKOUT-PROOF: there is NO default management network. You must pass
#     --allow-from <cidr> (repeatable) or export UFW_MGMT_CIDRS. The SSH allow
#     rule(s) for those CIDRs are added BEFORE anything else and BEFORE
#     `ufw enable`, and enabling is refused unless such a rule is confirmed.
#     (The repo's historical 10.10.10.0/24 assumption is wrong for this host,
#     which sits on 192.168.1.0/24 - see docs/validation/TASK-070.)
#     --apply also refuses when your own SSH client is outside those CIDRs,
#     through sudo too (see find_operator).
#   * Idempotent: rules that already exist in `ufw status` are skipped, and the
#     after.rules block is replaced in place, never duplicated.
#
# WHAT IT CONFIGURES
#   1. SSH allow rules from each management CIDR (port auto-detected, default 22)
#   2. (optional, default on) allow from Docker bridge subnets, so containers can
#      still reach host-published ports through the host IP
#   3. one allow rule per enabled entry of PORT_TABLE below, per management CIDR
#   4. default deny incoming / default allow outgoing
#   5. (only with --docker-user) a managed DOCKER-USER block in
#      /etc/ufw/after.rules, see next section
#   6. `ufw --force enable` (or `ufw reload` if already active)
#
# !! DOCKER CAVEAT - READ THIS !!
#   Ports PUBLISHED BY DOCKER (`ports: "3000:8080"` in a compose file) are NOT
#   filtered by UFW's normal rules. Docker DNATs them in the nat table and the
#   packets then traverse the FORWARD chain (DOCKER / DOCKER-USER), never UFW's
#   INPUT chain. So on a Docker host, `ufw default deny incoming` + `ufw allow
#   from <cidr> to any port 3000` protects only processes running directly on
#   the host (sshd, ...). Almost every service on this workstation is a
#   container, so WITHOUT --docker-user UFW WILL NOT PROTECT THEM.
#
#   --docker-user adds a clearly delimited, managed block to
#   /etc/ufw/after.rules (backup taken first, own block replaced idempotently)
#   that hooks Docker's DOCKER-USER chain - the well-known ufw-docker pattern -
#   so new connections to published ports are dropped unless they come from a
#   management CIDR (or from a Docker bridge subnet). Rules match the
#   ORIGINAL destination port (conntrack --ctorigdstport), i.e. the host port
#   you see in compose files, not the container port.
#
# OTHER LIMITS
#   * IPv4 only. Docker does not publish IPv6 by default; the DOCKER-USER block
#     does not touch ip6tables. UFW's own default-deny does apply to IPv6 when
#     IPV6=yes in /etc/default/ufw.
#   * Does not touch SSH hardening (password auth is still enabled per
#     TASK-071), the BMC, or Docker/compose files.
#   * Written to be verified statically; it has not been run against the live
#     workstation. See docs/runbooks/ufw-setup.md before using --apply.
#
# Usage: scripts/setup-ufw.sh --help
# ============================================================================

set -euo pipefail

# ---------------------------------------------------------------------------
# PORT TABLE - edit here.
#
# One service per line:   GROUP  PORT  PROTO  SCOPE  LABEL...
#   GROUP  free-form purpose tag, used only for grouping in output
#   PORT   host port as published/listened, a single port or a range a:b
#   PROTO  tcp | udp
#   SCOPE  mgmt = reachable only from the management CIDRs   (default for all)
#          any  = reachable from anywhere (use sparingly)
#   LABEL  free text, becomes the UFW rule comment ("beta-ws: <label>")
#
# To disable an entry, comment it out. To enable one that is commented out,
# remove the leading "# ". Source of truth for ports: plan/PROJECT_PLAN.md
# "Key Ports Reference" plus the host ports published in docker/compose.*.yml.
# SSH is NOT in this table; its port is detected (see detect_ssh_ports).
# ---------------------------------------------------------------------------
read -r -d '' PORT_TABLE <<'EOF' || true
# --- web UIs operators open in a browser -------------------------------------
# Langfuse (3002) and n8n (5678) are loopback only since #474, Grafana, Label Studio,
# JupyterLab and the MinIO console since #68, so their lines are commented out: the LAN
# reaches them through Caddy (port 443).
ui      3000   tcp  mgmt  Open WebUI
# ui      3001   tcp  mgmt  Grafana
# ui      3002   tcp  mgmt  Langfuse
# ui      3003   tcp  mgmt  OpenHands
# ui      3004   tcp  mgmt  OpenHands overseer API (bearer token)
# ui      3010   tcp  mgmt  Dify Web
# ui      5678   tcp  mgmt  n8n
# ui      7860   tcp  mgmt  Kohya_ss
# ui      8081   tcp  mgmt  Label Studio
# ui      8188   tcp  mgmt  ComfyUI
# ui      8501   tcp  mgmt  Unsloth Studio
# ui      8889   tcp  mgmt  Unsloth JupyterLab
ui      8800   tcp  mgmt  Loadout Manager
# ui      8888   tcp  mgmt  JupyterLab
# ui      9001   tcp  mgmt  MinIO Console
# ui      9090   tcp  mgmt  InvokeAI

# --- reverse proxy / identity ------------------------------------------------
edge    80     tcp  mgmt  Caddy HTTP
edge    443    tcp  mgmt  Caddy HTTPS
edge    9080   tcp  mgmt  Authentik HTTP
edge    9443   tcp  mgmt  Authentik HTTPS

# --- model / media APIs ------------------------------------------------------
# api     8000   tcp  mgmt  vLLM pair A
# api     8001   tcp  mgmt  vLLM pair B
# api     8002   tcp  mgmt  vLLM 4-GPU (Qwen3.8-27B: Copilot, Continue)
# api     8003   tcp  mgmt  vLLM embeddings
# api     8004   tcp  mgmt  vLLM Huihui FP8 (Continue, Copilot)
# api     8005   tcp  mgmt  vLLM Huihui Coder FP8 (Continue, Copilot)
# api     8014   tcp  mgmt  vLLM Huihui bf16 (inference-huihui-4gpu)
# api     8015   tcp  mgmt  vLLM Huihui Coder bf16 (inference-huihui-coder-4gpu)
# api     9099   tcp  mgmt  Whisper STT
# api     5000   tcp  mgmt  Piper TTS
# api     8190   tcp  mgmt  Rembg

# --- data stores --------------------------------------------------------------
# data    6333   tcp  mgmt  Qdrant REST
# data    6334   tcp  mgmt  Qdrant gRPC
data    9000   tcp  mgmt  MinIO S3 API

# --- monitoring ---------------------------------------------------------------
# mon     9091   tcp  mgmt  Prometheus

# --- OFF: loopback-only since #257 (127.0.0.1 bind, so a LAN allow rule is dead) -
# OpenHands, Kohya, ComfyUI, Unsloth, InvokeAI, Piper, Rembg, Qdrant and Prometheus are
# reached through Caddy (https://<name>.ai.local) or from the host itself.
# The "# ui/api/data/mon" lines above with those names are kept only as a record.
# Dify API (5001) too since #329, and Dify Web (3010) since #369: reached through
# Caddy at https://dify.ai.local. The OpenHands overseer API (3004) since #291:
# reached through Caddy at https://overseer.ai.local.
# vLLM (8000-8005, 8014, 8015) and Whisper (9099) too since #213: LAN clients use
# https://ai.local/v1 (Caddy -> loadout-manager's LLM endpoint, an API key or Authentik).
# agent   5001   tcp  mgmt  Dify API

# --- OFF by default: internal plumbing, no reason to expose to the LAN --------
# Containers still reach these through the Docker-subnet allow rule.
# data    5432   tcp  mgmt  PostgreSQL
# mon     9100   tcp  mgmt  node-exporter
# mon     9400   tcp  mgmt  DCGM exporter
# mon     8989   tcp  mgmt  cAdvisor
# mon     9093   tcp  mgmt  Alertmanager
# web     8080   tcp  mgmt  SearXNG
#
# NOTE: TASK-071 also saw something listening on 5201 (and DNS on 53). 5201 is
# not defined in any compose file in this repo - identify it before allowing it.
EOF

# ---------------------------------------------------------------------------
# Configuration / testing hooks (environment)
# ---------------------------------------------------------------------------
UFW_ETC_DIR="${UFW_ETC_DIR:-/etc/ufw}"            # where after.rules lives
SSHD_CONFIG="${SSHD_CONFIG:-/etc/ssh/sshd_config}"
UFW_PROC_DIR="${UFW_PROC_DIR:-/proc}"             # process tree, to find your SSH session
UFW_MGMT_CIDRS="${UFW_MGMT_CIDRS:-}"              # comma/space separated
UFW_DOCKER_SUBNETS="${UFW_DOCKER_SUBNETS:-172.16.0.0/12}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UFW_COMPOSE_DIR="${UFW_COMPOSE_DIR:-$REPO_ROOT/docker}"                       # --check reads compose.*.yml here
UFW_CADDYFILE="${UFW_CADDYFILE:-$REPO_ROOT/configs/caddy/Caddyfile.security}" # --check: which services Caddy fronts

DOCKER_BEGIN="# BEGIN BETA-WORKSTATION UFW-DOCKER (managed by scripts/setup-ufw.sh - do not edit by hand)"
DOCKER_END="# END BETA-WORKSTATION UFW-DOCKER"
DOCKER_CHAIN="ufw-mgmt-docker"
COMMENT_PREFIX="beta-ws"

# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
APPLY=0
DO_STATUS=0
DO_CHECK=0
DOCKER_USER=0
DOCKER_SUBNETS_ON=1
ALLOW_CLIENT_OUTSIDE=0
CLI_CIDRS=()
CLI_SSH_PORTS=()
MGMT_CIDRS=()
SSH_PORTS=()
DOCKER_SUBNETS=()
TBL_GROUP=(); TBL_PORT=(); TBL_PROTO=(); TBL_SCOPE=(); TBL_LABEL=()
EXISTING=""
UFW_ACTIVE=0
UFW_READABLE=0
SSH_RULES_OK=0
DOCKER_BLOCK_CHANGED=0
CLIENT_OUTSIDE=0
REFUSE_WHY=""
OP_IP=""        # client address from SSH_CONNECTION/SSH_CLIENT, own or an ancestor's
OP_PORT=""      # the port on this host that session is connected to
OP_SELF=0       # 1: that session comes from this host (loopback or its own address)
OP_LIVE=0       # 1: an SSH server process is an ancestor of this one
OP_MUX=0        # 1: so is a terminal multiplexer (below that SSH server, if any)
OP_MOSH=0       # 1: so is mosh-server
OP_IDE=0        # 1: a VS Code terminal, whose server several logins can share
OUTSIDE_WARNING=""  # warn_outside_peers: repeated at the end of the run
UFW_RAW=""
NOTICES=()

# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------
say()  { printf '%s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
usage_error() { printf 'ERROR: %s\nTry: %s --help\n' "$*" "$0" >&2; exit 2; }

usage() {
    cat <<'EOF'
Usage: setup-ufw.sh [--allow-from CIDR]... [options]

Configures UFW for the beta workstation. DRY RUN by default; nothing changes
until --apply is given (which requires root).

Management network (REQUIRED for dry-run and --apply, no default):
  --allow-from CIDR        management source network, e.g. 192.168.1.0/24 or a
                           single host 192.168.1.50. Repeatable. Also accepts a
                           comma-separated list. Overrides UFW_MGMT_CIDRS.
  UFW_MGMT_CIDRS=...       same, via environment (comma or space separated)

Modes:
  (default)                dry run: print the ufw commands that would be run
  --apply                  make the changes (root/sudo required)
  --status                 read-only report of firewall / Docker-integration state
  --check                  read-only audit: UFW active + default policy, expected
                           allow rules present (needs a CIDR), and every port
                           published in docker/compose.*.yml classified against
                           PORT_TABLE (unknown / internal-only / also fronted by
                           Caddy). Exit 1 on findings, 3 when nothing was found
                           but some state could not be read (no root / sudo -n
                           for ufw, after.rules, iptables): that is NOT a pass.
                           Uses `sudo -n` when not root. The CIDR is optional.
  --help, -h               this text

Options:
  --docker-user            ALSO install the managed DOCKER-USER block in
                           /etc/ufw/after.rules so Docker-published ports are
                           restricted to the management CIDRs. WITHOUT THIS,
                           UFW DOES NOT PROTECT DOCKER-PUBLISHED PORTS.
  --ssh-port N             extra SSH port to allow (repeatable); added to the
                           ports detected from the current session, sshd and
                           live listeners (fallback 22)
  --no-docker-subnets      do not allow Docker bridge subnets to reach host
                           ports (default: allow, so container-to-host-IP
                           traffic keeps working); subnets from
                           UFW_DOCKER_SUBNETS, default 172.16.0.0/12
  --allow-client-outside-mgmt
                           proceed with --apply even though the SSH client you
                           are connected from is not inside any management CIDR
                           (new SSH sessions from there WILL be blocked). When
                           the script cannot tell which SSH connection is yours
                           (tmux, screen, a VS Code terminal, ...) it refuses if
                           ANY established SSH peer is outside; this flag
                           overrides that too.

Exit codes: 0 ok, 1 refused/failed (--check: findings), 2 usage error,
            3 --check could not read some state (unverified).

Examples:
  scripts/setup-ufw.sh --allow-from 192.168.1.0/24                  # dry run
  scripts/setup-ufw.sh --allow-from 192.168.1.50 --docker-user      # dry run
  sudo scripts/setup-ufw.sh --allow-from 192.168.1.0/24 --docker-user --apply
  scripts/setup-ufw.sh --status
  scripts/setup-ufw.sh --check --allow-from 192.168.1.0/24

See docs/runbooks/ufw-setup.md for the operator runbook and rollback.
EOF
}

# Print a command with shell quoting for arguments that need it.
fmt_cmd() {
    local a q="'" out=""
    for a in "$@"; do
        if [[ $a =~ ^[A-Za-z0-9_./:@%+=,-]+$ ]]; then
            out+="$a "
        else
            out+="'${a//$q/$q\\$q$q}' "
        fi
    done
    printf '%s\n' "${out% }"
}

# Run (apply) or just print (dry run) a state-changing command.
run_cmd() {
    if (( APPLY )); then
        printf '  + '
        fmt_cmd "$@"
        "$@" || die "command failed: $(fmt_cmd "$@")
       Aborting. ufw has NOT been enabled by this run; the firewall may be partially
       configured - review with: ufw status verbose"
    else
        printf '  [dry-run] '
        fmt_cmd "$@"
    fi
}

is_root() { [[ $(id -u) -eq 0 ]]; }

# Read-only ufw invocation: direct as root, else non-interactive sudo (never
# prompts; if sudo needs a password the read simply fails and is reported).
ufw_ro() {
    if is_root || ! command -v sudo >/dev/null 2>&1; then
        ufw "$@"
    else
        sudo -n ufw "$@"
    fi
}

# Read-only access to a root-only file / command: direct when possible, else
# non-interactive sudo. Fails (status 1) when neither works.
ro_cat() {
    if [[ -r $1 ]]; then cat -- "$1"
    elif ! is_root && command -v sudo >/dev/null 2>&1; then sudo -n cat -- "$1" 2>/dev/null
    else return 1; fi
}
ro_iptables() {
    command -v iptables >/dev/null 2>&1 || return 1
    if is_root; then iptables "$@" 2>/dev/null
    elif command -v sudo >/dev/null 2>&1; then sudo -n iptables "$@" 2>/dev/null
    else return 1; fi
}

# ---------------------------------------------------------------------------
# IPv4 / CIDR helpers (pure bash)
# ---------------------------------------------------------------------------
is_ip4() {
    local o
    [[ $1 =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] || return 1
    for o in "${BASH_REMATCH[@]:1:4}"; do
        (( 10#$o <= 255 )) || return 1
    done
    return 0
}

ip4_to_int() {   # caller must have validated with is_ip4
    local a b c d
    IFS=. read -r a b c d <<<"$1"
    echo $(( (10#$a << 24) | (10#$b << 16) | (10#$c << 8) | 10#$d ))
}

int_to_ip4() {
    local n=$1
    echo "$(( (n >> 24) & 255 )).$(( (n >> 16) & 255 )).$(( (n >> 8) & 255 )).$(( n & 255 ))"
}

prefix_mask() {  # prefix length -> 32-bit mask as integer
    local p=$1
    if (( p == 0 )); then echo 0; else echo $(( (0xFFFFFFFF << (32 - p)) & 0xFFFFFFFF )); fi
}

# normalize_cidr "a.b.c.d[/n]" -> prints "network/n". Returns 1 if invalid.
normalize_cidr() {
    local in=$1 ip prefix mask net
    ip=${in%%/*}
    if [[ $in == */* ]]; then prefix=${in#*/}; else prefix=32; fi
    is_ip4 "$ip" || return 1
    [[ $prefix =~ ^[0-9]{1,2}$ ]] || return 1
    prefix=$(( 10#$prefix ))
    (( prefix <= 32 )) || return 1
    mask=$(prefix_mask "$prefix")
    net=$(( $(ip4_to_int "$ip") & mask ))
    echo "$(int_to_ip4 "$net")/$prefix"
}

ip_in_cidr() {   # ip, normalized cidr
    local ip=$1 cidr=$2 net prefix mask
    is_ip4 "$ip" || return 1
    net=${cidr%/*}
    prefix=${cidr#*/}
    mask=$(prefix_mask "$prefix")
    (( ( $(ip4_to_int "$ip") & mask ) == $(ip4_to_int "$net") ))
}

ip_in_any_mgmt() {
    local c
    for c in "${MGMT_CIDRS[@]}"; do
        if ip_in_cidr "$1" "$c"; then return 0; fi
    done
    return 1
}

# ---------------------------------------------------------------------------
# Argument / environment handling
# ---------------------------------------------------------------------------
split_list() {   # split on commas / whitespace, one item per line
    local IFS=$', \t\n' item
    for item in $1; do
        [[ -n $item ]] && printf '%s\n' "$item"
    done
    return 0
}

parse_args() {
    while (( $# )); do
        case $1 in
            --allow-from)
                (( $# >= 2 )) || usage_error "--allow-from needs a CIDR argument"
                CLI_CIDRS+=("$2"); shift 2 ;;
            --allow-from=*)
                CLI_CIDRS+=("${1#*=}"); shift ;;
            --ssh-port)
                (( $# >= 2 )) || usage_error "--ssh-port needs a port number"
                CLI_SSH_PORTS+=("$2"); shift 2 ;;
            --ssh-port=*)
                CLI_SSH_PORTS+=("${1#*=}"); shift ;;
            --apply)                    APPLY=1; shift ;;
            --status)                   DO_STATUS=1; shift ;;
            --check)                    DO_CHECK=1; shift ;;
            --docker-user)              DOCKER_USER=1; shift ;;
            --no-docker-subnets)        DOCKER_SUBNETS_ON=0; shift ;;
            --allow-client-outside-mgmt) ALLOW_CLIENT_OUTSIDE=1; shift ;;
            -h|--help)                  usage; exit 0 ;;
            *)                          usage_error "unknown argument: $1" ;;
        esac
    done
    if (( APPLY && (DO_STATUS || DO_CHECK) )); then
        usage_error "--status/--check are read-only and cannot be combined with --apply"
    fi
    if (( DO_STATUS && DO_CHECK )); then
        usage_error "--status and --check are separate reports; pick one"
    fi
}

resolve_mgmt_cidrs() {
    local raw item norm
    local -a items=()
    if (( ${#CLI_CIDRS[@]} )); then
        for raw in "${CLI_CIDRS[@]}"; do
            while IFS= read -r item; do items+=("$item"); done < <(split_list "$raw")
        done
    elif [[ -n $UFW_MGMT_CIDRS ]]; then
        while IFS= read -r item; do items+=("$item"); done < <(split_list "$UFW_MGMT_CIDRS")
    fi

    if (( ${#items[@]} == 0 )); then
        (( DO_CHECK )) && return 0     # --check without a CIDR skips the per-CIDR rule checks
        cat >&2 <<'EOF'
ERROR: no management CIDR given - refusing to continue.

There is deliberately NO default: a wrong guess would either lock you out or
leave the host open. Pass the network(s) you administer this host from:

    scripts/setup-ufw.sh --allow-from 192.168.1.0/24
    UFW_MGMT_CIDRS=192.168.1.50,192.168.1.51 scripts/setup-ufw.sh

(This host is on 192.168.1.0/24 per TASK-070; the 10.10.10.0/24 in older docs
does not exist here.)
EOF
        exit 2
    fi

    for item in "${items[@]}"; do
        norm=$(normalize_cidr "$item") || usage_error "not a valid IPv4 address or CIDR: '$item' (IPv6 is not supported)"
        if [[ $norm == */0 ]]; then
            usage_error "'$item' is a /0 - that would allow the whole internet. Refusing."
        fi
        if [[ $norm != "$item" && $item == */* ]]; then
            say "note: '$item' normalized to network address $norm"
        fi
        if (( ${norm#*/} < 16 )); then
            NOTICES+=("management CIDR $norm is very broad (prefix < /16); is that intended?")
        fi
        # de-duplicate, keep order
        local seen=0 e
        for e in ${MGMT_CIDRS[@]+"${MGMT_CIDRS[@]}"}; do
            [[ $e == "$norm" ]] && seen=1
        done
        (( seen )) || MGMT_CIDRS+=("$norm")
    done
}

resolve_docker_subnets() {
    local item norm
    (( DOCKER_SUBNETS_ON )) || return 0
    while IFS= read -r item; do
        norm=$(normalize_cidr "$item") || usage_error "UFW_DOCKER_SUBNETS: not a valid IPv4 CIDR: '$item'"
        DOCKER_SUBNETS+=("$norm")
    done < <(split_list "$UFW_DOCKER_SUBNETS")
}

# ---------------------------------------------------------------------------
# Port table
# ---------------------------------------------------------------------------
parse_port_table() {
    local line group port proto scope label n=0
    while IFS= read -r line; do
        line="${line#"${line%%[![:space:]]*}"}"          # ltrim
        [[ -z $line || $line == \#* ]] && continue
        n=$(( n + 1 ))
        read -r group port proto scope label <<<"$line"
        [[ $port =~ ^[0-9]+(:[0-9]+)?$ ]]   || die "PORT_TABLE: bad port '$port' in: $line"
        [[ $proto == tcp || $proto == udp ]] || die "PORT_TABLE: bad proto '$proto' in: $line"
        [[ $scope == mgmt || $scope == any ]] || die "PORT_TABLE: bad scope '$scope' in: $line"
        [[ -n $label ]]                      || die "PORT_TABLE: missing label in: $line"
        TBL_GROUP+=("$group"); TBL_PORT+=("$port"); TBL_PROTO+=("$proto")
        TBL_SCOPE+=("$scope"); TBL_LABEL+=("$label")
    done <<<"$PORT_TABLE"
    (( n > 0 )) || die "PORT_TABLE is empty"
}

# ---------------------------------------------------------------------------
# SSH detection
# ---------------------------------------------------------------------------
add_ssh_port() {
    local p=$1 e
    [[ $p =~ ^[0-9]+$ ]] || return 0
    p=$(( 10#$p ))
    (( p >= 1 && p <= 65535 )) || return 0
    for e in ${SSH_PORTS[@]+"${SSH_PORTS[@]}"}; do
        [[ $e == "$p" ]] && return 0
    done
    SSH_PORTS+=("$p")
}

# An address as sshd or ss prints it, in bare form: no brackets, no %zone, and an
# IPv4-mapped address (::ffff:a.b.c.d) as the IPv4 address it stands for.
bare_ip() {
    local ip=$1 v4
    ip=${ip#\[}; ip=${ip%%\]*}; ip=${ip%%\%*}
    v4=${ip#::[fF][fF][fF][fF]:}
    if is_ip4 "$v4"; then ip=$v4; fi
    printf '%s' "$ip"
}

is_loopback() {   # ufw never filters loopback
    if [[ $1 == ::1 ]]; then return 0; fi
    is_ip4 "$1" && [[ $1 == 127.* ]]
}

# Record an SSH_CONNECTION ("client cport server sport") or, failing that, an
# SSH_CLIENT ("client cport sport") value. Anything that does not look like an
# address is ignored, so nothing else from a process environment is ever shown.
take_ssh_env() {   # SSH_CONNECTION value, SSH_CLIENT value
    local ip="" server="" port=""
    if [[ -n $1 ]]; then
        read -r ip _ server port _ <<<"$1" || true
    elif [[ -n $2 ]]; then
        read -r ip _ port _ <<<"$2" || true
    fi
    [[ $ip =~ ^[0-9A-Fa-f:.]+(%[A-Za-z0-9_.-]+)?$ && $ip == *[.:]* ]] || return 0
    OP_IP=$(bare_ip "$ip")
    [[ $port =~ ^[0-9]+$ ]] || port=""
    OP_PORT=$port
    OP_SELF=0
    if is_loopback "$OP_IP" || [[ $OP_IP == "$(bare_ip "$server")" ]]; then OP_SELF=1; fi
}

# sudo strips SSH_CONNECTION, so also look for it up the process tree: the login
# shell that sshd started still has it (root can read /proc/<pid>/environ, so
# this works through sudo, `sudo -i` and `su`). The value nearest to sshd wins.
# It only counts as "you" when the walk reaches an SSH server (OP_LIVE) without
# passing a terminal multiplexer or mosh: those sessions can be attached from
# anywhere, and what their shells inherited can be from an earlier login on
# another network. Reaching sshd does not rule that out: a screen server stays a
# child of the frontend that started it until that frontend detaches or exits.
# The same goes for a VS Code Remote terminal (OP_IDE): one server serves every
# window, and a terminal inherits the SSH_CONNECTION of the login that started
# the server. It is recognised by what the server puts in a terminal's
# environment, not by process names (they are "node", "sh", ...); forks built on
# the same server code (Cursor, code-server) are expected to do the same.
# `who -m` is no help here: sudo's own pty is not in utmp.
find_operator() {
    local pid=$PPID depth=0 comm entry conn client key value
    take_ssh_env "${SSH_CONNECTION:-}" "${SSH_CLIENT:-}"
    if [[ ${TERM_PROGRAM:-} == vscode || -n ${VSCODE_IPC_HOOK_CLI+x} ]]; then OP_IDE=1; fi
    while [[ $pid =~ ^[0-9]+$ ]] && (( pid > 1 && depth < 64 )); do
        comm=""
        { read -r comm <"$UFW_PROC_DIR/$pid/comm"; } 2>/dev/null || true
        case $comm in
            sshd|sshd-*|dropbear|tailscaled) OP_LIVE=1; return 0 ;;
            screen|SCREEN|screen-*|tmux|tmux:*|dtach|abduco|zellij) OP_MUX=1 ;;
            mosh-server) OP_MOSH=1 ;;
        esac
        conn=""; client=""
        {
            while IFS= read -r -d '' entry; do
                case $entry in
                    SSH_CONNECTION=*) conn=${entry#*=} ;;
                    SSH_CLIENT=*)     client=${entry#*=} ;;
                    TERM_PROGRAM=vscode|VSCODE_IPC_HOOK_CLI=*) OP_IDE=1 ;;
                esac
            done <"$UFW_PROC_DIR/$pid/environ"
        } 2>/dev/null || true
        take_ssh_env "$conn" "$client"
        value=""
        {
            while read -r key value; do
                [[ $key == PPid: ]] && break
                value=""
            done <"$UFW_PROC_DIR/$pid/status"
        } 2>/dev/null || true
        pid=$value
        depth=$(( depth + 1 ))
    done
    return 0
}

# Union of every source we can find. Over-allowing an extra SSH port from the
# management CIDRs is harmless; missing the real one is a lockout.
detect_ssh_ports() {
    local p line sshd_bin f
    local -a conf_files=()

    # 1. the port this very session is connected to (also when sudo hid it)
    find_operator
    add_ssh_port "$OP_PORT"

    # 2. effective config (root only; resolves Include and defaults)
    sshd_bin=$(command -v sshd 2>/dev/null || true)
    [[ -x /usr/sbin/sshd ]] && sshd_bin=/usr/sbin/sshd
    if [[ -n $sshd_bin ]] && is_root; then
        while IFS= read -r line; do
            [[ $line == "port "* ]] && add_ssh_port "${line#port }"
        done < <("$sshd_bin" -T 2>/dev/null || true)
    fi

    # 3. static config files
    [[ -f $SSHD_CONFIG ]] && conf_files+=("$SSHD_CONFIG")
    if [[ -d ${SSHD_CONFIG}.d ]]; then
        for f in "${SSHD_CONFIG}".d/*.conf; do
            [[ -f $f ]] && conf_files+=("$f")
        done
    fi
    if (( ${#conf_files[@]} )); then
        while IFS= read -r p; do
            add_ssh_port "$p"
        done < <(grep -hiE '^[[:space:]]*Port[[:space:]]+[0-9]+' "${conf_files[@]}" 2>/dev/null | awk '{print $2}' || true)
    fi

    # 4. live listeners owned by sshd (also covers systemd ssh.socket, where
    #    sshd_config's Port is ignored). Needs root to see process names.
    if command -v ss >/dev/null 2>&1; then
        while IFS= read -r p; do
            add_ssh_port "$p"
        done < <(ss -Hltnp 2>/dev/null | grep -F '"sshd"' | awk '{n=split($4,a,":"); print a[n]}' || true)
    fi

    # 5. explicit --ssh-port
    for p in ${CLI_SSH_PORTS[@]+"${CLI_SSH_PORTS[@]}"}; do
        if ! [[ $p =~ ^[0-9]+$ ]] || (( 10#$p < 1 || 10#$p > 65535 )); then
            usage_error "--ssh-port: not a valid port: '$p'"
        fi
        add_ssh_port "$p"
    done

    (( ${#SSH_PORTS[@]} )) || add_ssh_port 22
}

# Remote peers of established connections to the SSH port(s): they decide when we
# cannot tell which connection is "us", and are named in a warning when we can.
# Loopback is left out: ufw never filters it.
# Status 1: ss is missing or failed, so "no peers" would mean nothing.
ssh_established_peers() {
    local p peer out all=""
    command -v ss >/dev/null 2>&1 || return 1
    for p in "${SSH_PORTS[@]}"; do
        out=$(ss -Htn state established "( sport = :$p )" 2>/dev/null) || return 1
        all+=$out$'\n'
    done
    awk '{print $NF}' <<<"$all" | while IFS= read -r peer; do
        [[ -n $peer ]] || continue
        peer=$(bare_ip "${peer%:*}")
        if ! is_loopback "$peer"; then printf '%s\n' "$peer"; fi
    done | LC_ALL=C sort -u
}

in_mgmt() { is_ip4 "$1" && ip_in_any_mgmt "$1"; }

# For an identified client inside the CIDRs: never refuses, but names the other
# connections that will lose access. In a program several logins share that we do
# not recognise (VS Code is handled like tmux) the address we read can be an older
# login's, and one of these is then you.
warn_outside_peers() {
    local peers peer outside=""
    if ! peers=$(ssh_established_peers); then
        NOTICES+=("could not check for other established SSH connections (ss missing or failed).")
        return 0
    fi
    while IFS= read -r peer; do
        [[ -z $peer ]] || in_mgmt "$peer" || outside+=" $peer"
    done <<<"$peers"
    [[ -n $outside ]] || return 0
    OUTSIDE_WARNING="other established SSH connection(s) from outside every management CIDR:$outside - each will be cut off or unable to reconnect. One of them can be YOU if this terminal belongs to a program that several logins share (an IDE server): the address above is then an older login's. If so, keep this session open and re-run with that network in --allow-from too."
    NOTICES+=("$OUTSIDE_WARNING")
}

# Set CLIENT_OUTSIDE (--apply then refuses) when new SSH sessions from where you
# are would be blocked, or when we cannot tell and somebody's would be.
ssh_session_checks() {
    local peers peer outside=""

    # mosh keeps no SSH connection open, so the established peers cannot speak
    # for it: the address it was started from is all there is.
    if (( OP_MOSH && ! OP_SELF )) && [[ -n $OP_IP ]] && ! in_mgmt "$OP_IP"; then
        say "SSH session : mosh session, started over SSH from $OP_IP"
        NOTICES+=("this mosh session was started from $OP_IP, which is not inside any management CIDR; new SSH sessions from there will be blocked.")
        CLIENT_OUTSIDE=1
        REFUSE_WHY="your mosh session was started from $OP_IP, outside every management CIDR (see warning above). Add its network with --allow-from"
        return 0
    fi

    # A plain SSH session with a remote address: that is you, only it can refuse.
    if (( OP_LIVE && ! OP_SELF && ! OP_MUX && ! OP_MOSH && ! OP_IDE )) && [[ -n $OP_IP ]]; then
        say "SSH session : you appear to be connected over SSH from $OP_IP"
        if in_mgmt "$OP_IP"; then
            say "               $OP_IP is inside a management CIDR - OK"
            warn_outside_peers
            return 0
        fi
        if is_ip4 "$OP_IP"; then
            NOTICES+=("your SSH client $OP_IP is NOT inside any management CIDR. Existing sessions survive 'ufw enable' (conntrack), but NEW SSH sessions from $OP_IP will be blocked.")
        else
            NOTICES+=("your SSH client address '$OP_IP' is not IPv4; this script only manages IPv4 allow rules, so new SSH sessions from it will be blocked.")
        fi
        CLIENT_OUTSIDE=1
        REFUSE_WHY="your SSH client $OP_IP is not inside any management CIDR (see warning above). Add its network with --allow-from"
        return 0
    fi

    if ! peers=$(ssh_established_peers); then
        say "SSH session : could not check the established SSH connections (ss missing or failed)"
        if (( OP_LIVE || OP_MUX || OP_MOSH || OP_IDE )) || { (( ! OP_SELF )) && [[ -n $OP_IP ]]; }; then
            NOTICES+=("the check of established SSH connections could not run (ss missing or failed), and this looks like a remote, tmux/screen, mosh or VS Code session.")
            CLIENT_OUTSIDE=1
            REFUSE_WHY="could not check which SSH connections are established (see warning above). Repair ss or run this from the console"
        else
            NOTICES+=("the check of established SSH connections could not run (ss missing or failed); no sign of a remote session here.")
        fi
        return 0
    fi
    if [[ -n $peers ]]; then
        local why="cannot tell which SSH connection is yours"
        if (( OP_IDE )); then why+=" (VS Code terminal: its server can be shared between logins)"; fi
        say "SSH session : $why; established SSH peers on this host:"
        while IFS= read -r peer; do
            if in_mgmt "$peer"; then
                say "               $peer  (inside management CIDR)"
            else
                say "               $peer  (NOT inside any management CIDR)"
                outside+=" $peer"
            fi
        done <<<"$peers"
        if [[ -n $outside ]]; then
            NOTICES+=("established SSH peer(s) outside the management CIDRs:$outside - if one of them is you, new sessions from there will be blocked.")
            CLIENT_OUTSIDE=1
            REFUSE_WHY="$why, and these established SSH peers are outside every management CIDR:$outside (see warning above). Add their network with --allow-from"
        elif (( ! OP_SELF )) && [[ -n $OP_IP ]] && ! in_mgmt "$OP_IP"; then
            NOTICES+=("ignoring SSH_CONNECTION=$OP_IP (outside the management CIDRs): no established SSH connection comes from there, so it is taken to be from an earlier login.")
        fi
        return 0
    fi

    # No remote SSH connection at all: a console login passes, unless what this
    # shell knows about SSH says otherwise.
    if (( ! OP_SELF )) && [[ -n $OP_IP ]] && ! in_mgmt "$OP_IP"; then
        NOTICES+=("this shell's SSH_CONNECTION says you came from $OP_IP, which is not inside any management CIDR.")
        CLIENT_OUTSIDE=1
        REFUSE_WHY="your SSH client $OP_IP is not inside any management CIDR (see warning above). Add its network with --allow-from"
    elif (( OP_LIVE )) && [[ -z $OP_IP ]]; then
        NOTICES+=("this is an SSH session, but neither its client address nor any established SSH connection could be read.")
        CLIENT_OUTSIDE=1
        REFUSE_WHY="cannot tell where your SSH session comes from (see warning above); run this from the console"
    fi
}

# ---------------------------------------------------------------------------
# UFW state
# ---------------------------------------------------------------------------
# Normalize `ufw status verbose` text: strip comments, squeeze whitespace, drop
# the "IN" of "ALLOW IN" so lines look like "3000/tcp ALLOW 192.168.1.0/24".
normalize_status() {
    sed -e 's/[[:space:]]*#.*$//' -e 's/[[:space:]]\{1,\}/ /g' -e 's/ ALLOW IN / ALLOW /'
}

load_existing() {
    EXISTING=""; UFW_ACTIVE=0; UFW_READABLE=0; UFW_RAW=""
    command -v ufw >/dev/null 2>&1 || return 0
    if UFW_RAW=$(ufw_ro status verbose 2>/dev/null); then
        UFW_READABLE=1
        EXISTING=$(normalize_status <<<"$UFW_RAW")
        if grep -q '^Status: active' <<<"$UFW_RAW"; then UFW_ACTIVE=1; fi
    else
        UFW_RAW=""
    fi
}

# ufw prints single hosts without the /32 suffix.
ufw_addr() { printf '%s' "${1%/32}"; }

rule_present() {  # normalized "TO ALLOW FROM" key as printed by `ufw status`
    [[ -n $EXISTING ]] && grep -Fxq -- "$1" <<<"$EXISTING"
}

# add_allow LABEL PORT PROTO FROM   (PORT empty = any port; FROM "any" = anywhere)
# Skips rules already shown by `ufw status`; otherwise runs/prints the command.
add_allow() {
    local label=$1 port=$2 proto=$3 from=$4 key to from_key
    [[ $from == any ]] || from=$(ufw_addr "$from")
    local -a cmd=(ufw allow from "$from" to any)
    if [[ $from == any ]]; then from_key="Anywhere"; else from_key=$from; fi
    if [[ -n $port ]]; then
        cmd+=(port "$port" proto "$proto")
        to="$port/$proto"
    else
        to="Anywhere"
    fi
    cmd+=(comment "$COMMENT_PREFIX: $label")
    key="$to ALLOW $from_key"
    if rule_present "$key"; then
        printf '  [skip] already present: %s\n' "$key"
        return 0
    fi
    run_cmd "${cmd[@]}"
}

# Independent confirmation that an SSH allow rule from a management CIDR is in
# place (from `ufw show added`, which also works while ufw is inactive, or from
# the active status). Fail closed: if we cannot positively see one, return 1.
verify_ssh_rule_exists() {
    local added="" status="" c p a
    added=$(ufw show added 2>/dev/null || true)
    status=$(ufw status verbose 2>/dev/null | normalize_status || true)
    for c in "${MGMT_CIDRS[@]}"; do
        a=$(ufw_addr "$c")
        for p in "${SSH_PORTS[@]}"; do
            if grep -Eq "allow.* from ${a//./\.} .*port ${p}( |\$)" <<<"$added"; then return 0; fi
            if grep -Fxq -- "$p/tcp ALLOW $a" <<<"$status"; then return 0; fi
        done
    done
    return 1
}

# ---------------------------------------------------------------------------
# DOCKER-USER block
# ---------------------------------------------------------------------------
build_docker_block() {
    local i c s
    printf '%s\n' "$DOCKER_BEGIN"
    cat <<EOF
# Restricts connections to Docker-PUBLISHED ports (DNAT'd, so they bypass UFW's
# INPUT rules) to the management CIDRs. Generated from PORT_TABLE in
# scripts/setup-ufw.sh - re-run that script instead of editing this block.
# Containers talking to each other / to the internet are not affected: only
# NEW, DNAT'd (= published-port) connections are inspected.
*filter
:DOCKER-USER - [0:0]
:${DOCKER_CHAIN} - [0:0]
:${DOCKER_CHAIN}-deny - [0:0]
# insert (not append) so we sit in front of dockerd's own trailing RETURN
-I DOCKER-USER 1 -j ${DOCKER_CHAIN}
-A ${DOCKER_CHAIN} -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
-A ${DOCKER_CHAIN} -m conntrack ! --ctstate DNAT -j RETURN
EOF
    for s in ${DOCKER_SUBNETS[@]+"${DOCKER_SUBNETS[@]}"}; do
        printf -- '-A %s -s %s -j RETURN\n' "$DOCKER_CHAIN" "$s"
    done
    for i in "${!TBL_PORT[@]}"; do
        printf '# %s: %s\n' "${TBL_GROUP[$i]}" "${TBL_LABEL[$i]}"
        if [[ ${TBL_SCOPE[$i]} == any ]]; then
            printf -- '-A %s -p %s -m conntrack --ctorigdstport %s --ctdir ORIGINAL -j RETURN\n' \
                "$DOCKER_CHAIN" "${TBL_PROTO[$i]}" "${TBL_PORT[$i]}"
        else
            for c in "${MGMT_CIDRS[@]}"; do
                printf -- '-A %s -s %s -p %s -m conntrack --ctorigdstport %s --ctdir ORIGINAL -j RETURN\n' \
                    "$DOCKER_CHAIN" "$c" "${TBL_PROTO[$i]}" "${TBL_PORT[$i]}"
            done
        fi
    done
    cat <<EOF
# everything else that was published and is not allowed above
-A ${DOCKER_CHAIN} -j ${DOCKER_CHAIN}-deny
-A ${DOCKER_CHAIN}-deny -m limit --limit 3/min --limit-burst 10 -j LOG --log-prefix "[UFW DOCKER BLOCK] "
-A ${DOCKER_CHAIN}-deny -j DROP
COMMIT
EOF
    printf '%s\n' "$DOCKER_END"
}

# Print the existing managed block (markers included) from a file, or nothing.
extract_docker_block() {
    awk -v b="$DOCKER_BEGIN" -v e="$DOCKER_END" '
        $0 == b { inb = 1 }
        inb     { print }
        $0 == e { inb = 0 }
    ' "$1"
}

# Print the file with the managed block removed.
strip_docker_block() {
    awk -v b="$DOCKER_BEGIN" -v e="$DOCKER_END" '
        $0 == b { skip = 1; next }
        $0 == e { skip = 0; next }
        !skip   { print }
    ' "$1"
}

install_docker_block() {
    local rules="$UFW_ETC_DIR/after.rules" new_block cur_block stripped tmp backup nb ne

    new_block=$(build_docker_block)
    say "  target file : $rules"

    if [[ ! -r $rules ]]; then
        if (( APPLY )); then
            die "$rules not found or not readable - is ufw installed? (apt install ufw)"
        fi
        say "  ($rules not readable here; assuming block is not yet present)"
        cur_block=""
    else
        nb=$(grep -cxF -- "$DOCKER_BEGIN" "$rules" || true)
        ne=$(grep -cxF -- "$DOCKER_END" "$rules" || true)
        if [[ $nb != "$ne" || $nb -gt 1 ]]; then
            die "$rules has unbalanced or duplicate managed-block markers (begin=$nb end=$ne); fix it by hand before re-running"
        fi
        cur_block=$(extract_docker_block "$rules")
    fi

    if [[ -n $cur_block && $cur_block == "$new_block" ]]; then
        say "  [skip] managed block already present and up to date"
        return 0
    fi

    if [[ -n $cur_block ]]; then
        say "  action      : REPLACE existing managed block"
    else
        say "  action      : APPEND managed block"
    fi
    DOCKER_BLOCK_CHANGED=1

    if (( ! APPLY )); then
        say "  backup      : $rules.bak-<timestamp> (taken first)"
        say "  block to be written:"
        printf '%s\n' "$new_block" | sed 's/^/    | /'
        return 0
    fi

    # Syntax-check the block on its own (self-contained: declares every chain it
    # references). Nothing is committed with --test.
    if command -v iptables-restore >/dev/null 2>&1; then
        if ! printf '%s\n' "$new_block" | iptables-restore --test --noflush; then
            die "iptables-restore rejected the generated DOCKER-USER block; after.rules NOT modified"
        fi
        say "  [ok] iptables-restore --test accepted the block"
    else
        warn "iptables-restore not found; skipping syntax test of the generated block"
    fi

    backup="$rules.bak-$(date +%Y%m%d-%H%M%S)"
    cp -p -- "$rules" "$backup"
    say "  backup      : $backup"

    tmp=$(mktemp "$UFW_ETC_DIR/.after.rules.XXXXXX")
    stripped=$(strip_docker_block "$rules")        # $(...) trims trailing blank lines
    printf '%s\n\n%s\n' "$stripped" "$new_block" >"$tmp"
    chmod --reference="$rules" -- "$tmp"
    chown --reference="$rules" -- "$tmp" 2>/dev/null || true
    mv -f -- "$tmp" "$rules"
    say "  [ok] wrote managed block to $rules"
}

# ---------------------------------------------------------------------------
# --status (read-only)
# ---------------------------------------------------------------------------
cmd_status() {
    local rules="$UFW_ETC_DIR/after.rules" line addr port p covered i
    local -A seen=()

    say "=== UFW status (read-only) ==="
    say ""
    say "-- ufw --"
    if ! command -v ufw >/dev/null 2>&1; then
        say "ufw is not installed (apt install ufw)"
    elif ! is_root; then
        say "need root to read ufw state; re-run with sudo for the rule list"
    else
        ufw status verbose || true
    fi

    say ""
    say "-- SSH --"
    detect_ssh_ports
    say "ssh port(s) detected: ${SSH_PORTS[*]}"
    if [[ -n $OP_IP ]]; then
        if (( OP_LIVE && ! OP_MUX && ! OP_MOSH && ! OP_IDE )); then say "this session's client: $OP_IP"
        else say "SSH_CONNECTION of this shell: $OP_IP (may not be where you are now: tmux, screen, mosh, VS Code, ...)"; fi
    fi

    say ""
    say "-- Docker integration (DOCKER-USER block in $rules) --"
    if [[ -r $rules ]]; then
        if grep -qxF -- "$DOCKER_BEGIN" "$rules"; then
            say "managed block: PRESENT"
            for line in "$rules".bak-*; do
                [[ -e $line ]] && say "backup: $line"
            done
        else
            say "managed block: ABSENT - Docker-published ports are NOT restricted by UFW"
        fi
    else
        say "cannot read $rules (not root, or ufw not installed)"
    fi
    if command -v iptables >/dev/null 2>&1 && is_root; then
        say "live DOCKER-USER chain:"
        iptables -S DOCKER-USER 2>&1 | sed 's/^/    /' || true
    fi

    say ""
    say "-- listening TCP ports vs PORT_TABLE --"
    if ! command -v ss >/dev/null 2>&1; then
        say "ss not available"
        return 0
    fi
    parse_port_table
    while IFS= read -r line; do
        addr=$(awk '{print $4}' <<<"$line")
        port=${addr##*:}
        [[ $port =~ ^[0-9]+$ ]] || continue
        [[ -n ${seen[$port]:-} ]] && continue
        seen[$port]=1
        case $addr in
            127.*|\[::1\]:*|::1:*) printf '  %-6s loopback only\n' "$port"; continue ;;
        esac
        covered=""
        for i in "${!TBL_PORT[@]}"; do
            p=${TBL_PORT[$i]}
            if [[ $p == *:* ]]; then
                (( port >= ${p%%:*} && port <= ${p##*:} )) && covered="${TBL_LABEL[$i]}"
            else
                [[ $p == "$port" ]] && covered="${TBL_LABEL[$i]}"
            fi
        done
        if (( ${#SSH_PORTS[@]} )); then
            for p in "${SSH_PORTS[@]}"; do [[ $p == "$port" ]] && covered="SSH"; done
        fi
        if [[ -n $covered ]]; then
            printf '  %-6s in rule table: %s\n' "$port" "$covered"
        else
            printf '  %-6s NOT in rule table (would be denied from the LAN once enabled)\n' "$port"
        fi
    done < <(ss -Hltn 2>/dev/null | sort -k4)
}

# ---------------------------------------------------------------------------
# --check (read-only audit)
# ---------------------------------------------------------------------------
# Emit one "service|spec" line per entry under any `ports:` list of a compose
# file (2-space service keys, 6-space list items - the layout used in docker/).
compose_ports() {
    awk '
        /^[[:space:]]*#/ { next }
        /^services:/ { ins = 1; next }
        /^[A-Za-z]/  { ins = 0 }
        ins && /^  [A-Za-z0-9_.-]+:[[:space:]]*$/ { svc = $1; sub(":", "", svc); inp = 0; next }
        ins && /^    ports:/ { inp = 1; next }
        ins && inp && /^      - / {
            l = $0; sub(/^      - /, "", l); sub(/[[:space:]]+#.*$/, "", l); gsub(/["\047]/, "", l)
            print svc "|" l; next
        }
        ins && inp && !/^      / { inp = 0 }
    ' "$1"
}

# Every name other containers can reach service SVC of compose file FILE by, one per
# line: the service name, container_name and network aliases (list or [a, b] form).
compose_names() {
    awk -v want="$2" '
        function emit(v) { gsub(/["\047\[\],]/, " ", v); n = split(v, w, " "); for (i = 1; i <= n; i++) print w[i] }
        BEGIN { print want }
        { sub(/\r$/, ""); sub(/[[:space:]]+#.*$/, "") }
        /^[[:space:]]*(#|$)/ { next }
        /^services:/ { ins = 1; next }
        /^[A-Za-z]/  { ins = 0 }
        ins && /^  [A-Za-z0-9_.-]+:[[:space:]]*$/ { svc = $1; sub(":", "", svc); ina = 0; next }
        !ins || svc != want { next }
        /^    container_name:/ { sub(/^    container_name:/, ""); emit($0); next }
        /^ +aliases:/ { ina = 1; sub(/^ +aliases:/, ""); emit($0); next }
        ina && /^ +- / { sub(/^ +- /, ""); emit($0); next }
        { ina = 0 }
    ' "$1"
}

# Print the name under which the Caddyfile proxies to port CONT of service SVC of
# compose file FILE; returns 1 when it does not, or cannot be read.
caddy_upstream() {
    local file=$1 svc=$2 cont=$3 name
    [[ -r $UFW_CADDYFILE ]] || return 1
    while IFS= read -r name; do
        if grep -Eq "reverse_proxy[[:space:]]+${name//./\\.}:${cont}([[:space:]]|\$)" "$UFW_CADDYFILE"; then
            printf '%s\n' "$name"
            return 0
        fi
    done < <(compose_names "$file" "$svc")
    return 1
}

# 0 if PORT (number) lies in table-style spec P ("80" or "3100:3103")
port_in_spec() {
    local port=$1 p=$2
    if [[ $p == *:* ]]; then (( port >= ${p%%:*} && port <= ${p##*:} )); else [[ $p == "$port" ]]; fi
}

# PORT_TABLE entries that are commented out ("# group port proto mgmt label"):
# deliberately NOT allowed, internal plumbing. Prints one port spec per line.
internal_specs() {
    sed -n -E 's/^#[[:space:]]+[a-z]+[[:space:]]+([0-9]+(:[0-9]+)?)[[:space:]]+(tcp|udp)[[:space:]]+mgmt.*/\1/p' <<<"$PORT_TABLE"
}

cmd_check() {
    local hard=0 soft=0 unknown=0 i c p a key f line svc spec bind host cont proto n
    local in_table is_internal fronted upstream ti rules_verified=0 present tag note after_rules
    local -a parts=() internal=()
    local -A seen=()

    parse_port_table
    detect_ssh_ports
    while IFS= read -r p; do [[ -n $p ]] && internal+=("$p"); done < <(internal_specs)
    load_existing

    say "=== UFW check (read-only) ==="
    say ""
    say "-- ufw state --"
    if ! command -v ufw >/dev/null 2>&1; then
        say "FINDING: ufw is not installed"; hard=$(( hard + 1 ))
    elif (( ! UFW_READABLE )); then
        say "UNKNOWN: cannot read 'ufw status' (needs root or passwordless sudo); rule checks skipped"
        unknown=$(( unknown + 1 ))
    else
        if (( UFW_ACTIVE )); then
            say "ok: ufw is active"
        else
            say "FINDING: ufw is INACTIVE (ENABLED=no); no rule below is enforced"; hard=$(( hard + 1 ))
        fi
        if grep -q 'deny (incoming)' <<<"$UFW_RAW"; then say "ok: default incoming = deny"
        else say "FINDING: default incoming is not deny"; hard=$(( hard + 1 )); fi
        if grep -q 'allow (outgoing)' <<<"$UFW_RAW"; then say "ok: default outgoing = allow"
        else say "FINDING: default outgoing is not allow"; hard=$(( hard + 1 )); fi
        if (( ${#MGMT_CIDRS[@]} )); then
            rules_verified=1
            for c in "${MGMT_CIDRS[@]}"; do
                a=$(ufw_addr "$c")
                for i in "${!TBL_PORT[@]}"; do
                    [[ ${TBL_SCOPE[$i]} == mgmt ]] || continue
                    key="${TBL_PORT[$i]}/${TBL_PROTO[$i]} ALLOW $a"
                    if ! rule_present "$key"; then
                        say "FINDING: missing rule  $key  (${TBL_LABEL[$i]})"; hard=$(( hard + 1 ))
                    fi
                done
                for p in "${SSH_PORTS[@]}"; do
                    key="$p/tcp ALLOW $a"
                    rule_present "$key" || { say "FINDING: missing SSH rule  $key"; hard=$(( hard + 1 )); }
                done
            done
        else
            say "note: no CIDR given (--allow-from / UFW_MGMT_CIDRS); per-port allow rules not verified"
        fi
    fi
    # after.rules is root-only: read it through `sudo -n cat` when not root
    if after_rules=$(ro_cat "$UFW_ETC_DIR/after.rules"); then
        if grep -qxF -- "$DOCKER_BEGIN" <<<"$after_rules"; then
            say "ok: DOCKER-USER block present in after.rules"
            # The file alone proves nothing: the chain must be loaded in the kernel
            if live_chain=$(ro_iptables -S DOCKER-USER); then
                if grep -Eq -- "-j ${DOCKER_CHAIN}\$" <<<"$live_chain"; then
                    say "ok: live DOCKER-USER chain jumps to $DOCKER_CHAIN"
                else
                    say "FINDING: DOCKER-USER block is in after.rules but NOT loaded (no jump to $DOCKER_CHAIN in 'iptables -S DOCKER-USER'): ufw reload / restart docker, then re-check"
                    hard=$(( hard + 1 ))
                fi
            else
                say "UNKNOWN: live DOCKER-USER chain not readable (needs root or passwordless sudo for iptables); block not verified as loaded"
                unknown=$(( unknown + 1 ))
            fi
        else
            say "FINDING: no DOCKER-USER block: Docker-published ports bypass UFW (setup-ufw.sh --docker-user)"
            hard=$(( hard + 1 ))
        fi
    else
        say "UNKNOWN: $UFW_ETC_DIR/after.rules not readable (needs root or passwordless sudo); DOCKER-USER block not verified"
        unknown=$(( unknown + 1 ))
    fi

    say ""
    say "-- ports published in $UFW_COMPOSE_DIR/compose.*.yml --"
    for f in "$UFW_COMPOSE_DIR"/compose.*.yml; do
        [[ -f $f ]] || continue
        n=$(basename "$f")
        while IFS= read -r line; do
            [[ -n $line ]] || continue
            svc=${line%%|*}; spec=${line#*|}
            line=$spec
            spec=$(sed -E 's/\$\{[A-Za-z_0-9]+:-([^}]*)\}/\1/g' <<<"$spec")
            proto=tcp
            [[ $spec == */udp ]] && proto=udp
            spec=${spec%%/*}
            IFS=: read -r -a parts <<<"$spec"
            case ${#parts[@]} in
                3) bind=${parts[0]}; host=${parts[1]}; cont=${parts[2]} ;;
                2) bind=0.0.0.0;     host=${parts[0]}; cont=${parts[1]} ;;
                *) bind="" ;;
            esac
            # Anything this audit cannot classify (IPv6 binds, ranges, long
            # form, a variable without a default) must not vanish silently
            if [[ -z $bind ]] || ! [[ $host =~ ^[0-9]+$ ]]; then
                printf '  UNPARSED %-8s %-18s %s: cannot classify "%s" (IPv6 bind, range, long form or unexpanded variable); review by hand\n' "?" "$svc" "$n" "$line"
                hard=$(( hard + 1 ))
                continue
            fi
            [[ -n ${seen[$host/$proto]:-} ]] && continue
            seen[$host/$proto]=1
            if [[ $bind == 127.* ]]; then
                printf '  ok       %-8s %-18s %s: loopback only\n' "$host/$proto" "$svc" "$n"; continue
            elif [[ $bind != 0.0.0.0 ]]; then
                printf '  ok       %-8s %-18s %s: bound to %s only\n' "$host/$proto" "$svc" "$n" "$bind"; continue
            fi
            in_table=0; is_internal=0; fronted=0; ti=""
            for i in "${!TBL_PORT[@]}"; do
                if [[ ${TBL_PROTO[$i]} == "$proto" ]] && port_in_spec "$host" "${TBL_PORT[$i]}"; then in_table=1; ti=$i; fi
            done
            for p in ${internal[@]+"${internal[@]}"}; do
                if port_in_spec "$host" "$p"; then is_internal=1; fi
            done
            if upstream=$(caddy_upstream "$f" "$svc" "$cont"); then fronted=1; fi
            if (( is_internal )); then
                printf '  EXPOSED  %-8s %-18s %s: internal-only service published on 0.0.0.0 (debt #68: bind 127.0.0.1 / network only)\n' "$host/$proto" "$svc" "$n"
                soft=$(( soft + 1 ))
            elif (( ! in_table )); then
                printf '  FINDING  %-8s %-18s %s: published but NOT in PORT_TABLE (blocked from the LAN once enforced)\n' "$host/$proto" "$svc" "$n"
                hard=$(( hard + 1 ))
            elif (( fronted )); then
                printf '  EXPOSED  %-8s %-18s %s: Caddy fronts %s:%s, direct port also open (bypasses forward-auth)\n' "$host/$proto" "$svc" "$n" "$upstream" "$cont"
                soft=$(( soft + 1 ))
            else
                # "ok" only when the live ufw state was read and the allow rule(s)
                # exist; the table alone says what the script WOULD configure
                tag=unverified; note="in PORT_TABLE; live allow rule NOT verified (ufw state unreadable or no CIDR given)"
                if (( rules_verified )); then
                    present=1
                    for c in "${MGMT_CIDRS[@]}"; do
                        rule_present "${TBL_PORT[$ti]}/${TBL_PROTO[$ti]} ALLOW $(ufw_addr "$c")" || present=0
                    done
                    if [[ ${TBL_SCOPE[$ti]} == any ]]; then present=1; fi
                    if (( present )); then tag=ok; note="allow rule present for the management CIDRs only"
                    else tag=note; note="in PORT_TABLE but the live allow rule is MISSING (counted above)"; fi
                fi
                printf '  %-8s %-8s %-18s %s: %s\n' "$tag" "$host/$proto" "$svc" "$n" "$note"
            fi
        done < <(compose_ports "$f")
    done

    say ""
    say "Summary: $hard finding(s), $soft known-exposure item(s) (access-model debt, see docs/security/access-model.md), $unknown unverified check(s)"
    if (( hard > 0 )); then return 1; fi
    if (( unknown > 0 )); then
        say "RESULT: UNVERIFIED - no finding, but $unknown check(s) could not read their state. Re-run as root or with passwordless sudo; this is not a pass."
        return 3
    fi
    return 0
}

# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
main() {
    local i c p s group last_group=""

    parse_args "$@"

    if (( DO_CHECK )); then
        resolve_mgmt_cidrs
        cmd_check
        return $?
    fi

    if (( DO_STATUS )); then
        cmd_status
        return 0
    fi

    resolve_mgmt_cidrs
    resolve_docker_subnets
    parse_port_table
    detect_ssh_ports

    if (( APPLY )); then
        is_root || die "--apply must run as root (try: sudo $0 ... --apply)"
        command -v ufw >/dev/null 2>&1 || die "ufw is not installed (apt install ufw); not installing it automatically"
    fi

    load_existing

    say "=== beta-workstation UFW setup: $( (( APPLY )) && echo APPLY || echo 'DRY RUN - nothing will be changed') ==="
    say ""
    say "Management CIDRs : ${MGMT_CIDRS[*]}"
    say "SSH port(s)      : ${SSH_PORTS[*]}"
    if (( DOCKER_SUBNETS_ON )); then
        say "Docker subnets   : ${DOCKER_SUBNETS[*]} (allowed to reach host ports)"
    else
        say "Docker subnets   : not allowed (--no-docker-subnets) - containers reaching host IP:port will be blocked"
    fi
    say "Docker-user mode : $( (( DOCKER_USER )) && echo ON || echo off)"
    if ! command -v ufw >/dev/null 2>&1; then
        say "ufw             : not installed here - existing-rule detection skipped"
    elif (( ! UFW_READABLE )); then
        say "ufw             : state not readable without root - existing-rule detection skipped"
    else
        say "ufw             : $( (( UFW_ACTIVE )) && echo active || echo inactive)"
    fi
    ssh_session_checks
    say ""

    if (( ! DOCKER_USER )); then
        cat <<'EOF'
*** DOCKER CAVEAT *********************************************************
Without --docker-user, UFW WILL NOT PROTECT PORTS PUBLISHED BY DOCKER.
Docker DNATs published ports into the FORWARD/DOCKER-USER path, bypassing
UFW's INPUT rules. The allow rules below protect only host processes (e.g.
sshd). Nearly every service here is a container: add --docker-user to
restrict them to the management CIDRs. Not yet protected otherwise.
***************************************************************************

EOF
    fi

    for c in ${NOTICES[@]+"${NOTICES[@]}"}; do
        warn "$c"
    done
    if (( CLIENT_OUTSIDE )); then
        if (( APPLY && ! ALLOW_CLIENT_OUTSIDE )); then
            die "refusing to --apply: $REFUSE_WHY, or pass --allow-client-outside-mgmt if you really intend this."
        fi
        (( APPLY )) && warn "continuing because --allow-client-outside-mgmt was given"
        (( APPLY )) || say "(--apply would REFUSE here unless --allow-client-outside-mgmt is given)"
    fi
    (( ${#NOTICES[@]} )) && say ""

    # ---- 1. SSH first: lockout protection ---------------------------------
    say "[1/6] SSH access from management CIDRs (added first, before anything else)"
    for c in "${MGMT_CIDRS[@]}"; do
        for p in "${SSH_PORTS[@]}"; do
            add_allow "ssh (management)" "$p" tcp "$c"
            SSH_RULES_OK=$(( SSH_RULES_OK + 1 ))
        done
    done
    # Fail closed, and do it NOW - before defaults or enable are touched, so an
    # already-active ufw never ends up with deny-incoming and no SSH rule.
    if (( APPLY )); then
        if ! verify_ssh_rule_exists; then
            die "could not confirm an SSH allow rule from a management CIDR in ufw (checked 'ufw show added' and 'ufw status'); stopping before default policy or enable are changed."
        fi
        say "  [ok] confirmed SSH allow rule from a management CIDR exists"
    fi
    say ""

    # ---- 2. Docker bridge subnets ------------------------------------------
    say "[2/6] Docker bridge subnets -> host ports"
    if (( DOCKER_SUBNETS_ON )); then
        for s in "${DOCKER_SUBNETS[@]}"; do
            add_allow "docker bridge subnet to host" "" "" "$s"
        done
    else
        say "  (skipped: --no-docker-subnets)"
    fi
    say ""

    # ---- 3. Service rules from PORT_TABLE ----------------------------------
    say "[3/6] Service ports from PORT_TABLE"
    for i in "${!TBL_PORT[@]}"; do
        group=${TBL_GROUP[$i]}
        if [[ $group != "$last_group" ]]; then
            say " # group: $group"
            last_group=$group
        fi
        if [[ ${TBL_SCOPE[$i]} == any ]]; then
            add_allow "${TBL_LABEL[$i]}" "${TBL_PORT[$i]}" "${TBL_PROTO[$i]}" any
        else
            for c in "${MGMT_CIDRS[@]}"; do
                add_allow "${TBL_LABEL[$i]}" "${TBL_PORT[$i]}" "${TBL_PROTO[$i]}" "$c"
            done
        fi
    done
    say ""

    # ---- 4. Defaults (after the allows, so an already-active ufw never ------
    #         has deny-incoming without the SSH rule in place) ----------------
    say "[4/6] Default policy"
    if (( UFW_READABLE )) && grep -q 'deny (incoming)' <<<"$UFW_RAW"; then
        say "  [skip] default incoming already deny"
    else
        run_cmd ufw default deny incoming
    fi
    say "  note: deny incoming also blocks every host service without a rule here (file"
    say "        sharing: SMB, NFS, ...). List them with 'sudo ss -ltnup' (TCP and UDP, see"
    say "        docs/runbooks/ufw-setup.md) and 'ufw allow' them first."
    if (( UFW_READABLE )) && grep -q 'allow (outgoing)' <<<"$UFW_RAW"; then
        say "  [skip] default outgoing already allow"
    else
        run_cmd ufw default allow outgoing
    fi
    say ""

    # ---- 5. DOCKER-USER block ----------------------------------------------
    say "[5/6] Docker-published ports (DOCKER-USER block in $UFW_ETC_DIR/after.rules)"
    if (( DOCKER_USER )); then
        install_docker_block
    else
        say "  (skipped: --docker-user not given - Docker-published ports stay UNFILTERED by UFW)"
    fi
    say ""

    # ---- 6. Enable ----------------------------------------------------------
    say "[6/6] Enable"
    if (( SSH_RULES_OK < 1 )); then
        die "internal check failed: no SSH allow rule from a management CIDR is planned; refusing to enable ufw"
    fi
    if (( APPLY )); then
        if (( UFW_ACTIVE )); then
            if (( DOCKER_BLOCK_CHANGED )); then
                run_cmd ufw reload
            else
                say "  [skip] ufw already active; rules above are live"
            fi
        else
            run_cmd ufw --force enable
        fi
        say ""
        say "Done. Verify:  sudo ufw status verbose"
        if (( DOCKER_USER )); then
            say "              sudo iptables -S DOCKER-USER ; sudo iptables -S $DOCKER_CHAIN"
            say "From a host OUTSIDE the management CIDRs, a published port must now time out:"
            say "              curl --max-time 5 http://<workstation-ip>:3000/"
        fi
        say "Rollback: see docs/runbooks/ufw-setup.md  (quick: sudo ufw disable)"
        # Also for a block that an earlier run installed.
        if (( DOCKER_USER )) || grep -qxF -- "$DOCKER_BEGIN" "$UFW_ETC_DIR/after.rules" 2>/dev/null; then
            say "          published ports stay filtered until you also run:  sudo iptables -F DOCKER-USER"
        fi
    else
        if (( UFW_ACTIVE )); then
            if (( DOCKER_BLOCK_CHANGED )); then
                run_cmd ufw reload
            else
                say "  [skip] ufw already active; rules above would be live immediately"
            fi
        else
            run_cmd ufw --force enable
        fi
        say ""
        say "DRY RUN complete - nothing was changed."
        say "Review the list above, keep a second SSH session open, then re-run with --apply (as root)."
    fi
    # again, last: the first copy is far up by now
    if [[ -n $OUTSIDE_WARNING ]]; then
        warn "$OUTSIDE_WARNING"
        warn "keep this session open until you have seen a new SSH login work."
    fi
}

main "$@"
