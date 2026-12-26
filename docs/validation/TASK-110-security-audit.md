# TASK-110 — Run Docker Bench Security and document findings

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated
on the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #42

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| 20 containers may run as root | Partly fixed; **still open** for the rest (#68) | #97, #358 (#68); vLLM and InvokeAI in draft PR #372, not merged | per service in TASK-111 |
| No `cap_drop: ALL` | Partly fixed; **still open** (#68) | #97, #358; vLLM and InvokeAI in draft PR #372, not merged | Set on every other service. **Neither**: the 8 vLLM services in `docker/compose.inference.yml` (`vllm-pair-a`, `vllm-pair-b`, `vllm-4gpu`, `vllm-embed`, `vllm-huihui`, `vllm-huihui-fp8`, `vllm-huihui-coder`, `vllm-huihui-coder-fp8`; no comment says why). **`no-new-privileges` but no `cap_drop`**: whisper, ComfyUI, InvokeAI, Kohya, Axolotl, Unsloth, Label Studio, JupyterLab (`TODO(#68)`) and Piper ("not yet (#68)"). **Neither, with a documented reason**: loadout-manager, OpenHands, dify-sandbox, dcgm-exporter, cAdvisor |
| No `no-new-privileges` | Partly fixed; **still open** (#68) | #97, #358; draft PR #372 for vLLM | missing on the 8 vLLM services and on the five with a documented reason (see the `cap_drop` row) |
| No read-only root filesystem | **Still open** (no issue) | - | 5 services: `docker/compose.agentic.yml` (4), `docker/compose.voice.yml` (1); the audit wants more than 5 |
| Five of six networks missing | Audit check fixed; per-tier segmentation **still open** (#68) | #596 (check), #358 (internal `ai-auth-backend`) | audit checks the four networks compose defines and warns about the shared `ai-workstation` (`scripts/security-hardening-audit.sh` 304 at `03746f0f`); `scripts/tests/test-phase13-networks.sh` |
| Secrets: no Docker secrets, `.env` missing, not gitignored | Fixed in the audit; `docker/.env` on the host **needs a host check** | #344 (#291) | see TASK-081 |
| UFW off, SSH password auth | **Needs a host check** | `8c417c4d`, #453 | see TASK-071; applying UFW is #75 |
| Manual checklist (BMC, rotation, forward-auth, audit logging) | **Needs a host check** | - | human tasks; rotation in #75, forward-auth in #50 |

---

## Original findings (history)

Written before the fixes above. Line numbers, counts and "defect" wording describe the
code and the host at that time.

**Result: RAN** — 2 automated checks pass, 12 flag warnings.

### Correction confirmed

The issue's correction is accurate: this repo does not use a generic
`docker/docker-bench-security` container. The checked-in tool is
`scripts/security-hardening-audit.sh`. It was run from the deployed copy at
`/srv/src/src/beta-workstation` (the issue's `~/ai-workstation` path does not exist —
see #44).

### Automated results

**Docker security — 2 passed, 0 failed, 5 warnings:**

| Check | Result |
| --- | --- |
| Containers running as root | ⊘ **20 containers may be running as root** |
| Privileged containers | 0 — good |
| Read-only root filesystem | ⊘ 0 services |
| Hardcoded secrets in compose | ✓ none found |
| Volume permissions | ✓ 0 excessive RW mounts |
| Capabilities dropped (ALL) | ⊘ 0 services |
| `no-new-privileges` | ⊘ 0 services |

**Network segmentation — 1 of 6 networks exists:**

`ai-auth` ✓. Missing: `ai-inference`, `ai-training`, `ai-storage`, `ai-monitoring`,
`ai-agents`. The segmentation model in the Ph13 spec is essentially not deployed —
five of six planned networks were never created, so services that were meant to be
isolated from each other are sharing whatever network they landed on.

*Note (2026-12-25):* the check itself is fixed in code. It now looks for the networks
the compose files define, by exact name, and checks that the database networks are internal.
The stacks sharing `ai-workstation` is still true; the audit warns about it (#68).

**Secrets — all three warn:** no Docker secrets, `.env` missing, `.env` not
gitignored. See #35.

**Host firewall — both warn:** UFW not enabled, SSH password auth still enabled.
See #33.

**Authentik — all four pass:** service, PostgreSQL, Redis and the API on :9080 are
all running and responding.

### Reading the results

The privileged-container count of 0 is genuinely good, and Authentik being fully up
is a real positive. Everything else in the Docker section reflects hardening that was
specified but never applied — no capability drops, no `no-new-privileges`, no
read-only root filesystems anywhere across 20 containers.

Combined with UFW being off (#33) and Caddy's TLS being broken (#50), the practical
posture is: no host firewall, no working reverse-proxy gate, minimal container
hardening, and five of six network segments absent.

### Not covered

The script prints a manual checklist after the automated section — BMC hardening,
secrets rotation, forward-auth testing, audit logging, compliance review. Those are
human tasks and were not attempted. Per-container root detail needs `docker inspect`;
see #43.

### Verdict

Ran successfully. The estate is materially less hardened than the Phase 13 spec
describes. Firewall (#33) first, then network segmentation.
