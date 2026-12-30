#!/usr/bin/env bash
# validate-phase13.sh and security-hardening-audit.sh check the docker networks the
# compose files define, by exact name, and that the database networks are internal.
#
# Both run in a throwaway repo against stub `docker`, `curl` and `sudo`. Nothing
# touches Docker, the network or the firewall. PyYAML reads the compose files
# ($PYTHON, default python3).
#
# Usage: bash scripts/tests/test-phase13-networks.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
says()  { grep -qF -- "$1" <<<"$OUT"; }
lacks() { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is() { [[ "$RC" -eq "$1" ]]; }
blank_line_before() { says "$1" && [[ -z "$(grep -B1 -F -- "$1" <<<"$OUT" | head -1)" ]]; }
no_blank_line_without_heading() { local OUT="no heading here"; ! blank_line_before 'Secrets Management:'; }

# ── the lists match the compose files ─────────────────────────────────────────
echo "network lists"
# shellcheck source=../lib/phase13-networks.sh
source "$ROOT/scripts/lib/phase13-networks.sh"
# "<name> <internal: 0|1>" for every network compose creates or joins
compose_networks() {
    "${PYTHON:-python3}" - "$ROOT"/docker/compose.*.yml <<'PYEOF'
import sys, yaml

class Loader(yaml.SafeLoader):
    pass
Loader.add_multi_constructor("!", lambda loader, suffix, node: None)

found = {}
for path in sys.argv[1:]:
    with open(path) as f:
        doc = yaml.load(f, Loader)
    project = doc["name"]
    nets = dict(doc.get("networks") or {})
    # a service with neither key joins the project's default network
    if any("networks" not in s and "network_mode" not in s for s in doc["services"].values()):
        nets.setdefault("default", None)
    for key, cfg in nets.items():
        cfg = cfg or {}
        name = cfg.get("name") or (key if cfg.get("external") else f"{project}_{key}")
        found[name] = found.get(name, False) or bool(cfg.get("internal"))
for name, internal in found.items():
    print(name, int(internal))
PYEOF
}
sorted() { printf '%s\n' "$@" | sort; }
if NETS_FROM_COMPOSE=$(compose_networks); then
    # the test reads the shipped project name; the scripts do not depend on it
    DIFY=("${PHASE13_DIFY_NETWORKS[@]/#/ai-agentic_}")
    MCP="ai-agentic_$PHASE13_MCP_NETWORK"
    check "required, Dify's, MCP's and the open ones are the networks compose defines" \
        test "$(sorted "${PHASE13_NETWORKS[@]}" "${DIFY[@]}" "$MCP" "${PHASE13_OPEN_NETWORKS[@]/#/ai-agentic_}")" \
           = "$(awk '{print $1}' <<<"$NETS_FROM_COMPOSE" | sort)"
    check "the internal list is what compose marks internal" \
        test "$(sorted "${PHASE13_INTERNAL_NETWORKS[@]}" "${DIFY[@]}" "$MCP")" \
           = "$(awk '$2 == 1 {print $1}' <<<"$NETS_FROM_COMPOSE" | sort)"
else
    fail "cannot read the compose files (PyYAML?)"
fi

# ── throwaway repo and stubs ──────────────────────────────────────────────────
REPO="$WORK/repo"
STUB="$WORK/bin"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/configs/caddy" "$STUB" \
    "$WORK"/data/authentik/{postgres,redis,media,custom-templates}
cp "$ROOT"/scripts/{validate-phase13,security-hardening-audit}.sh "$REPO/scripts/"
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$ROOT"/docker/compose.*.yml "$REPO/docker/"
cp "$ROOT/configs/caddy/Caddyfile.security" "$REPO/configs/caddy/"
cp "$ROOT/.gitignore" "$REPO/"
sed -i "s#/data/authentik#$WORK/data/authentik#g" "$REPO/scripts/validate-phase13.sh"
printf 'AUTHENTIK_PG_PASSWORD=a\nAUTHENTIK_REDIS_PASSWORD=b\nAUTHENTIK_SECRET_KEY=c\n' > "$REPO/docker/.env"
chmod 600 "$REPO/docker/.env"

# docker: STUB_NETS are the networks there are, STUB_INTERNAL the internal ones.
# `network ls` without --format prints the table, as docker does. The compose
# labels of <project>_<key> are <project> and <key>. STUB_CUSTOM adds networks named
# otherwise, as <name>:<key>:<project>; an empty project is no project label.
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
case "$1 ${2:-}" in
    "version --format") [[ -n "${STUB_VERSION-29.10.2}" ]] || exit 1; echo "${STUB_VERSION-29.10.2}" ;;
    "network ls")
        [[ -z "${STUB_LS_FAIL:-}" ]] || exit 1
        if [[ "$*" == *label=com.docker.compose.network=* ]]; then
            key=${4#label=com.docker.compose.network=}
            fmt=${!#}
            for n in $STUB_NETS; do
                [[ "$n" != *"_$key" ]] || if [[ "$fmt" == *compose.project* ]]; then echo "$n ${n%_"$key"}"; else echo "$n"; fi
            done
            for c in ${STUB_CUSTOM:-}; do
                IFS=: read -r n k p <<<"$c"
                [[ "$k" != "$key" ]] || if [[ "$fmt" == *compose.project* ]]; then echo "$n $p"; else echo "$n"; fi
            done
        elif [[ "$*" == *--format* ]]; then
            printf '%s\n' $STUB_NETS
        else
            echo "NETWORK ID     NAME     DRIVER    SCOPE"
            for n in $STUB_NETS; do echo "0123456789ab   $n   bridge    local"; done
        fi ;;
    "network inspect")
        name=${!#}
        [[ " $STUB_NETS " == *" $name "* || " ${STUB_CUSTOM:-}" == *" $name:"* ]] || exit 1
        if [[ " $STUB_INTERNAL " == *" $name "* ]]; then echo true; else echo false; fi ;;
    "ps "*) [[ "$*" == *-a* ]] || printf '%s\n' authentik authentik-worker authentik-postgres authentik-redis caddy ;;
    "inspect "*) [[ "$*" != *'{{.State.Status}} {{if .State.Health}}'* ]] || echo "running healthy" ;;
esac
exit 0
STUBEOF
printf '#!/usr/bin/env bash\n[[ "$*" != *--resolve* ]] || echo "401 "\n' > "$STUB/curl"
printf '#!/usr/bin/env bash\nexit 1\n' > "$STUB/sudo"
chmod +x "$STUB"/*

CLEAN="bridge host none ai-workstation ai-loadout ai-auth ai-auth-backend ai-agentic_dify-internal ai-agentic_dify-backend"
INTERNAL="ai-auth-backend ai-agentic_dify-internal ai-agentic_dify-backend"
without() { # without <name...>: CLEAN minus these
    local n out=""
    for n in $CLEAN; do [[ " $* " == *" $n "* ]] || out+="$n "; done
    echo "$out"
}
run() { # run <script> <networks> [VAR=value ...]: sets OUT and RC
    local script=$1 nets=$2
    shift 2
    OUT=$(env PATH="$STUB:$PATH" CADDYFILE="$REPO/configs/caddy/Caddyfile.security" \
          STUB_NETS="$nets" STUB_INTERNAL="$INTERNAL" "$@" \
          timeout 60 bash "$REPO/scripts/$script" 2>&1 </dev/null)
    RC=$?
}

# ── validate-phase13.sh ───────────────────────────────────────────────────────
echo "validate-phase13.sh"
run validate-phase13.sh "$CLEAN"
check "a clean install passes"                     rc_is 0
check "...with the four required networks"         says '✓ All required networks exist (4/4)'
check "...and the database network internal"       says "✓ Network 'ai-auth-backend' is internal"
run validate-phase13.sh "$(without ai-agentic_dify-internal ai-agentic_dify-backend)"
check "without Dify it passes too"                 rc_is 0
check "...and says Dify was not checked"           says "Network 'dify-backend' not present (Dify not deployed): not checked"
for net in ai-workstation ai-auth; do
    run validate-phase13.sh "$(without "$net")"
    check "without $net it fails"                  rc_is 1
    check "...and names it"                        says "✗ Missing networks: $net"
done
run validate-phase13.sh "$(without ai-workstation ai-auth) ai-storage_default ai-auth_old my-ai-workstation"
check "look-alike names do not count"              says '✗ Missing networks: ai-workstation ai-auth'
run validate-phase13.sh "$CLEAN" STUB_INTERNAL=""
check "a database network that is not internal fails"  rc_is 1
check "...and is named"                            says "✗ Network 'ai-auth-backend' is not confirmed internal"
run validate-phase13.sh "$CLEAN" STUB_LS_FAIL=1
check "docker network ls failing is a failure"     says '✗ Docker networks not checked'

OTHER="$(without ai-agentic_dify-internal ai-agentic_dify-backend) myproj_dify-internal myproj_dify-backend"
run validate-phase13.sh "$OTHER" STUB_INTERNAL="ai-auth-backend myproj_dify-internal myproj_dify-backend"
check "another compose project name: Dify is found" says "✓ Network 'myproj_dify-backend' is internal"
check "...and passes"                              rc_is 0
run validate-phase13.sh "$OTHER" STUB_INTERNAL="ai-auth-backend myproj_dify-internal"
check "...and a non-internal one fails"            says "✗ Network 'myproj_dify-backend' is not confirmed internal"
check "...with a non-zero exit"                    rc_is 1

for present in internal backend; do
    absent=backend
    [[ "$present" == backend ]] && absent=internal
    run validate-phase13.sh "$(without "ai-agentic_dify-$absent")"
    check "only dify-$present present: it fails"       rc_is 1
    check "...naming dify-$absent"                     says "✗ Network 'dify-$absent' missing: Dify is partly deployed"
    check "...and still checks dify-$present"          says "✓ Network 'ai-agentic_dify-$present' is internal"
    check "...not as 'not deployed'"                   lacks 'Dify not deployed'
done

# Another project's network with the same compose key, under its own name.
CUSTOM="shared-dify-internal:dify-internal:other x_dify-backend-old:dify-backend:x y_dify-backend:dify-backend:"
run validate-phase13.sh "$CLEAN" STUB_CUSTOM="$CUSTOM"
check "unrelated networks are not taken for Dify's" rc_is 0
for name in shared-dify-internal x_dify-backend-old y_dify-backend; do
    check "...$name is not checked"                lacks "$name"
done
run validate-phase13.sh "$(without ai-agentic_dify-internal ai-agentic_dify-backend)" STUB_CUSTOM="$CUSTOM"
check "...nor taken as a sign of Dify"             says "Network 'dify-backend' not present (Dify not deployed)"
check "...so that passes"                          rc_is 0

# The network of mcp-browser and mcp-fetch (#68)
run validate-phase13.sh "$CLEAN ai-agentic_mcp-isolated" STUB_INTERNAL="$INTERNAL ai-agentic_mcp-isolated"
check "the MCP servers' network is internal: passes" rc_is 0
check "...and is named"                            says "✓ Network 'ai-agentic_mcp-isolated' is internal"
for version in 27.5.1 ""; do
    run validate-phase13.sh "$CLEAN ai-agentic_mcp-isolated" STUB_INTERNAL="$INTERNAL ai-agentic_mcp-isolated" STUB_VERSION="$version"
    check "...but Docker '$version' cannot isolate it: fails" rc_is 1
    check "...and says so"                         says '✗ Docker is older than 28 or did not give its version'
    run validate-phase13.sh "$CLEAN" STUB_VERSION="$version"
    check "...which does not matter without that network" rc_is 0
done
run validate-phase13.sh "$CLEAN ai-agentic_mcp-isolated"
check "the MCP servers' network is not internal: fails" rc_is 1
run validate-phase13.sh "$CLEAN"
check "without it, it is not mentioned"            lacks 'mcp-isolated'

# ── security-hardening-audit.sh ───────────────────────────────────────────────
# Its exit status depends on other checks too: only the network lines are read.
echo "security-hardening-audit.sh"
run security-hardening-audit.sh "$CLEAN"
for net in ai-workstation ai-loadout ai-auth ai-auth-backend; do
    check "clean install: $net exists"             says "✓ Network '$net' exists"
done
check "...nothing reported missing"                lacks "' not found"
check "...the Dify database network is internal"   says "✓ Network 'ai-agentic_dify-backend' is internal"
check "...and the shared network is pointed out"   says '⊘ No per-tier segmentation'
for net in ai-workstation ai-auth; do
    run security-hardening-audit.sh "$(without "$net")"
    check "without $net it warns"                  says "⊘ Network '$net' not found"
done
run security-hardening-audit.sh "$(without ai-workstation) ai-workstation_default ai-storage_default"
check "look-alike names do not count"              says "⊘ Network 'ai-workstation' not found"
check "...and no tier network is expected"         lacks "Network 'ai-storage'"
run security-hardening-audit.sh "$(without ai-agentic_dify-internal ai-agentic_dify-backend)"
check "without Dify: its networks are not checked" says "Network 'dify-internal' not present (Dify not deployed)"
check "...and not reported missing"                lacks "' not found"
for present in internal backend; do
    absent=backend
    [[ "$present" == backend ]] && absent=internal
    run security-hardening-audit.sh "$(without "ai-agentic_dify-$absent")"
    check "only dify-$present present: it warns" says "⊘ Network 'dify-$absent' missing: Dify is partly deployed"
    check "...not as 'not deployed'"             lacks 'Dify not deployed'
done
run security-hardening-audit.sh "$CLEAN" STUB_INTERNAL=""
check "a database network that is not internal fails"  says "✗ Network 'ai-auth-backend' is not internal"
check "...so the audit fails"                      rc_is 1
run security-hardening-audit.sh "$OTHER" STUB_INTERNAL="ai-auth-backend myproj_dify-internal"
check "another compose project name: a non-internal Dify network fails" \
    says "✗ Network 'myproj_dify-backend' is not internal"
run security-hardening-audit.sh "$CLEAN ai-agentic_mcp-isolated"
check "a non-internal network of the MCP servers fails" says "✗ Network 'ai-agentic_mcp-isolated' is not internal"
check "...on a Docker that can isolate it"         says "✓ Docker can keep the host off 'mcp-isolated'"
run security-hardening-audit.sh "$CLEAN ai-agentic_mcp-isolated" STUB_VERSION=26.1.4
check "Docker 26 cannot: fails"                    says '✗ Docker is older than 28'
run security-hardening-audit.sh "$CLEAN ai-agentic_mcp-isolated" STUB_VERSION=
check "an unknown Docker version is a warning"     says '⊘ Docker did not give its version'
run security-hardening-audit.sh "$CLEAN"
check "the next section's heading is printed" says 'Secrets Management:'
check "the section ends with a blank line"    blank_line_before 'Secrets Management:'
# without the heading there is no line before it, which must not read as a blank one
check "...which needs the heading"            no_blank_line_without_heading
run security-hardening-audit.sh "$(without ai-agentic_dify-backend)" STUB_INTERNAL="ai-auth-backend"
check "...and a non-internal one there is fails"   says "✗ Network 'ai-agentic_dify-internal' is not internal"
run security-hardening-audit.sh "$(without ai-agentic_dify-internal ai-agentic_dify-backend)" STUB_CUSTOM="$CUSTOM"
check "unrelated networks are no sign of Dify"     says "Network 'dify-backend' not present (Dify not deployed)"
check "...and are not checked"                     lacks "shared-dify-internal"
run security-hardening-audit.sh "$CLEAN" STUB_LS_FAIL=1
check "docker network ls failing is a warning"     says '⊘ Docker networks not checked'

# ── set -u: a bare environment ────────────────────────────────────────────────
# Nothing but PATH and what the stubs read (no WORKSTATION_HOST, SSHD_CONFIG, HOME or
# USER), with no docker/.env and with one that has none of the keys the scripts read.
# No Dify and no MCP network leaves their lists empty.
echo "set -u: a bare environment"
bare() { # bare <script> <networks> [VAR=value ...]: as run, with env -i
    local script=$1 nets=$2
    shift 2
    OUT=$(env -i PATH="$STUB:/usr/bin:/bin" STUB_NETS="$nets" STUB_INTERNAL="$INTERNAL" "$@" \
          timeout 60 bash "$REPO/scripts/$script" 2>&1 </dev/null)
    RC=$?
}
# ran <last line>: reached the end, a verdict rather than an abort, no unbound variable
ran() { [[ "$RC" -le 1 ]] && says 'Automated checks:' && says "$1" && lacks 'unbound variable'; }
NO_DIFY=$(without ai-agentic_dify-internal ai-agentic_dify-backend)
for envfile in none bare; do
    rm -f "$REPO/docker/.env"
    [[ "$envfile" == none ]] || { echo 'A=1' > "$REPO/docker/.env"; chmod 600 "$REPO/docker/.env"; }
    for nets in "$CLEAN ai-agentic_mcp-isolated" "$NO_DIFY" ""; do
        label="docker/.env $envfile, $(wc -w <<<"$nets") networks"
        bare validate-phase13.sh "$nets"
        check "validate-phase13, $label"      ran 'Check audit logs for authentication'
        bare security-hardening-audit.sh "$nets"
        check "audit, $label"                 ran 'Ensure least-privilege principle applied'
    done
done
bare validate-phase13.sh "" STUB_LS_FAIL=1
check "validate-phase13, docker does not answer" ran 'Check audit logs for authentication'
bare security-hardening-audit.sh "" STUB_LS_FAIL=1
check "audit, docker does not answer"            ran 'Ensure least-privilege principle applied'

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
