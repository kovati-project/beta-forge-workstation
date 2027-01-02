#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 13 deployment: Security Hardening Stack
# Deploys Authentik IdP, configures network segmentation, secrets management

set -e

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/phase-warnings.sh
source "$REPO_ROOT/scripts/lib/phase-warnings.sh"    # phase_warning
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"   # container_running
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"    # wait_for_url (#291)
# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh"   # service_disabled, used by databases.sh
# shellcheck source=lib/databases.sh
source "$REPO_ROOT/scripts/lib/databases.sh"       # up_keeping_databases (#233)
# For lib/databases.sh
log_step()  { echo "$1"; }
log_error() { echo "ERROR: $1" >&2; }
warn()      { echo "WARNING: $1"; }
MANUAL=()
# What `caddy` itself said, indented. The Caddyfile holds no password, key or
# environment placeholder, so its messages cannot quote one.
show_output() { [[ -z "$1" ]] || printf '%s\n' "$1" | tail -n 20 | sed 's/^/    /'; }
# caddy_stays_up: false when the container just started has stopped or restarted
# within 5 seconds, as it does when Caddy rejects its Caddyfile or cannot take a port.
caddy_stays_up() {
    local before after
    before=$(docker inspect -f '{{.State.Status}} {{.State.StartedAt}}' caddy 2>/dev/null) || return 0
    sleep 5
    after=$(docker inspect -f '{{.State.Status}} {{.State.StartedAt}}' caddy 2>/dev/null) || return 0
    [[ "$after" == "$before" && ( -z "$after" || "$after" == "running "* ) ]]
}
AUTHENTIK_TIMEOUT=$(wait_seconds "${PHASE13_AUTHENTIK_TIMEOUT:-300}" 300 PHASE13_AUTHENTIK_TIMEOUT)

# Paths are built from REPO_ROOT, not the caller's cwd: this script is run from
# deploy-all.sh, systemd and by hand from anywhere (#134).
ENV_FILE="$REPO_ROOT/docker/.env"
AUTH_COMPOSE="$REPO_ROOT/docker/compose.auth.yml"
CADDY_COMPOSE="$REPO_ROOT/docker/compose.caddy.yml"

echo "=== Phase 13: Security Hardening ==="
echo ""

# Nothing is applied from a docker/.env that a failed write may have cut short.
env_file_complete "$REPO_ROOT/docker/.env" || exit 1

# Verify dependencies
echo "Checking dependencies..."

if [[ ! -f "$ENV_FILE" ]]; then
    echo "ERROR: docker/.env not found — run init-secrets.sh first"
    exit 1
fi
echo "✓ docker/.env present"
echo ""

# Create Authentik storage directories
echo "Creating Authentik storage..."
sudo mkdir -p /data/authentik/{postgres,redis,media,custom-templates}
# Not recursive: /data/authentik/postgres is PGDATA, which PostgreSQL keeps at 0700
# (it refuses to start on a group/world-readable data directory) (#291).
sudo chmod 755 /data/authentik
# The server and worker run as uid 1000 (the image's `authentik` user; no `user:` in
# compose.auth.yml, and cap_drop ALL), so they cannot write a root-owned /media.
# Only an empty directory is re-owned, never recursively: one with files keeps its
# owner. -H: an operator's symlink to another disk is looked into, not taken as empty.
for _dir in /data/authentik/media /data/authentik/custom-templates; do
    _entry="$(sudo find -H "$_dir" -mindepth 1 -maxdepth 1 -print -quit)"
    if [ -z "$_entry" ]; then
        sudo chown 1000:1000 "$_dir"
    elif [ "$(sudo stat -L -c %u "$_dir")" != 1000 ]; then
        phase_warning "WARNING: $_dir has files and is not owned by uid 1000 (Authentik); owner left as is. See docs/troubleshooting-runbook.md, \"Authentik cannot save uploads or read custom templates\"."
    fi
done
echo "✓ Authentik directories created"
echo ""

# Verify compose files exist
if [ ! -f "$AUTH_COMPOSE" ]; then
    echo "ERROR: docker/compose.auth.yml not found"
    exit 1
fi
echo "✓ Authentik compose file exists"
echo ""

# Start Authentik services
echo "Starting Authentik Identity Provider..."
for _c in authentik authentik-worker authentik-postgres authentik-redis; do
    remove_orphan "$_c" ai-auth-stack
done
# An authentik-postgres that is already there is only started, never recreated
# (#233): a changed image or definition is reported with the command to apply it
# after a backup. A missing one is created.
up_keeping_databases compose.auth.yml
report_kept_databases compose.auth.yml
# Authentik and its worker are not started then (also when redis is not healthy).
if [ "${START_FAILED:-0}" -eq 1 ]; then
    echo "ERROR: $UNHEALTHY_DBS is not healthy; fix it and re-run this script"
    exit 1
fi
echo "✓ Authentik services starting"
echo ""

# Wait for Authentik to initialize (the first start runs its database migrations)
echo "Waiting for Authentik to initialize (up to ${AUTHENTIK_TIMEOUT}s)..."
if wait_for_url http://localhost:9080/-/health/ready/ "$AUTHENTIK_TIMEOUT" 5; then
    echo "✓ Authentik ready"
else
    echo "ERROR: Authentik is not answering on :9080 after ${AUTHENTIK_TIMEOUT}s — check: docker logs authentik"
    exit 1
fi
echo ""

# Verify Authentik database
AUTH_DOWN=0
wait_steady_containers authentik-postgres authentik-redis authentik-worker || true
for _c in authentik-postgres authentik-redis authentik-worker; do
    if [[ " $NOT_STEADY " != *" $_c "* ]]; then
        echo "✓ $_c running"
    else
        echo "✗ $_c not running (or restarting) — check: docker logs $_c"
        AUTH_DOWN=1
    fi
done
if [ "$AUTH_DOWN" -eq 1 ]; then
    echo "ERROR: the Authentik stack is not fully running"
    exit 1
fi
echo ""

# Tiles (#1149) and who may open which app (#1153). Not fatal, but without the rules the
# Caddyfile below lets only authentik Admins open the apps.
echo "Authentik tiles..."
bash "$REPO_ROOT/scripts/authentik-tiles.sh" ||
    phase_warning "⚠ Authentik tiles and access rules were not set: only authentik Admins can open the apps until this succeeds (rules from an earlier run stay) — run: bash scripts/authentik-tiles.sh"
echo ""

# Caddy forward auth config (Phase 01 — optional)
# Deploys configs/caddy/Caddyfile.security to /data/caddy/Caddyfile, which is the
# path docker/compose.caddy.yml bind-mounts (see issue #62).
CADDY_SRC="$REPO_ROOT/configs/caddy/Caddyfile.security"
CADDY_DEST="/data/caddy/Caddyfile"
if [ -f "$CADDY_SRC" ]; then
    echo "✓ Caddy security configuration present"

    echo "Creating Caddy storage..."
    sudo mkdir -p /data/caddy/certs /data/caddy/config /var/log/caddy
    echo "✓ Caddy directories created"

    # If compose.caddy.yml was ever started before the Caddyfile existed, Docker
    # creates a *directory* at the bind-mount source. cp would then drop the file
    # inside it and Caddy would still fail to start.
    if [ -d "$CADDY_DEST" ]; then
        if sudo rmdir "$CADDY_DEST" 2>/dev/null; then
            echo "  [idempotency] Removed empty directory at $CADDY_DEST (left by a bind mount of a missing file)"
        else
            echo "ERROR: $CADDY_DEST is a non-empty directory, expected a file — remove it and re-run"
            exit 1
        fi
    fi

    # Refuse to deploy a config Caddy would reject (only when the image is already local)
    CADDY_IMAGE=$(grep -m1 -oE 'caddy:[0-9][^ ]*' "$REPO_ROOT/docker/compose.caddy.yml") || true
    if docker image inspect "$CADDY_IMAGE" &> /dev/null; then
        if CADDY_OUT=$(docker run --rm -v "$CADDY_SRC:/etc/caddy/Caddyfile:ro" "$CADDY_IMAGE" \
                caddy validate --config /etc/caddy/Caddyfile 2>&1); then
            echo "✓ Caddyfile.security validates"
        else
            echo "ERROR: Caddyfile.security failed 'caddy validate' — not deploying. It said:"
            show_output "$CADDY_OUT"
            exit 1
        fi
    else
        echo "NOTE: the ${CADDY_IMAGE:-Caddy} image not present locally — skipping Caddyfile validation"
    fi

    if [ -f "$CADDY_DEST" ] && sudo cmp -s "$CADDY_SRC" "$CADDY_DEST"; then
        echo "✓ $CADDY_DEST already up to date"
    else
        if [ -f "$CADDY_DEST" ]; then
            CADDY_BACKUP="$CADDY_DEST.bak.$(date +%Y%m%d-%H%M%S)"
            sudo cp -p "$CADDY_DEST" "$CADDY_BACKUP"
            echo "  Existing Caddyfile differs — backed up to $CADDY_BACKUP"
        fi
        # cp (not install/mv) overwrites in place so a running container's
        # single-file bind mount keeps pointing at the same inode.
        sudo cp "$CADDY_SRC" "$CADDY_DEST"
        sudo chmod 644 "$CADDY_DEST"
        echo "✓ Caddyfile deployed to $CADDY_DEST"
    fi

    # Start (or refresh) Caddy. compose.caddy.yml joins the ai-auth network that
    # the Authentik stack above just created. Non-fatal: Authentik is the core of
    # this phase and a 80/443 port clash should not abort the deploy.
    if [ -f "$CADDY_COMPOSE" ]; then
        CADDY_WAS_RUNNING=""
        CADDY_OLD_ID=""
        if container_running caddy; then
            CADDY_WAS_RUNNING=1
            CADDY_OLD_ID=$(docker inspect -f '{{.Id}}' caddy 2>/dev/null) || CADDY_OLD_ID=""
        fi
        # Non-fatal like the rest of this step: a running `caddy` from another
        # compose project is reported (remove_orphan explains it) and left alone,
        # instead of aborting the phase under `set -e` after Authentik started.
        if remove_orphan caddy ai-caddy; then
            if ! ensure_workstation_network; then
                phase_warning "⚠ Caddy not started: the ai-workstation network is missing — fix that and re-run"
            elif docker compose -f "$CADDY_COMPOSE" up -d; then
                CADDY_NEW_ID=$(docker inspect -f '{{.Id}}' caddy 2>/dev/null) || CADDY_NEW_ID=""
                # A new container reads the file as it starts, and may not take a reload yet.
                if [ -z "$CADDY_WAS_RUNNING" ] ||
                   { [ -n "$CADDY_OLD_ID" ] && [ -n "$CADDY_NEW_ID" ] && [ "$CADDY_OLD_ID" != "$CADDY_NEW_ID" ]; }; then
                    if ! caddy_stays_up; then
                        phase_warning "⚠ Caddy was started but does not stay up — check: docker logs caddy"
                    elif [ -n "$CADDY_WAS_RUNNING" ]; then
                        echo "✓ Caddy was recreated: it reads the Caddyfile as it starts, no reload needed"
                    else
                        echo "✓ Caddy started"
                    fi
                # Reload also when the file was already up to date: an earlier run may have
                # copied it and stopped before Caddy took it. An unchanged config is a no-op.
                elif CADDY_OUT=$(docker exec caddy caddy reload --config /etc/caddy/Caddyfile 2>&1); then
                    echo "✓ Caddy configuration reloaded"
                else
                    show_output "$CADDY_OUT"
                    # Never "restart it": the running Caddy still serves the old config,
                    # and one that starts with a file it cannot load serves nothing.
                    phase_warning "⚠ Caddy reload failed (reason above): it still serves the old config. Do not restart it with this file — docs/runbooks/caddy-subpaths.md, \"Changing the Caddyfile\""
                    echo "  Check the file: docker exec caddy caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile"
                    echo "  (\"Valid configuration\" does not prove that a reload will work.)"
                    [ -z "${CADDY_BACKUP:-}" ] || echo "  This run saved the file that was there as $CADDY_BACKUP"
                    echo "  Go back to the copy saved before your first try (ls $CADDY_DEST.bak.*): a copy"
                    echo "  saved after a failed reload is a failed file, and passes the check too."
                    echo "  Check that copy, then sudo cp it to $CADDY_DEST, then reload (commands: the runbook)."
                    echo "  Or fix configs/caddy/Caddyfile.security and re-run this script."
                fi
            else
                phase_warning "⚠ Caddy failed to start — check: docker logs caddy"
            fi
        else
            phase_warning "⚠ Caddy not (re)started: a running container named caddy belongs to another compose project (see above)."
            echo "  Stop it yourself and re-run, or REMOVE_ORPHAN_FORCE=1 bash scripts/deploy-phase13.sh to replace it."
        fi
    else
        echo "NOTE: docker/compose.caddy.yml not found — Caddyfile deployed but Caddy not started"
    fi
else
    echo "NOTE: Caddyfile.security not found — Caddy (Phase 01) not yet deployed, skipping"
fi
echo ""

# The Caddy container makes its own CA for `tls internal`. A `caddy` installed on the
# host can only add the CA of a Caddy running on the host to the host's trust store.
echo "Internal TLS certificates..."
if command -v caddy &> /dev/null; then
    if CADDY_OUT=$(caddy trust 2>&1); then
        echo "✓ caddy trust succeeded (for a Caddy running on this host, not for the container's CA):"
    else
        echo "⚠ caddy trust failed:"
    fi
    show_output "$CADDY_OUT"
else
    echo "NOTE: no caddy command on this host: nothing was added to its trust store"
fi
echo "  The CA of the Caddy container, made on its first start: /data/caddy/certs/caddy/pki/authorities/local/root.crt"
echo ""

# Secrets live in docker/.env (mode 600), written by scripts/init-secrets.sh.

# Apply security hardening to existing services
echo "Security hardening recommendations:"
echo ""
echo "1. Caddy configuration (deployed above):"
echo "   - configs/caddy/Caddyfile.security -> /data/caddy/Caddyfile"
echo "   - docker/compose.caddy.yml mounts it and joins the ai-auth network"
echo "   - After editing Caddyfile.security, re-run this script (backs up + reloads)"
echo ""
echo "2. Audit existing services for security:"
echo "   bash scripts/security-hardening-audit.sh"
echo ""
echo "3. Set up Authentik (manual; steps 1 and 2 under \"Next steps\" below)"
echo ""

# Firewall: scripts/setup-ufw.sh adds the SSH allow rules before it enables UFW
# (no lockout), and is a dry run unless --apply is given.
echo "Firewall Setup (docs/runbooks/ufw-setup.md; keep a second SSH session open):"
echo ""
# --docker-user: without it UFW does not filter the ports Docker publishes.
echo "  bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user            # dry run: prints the rules"
echo "  sudo bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user --apply"
echo "  sudo bash scripts/setup-ufw.sh --check --allow-from <your management CIDR>"
echo ""
echo "  Default deny also blocks host services the script has no rule for (file sharing:"
echo "  SMB, NFS, ...): 'ufw allow' those before --apply."
echo ""

echo ""
echo "=== Setup Complete ==="
echo ""
echo "Authentik services ready:"
echo ""
echo "  Authentik (admin):     http://${WORKSTATION_HOST}:9080/if/flow/initial-setup/"
echo "  Authentik PostgreSQL:  authentik-postgres:5432 (ai-auth network only, no host port)"
echo "  Authentik Redis:       authentik-redis:6379 (ai-auth network only, no host port)"
echo ""
echo "Next steps:"
echo ""
echo "1. Initial Authentik Setup (FIRST TIME ONLY):"
echo "   Visit: http://${WORKSTATION_HOST}:9080/if/flow/initial-setup/"
echo "   Create admin account"
echo "   Log in with your credentials"
echo ""
echo "2. Set up forward auth in Authentik:"
echo "   One proxy provider and one application cover every app: Caddy asks Authentik"
echo "   before it passes a request on (forward auth). No OAuth2 provider per app."
echo "   - Applications → Providers → Create → Proxy Provider, 'Forward auth (domain level)':"
echo "     Authentication URL https://ai.local, cookie domain ai.local"
echo "   - Applications → Applications → Create: any name, with that provider,"
echo "     Launch URL blank://blank (the apps have tiles of their own)"
echo "   - Applications → Outposts → authentik Embedded Outpost → Edit: select the application"
echo "   Then docs/runbooks/authentik-https.md (login address) and"
echo "   docs/runbooks/caddy-subpaths.md (names the clients need)."
echo ""
echo "3. User Groups (created automatically):"
echo "   configs/authentik/blueprints/kovati-rbac-groups.yaml creates the"
echo "   Administrator, Developer and User groups (mounted at /blueprints/custom)."
echo "   Check: Admin → Customization → Blueprints → 'Kovati - RBAC groups' is successful"
echo "   Assign users from the Loadout Manager admin panel (Users tab)."
echo ""
echo "4. Enable MFA for the Administrator group:"
echo "   Admin → Groups → Administrator → Edit"
echo "   Add TOTP MFA policy"
echo ""
echo "5. Verify Caddy is serving the security configuration:"
echo "   docker ps --filter name=caddy"
echo "   curl -k https://localhost/.health   (should print OK)"
echo ""
echo "6. Test Forward Auth:"
echo "   curl -k https://webui.ai.local/ (should redirect to Authentik login)"
echo ""
echo "7. Harden Host Firewall:"
echo "   See \"Firewall Setup\" above and docs/runbooks/ufw-setup.md"
echo ""
echo "8. Run Security Audit:"
echo "   bash scripts/security-hardening-audit.sh"
echo ""
echo "9. Audit hardening options for existing services:"
echo "   - Add 'cap_drop: [ALL]' to reduce privileges"
echo "   - Add 'read_only: true' + tmpfs where possible"
echo "   - Add 'security_opt: [no-new-privileges:true]'"
echo "   - Add resource limits: mem_limit, cpus"
echo ""
echo "10. Document security exceptions:"
echo "    Services that need elevated privileges (Loadout, OpenHands, cAdvisor)"
echo "    should have explicit comments in compose files explaining why."
echo ""
print_database_notes
[[ ${#MANUAL[@]} -eq 0 ]] \
    || phase_warning "WARNING: not recreated, update by hand (see the phase's output): ${MANUAL[*]%%:*}"
