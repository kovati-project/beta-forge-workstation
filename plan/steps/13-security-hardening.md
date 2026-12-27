# Phase 13 — Security Hardening
[← Voice I/O](12-voice-io.md) | [Next: Operations Runbook →](14-operations-runbook.md)

---

## Objective
Harden the full stack for production use: replace basic auth with a proper IdP, enforce mTLS between services where practical, lock down the BMC, segment the network, audit Docker configurations, and establish secrets management.

---

## Threat Model

Given the workstation's role:
- **External perimeter:** Jumpbox is the only ingress; workstation has no direct external exposure
- **Internal threats:** Misconfigured services exposing APIs without auth; over-privileged containers
- **Data risks:** Model weights, training data, and checkpoints are high-value; API keys and credentials in compose files
- **BMC risk:** Out-of-band management port is a full hardware takeover if compromised

---

## Step 1 — Replace Basic Auth with Authentik

Authentik is a self-hosted IdP providing SSO, MFA, OAuth2/OIDC, and LDAP. Replaces Caddy's basic auth with proper identity management.

Use the repo's `docker/compose.auth.yml`. Do not download the upstream compose file over it.

The secrets are in `docker/.env`, which `scripts/init-secrets.sh` writes. Then deploy:

```bash
cd ~/share/src/beta-workstation && bash scripts/deploy-phase13.sh
# Access at http://10.10.10.2:9080/if/flow/initial-setup/
# Create admin account, then configure:
```

**Set up Authentik:**
1. Forward auth: one proxy provider in domain mode, one application, selected in the embedded outpost. No OAuth2 provider per app. Steps: [phase 13 guide, step 6](../deployment/phase13-security-hardening.md)
2. Login address: [authentik-https runbook](../../docs/runbooks/authentik-https.md)
3. Create groups: `admins`, `users`, `readonly`
4. Enable MFA: TOTP required for admin group

**Update Caddy to use Authentik forward auth:**

```caddy
ai.local {
    tls internal

    # Forward auth to Authentik
    forward_auth authentik:9000 {
        uri /outpost.goauthentik.io/auth/caddy
        copy_headers X-Authentik-Username X-Authentik-Groups X-Authentik-Email
        trusted_proxies private_ranges
    }

    handle /webui/* {
        uri strip_prefix /webui
        reverse_proxy 10.10.10.2:3000
    }
    # ... rest of routes
}
```

---

## Step 2 — Secrets Management

The secrets are in `docker/.env` (mode `600`), which the compose files read. `scripts/init-secrets.sh` writes it on a fresh install; do not run that on an installed host to change one secret. To rotate, use Settings > Secrets in the UI ([rotate-postgres-passwords.md](../../docs/runbooks/rotate-postgres-passwords.md)).

No Docker secrets or Vault are set up, and nothing reads them.

---

## Step 3 — Networks

There are no networks to create by hand. The compose files and deploy scripts set them up:

| Network | Created by | Used by |
| ------- | ---------- | ------- |
| `ai-workstation` | the deploy scripts, when missing | the service stacks |
| `ai-loadout` | `docker/compose.loadout.yml` | Loadout Manager, Caddy |
| `ai-auth` | `docker/compose.auth.yml` | Authentik server and worker, Caddy |
| `ai-auth-backend` (internal) | `docker/compose.auth.yml` | Authentik and its Postgres and Redis |
| `dify-internal`, `dify-backend` (internal) | `docker/compose.agentic.yml` | Dify |

Segmentation per service tier is not in place: the service stacks share `ai-workstation` (#68).

---

## Step 4 — Docker Security Hardening

Audit all compose files for these issues:

```bash
# Run Docker Bench Security
docker run --rm --net host --pid host --userns host --cap-add audit_control \
  -e DOCKER_CONTENT_TRUST=$DOCKER_CONTENT_TRUST \
  -v /etc:/etc:ro \
  -v /usr/bin/containerd:/usr/bin/containerd:ro \
  -v /usr/bin/runc:/usr/bin/runc:ro \
  -v /usr/lib/systemd:/usr/lib/systemd:ro \
  -v /var/lib:/var/lib:ro \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  --label docker_bench_security \
  docker/docker-bench-security
```

**Fix list — apply to all compose files:**

```yaml
services:
  my-service:
    # Drop all capabilities, add only what's needed
    cap_drop:
      - ALL
    cap_add:
      - NET_BIND_SERVICE    # only if binding to port <1024
    
    # Read-only root filesystem where possible
    read_only: true
    tmpfs:
      - /tmp
    
    # No privilege escalation
    security_opt:
      - no-new-privileges:true
    
    # Non-root user
    user: "1000:1000"
    
    # Resource limits
    mem_limit: 8g
    cpus: 4.0
```

**Exceptions (require elevated privileges):**
- DCGM exporter: needs `SYS_ADMIN`
- Loadout Manager: needs Docker socket
- OpenHands: needs Docker socket for sandboxes
- cAdvisor: needs `privileged: true`

Document each exception explicitly in compose comments.

---

## Step 5 — BMC Hardening (M12SWA-TF IPMI)

```bash
# Access BMC web UI at its management IP and change the password immediately.
# Supermicro factory user: ADMIN (upper case, case-sensitive). Boards from about
# 2020 on, including the M12SWA-TF, ship with a unique password on a label on the
# board or chassis; older ones use ADMIN. Check the board label and manual.

# Via ipmitool from jumpbox. -a prompts for the login password, so it does not
# end up in shell history or the process list.
# 1. Look up the admin account's user id. It is often 2 (id 1 is often the
#    anonymous/NULL user), but do not assume: read it from the list.
ipmitool -I lanplus -H <bmc-ip> -U ADMIN -a user list 1
#    Set the new password. Without a password argument ipmitool prompts for it.
#    Use 16 characters or fewer: some IPMI tools and BMCs do not accept more.
ipmitool -I lanplus -H <bmc-ip> -U ADMIN -a user set password <user-id>

# 2. Disable IPMI cipher suite 0 (no-auth vulnerability).
#    Read the current settings. "RMCP+ Cipher Suites" lists suite ids, and the
#    Nth character of "Cipher Suite Priv Max" belongs to the Nth id in that list,
#    not to suite number N (X = disabled). The channel is often 1; check your
#    board's manual.
ipmitool -I lanplus -H <bmc-ip> -U ADMIN -a lan print <channel>
#    Many BMCs (Supermicro included) do not list suite 0 at all: then there is
#    nothing to change. If 0 is listed, put X at its position only.
#
#    Before changing anything, note the current string, and keep the suite your
#    own client connects with enabled or you lose IPMI-over-LAN access. To test
#    that your client can use suite 17 (HMAC-SHA256 with AES-128-CBC):
ipmitool -I lanplus -C 17 -H <bmc-ip> -U ADMIN -a lan print <channel>
#    Recovery if locked out: run "sudo ipmitool lan set <channel> cipher_privs
#    <old-string>" on the workstation itself (in-band), or use the BMC web UI.
#    In-band needs ipmitool installed there and the kernel modules loaded:
#    "sudo modprobe ipmi_si" and "sudo modprobe ipmi_devintf" (an SSIF BMC may
#    need ipmi_ssif instead of ipmi_si).
#
#    The new string must be exactly 15 characters. Start from the current value
#    and copy the other characters, including the trailing ones, unchanged.
ipmitool -I lanplus -H <bmc-ip> -U ADMIN -a lan set <channel> cipher_privs <privlist>
#    Verify. BMC vendors differ: if the string did not change, check your
#    board's manual.
ipmitool -I lanplus -H <bmc-ip> -U ADMIN -a lan print <channel>

# 3. To enable only the suites you need, set the others to X the same way, with
#    the same precautions.
# Disable unused BMC services in web UI:
#   - Disable Telnet
#   - Disable IKVM if not needed
#   - Enable only HTTPS for web UI (disable HTTP)
#   - Restrict IPMI LAN access to management VLAN IP range

# Do not clear the event log (`ipmitool ... sel clear`): that erases the audit history.
```

**Network isolation for BMC:**
- BMC/IPMI port should be on a dedicated management VLAN
- Only the jumpbox (or a dedicated management host) should route to the BMC network
- Never expose BMC to the general LAN or internet

---

## Step 6 — Host Firewall

Use `scripts/setup-ufw.sh` ([runbook](../../docs/runbooks/ufw-setup.md)). Do not
type `ufw default deny incoming` / `ufw enable` by hand: with the wrong source
network that cuts off SSH, and UFW alone does not filter Docker's published ports.
The script allows SSH from your management network first and refuses to apply when
your own SSH client is outside it.

```bash
# Keep a second SSH session (and console/BMC access) open.
bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user            # dry run
sudo bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user --apply
sudo bash scripts/setup-ufw.sh --check --allow-from <your management CIDR>
```

Default deny also blocks host services the script has no rule for (file sharing:
SMB, NFS, ...): `ufw allow` those before `--apply`.

---

## Step 7 — Audit Logging

Docker log rotation is set up by phase 02: `scripts/deploy-phase02.sh` adds the `json-file` driver, `max-size` 100m and `max-file` 3 to `/etc/docker/daemon.json`. It keeps what the file already sets, saves the previous version next to it, and restarts Docker when something was missing. A container keeps the log settings it was created with, so an older one gets the limit only when it is created again; `validate-phase13.sh` and `security-hardening-audit.sh` name the containers without one. Do not append to that file by hand: a second JSON object makes it invalid, and Docker then fails on its next restart.

```bash
# Enable auditd for system-level events
sudo apt install -y auditd
sudo auditctl -w /var/run/docker.sock -p rwa -k docker_socket
sudo auditctl -w /data/models -p r -k model_access
sudo auditctl -w /etc/docker -p rwa -k docker_config

# Forward logs to a SIEM if available (Graylog, Splunk, Elastic)
# For local audit: ausearch -k docker_socket
```

---

## Step 8 — TLS for Internal Services

Even within the internal network, encrypt service-to-service traffic:

```bash
# Generate local CA and certs with Caddy PKI
# Caddy automatically creates a local CA when `tls internal` is used
# Export the CA cert for clients:
caddy trust

# For Docker inter-service TLS (optional, higher security):
# Use Caddy as a local CA, issue certs to each service,
# configure mutual TLS between high-value service pairs
# (e.g., Loadout Manager ↔ Docker daemon)
```

---

## Validation Checklist

- [ ] Authentik running, SSO working for Open WebUI
- [ ] MFA enforced for admin accounts
- [ ] All hardcoded passwords removed from compose files, replaced with secrets
- [ ] Docker Bench Security score improved (address all HIGH findings)
- [ ] Network segmentation applied — services only on their required networks
- [ ] BMC password changed from default, HTTP disabled, cipher 0 disabled
- [ ] Host UFW enabled, only jumpbox IP can reach service ports
- [ ] Auditd logging Docker socket access
- [ ] No service running as root unless explicitly documented
- [ ] `docker ps --format "{{.Names}}: {{.Status}}"` — all services healthy

---

## Notes
- Security is a process, not a state — revisit this phase quarterly
- The Docker socket mounts on Loadout Manager and OpenHands are inherently privileged; accept this risk consciously or implement a Docker socket proxy (Tecnativa/docker-socket-proxy) to restrict allowed API calls
- Authentik's forward auth adds ~5-10ms per request — negligible for this workload
- Keep the BMC on a completely separate physical network segment if possible; if your managed switch supports it, put the BMC port in its own VLAN with no routing to the AI service network
