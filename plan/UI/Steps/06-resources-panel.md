# KOVATI OS — Component Spec 06
## Resources Panel
*Models · Datasets · Checkpoints · Vectors · Storage*

## Status as of 2026-12-25 (main 9d704f42)

Compared with `ui/src/` (router in `ui/src/App.jsx`, `ui/src/pages/Resources.jsx`, the tab components, `ui/src/utils/resourcesAPI.js`) and the loadout-manager routes in `loadout-manager/api/`. Ollama was replaced by vLLM (PR #115), so the Models tab manages vLLM model directories and slots instead. The Datasets and Checkpoints tabs say listing is not available, as there is no route for it (PR #240). Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written.

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 2. Layout | 2 | 0 | 0 | 0 |
| 3. Models tab | 0 | 5 | 4 | 0 |
| 4. Datasets tab | 1 | 1 | 5 | 0 |
| 5. Checkpoints tab | 0 | 0 | 4 | 0 |
| 6. Vectors tab | 3 | 1 | 2 | 0 |
| 7. Storage tab | 3 | 4 | 0 | 0 |
| 8. API dependencies | 5 | 2 | 5 | 0 |
| **Total** | 14 | 13 | 20 | 0 |

Not built:
- Dataset and checkpoint listing (no route; the tabs say so, PR #240): no issue.
- Dataset upload: the Datasets tab has a drop zone and file picker, but they post to `POST /api/storage/upload`, which does not exist, so every upload fails. A known gap in `loadout-manager/tests/test_ui_api_contract.py` (`MISSING`).
- Re-embed: the Vectors tab shows a Re-embed button, but it posts to `POST /api/vectors/re-embed`, which does not exist. A known gap in `loadout-manager/tests/test_ui_api_contract.py` (`MISSING`).
- LoRA adapters and loading a LoRA (`POST /api/models/load-lora` answers 501), "Merge & Pull", creating a vector collection, Set Default and Copy model ID: no issue.
- Previewing or deleting a dataset file from this panel: the routes exist (`GET /api/storage/preview`, `DELETE /api/storage/file`) but nothing in this panel calls them. No issue.

---

> **Design spec, not the current API** (checked 2026-12-25):
> `/api/models`, dataset upload, bucket listing and re-embedding,
> among others, were not built. The upload zone and the Re-embed button below are not
> in the UI: copy datasets onto the workstation under `/data/datasets/`.
> See [Routes as built](10-backend-api.md#routes-as-built).

## 1. Purpose

The Resources panel is the operator's file manager and artifact browser for everything stored in the stack: AI models loaded into Ollama/vLLM, training datasets in MinIO, fine-tuned LoRA checkpoints, Qdrant vector collections, and raw storage usage. All actions are non-destructive reads or explicitly confirmed deletes/loads.

---

## 2. Layout

```
┌─────────────────────────────────────────────────────────┐
│ PANEL HEADER: "Resources"                               │
├─────────────────────────────────────────────────────────┤
│ [Models] [Datasets] [Checkpoints] [Vectors] [Storage]  │  ← tab bar
├─────────────────────────────────────────────────────────┤
│                                                         │
│  Tab content area (varies by active tab)                │
│                                                         │
└─────────────────────────────────────────────────────────┘
```

Tab bar: horizontal, border-bottom only on active tab (`--cyan`), 10px text. **[Built]** `ui/src/components/ResourcesTabs.jsx`

URL state: `/#/resources?tab=models` (or datasets, checkpoints, vectors, storage) — tabs are URL-addressable. **[Built]** `ui/src/pages/Resources.jsx` (switching tabs replaces the history entry, #287)

---

## 3. Models Tab

Source: `GET /api/models` — merged from Ollama API (`GET :11434/api/tags`) and vLLM loaded models. **[Changed]** no `GET /api/models`; Ollama is gone (PR #115). The tab reads `GET /api/models/vllm/local` and `GET /api/models/local`, `ui/src/components/models/VllmModelsSection.jsx` and `LocalModelsSection.jsx` (tab: `ui/src/components/ModelsTab.jsx`).

### Ollama Models Table

```
┌──────────────────────────────────────────────────────────────┐
│ Name                    │ Size   │ Quant    │ Last Used │ Act │
├──────────────────────────────────────────────────────────────┤
│ qwen2.5-32b-instruct    │ 65 GB  │ Q4_K_M   │ 2h ago    │[▼] │
│ qwen2.5-7b-instruct     │ 4.1 GB │ Q4_K_M   │ 1d ago    │[▼] │
│ nomic-embed-text-v1.5   │ 274 MB │ F32      │ 3d ago    │[▼] │
│ sdxl-1.0-base           │ 6.9 GB │ FP16     │ 5d ago    │[▼] │
└──────────────────────────────────────────────────────────────┘
```

**Actions (in `[▼]` dropdown per row):** **[Changed]** the Ollama table became "Ready for vLLM": the model directories, each with a slot picker and Load
- Set Default (marks this model for default use in Open WebUI) **[Not built]**
- Pull Update (runs `ollama pull {name}`) **[Not built]** (no Ollama)
- Delete (confirms → `DELETE /api/models/{name}`) **[Changed]** only incomplete downloads can be deleted, `DELETE /api/models/vllm/incomplete/{name}`
- Copy model ID to clipboard **[Not built]**

**Name color:** `--cyan` for currently-loaded models, `--text` for others.

**"Pull New Model" button** (top of section): text input + "Pull" button → `POST /api/models/pull {name}`. Shows streaming pull progress. **[Changed]** "Download by repo id" and a Hugging Face browser download from Hugging Face with `POST /api/models/vllm/download`, polled progress and Cancel; "Local Models" registers a model already on disk (`POST /api/models/local/register`).

### vLLM Loaded Models Table

```
Endpoint    │ Model ID              │ TP Config    │ VRAM
:8000/v1    │ qwen2.5-32b-instruct  │ GPU 0+3      │ 42.1 GB
:8001/v1    │ (stopped)             │ GPU 1+2      │ —
```

Read-only. Source: `GET :8000/v1/models` and `GET :8001/v1/models` (proxied through `/api/models/vllm`). **[Changed]** "Active Slots" shows what each vLLM slot serves (`GET /api/models/vllm/local`), and a model can be loaded into a slot (`POST /api/models/vllm/activate`) or the slot's service restarted.

### Custom LoRA Adapters (MinIO)

```
Name                    │ Base Model    │ Date     │ Size   │ Act
qwen25-32b-20250115.bin │ qwen2.5-32b  │ Jan 15   │ 1.8 GB │ [Load] [Delete]
char-lora-v3.safetensors│ sdxl-1.0     │ Jan 10   │ 380 MB │ [Load] [Delete]
```

"Load" action: `POST /api/models/load-lora` → triggers Ollama modelfile creation or vLLM adapter load. **[Not built]** no adapter list in the UI, and the route answers 501 (`loadout-manager/api/models.py`).

---

## 4. Datasets Tab

Source: `GET /api/storage/buckets/training` (MinIO bucket listing). **[Not built]** no such route; the tab says listing is not available (PR #240), `ui/src/components/DatasetsTab.jsx`

### Upload Zone

```
┌──────────────────────────────────────────────────────────┐
│  ┌ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ┐   │
│  │  Drop .jsonl or .zip here to upload             │   │
│  │  → /data/training/text/formatted/ or /images/   │   │
│   ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─    │
└──────────────────────────────────────────────────────────┘
```

`border: 2px dashed --border2`, `border-radius: 6px`. Drag-over state: `border-color: --cyan`, `background: --cyan-dim`. **[Built]** drop zone plus a file picker for the keyboard (#288), `ui/src/components/DatasetsTab.jsx`

Upload uses multipart form to `POST /api/storage/upload` with a `path` parameter (user selects destination: text/formatted or images). **[Not built]** the UI posts there (destination picked from the extension), but the route does not exist, so uploads fail. Known gap: `loadout-manager/tests/test_ui_api_contract.py` (`MISSING`).

Progress bar shown per file: `VBar` component at 0-100% driven by XHR `upload.onprogress`. **[Changed]** a spinner, then one result line per file (#288); no progress bar

### File Browser

Three sub-sections, collapsible: **[Not built]** no listing route (see Source above)

**text/raw/** — raw scraped/collected text, not yet formatted  
**text/formatted/** — JSONL files ready for training  
**images/** — image zip archives or folders

Per-section table:

| Name | Size | Modified | Actions |
|------|------|----------|---------|
| alpaca-52k.jsonl | 84 MB | 2d ago | Preview · Download · Delete |
| custom-instruct-3k.jsonl | 12 MB | 12d ago | Preview · Download · Delete |

**Preview action:** Fetches first 5 lines from `/api/storage/preview?path={path}&n=5`. Displays in a modal with JSONL → formatted table (instruction/input/output columns). **[Not built]** in this tab; the route exists and the Training wizard uses it

**Delete action:** Confirmation dialog → `DELETE /api/storage/file?path={path}`. **[Not built]** in the UI; the route exists (`loadout-manager/api/storage.py`) but nothing calls it

---

## 5. Checkpoints Tab

Source: `GET /api/storage/buckets/checkpoints` — grouped by run name. **[Not built]** no such route; the tab says listing is not available (PR #240), `ui/src/components/CheckpointsTab.jsx`. No issue.

```
┌──────────────────────────────────────────────────────────────┐
│ ▾ qwen25-32b-20250115         (text LoRA)         Jan 15     │
│   checkpoint-step-800.bin     1.2 GB   [Load into Ollama]   │
│   checkpoint-final.bin        1.8 GB   [Load into Ollama]   │
│   adapter_config.json         2 KB     [View]                │
│                                                              │
│ ▾ char-lora-v3                (image LoRA)        Jan 10     │
│   char-lora-v3.safetensors    380 MB   [Load into ComfyUI]  │
└──────────────────────────────────────────────────────────────┘
```

**Grouping:** By top-level folder name in `/data/checkpoints/`. Sub-folders are step checkpoints.

**Load action:**
- Text LoRA: `POST /api/models/load-lora {path, base_model}` — creates an Ollama modelfile merging base + adapter **[Not built]** answers 501
- Image LoRA: Opens a dialog asking which ComfyUI workflow to attach to, or copies the safetensors path **[Not built]**

**One-click merge (text LoRA):** "Merge & Pull" button — calls backend to run `ollama create {name} -f {modelfile}` and stream output. **[Not built]** (no Ollama)

---

## 6. Vectors Tab

Source: `GET /api/vectors/collections` (Qdrant REST API proxied). **[Built]** `ui/src/components/VectorsTab.jsx`, `loadout-manager/api/vectors.py`

```
┌──────────────────────────────────────────────────────────────┐
│ Collection              │ Vectors  │ Dim │ Disk    │ Actions │
├──────────────────────────────────────────────────────────────┤
│ codebase-embeddings     │ 142,880  │ 768 │ 1.1 GB  │[Re-embed][Delete]│
│ docs-nomic              │ 28,441   │ 768 │ 218 MB  │[Re-embed][Delete]│
└──────────────────────────────────────────────────────────────┘
```

**[Changed]** the table's columns are Collection, Points, Dimension and Actions; no disk size (sizes are on the Storage tab).

**Vector counts:** Formatted with `toLocaleString()`. **[Built]**

**Re-embed action:** `POST /api/vectors/re-embed {collection}` — triggers re-ingestion pipeline (runs nomic-embed-text via Ollama, re-populates Qdrant). Shows progress indicator. **[Not built]** the button is shown and posts there, but the route does not exist, so it always fails. Known gap: `loadout-manager/tests/test_ui_api_contract.py` (`MISSING`).

**Delete action:** Two-step confirmation (type collection name to confirm) → `DELETE /api/vectors/collections/{name}`. **[Built]**

**Create new collection button:** Form: name, dimension (default 768), distance metric (cosine/dot/euclidean). `POST /api/vectors/collections`. **[Not built]** no form, no route

---

## 7. Storage Tab

Source: `GET /api/storage/summary` (MinIO + PostgreSQL + disk). **[Built]** `ui/src/components/StorageTab.jsx` (also Qdrant collections and data directories; a row opens `ui/src/components/StorageDetail.jsx` via `GET /api/storage/detail`)

### Disk Usage

```
/data/ partition — 14.8 TB / 20 TB
[████████████████████████████░░░░░░░░] 74%
```

`VBar variant="amber"` (amber at >70%, red at >90%). **[Built]** one card per partition, cyan/amber/red at the same thresholds

### MinIO Bucket Breakdown

Horizontal stacked bar, then per-bucket breakdown: **[Changed]** a table of buckets (objects, size, mount); no stacked bar

| Bucket | Used | Bar |
|--------|------|-----|
| models/ | 10.1 TB | cyan fill |
| training/ | 2.7 TB | amber fill |
| checkpoints/ | 1.2 TB | purple fill |
| backups/ | 0.8 TB | green fill |

### PostgreSQL Sizes

```
Database      │ Size
langfuse       │ 2.4 GB
n8n            │ 890 MB
dify           │ 1.1 GB
```

Source: `GET /api/storage/postgres-sizes` (query via `pg_database_size`). **[Changed]** shown as a Databases table from `GET /api/storage/summary`; no separate route

### Backup Controls

```
Last backup:    06:00 today · 42 GB · ✓ success
Schedule:       0 6 * * *   (daily at 06:00)
                [edit cron expression]

[Run Backup Now]
```

"Run Backup Now" → `POST /api/backup/run` → shows progress banner → records to backup history. **[Built]** with the script's streamed output, `ui/src/components/BackupRunOutput.jsx`, `ui/src/utils/backupRun.js`. **[Changed]** the schedule is shown, not edited: it is the host's systemd timer and `PATCH /api/backup/config` answers 501.

**Backup history** (last 10):

| Date | Size | Status | Action |
|------|------|--------|--------|
| 2026-06-05 06:00 | 42 GB | ✓ success | [Delete] |
| 2026-06-04 06:00 | 41 GB | ✓ success | [Delete] **[Changed]** history is shown here without Delete; deleting a backup is on Settings, `ui/src/components/BackupsSection.jsx` |

---

## 8. API Dependencies

| Data | Endpoint | Notes |
|------|----------|-------|
| Ollama models | `GET /api/models` | Merged from Ollama + vLLM **[Changed]** `GET /api/models/vllm/local`, `/api/models/local` |
| MinIO datasets | `GET /api/storage/buckets/training` | File listing **[Not built]** |
| File preview | `GET /api/storage/preview?path=&n=` | First N lines **[Built]** |
| Checkpoints | `GET /api/storage/buckets/checkpoints` | Grouped **[Not built]** |
| Vector collections | `GET /api/vectors/collections` | Qdrant proxy **[Built]** |
| Storage summary | `GET /api/storage/summary` | MinIO + PG + disk **[Built]** |
| Backup history | `GET /api/backup/history` | Last 10 **[Built]** |
| Upload | `POST /api/storage/upload` | Multipart **[Not built]** the UI calls it anyway |
| Pull model | `POST /api/models/pull` | Ollama pull **[Changed]** `POST /api/models/vllm/download` (Hugging Face) |
| Load LoRA | `POST /api/models/load-lora` | Merge adapter **[Not built]** answers 501 |
| Re-embed | `POST /api/vectors/re-embed` | Trigger pipeline **[Not built]** the UI calls it anyway |
| Run backup | `POST /api/backup/run` | Returns job ID **[Built]** `loadout-manager/api/backup.py` |
