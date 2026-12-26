# TASK-051 — Validate Qdrant collections and embedding pipeline

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #26

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| No Qdrant collections: `setup-qdrant.py` was a manual step that was never run | Fixed in code; **needs a host check** | #106 (commit `127fbc94`) | `scripts/deploy-phase09.sh` 269 runs `scripts/setup-qdrant.py` on every deploy; the script is standard library only (it needed `pip install qdrant-client` before), idempotent, and has `--check` (`setup-qdrant.py` 9-14). Same four 768-dim collections, `COLLECTIONS` 28-33 |
| Embedding model for the collections | Changed; **needs a host check** | vLLM migration (#106) | Ollama is gone; `nomic-embed-text` is served by `vllm-embed` (`docker/compose.inference.yml` 245), which runs only in loadouts that list it (`loadout-manager/profiles.yaml`). Open WebUI RAG uses it and Qdrant (`docker/compose.webui.yml` 53-58) |
| Ingestion (embed a document, confirm it is searchable) | **Needs a host check** | - | writes to Qdrant; never run. `scripts/ingest-documents.py` exists |

Notes:

- Nothing tests `setup-qdrant.py` against a Qdrant: `scripts/tests/test-phase-leftovers.sh`
  replaces it with an empty stub, and `validate-phase09.sh` checks only that Qdrant answers
  (48) and that the script exists (101); the collections are a manual checklist item there
  (122-123). The host check is `python3 scripts/setup-qdrant.py --check`.

---

## Original findings (history)

*Written before the fixes above; paths, models and line numbers describe the code at that time.*

**Result: FAIL** — Qdrant is healthy but holds **zero** collections. None of the four
required collections has ever been created.

### Evidence

`GET http://localhost:6333/collections`:

```json
{"result":{"collections":[]},"status":"ok","time":0.000016101}
```

Qdrant itself is up and answering on both 6333 (HTTP) and 6334 (gRPC).

### Expected

`scripts/setup-qdrant.py:22-27` defines four collections, each 768-dimensional for
`nomic-embed-text`: `documents`, `code`, `research`, `security`. None exist.

The embedding model itself *is* present — `GET /api/tags` on Ollama returns
`nomic-embed-text:latest` — so the dependency is satisfied and only the collection
creation step is missing. `scripts/setup-qdrant.py` has evidently never been run
against this deployment.

### Not covered

The ingestion half of the task (embed a document, confirm it lands and is
searchable) writes to Qdrant and is outside the read-only remit. It is also moot
until the collections exist.

### Verdict

Fails at the first step. Run `scripts/setup-qdrant.py`, then re-run this validation
to exercise ingestion.
