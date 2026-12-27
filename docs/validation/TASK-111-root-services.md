# TASK-111 — Verify no services are running as root unnecessarily

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated
on the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #43

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| 20 containers may run as root | Partly fixed; **still open** (#68) | #97, #358 (#68); vLLM and InvokeAI in draft PR #372, not merged | non-root now: Caddy (`docker/compose.caddy.yml` 22), MinIO (`docker/compose.storage.yml` 18), Qdrant (51). Still root, waiting on #68: Open WebUI (`docker/compose.webui.yml` 12), rembg (`docker/compose.studio.yml` 93) |
| No `cap_drop` or `no-new-privileges` anywhere | Partly fixed; **still open** (#68) | #97, #358; vLLM and InvokeAI in draft PR #372, not merged | Set on every other service. **Neither**: the 8 vLLM services in `docker/compose.inference.yml` (`vllm-pair-a`, `vllm-pair-b`, `vllm-4gpu`, `vllm-embed`, `vllm-huihui`, `vllm-huihui-fp8`, `vllm-huihui-coder`, `vllm-huihui-coder-fp8`; no comment says why). **`no-new-privileges` but no `cap_drop`**: whisper, ComfyUI, InvokeAI, Kohya, Axolotl, Unsloth, Label Studio, JupyterLab (`TODO(#68)`) and Piper ("not yet (#68)"). **Neither, with a documented reason**: loadout-manager, OpenHands, dify-sandbox, dcgm-exporter, cAdvisor |
| No read-only root filesystem | **Still open** (no issue) | - | 5 services: `docker/compose.agentic.yml` (4), `docker/compose.voice.yml` (1) |
| Which containers are justified was not known | Fixed in code; **needs a host check** | #358; #43 closed into #68 | accepted root exceptions are commented `(#43)`: loadout-manager (`docker/compose.loadout.yml` 12-14), OpenHands (`docker/compose.codegen.yml` 22-24), dcgm-exporter (`docker/compose.monitoring.yml` 111-112), cAdvisor (187-188). The live per-container `docker inspect` is still not done |
| SSH sessions reset during `docker` commands | **Needs a host check** | - | host behaviour, nothing in the repo; no issue |

---

## Original findings (history)

Written before the fixes above. Line numbers, counts and "defect" wording describe the
code and the host at that time.

**Result: FAIL (aggregate) / PARTIAL (detail)** — 20 containers flag as possibly root;
per-container attribution was not obtainable.

### Evidence

`scripts/security-hardening-audit.sh`:

```
⊘ 20 container(s) may be running as root
Privileged containers (should be documented): 0
⊘ Only 0 services have read-only root filesystem
⊘ Only 0 services drop ALL capabilities
⊘ Only 0 services have no-new-privileges
```

### What this establishes

- **No container is privileged.** That is the most dangerous category and it is clean.
- **20 containers may run as root**, i.e. no `user:` directive constrains them.
- **No container drops capabilities, sets `no-new-privileges`, or uses a read-only
  root filesystem.** So a root process inside any of them retains the full default
  capability set.

### Expected exceptions

The issue lists acceptable cases verified against the compose files — `dcgm-exporter`
(`cap_add: SYS_ADMIN` for GPU telemetry), and others needing the Docker socket or GPU
access. Those remain legitimate. The finding is that the count is 20 rather than the
handful the exceptions would justify.

### Why per-container detail is missing

The issue's command is:

```
docker ps -q | xargs -I{} docker inspect {} --format '{{.Name}}: User={{.Config.User}} ...'
```

The `nestled` account is not in the `docker` group. Beyond the permission problem,
every SSH session that issued a `docker ps` / `docker inspect` during this validation
was reset by the host mid-command — reproducibly, across several attempts, while
non-docker commands on the same session ran fine. The audit script obtains its counts
through its own path, which is why the aggregate is available and the breakdown is
not.

That SSH behaviour is worth investigating on its own; it is not a normal failure mode.

### Verdict

Fails in aggregate. To close this properly someone with docker group membership needs
to run the per-container inspect and mark each of the 20 as justified or fixable.
