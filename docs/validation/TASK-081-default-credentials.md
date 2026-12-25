# TASK-081 — Validate all default credentials have been changed

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated
on the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #35

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| `.env` missing on the deployed host | **Needs a host check** | audit check corrected in #344 (#291) | the audit looked for `.env` in the repo root; secrets live in `docker/.env`, which it now checks, with mode 600 (`scripts/security-hardening-audit.sh` 315-325 at `03746f0f`). `scripts/init-secrets.sh` writes it |
| `.env not in .gitignore` warning | Fixed | #344 (#291) | `.gitignore` 2 lists `docker/.env`; the audit checks it with `git check-ignore` (327-333) |
| "No Docker secrets found" | Fixed (check removed) | #344 (#291) | plain compose, not Swarm; secrets are in `docker/.env` (audit 312-313) |
| `f486145` and `39990e4` not on the host (#44) | **Needs a host check** | - | both are on main; #44 is closed. Whether the host checkout has them is a host question |
| Live credentials per service not enumerated | **Needs a host check** | - | needs `docker exec` or reading secrets; rotating the leaked passwords is in #75 |

Grafana, the one default probed, has no default in compose any more:
`GF_SECURITY_ADMIN_PASSWORD=${GF_ADMIN_PASSWORD:-}` and the container refuses to start when it
is empty (`docker/compose.monitoring.yml` 72, 89). The hardcoded-secret check (audit 64-158 at `03746f0f`) always failed, even on a clean
checkout, until #605 (merged 2026-12-25) narrowed it to compose and config files and made it
fail only on real hits or unreadable files.

---

## Original findings (history)

Written before the fixes above. Line numbers, counts and "defect" wording describe the
code and the host at that time.

**Result: MIXED** — one default is confirmed changed, no hardcoded secrets remain in
compose, but the deployed host has **no `.env` file at all**.

### Confirmed changed

Grafana rejects the documented default:

```
$ curl -u admin:changeme http://localhost:3001/api/datasources
{"message":"Invalid username or password","messageId":"password-auth.failed","statusCode":401}
```

### Confirmed clean

`scripts/security-hardening-audit.sh`:

```
✓ No obvious hardcoded secrets in compose files
```

Consistent with `f486145` (MinIO password removed) and `39990e4` (SearXNG secret
rotated) — though note both of those commits are **absent from the deployed copy**
(see #44): the host is at `9ffd774`.

### The problem

```
Secrets Management:
  ⊘ No Docker secrets found
  ⊘ .env file missing (needed for Authentik POSTGRES_PASSWORD, etc)
  ⊘ .env not in .gitignore (secrets at risk!)
```

**`.env` is missing on the deployed host.** Services currently running received their
environment at start time and are unaffected, but any `docker compose up` from this
checkout will fall back to compose defaults or fail outright. `scripts/init-secrets.sh`
— which generates the strong random values the issue describes — has evidently not
been run here, or its output was not retained.

The `.env not in .gitignore` warning deserves checking against the real repo rather
than the stale deployment, since a missing file cannot leak.

### Not covered

Enumerating live credentials per service requires either `docker exec` (not available
— `nestled` is not in the `docker` group) or reading secrets, which is out of scope
for a read-only audit. Only Grafana was directly probed, because the issue named its
default explicitly.

### Verdict

Mixed. Grafana is good and compose is clean, but the missing `.env` means the secret
material on this host is not reproducible from the repo. Resolve alongside the stale
deployment in #44.
