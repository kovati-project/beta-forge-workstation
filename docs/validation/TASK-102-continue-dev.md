# TASK-102 — Validate Continue.dev connects to local inference endpoints

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original findings"
on is kept as history.

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| Every `apiBase` is the unroutable `10.10.10.2` | Fixed | #78 (address), #470 (proxy URL) | `configs/continue/config.json` 7 and `config.yaml` 33: `https://ai.local/v1` (the authenticated LLM proxy) |
| Ollama models (Debug, Fast, Autocomplete) not pulled | Fixed (no longer used) | #78, #115 (vLLM replaces Ollama) | every role, autocomplete included, is `qwen3.8-27b` (`configs/continue/config.json` 6) |
| Architect `large-model` on port 8002 not running | Fixed (role removed) | #115 | `qwen3.8-27b` is served by `vllm-4gpu` (`docker/compose.inference.yml` 215), in the `inference-4gpu` and `inference-4gpu-large` loadouts; embeddings by `vllm-embed` (259) |
| Continue actually connecting from a client | **Needs a host check** | - | the model is served only while one of those loadouts is active; other loadouts answer `404 model_not_found` (`docs/runbooks/stable-llm-endpoint.md` 110) |

#41 was closed on 2026-11-28 as superseded: local coding-assistant use moved to the VS Code
config (#118).

---

## Original findings (history)

Written before the re-check above. Line numbers, ports, images and "defect" wording describe
the code and the host at that time.

**Issue:** #41
**Result: FAIL** — every configured endpoint is unreachable, and four of the five
models are not present on the host.

### Configured in `configs/continue/config.json`

| Role | Model | apiBase |
| --- | --- | --- |
| Primary | `current-model` | `http://10.10.10.2:8000/v1` |
| Debug | `deepseek-coder-v2:16b` | `http://10.10.10.2:11434` |
| Architect | `large-model` | `http://10.10.10.2:8002/v1` |
| Fast | `qwen2.5-coder:14b` | `http://10.10.10.2:11434` |
| Autocomplete | `qwen2.5-coder:7b` | `http://10.10.10.2:11434` |
| Embeddings | `nomic-embed-text` | — |

The issue's claim that the autocomplete model matches the plan spec is accurate.

### Failure 1 — every apiBase is unroutable

All six entries point at `10.10.10.2`, which this host does not hold (see #32).
Continue.dev cannot reach any of them regardless of model availability.

### Failure 2 — the models mostly do not exist

`GET /api/tags` on Ollama returns exactly one model:

```
nomic-embed-text:latest
```

So of the three Ollama-backed roles — Debug, Fast, Autocomplete — **none** of the
referenced models is pulled. Only the embeddings model is present.

On the vLLM side, `current-model` **is** served (`localhost:8000/v1/models` confirms
it, `max_model_len` 16384), so the Primary role would work once the address is fixed.
`large-model` on port 8002 is not running — 8002 is absent from the listening set —
so the Architect role has no backend at all.

### Net effect

| Role | After fixing the IP | Fully working |
| --- | --- | --- |
| Primary | yes | yes |
| Debug | no — model not pulled | no |
| Architect | no — vllm-4gpu not running | no |
| Fast | no — model not pulled | no |
| Autocomplete | no — model not pulled | no |
| Embeddings | yes | yes |

Fixing #51 alone recovers 2 of 6. The other four additionally need
`ollama pull` for three models and the `inference-4gpu` profile running.

### Verdict

Fails on two independent axes. Address rewrite is necessary but not sufficient.
