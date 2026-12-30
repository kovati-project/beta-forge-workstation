#!/usr/bin/env bash
# Test harness for #278: the validate scripts report failures.
#   validate-phase03..08     `((PASS++))` under `set -e` killed the script at the
#                            first check (0++ has status 1): every check must run
#                            and the summary must print
#   validate-phase13,        always exited 0, even with failed checks
#   security-hardening-audit
#
# Every script runs against stubs (docker, curl, nvidia-smi, ...) that fail, so
# every automated check fails: the script must get to its summary and exit
# non-zero. Nothing touches Docker, the network, systemd or the firewall.
#
# Usage: bash scripts/tests/test-validate-scripts.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }

mkdir -p "$WORK/bin"
SUDO_LOG="$WORK/sudo.log"
for c in docker curl nvidia-smi ss systemctl sudo ufw nc python3 jq getent; do
    printf '#!/usr/bin/env bash\nexit 1\n' > "$WORK/bin/$c"
    chmod +x "$WORK/bin/$c"
done
# sudo and ufw record what they were asked: the validate scripts only read.
for c in sudo ufw; do
    printf '#!/usr/bin/env bash\necho "%s $*" >> "%s"\nexit 1\n' "$c" "$SUDO_LOG" > "$WORK/bin/$c"
done

run() { # run <script>: sets OUT and RC
    OUT=$(PATH="$WORK/bin:$PATH" timeout 120 bash "$ROOT/scripts/$1" 2>&1 </dev/null)
    RC=$?
}

echo "validate scripts with every check failing"
for n in 03 04 05 06 07 08; do
    s="validate-phase$n.sh"
    run "$s"
    crosses=$(grep -c '✗' <<<"$OUT")
    if [[ "$RC" -ne 0 && "$OUT" == *"Result:"* && "$OUT" == *"NOT READY"* && "$crosses" -ge 2 ]]; then
        pass "$s runs every check ($crosses failed), prints the summary, exits $RC"
    else
        fail "$s: exit $RC, $crosses failed checks shown, summary $([[ "$OUT" == *"Result:"* ]] && echo present || echo missing)"
        echo "$OUT" | sed 's/^/       /' | tail -5
    fi
done

for s in validate-phase13.sh security-hardening-audit.sh; do
    run "$s"
    if [[ "$RC" -ne 0 && "$OUT" == *"issue(s)"* ]]; then
        pass "$s exits non-zero when checks fail (exit $RC)"
    else
        fail "$s: exit $RC with failing checks"
        echo "$OUT" | sed 's/^/       /' | tail -5
    fi
done

echo "operator advice (#291)"
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
says()      { grep -qF -- "$1" <<<"$OUT"; }
never_says() { ! grep -qE -- "$1" <<<"$OUT"; }
for s in validate-phase13.sh security-hardening-audit.sh; do
    : > "$SUDO_LOG"
    run "$s"
    check "$s: no bare 'ufw enable' advice"            never_says 'sudo ufw enable|ufw allow'
    check "$s: previews the firewall with setup-ufw.sh" says 'bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user'
    check "$s: applies it with --apply"                 says 'sudo bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user --apply'
    check "$s: no address this host does not have"      never_says '10\.10\.10\.1([^0-9]|$)'
    check "$s: Authentik setup is not sent to MinIO"    never_says ':9000/if/'
    check "$s: no /webui forward-auth test"             never_says 'ai\.local/webui'
    check "$s: names the groups the blueprint creates"  never_says 'readonly'
    # `ss -Hltnp` and `sshd -T` are how validate-phase13 finds sshd's port (#455).
    # `cat`, and `true`/`test -f`, read an ssh drop-in or Caddy CA that only root can.
    check "$s: only reads the firewall"                 bash -c '! grep -Ev "^sudo (-n )?(ufw (status|show added)|ss -Hltnp|sshd -T|true|test -f|cat --)( |$)" "$0"' "$SUDO_LOG"
done
run security-hardening-audit.sh
check "security-hardening-audit.sh: Authentik setup on :9080" says ':9080/if/flow/initial-setup/'

# validate-phase13.sh reads docker/.env, as compose does, from any directory.
echo "validate-phase13.sh secrets checks (#291)"
REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$WORK/elsewhere"
cp "$ROOT/scripts/validate-phase13.sh" "$REPO/scripts/"
cp "$ROOT"/scripts/lib/{args,env-file,workstation-host,ssh-access,caddy-ca,caddy-checks,loadout-state,docker-logs,phase13-networks,optional-services,boot-services,validate-docker,docker-limit,wait-helpers}.sh "$REPO/scripts/lib/"
cp "$ROOT/.gitignore" "$REPO/"
run_repo() { # OUT of the copy, run from another directory
    OUT=$(cd "$WORK/elsewhere" && PATH="$WORK/bin:$PATH" timeout 60 bash "$REPO/scripts/validate-phase13.sh" 2>&1 </dev/null)
}
printf 'AUTHENTIK_PG_PASSWORD=a\nAUTHENTIK_REDIS_PASSWORD=b\nAUTHENTIK_SECRET_KEY=c\n' > "$REPO/docker/.env"
chmod 600 "$REPO/docker/.env"
run_repo
check "a docker/.env from init-secrets.sh is found"  says '✓ docker/.env file exists'
check "its Authentik secrets are found"              says '✓ All Authentik secrets in docker/.env (3/3)'
check "it is seen as gitignored"                     says '✓ docker/.env is gitignored'
check "mode 600 passes"                              says '✓ docker/.env permissions secure (600)'
printf 'AUTHENTIK_PG_PASSWORD=a\nAUTHENTIK_REDIS_PASSWORD=\n' > "$REPO/docker/.env"
chmod 644 "$REPO/docker/.env"
run_repo
check "empty and missing secrets are counted"        says '✗ Missing secrets in docker/.env: 2'
check "a loose mode is reported"                     says 'docker/.env is mode 644'

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
