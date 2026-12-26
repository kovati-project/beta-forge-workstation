# TASK-071 — Validate UFW rules are in place and correctly scoped

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated
on the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #33

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| UFW not enabled, no default policy, no per-port scoping | Fixed in code; **needs a host check** | `8c417c4d` (`setup-ufw.sh`), #309 (#304), #453 (#449) | `scripts/setup-ufw.sh`: dry run by default, `--check`, `--docker-user` for Docker-published ports, refuses to lock out the operator; `scripts/tests/test-setup-ufw.sh`; `docs/runbooks/ufw-setup.md`. A read-only `--check` on the host (comment on #33, 2026-12-25) still found UFW inactive and no DOCKER-USER block. Applying it is in #75 |
| Prometheus 9091, Qdrant 6333/6334, Postgres 5432 reachable from the LAN | Fixed in code; **needs a host check** | #257 (#213) | bound to `127.0.0.1`: `docker/compose.monitoring.yml` 15, `docker/compose.storage.yml` 63-64 and 100 |
| Ollama 11434 | Fixed | `4e7ed633` (Ollama replaced by vLLM); vLLM on loopback in #257, #470 (#213) | no Ollama service in `docker/`; vLLM ports `127.0.0.1:` in `docker/compose.inference.yml` 50, 108, 200, 252, 410, 460 |
| Loadout-manager API 8800 reachable without a login | **Still open**: owner decision, `LOADOUT_REQUIRE_AUTH` still defaults to `false` | - | `docker/compose.loadout.yml` 16 publishes `8800:8800`; `docs/security-api-access.md` 17-30 |
| Other ports published on all interfaces (Open WebUI 3000, MinIO 9000/9001 and the rest) | **Needs a host check** | - | apps with their own login, e.g. `docker/compose.webui.yml` 19, `docker/compose.storage.yml` 28-29; UFW with `--docker-user` is what scopes them. The #33 comment lists the ports still open on the host checkout |
| Caddy's TLS listener broken (#50) | Fixed in code; **needs a host check** | `a5a82630` | see TASK-114 |
| SSH password authentication enabled | **Needs a host check** | - | an sshd setting the repo does not manage; `scripts/security-hardening-audit.sh` 350 (at `03746f0f`) and `scripts/validate-phase13.sh` 230 report it |

`scripts/tests/test-setup-ufw.sh` run for this re-check on Windows: 275 passed, 1 failed
("unreadable after.rules is reported"; the test makes a file unreadable, which Git Bash
cannot do). CI runs it on Linux.

---

## Original findings (history)

Written before the fixes above. Line numbers, counts and "defect" wording describe the
code and the host at that time.

**Result: FAIL** — UFW is **not enabled**. There are no rules to scope.

### Evidence

Direct check as `nestled`:

```
$ ufw status verbose
ERROR: You need to be root to run this script
```

`scripts/security-hardening-audit.sh`, which does have the necessary access,
reports plainly:

```
Host Firewall & BMC:
  ⊘ UFW firewall not enabled (sudo ufw enable)
  ⊘ SSH password auth still enabled (consider disabling)
```

### What this means

The Ph13 spec expects incoming `deny` by default with service ports reachable only
from the jumpbox. Neither half is in effect: with UFW disabled there is no default
policy and no per-port scoping, so **every listening port is reachable from anything
that can route to this host**.

That is a wide surface. The host is listening on:

```
22 53 80 443 3000 3001 3003 5000 5201 5432 5678 6333 6334 8000 8080 8081
8188 8190 8800 8888 8989 9000 9001 9080 9090 9091 9093 9099 9100 9400 9443 11434
```

Unauthenticated or weakly-authenticated services in that list include Prometheus
(9091), the loadout-manager API (8800), Qdrant (6333/6334), Ollama (11434) and
Postgres (5432).

This compounds #50: Caddy's TLS listener is broken, so the reverse proxy that was
meant to be the single guarded entry point serves nothing, while all the individual
service ports remain directly reachable. The intended architecture has forward-auth
in front; the actual posture has no gate at either layer.

Also flagged: **SSH password authentication is still enabled**, so the host accepts
password logins alongside keys.

### Not covered

Enabling UFW or adding rules is a state change on a read-only box, and getting the
scoping wrong would sever access to a machine reachable only over the LAN. Not
attempted.

### Verdict

Fails. This is the most exposed finding in the set — recommend prioritising it over
the cosmetic UI issues.
