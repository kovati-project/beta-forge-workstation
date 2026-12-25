#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 13 deployment: Security Hardening Stack
# Deploys Authentik IdP, configures network segmentation, secrets management

set -e

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"   # container_running
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"    # wait_for_url (#291)
# shellcheck source=lib/authentik-upgrade.sh
source "$REPO_ROOT/scripts/lib/authentik-upgrade.sh"  # unfinished-upgrade marker (#290)
AUTHENTIK_TIMEOUT="${PHASE13_AUTHENTIK_TIMEOUT:-300}"

# Paths are built from REPO_ROOT, not the caller's cwd: this script is run from
# deploy-all.sh, systemd and by hand from anywhere (#134).
ENV_FILE="$REPO_ROOT/docker/.env"
AUTH_COMPOSE="$REPO_ROOT/docker/compose.auth.yml"
CADDY_COMPOSE="$REPO_ROOT/docker/compose.caddy.yml"

echo "=== Phase 13: Security Hardening ==="
echo ""

# Verify dependencies
echo "Checking dependencies..."

if [[ ! -f "$ENV_FILE" ]]; then
    echo "ERROR: docker/.env not found — run init-secrets.sh first"
    exit 1
fi
echo "✓ docker/.env present"
echo ""

# An unfinished scripts/upgrade-authentik.sh step: `compose up` below would
# recreate authentik on docker/.env's AUTHENTIK_TAG, an older release than the
# database may already be migrated to (#290). Refuse before touching anything.
AK_UPGRADE_MARKER=$(authentik_upgrade_marker "$ENV_FILE")
if [ -n "$AK_UPGRADE_MARKER" ]; then
    while IFS= read -r line; do echo "ERROR: $line" >&2; done < <(authentik_upgrade_help "$AK_UPGRADE_MARKER")
    echo "ERROR: Phase 13 stopped before starting the Authentik stack." >&2
    exit 1
fi

# Create Authentik storage directories
echo "Creating Authentik storage..."
sudo mkdir -p /data/authentik/{postgres,redis,media,custom-templates}
# Not recursive: /data/authentik/postgres is PGDATA, which PostgreSQL keeps at 0700
# (it refuses to start on a group/world-readable data directory) (#291).
sudo chmod 755 /data/authentik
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
docker compose -f "$AUTH_COMPOSE" up -d
echo "✓ Authentik services starting"
echo ""

# Wait for Authentik to initialize (the first start runs its database migrations)
echo "Waiting for Authentik to initialize (up to ${AUTHENTIK_TIMEOUT}s)..."
if wait_for_url http://localhost:9080/-/health/live/ "$AUTHENTIK_TIMEOUT" 5; then
    echo "✓ Authentik ready"
else
    echo "ERROR: Authentik is not answering on :9080 after ${AUTHENTIK_TIMEOUT}s — check: docker logs authentik"
    exit 1
fi
echo ""

# Verify Authentik database
AUTH_DOWN=0
for _c in authentik-postgres authentik-redis authentik-worker; do
    if container_running "$_c"; then
        echo "✓ $_c running"
    else
        echo "✗ $_c not running — check: docker logs $_c"
        AUTH_DOWN=1
    fi
done
if [ "$AUTH_DOWN" -eq 1 ]; then
    echo "ERROR: the Authentik stack is not fully running"
    exit 1
fi
echo ""

# Caddy forward auth config (Phase 01 — optional)
# Deploys configs/caddy/Caddyfile.security to /data/caddy/Caddyfile, which is the
# path docker/compose.caddy.yml bind-mounts (see issue #62).
CADDY_SRC="$REPO_ROOT/configs/caddy/Caddyfile.security"
CADDY_DEST="/data/caddy/Caddyfile"
CADDY_CHANGED=0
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
    if docker image inspect caddy:2.11.9-alpine &> /dev/null; then
        if docker run --rm -v "$CADDY_SRC:/etc/caddy/Caddyfile:ro" caddy:2.11.9-alpine             caddy validate --config /etc/caddy/Caddyfile > /dev/null 2>&1; then
            echo "✓ Caddyfile.security validates"
        else
            echo "ERROR: Caddyfile.security failed 'caddy validate' — not deploying"
            exit 1
        fi
    else
        echo "NOTE: caddy:2.11.9-alpine image not present locally — skipping Caddyfile validation"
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
        CADDY_CHANGED=1
        echo "✓ Caddyfile deployed to $CADDY_DEST"
    fi

    # Start (or refresh) Caddy. compose.caddy.yml joins the ai-auth network that
    # the Authentik stack above just created. Non-fatal: Authentik is the core of
    # this phase and a 80/443 port clash should not abort the deploy.
    if [ -f "$CADDY_COMPOSE" ]; then
        CADDY_WAS_RUNNING=""
        if container_running caddy; then
            CADDY_WAS_RUNNING=1
        fi
        # Non-fatal like the rest of this step: a running `caddy` from another
        # compose project is reported (remove_orphan explains it) and left alone,
        # instead of aborting the phase under `set -e` after Authentik started.
        if remove_orphan caddy ai-caddy; then
            if docker compose -f "$CADDY_COMPOSE" up -d; then
                echo "✓ Caddy started"
                if [ -n "$CADDY_WAS_RUNNING" ] && [ "$CADDY_CHANGED" -eq 1 ]; then
                    if docker exec caddy caddy reload --config /etc/caddy/Caddyfile > /dev/null 2>&1; then
                        echo "✓ Caddy configuration reloaded"
                    else
                        echo "⚠ Caddy reload failed — run: docker restart caddy"
                    fi
                fi
            else
                echo "⚠ Caddy failed to start — check: docker logs caddy"
            fi
        else
            echo "⚠ Caddy not (re)started: a running container named caddy belongs to another compose project (see above)."
            echo "  Stop it yourself and re-run, or REMOVE_ORPHAN_FORCE=1 bash scripts/deploy-phase13.sh to replace it."
        fi
    else
        echo "NOTE: docker/compose.caddy.yml not found — Caddyfile deployed but Caddy not started"
    fi
else
    echo "NOTE: Caddyfile.security not found — Caddy (Phase 01) not yet deployed, skipping"
fi
echo ""

# Generate Caddy CA for internal TLS
echo "Generating internal TLS certificates..."
if command -v caddy &> /dev/null; then
    caddy trust 2>/dev/null || true
    echo "✓ Local Caddy CA certificate generated"
else
    echo "⚠ Caddy not in PATH (will be available in Docker)"
fi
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
echo "3. Configure Authentik applications (manual):"
echo "   Visit http://${WORKSTATION_HOST}:9080/if/flow/initial-setup/"
echo ""

# Firewall: scripts/setup-ufw.sh adds the SSH allow rules before it enables UFW
# (no lockout), and is a dry run unless --apply is given.
echo "Firewall Setup:"
echo ""
echo "  bash scripts/setup-ufw.sh --allow-from <your management CIDR>            # dry run: prints the rules"
echo "  sudo bash scripts/setup-ufw.sh --allow-from <your management CIDR> --apply"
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
echo "2. Configure Applications in Authentik:"
echo "   Admin → Applications → Create:"
echo "   - Open WebUI (OAuth2/OIDC, launch URL: https://ai.local/webui)"
echo "   - Grafana (OAuth2/OIDC, launch URL: https://ai.local/grafana)"
echo "   - n8n (OAuth2/OIDC, launch URL: https://ai.local/n8n)"
echo "   - JupyterLab (OAuth2/OIDC, launch URL: https://ai.local/jupyter)"
echo "   - Loadout Manager (OAuth2/OIDC)"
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
echo "   curl https://ai.local/webui (should redirect to Authentik login)"
echo ""
echo "7. Harden Host Firewall:"
echo "   bash scripts/validate-phase13.sh  (includes UFW configuration)"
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
