# KOVATI OS — Component Spec 09
## Settings Panel
*Secrets · Network · Auth · Stack Management · Backups · Mode*

## Status as of 2026-12-25 (main 9d704f42)

Compared with `ui/src/` (router in `ui/src/App.jsx`, `ui/src/pages/Settings.jsx`, its components, `ui/src/utils/settingsAPI.js` and `ui/src/utils/adminAPI.js`) and the loadout-manager routes in `loadout-manager/api/`. Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written.

The biggest changes: user management moved to Admin > Users (#288), the jumpbox IP setting was removed (#218), the backup schedule is the host's systemd timer and cannot be edited from the UI, and Settings gained a Configuration panel (`ui/src/components/ConfigSection.jsx`) for `docker/.env` settings such as `KOVATI_OS_MODE`.

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 1. Purpose (appliance mode) | 0 | 1 | 0 | 0 |
| 2. Layout | 1 | 0 | 0 | 0 |
| 3. Secrets | 4 | 1 | 0 | 0 |
| 4. Network | 1 | 2 | 2 | 0 |
| 5. Auth | 3 | 3 | 3 | 0 |
| 6. Stack Management | 5 | 2 | 0 | 0 |
| 7. Backups | 4 | 0 | 2 | 0 |
| 8. Mode & Platform Section | 2 | 1 | 0 | 0 |
| 9. API Dependencies | 11 | 1 | 2 | 0 |
| 10. Appliance Mode Restrictions | 4 | 1 | 3 | 0 |
| **Total** | 35 | 12 | 12 | 0 |

Not built:
- Jumpbox IP edit and `PATCH /api/network {jumpbox_ip}`: removed on purpose (#218).
- WireGuard "Config" link or peer-config modal: no issue.
- Forward-auth summary in the Auth panel: no issue.
- Reset password and revoke sessions for a user (Admin > Users sets a password only when creating one): no issue.
- Backup "Browse" link and the schedule editor (`PATCH /api/backup/config` answers 501): no issue.
- Appliance mode on Admin > Users (read-only list, no add or remove): no issue.

---

> **Design spec, not the current API** (checked 2026-12-25):
> `/api/auth/users` was removed, the jumpbox IP setting is gone and
> the backup schedule cannot be changed through the API.
> See [Routes as built](10-backend-api.md#routes-as-built).

## 1. Purpose

The Settings panel is where the operator configures and maintains the platform infrastructure itself — not individual service behavior. It covers:

- Rotating secrets stored in `docker/.env`
- Network and WireGuard configuration
- Authentik SSO user management
- Docker image updates and rollback
- Backup scheduling and execution

In **appliance mode**, most of this panel is read-only. Controls that are restricted show a lock icon and "Managed by administrator" tooltip. **[Changed]** No lock icons: restricted controls are hidden, and the Secrets and Stack Management panels show a "managed by administrator" sentence instead, as does Configuration, which also shows an admin the mode so that it can be set back. The mode comes from `/status` (#284).

---

## 2. Layout

```
┌────────────────────────────────┐ ┌────────────────────────────┐
│ Secrets                        │ │ Network                    │
│ 14 keys · docker/.env          │ │ Jumpbox · WireGuard · Caddy│
├────────────────────────────────┤ └────────────────────────────┘
│                                │ ┌────────────────────────────┐
│                                │ │ Auth                       │
│                                │ │ Authentik SSO · Users      │
└────────────────────────────────┘ └────────────────────────────┘
┌─────────────────────────────────────────────────────────────────┐
│ Stack Management                                                │
│ Container images · updates · rollback                          │
├─────────────────────────────────────────────────────────────────┤
│ Backups                                                         │
│ Schedule · history · run now                                    │
├─────────────────────────────────────────────────────────────────┤
│ Mode & Platform (shown only in relevant contexts)               │
└─────────────────────────────────────────────────────────────────┘
```

Two-column top row (Secrets left, Network + Auth stacked right). Single-column below. **[Built]** `ui/src/pages/Settings.jsx`, with a Configuration panel added above Stack Management

---

## 3. Secrets

Source: `GET /api/secrets` — returns key **names only**, never values. **[Built]** `ui/src/components/SecretsSection.jsx`: key, Last Rotated (recorded since #580; "Not recorded" otherwise), Affects, Rotate; the first 8 keys show, with Show All for the rest

```
┌──────────────────────────────────────────────────────────────┐
│ Secrets                                    14 keys · .env    │
│                                                              │
│ Key Name             │ Last Rotated │ Affects               │ Rotate │
├──────────────────────────────────────────────────────────────┤
│ POSTGRES_PASSWORD     │ 60d ago      │ langfuse, n8n, dify  │ [Rotate]│
│ LANGFUSE_SECRET_KEY   │ 60d ago      │ langfuse             │ [Rotate]│
│ MINIO_SECRET_KEY      │ 60d ago      │ minio                │ [Rotate]│
│ AUTHENTIK_SECRET_KEY  │ 60d ago      │ authentik            │ [Rotate]│
│ N8N_ENCRYPTION_KEY    │ 60d ago      │ n8n                  │ [Rotate]│
│ DIFY_SECRET_KEY       │ 60d ago      │ dify                 │ [Rotate]│
│ LANGFUSE_SALT         │ 60d ago      │ langfuse             │ [Rotate]│
│ GRAFANA_ADMIN_PASS    │ 60d ago      │ grafana              │ [Rotate]│
│ ...                   │ ...          │ ...                  │ ...     │
└──────────────────────────────────────────────────────────────┘
│ + 6 more                    [Show All]                        │
└──────────────────────────────────────────────────────────────┘
```

**Value column:** Never shown. No "reveal" button exists. The backend never sends secret values to the frontend. **[Built]**

**Rotate action:** **[Changed]** confirmation, `POST /api/secrets/{key}/rotate`, services recreated, Last Rotated updated; the dialog does not list the services, and there is no live per-container progress, only a result that names any service that failed
1. Confirmation dialog: `"Rotate POSTGRES_PASSWORD? This will restart: langfuse, n8n, dify. These services will be briefly unavailable."`
2. `POST /api/secrets/{key}/rotate`
3. Backend: generates new value → writes to `docker/.env` → restarts affected containers
4. Show progress: which containers are restarting (inline list with spinners)
5. On completion: "Last Rotated" updates to "just now"

**Rotate All button** (at bottom, requires explicit confirmation with two-step dialog): **[Built]** confirmation, then type "rotate all" (`POST /api/secrets/rotate-all`)
- Step 1: `"Rotate all 14 secrets? All services will restart."`
- Step 2: type "rotate all" in text input to confirm

**Appliance mode:** Rotate buttons hidden (not just disabled). "Secrets managed by administrator" label in place of the table. **[Built]** only the sentence is shown, no keys (`ui/src/components/SecretsSection.jsx`)

---

## 4. Network

Source: `GET /api/network`.

```
┌──────────────────────────────────────────────────────────────┐
│ Network                                                      │
│                                                              │
│ Jumpbox IP      10.0.0.1                          [Edit]     │
│ WireGuard       ● connected · 2 peers             [Config ↗] │
│ Caddy Proxy     ● running                         [Config ↗] │
│ Management IF   eth1 · 192.168.1.100 (1GbE)                 │
│ Data IF         eth0 · 10.0.0.5 (10GbE)                     │
│ Mode            [workstation]                                │
└──────────────────────────────────────────────────────────────┘
```
**[Changed]** `ui/src/components/NetworkSection.jsx` shows WireGuard, Caddy, the interfaces as seen from inside the loadout-manager container, and the mode. No jumpbox IP and no Config links; it is read-only, with a Refresh button.

**Jumpbox IP edit:** **[Not built]** the `JUMPBOX_IP` setting was removed because nothing read it (#218); `PATCH /api/network` changes nothing
- Click "Edit" → field becomes editable (text input, pre-filled with current value)
- Shows: "Save" + "Cancel" buttons
- `PATCH /api/network {jumpbox_ip: "10.0.0.1"}`
- Caddy restarts automatically after save

**WireGuard status:** **[Built]** green connected, red not connected, gray unknown with the reason
- `● connected · N peers` → green dot
- `○ disconnected` → red dot
- "Config ↗" opens WireGuard admin (if a web UI is available) or shows the peer config in a modal **[Not built]** no issue

**Mode field:** **[Changed]** read-only badge here; the mode is changed as `KOVATI_OS_MODE` in Settings > Configuration (`PATCH /api/config/KOVATI_OS_MODE`)
- `[workstation]` — editable toggle in workstation mode
- `[appliance]` — read-only if set by boot configuration

---

## 5. Auth

Source: `GET /api/auth/status` + `GET /api/auth/users`. **[Changed]** Settings > Auth reads only `GET /api/auth/status`; users are on Admin > Users (`GET /api/admin/users`), the one user-management screen (#288)

```
┌──────────────────────────────────────────────────────────────┐
│ Auth                                                         │
│                                                              │
│ Authentik SSO   ● running :9080 / :9443           [Open ↗]  │
│ Forward Auth    enabled: open-webui, n8n                     │
│                                                              │
│ Users                                  [+ Add User]         │
│ Username     │ Email              │ Last Login │ Role │ Act  │
│ kasemo       │ k@example.com      │ 2h ago     │ admin│ [▼]  │
│ devuser      │ dev@example.com    │ 3d ago     │ user │ [▼]  │
└──────────────────────────────────────────────────────────────┘
```
**[Not built]** The "Forward Auth enabled: ..." line: no issue.

**[Changed]** The users table is on Admin > Users (`ui/src/components/admin/UsersSection.jsx` and `UsersTable.jsx`; page: `ui/src/components/AdminPanel.jsx`, #288); Settings > Auth links there.

**"Open ↗"** → opens Authentik admin UI (`:9080`) in new tab. **[Built]** `ui/src/components/AuthSection.jsx`, using the service's address for this browser, not a fixed port

**"+ Add User"** → opens Authentik admin in new tab to the user creation flow. (The full Authentik admin is the source of truth for user management; KOVATI OS does not replicate its entire interface.) **[Changed]** Admin > Users creates the user itself through `POST /api/admin/users` (username, email, password, groups)

**User row actions dropdown `[▼]`:**
- Promote to admin / Demote to user **[Built]** Admin > Users (the last active admin cannot be demoted)
- Reset password (opens Authentik admin to that user) **[Not built]** no issue
- Revoke all sessions **[Not built]** no issue
- Delete user **[Built]** Admin > Users; not offered for Authentik service accounts (#607)

**Forward Auth toggle** (per service): not shown here — managed in Expose panel (external access) and Authentik directly.

---

## 6. Stack Management

Source: `GET /api/stack/images` — returns current image digest per container. **[Built]** `ui/src/components/StackManagementSection.jsx`

```
┌──────────────────────────────────────────────────────────────┐
│ Stack Management                                             │
│                                                              │
│ [Update All Services]           Last update: 3d ago · all ✓ │
│                                                              │
│ Service       │ Image                    │ Digest     │ Act  │
├──────────────────────────────────────────────────────────────┤
│ vllm-pair-a   │ vllm/vllm-openai:v0.9.1  │ a1b2...f3d4│[RB] │
│ ollama        │ ollama/ollama:0.6.8       │ c5d6...e7f8│[RB] │
│ open-webui    │ ghcr.io/open-webui:main   │ 9a0b...1c2d│[RB] │
│ n8n           │ n8nio/n8n:1.42.0          │ 3e4f...5a6b│[RB] │
│ ...           │ ...                       │ ...        │ [RB]│
└──────────────────────────────────────────────────────────────┘
```

**"Update All Services" button:** **[Built]** confirmation, `POST /api/stack/update`, lines streamed below the button
1. Confirmation: `"Pull latest images and restart all services? Brief downtime per service."`
2. `POST /api/stack/update`
3. Backend runs `docker compose pull` then rolling restart **[Changed]** after the pull it recreates only running services whose image changed; GPU and loadout services are skipped (switch the loadout again for those), databases are only reported, and Authentik and Caddy go last (`loadout-manager/api/stack.py`)
4. Live progress per service shown in a log panel below the button (SSE stream from update script)

**Update progress display:** **[Changed]** the stream's text lines; no per-image byte progress bar
```
Updating: vllm-pair-a...
  Pulling image: 2.1 GB / 4.3 GB [████████░░░░░░░░░]
  ✓ Pulled new image sha256:a1b2...
  Restarting container... ✓ Running (2.1s)
Updating: ollama...
```

**Rollback `[RB]` button:** **[Built]** shown only with a `previous_digest`, with confirmation and progress lines
- Shown only if a previous image digest is stored
- `POST /api/stack/rollback/{service}` — re-pulls the previous pinned digest and restarts
- Confirmation: `"Roll back {service} to {previous_digest}?"`

**Image digest display:** Truncated to first 8 chars + last 4. Full digest on hover tooltip. **[Built]**

**Appliance mode:** "Update All" button replaced with: "Updates managed via validated stack snapshots. Contact your administrator." Rollback button hidden. **[Built]** (the whole panel is replaced by that sentence)

---

## 7. Backups

Source: `GET /api/backup/history` + `GET /api/backup/config`. **[Built]** `ui/src/components/BackupsSection.jsx`: last backup, schedule (with where it comes from), destination

```
┌──────────────────────────────────────────────────────────────┐
│ Backups                                                      │
│                                                              │
│ Last backup: 2026-06-05 06:00 · 42 GB · ✓ success           │
│ Schedule:    0 6 * * *                    [Edit Schedule]    │
│ Destination: /data/backups/               [Browse ↗]        │
│                                                              │
│ [Run Backup Now]                                             │
│                                                              │
│ History:                                                     │
│ Date                │ Size   │ Status  │ Act                  │
│ 2026-06-05 06:00    │ 42 GB  │ ✓ ok    │ [Delete]            │
│ 2026-06-04 06:00    │ 41 GB  │ ✓ ok    │ [Delete]            │
│ 2026-06-03 06:00    │ 43 GB  │ ✗ fail  │ [Delete] [Retry]    │
│ ...                 │ ...    │ ...     │ [Delete]            │
│ (Last 10 entries)                                            │
└──────────────────────────────────────────────────────────────┘
```
**[Not built]** "Browse" for the destination: no issue.

**[Changed]** The history shows 10 runs and "Show more" lists older ones, 10 at a time (`GET /api/backup/history?n=`, up to 1000).

**"Edit Schedule":** Opens an inline cron editor: **[Not built]** The schedule is the host's systemd timer: `GET /api/backup/config` reports `schedule_editable: false`, and `PATCH /api/backup/config` answers 501 (fb3175ec). The UI has no editor; it says how to change the timer on the host. No issue.
```
[0] [6] [*] [*] [*]  → daily at 06:00
min  hr  dom  mon  dow
[Save Schedule]
```
`PATCH /api/backup/config {schedule: "0 6 * * *"}`.

**"Run Backup Now":** **[Built]** runs `scripts/backup.sh` through `POST /api/backup/run` and shows its output lines (`ui/src/components/BackupRunOutput.jsx`)
1. `POST /api/backup/run`
2. Button becomes "Backup running… [spinner]"
3. Progress shown inline: `Archiving /data/models/ (10.1 TB)… ████░░░░░░`
4. On completion: history table updates, button reverts

**Failed backup row:** Shows `✗ fail` in `--red`, with optional "[Retry]" button. **[Built]**

**Delete backup:** Removes the archive from `/data/backups/`. Confirmation required. **[Built]**

---

## 8. Mode & Platform Section

Shown only in specific conditions.

**First-Boot Wizard (distro / appliance mode only):**

```
┌──────────────────────────────────────────────────────────────┐
│ Platform Setup                                               │
│                                                              │
│ First-boot wizard: ✓ Completed 2026-06-01 14:22             │
│                                                              │
│ Hardware detected: 4× RTX A5500 · NVLink A(0↔3) B(1↔2)     │
│ Profile assigned: dual-stack                                 │
│ Secrets: generated                                           │
│ Network: configured                                          │
│ Stack: provisioned                                           │
│                                                              │
│ [Re-run First-Boot Wizard]  ← requires admin confirmation    │
└──────────────────────────────────────────────────────────────┘
```
**[Changed]** `ui/src/components/PlatformSetupSection.jsx` is always shown and says only whether setup is complete, what decided it and where the completion marker is; no completion time, hardware, profile, secrets, network or stack summary.

**[Built]** Re-run First-Boot Wizard, after a confirmation that says what it does (`DELETE /api/setup/completion-flag`).

**Appliance mode:** "Re-run" button hidden. **[Built]**

---

## 9. API Dependencies

| Data | Endpoint | Method | Notes |
|------|----------|--------|-------|
| Secret key names | `GET /api/secrets` | GET | Names only **[Built]** |
| Rotate secret | `POST /api/secrets/{key}/rotate` | POST | Restarts affected containers **[Built]** |
| Network config | `GET /api/network` | GET | IPs, WireGuard, Caddy **[Built]** |
| Update jumpbox IP | `PATCH /api/network` | PATCH | Triggers Caddy reload **[Not built]** setting removed (#218) |
| Auth status | `GET /api/auth/status` | GET | Authentik running/stopped **[Built]** |
| User list | `GET /api/auth/users` | GET | From Authentik API **[Changed]** `GET /api/admin/users` (#288) |
| Stack images | `GET /api/stack/images` | GET | Current + previous digests **[Built]** |
| Update all | `POST /api/stack/update` | POST | SSE progress stream **[Built]** |
| Rollback service | `POST /api/stack/rollback/{name}` | POST | **[Built]** |
| Backup config | `GET /api/backup/config` | GET | Schedule + destination **[Built]** |
| Update schedule | `PATCH /api/backup/config` | PATCH | **[Not built]** answers 501 |
| Backup history | `GET /api/backup/history` | GET | Last 10, older ones with `n` **[Built]** |
| Run backup | `POST /api/backup/run` | POST | **[Built]** |
| Delete backup | `DELETE /api/backup/{id}` | DELETE | **[Built]** |

---

## 10. Appliance Mode Restrictions Summary

| Feature | Workstation | Appliance |
|---------|------------|---------|
| Rotate secrets | ✓ | ✗ hidden **[Built]** |
| Edit jumpbox IP | ✓ | ✗ read-only **[Not built]** setting removed (#218) |
| Update all services | ✓ | ✗ locked to validated snapshots **[Built]** hidden, with a sentence; no snapshot mechanism |
| Rollback individual service | ✓ | ✗ hidden **[Built]** |
| Edit backup schedule | ✓ | ✗ read-only **[Changed]** read-only in both modes |
| Re-run first-boot wizard | ✓ (with confirm) | ✗ hidden **[Built]** |
| View user list | ✓ | ✓ (read-only) **[Not built]** Admin > Users does not look at the mode |
| Add/remove users | ✓ (via Authentik ↗) | ✗ **[Not built]** Admin > Users does not look at the mode |
