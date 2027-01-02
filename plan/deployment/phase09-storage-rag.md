# Phase 09 — Storage, Vector DB & RAG

**Services:** MinIO S3 API (`:9000`), MinIO Console (`:9001`), Qdrant (`:6333`/`:6334`), PostgreSQL (`:5432`), Langfuse (`:3002`); the MinIO Console, Qdrant, PostgreSQL and Langfuse are loopback only  
**Compose file:** `docker/compose.storage.yml`  
**Scripts:** `deploy-phase09.sh`, `validate-phase09.sh`, `setup-qdrant.py`, `ingest-documents.py`, `sync-checkpoints.sh`

---

## Prerequisites

- [ ] Phase 03 deployed — `vllm-embed` serving `nomic-embed-text` on `:8003` (required for document ingestion)
- [ ] Phase 06 deployed — Loadout Manager running at `:8800`
- [ ] The workstation checkout `~/share/src/beta-workstation` is up to date (`git pull --ff-only`)
- [ ] ≥20GB free disk space for MinIO data and Qdrant vectors

**Browser steps that use `https://*.ai.local` need phase 13 first.** Only `deploy-phase13.sh` deploys Caddy, which serves those names. Do those steps after phase 13, once the client resolves the names and trusts Caddy's root CA and the Authentik forward-auth provider is in domain-level mode (no script sets that): [caddy-subpaths.md, "One-time host steps"](../../docs/runbooks/caddy-subpaths.md#one-time-host-steps) and [authentik-https.md](../../docs/runbooks/authentik-https.md).

---

## Step 1 — Secrets

Nothing to edit by hand. The MinIO, PostgreSQL and Langfuse secrets are in `docker/.env` (`scripts/init-secrets.sh`), which also renders `configs/postgres/init.sql`.

---

## Step 2 — Deploy

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/deploy-phase09.sh"
```

The script (it exits without the Loadout Manager):
1. Renders `configs/postgres/init.sql` if missing and creates `/data/minio/` and `/data/documents/`
2. Builds the MinIO image from source
3. Starts the storage stack; an existing PostgreSQL or Qdrant container is started, never recreated
4. Creates the 5 buckets (`scripts/setup-minio-buckets.sh`); objects in `outputs` expire after 90 days
5. Creates the Qdrant collections (`scripts/setup-qdrant.py`)

To keep outputs for another number of days, run `OUTPUTS_EXPIRY_DAYS=30 bash scripts/setup-minio-buckets.sh`. It changes the rule the script added; later runs without the variable keep that period. A rule you added by hand with `mc` for the whole bucket with only a number of days looks the same as the script's: it is changed too, or removed as an extra copy. Rules with a prefix, tags, size limits, an expiry date, other actions or a name of their own are left alone. A rule by date also stays in force beside the period you set, and without the variable no 90-day rule is added next to it. With `--check` the script only reports, with the period or date it found.

---

## Step 3 — Verify MinIO

```bash
# List buckets
ssh kasemo@10.10.10.2 "docker exec minio mc ls local"
```

Expected output:
```
[...] models/
[...] loras/
[...] datasets/
[...] outputs/
[...] backups/
```

Open the console at `https://ai.local/minio/` to confirm.

---

## Step 4 — Verify Qdrant Collections

```bash
ssh kasemo@10.10.10.2 "curl -s http://localhost:6333/collections | python3 -m json.tool"
```

Expected: `documents`, `code`, `research`, `security`, empty until documents are ingested. Open WebUI adds its own `open-webui_*` collections.

---

## Step 5 — Verify Postgres Databases

```bash
ssh kasemo@10.10.10.2 "docker exec postgres psql -U admin -c '\l'"
```

Expected: `langfuse`, `n8n`, and `dify` databases listed alongside the default `postgres` database.

---

## Step 6 — Set Up Langfuse

Sign-up is off (#474), so there is no account to create until you open it. Follow [caddy-subpaths.md, "Langfuse accounts"](../../docs/runbooks/caddy-subpaths.md#langfuse-accounts): open sign-up, register at `https://langfuse.ai.local`, then close it again.

Once logged in:
1. **Settings → API Keys → Create API Key**
2. Copy the public and secret keys — you'll need them to instrument n8n workflows

---

## Step 7 — Ingest Documents (Optional)

The deploy script creates `/data/documents/*` with `sudo` and does not change their owner, so your user cannot write there. Take ownership first:

```bash
ssh kasemo@10.10.10.2 -t "sudo chown -R kasemo:kasemo /data/documents/{research,code,security,inbox}"
```

Then place documents in `/data/documents/{research,code,security}` and run:

```bash
ssh kasemo@10.10.10.2 "python3 -m venv ~/.local/share/beta-forge/ingest-venv && ~/.local/share/beta-forge/ingest-venv/bin/pip install -q requests qdrant-client pypdf cryptography"
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && ~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py"
```

The script chunks and embeds the files in those three directories into the collection of the same name via `nomic-embed-text` (vLLM `vllm-embed`, :8003): `.pdf`, `.md`, `.txt`, `.html` in `research`, source files and `.md` in `code`, `.md` and `.txt` in `security`. PDF text is extracted with `pypdf`; scanned PDFs without a text layer are skipped. Of HTML only the visible text is taken (no tags, scripts, styles or templates), and the data of base64 `data:` URIs is cut out of Markdown. A chunk is 512 words with 64 of overlap; one longer than 8000 characters (minified code, text without spaces) is cut into overlapping pieces, because `vllm-embed` refuses more than 8192 tokens. A file that is read but has no text any more (emptied, or a PDF replaced by a scan) has its earlier chunks removed; a file that cannot be read keeps them. Re-running is safe: point IDs come from the file path and chunk number, so a file's chunks are replaced, not duplicated. Chunks of a file that was since deleted or renamed stay in the collection.

Chunks are written in batches. Once the first batch of a file is in Qdrant, the rest of its earlier version is removed, so old text does not stay next to new: a chunk that could not be embedded is then missing, not old. A file of which no chunk could be embedded or written keeps its earlier version. If a run is cut off while it writes a file, that file can be incomplete (or, if cut between the first batch and the removal, hold old and new chunks) until you run it again. After 5 failed embeddings in a row (refusals of a text do not count) the script embeds a short test text: if that works, it goes on with the rest of the file and the later files; if it fails too, it stops. It also stops after 3 requests to Qdrant in a row that got no answer within 60 seconds. Do not run two ingests of the same files at the same time. The script also needs the collection to exist (`scripts/setup-qdrant.py`, which the deploy script runs).

Text files must be UTF-8 (with or without BOM) or UTF-16 with a BOM; an HTML page may name another charset in its `<meta>` tag or XML declaration (`iso-8859-1` and `us-ascii` are read as `windows-1252`, as browsers do; a page of plain ASCII is read even if its charset name is unknown). Any other file (another encoding, even a single bad byte, or binary) is reported, counts as failed and keeps its earlier chunks. Convert such a file and run again, for example `iconv -f WINDOWS-1251 -t UTF-8 old.txt > new.txt`. A file that starts with `%PDF-` is read as a PDF whatever its name.

Without file names the script reads only regular files that resolve inside their directory. It prints a `SKIP` line for a pipe or device, for a link that leads outside the directory and for a linked subfolder (not followed); these do not change the exit status, and the summary at the end says how many there were. To ingest a file that is elsewhere, name it on the command line: there a link may lead anywhere.

The script exits 1 if a file or folder could not be ingested (it goes on with the others), or if none of the three directories exists. Empty directories, and files without text, are not errors.

Each file has limits: at most 100 MB (`--max-file-mb`), a PDF at most 2000 pages (`--max-pages`), at most 5000 chunks (`--max-chunks`, about 2.3 million words), and at most 120 seconds to read and chunk it (`--max-file-seconds`, at most 86400; embedding it is not counted). A file over a limit gets a `SKIP` line that names the limit, is not embedded and keeps its earlier version; in a directory run it does not change the exit status, and the summary counts it. To ingest it, raise the limit or give 0 for none, for example `ingest-documents.py --max-chunks 20000`. The pip line above includes `cryptography`, which pypdf needs for PDFs encrypted with AES, also those that open without a password.

The output comes line by line, also through `ssh` as above, so you can follow the run. If the connection drops or the reader of the output goes away (`| head`), the run goes on to the end without output. So after a dropped connection, check that the first run has ended before you start it again, for example with `ssh ... "pgrep -af '[p]ython.* [^ ]*ingest-documents\.py'"`, which prints nothing once it has ended: two runs of the same files at once can leave a file with chunks of both. To be able to stop it with Ctrl-C, run the ingest command above as `ssh -t ...` instead of `ssh ...`: without `-t`, Ctrl-C ends only the local `ssh`, and the script on the host goes on.

Ctrl-C (or SIGTERM on the host) stops it with a short summary: the files done, the file it was on, which may be incomplete until you run again, and exit 130 (143 for SIGTERM). Running the same command again finishes the work. When the output goes into a pipe or a file, the summary also goes to stderr, because `| tee` gets the same Ctrl-C and may not pass it on. With `2>&1 | tee` both go into the pipe, so use `tee -i` there to keep the summary.

To ingest single files, into the `documents` collection unless `--collection` says otherwise:
```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && ~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py /data/documents/inbox/notes.md --collection documents"
```

Verify a collection has vectors:
```bash
ssh kasemo@10.10.10.2 "curl -s http://localhost:6333/collections/documents \
  | python3 -m json.tool | grep points_count"
```

---

## Step 8 — Open WebUI RAG

Nothing to set in the UI: `docker/compose.webui.yml` already selects Qdrant (`http://qdrant:6333`), `nomic-embed-text` from `vllm-embed`, chunk size 1000 and overlap 100.

Test: create a Knowledge Base in Workspace → Knowledge, upload a PDF, then query it in chat using `#knowledge-base-name`.

---

## Step 9 — Validate

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/validate-phase09.sh"
```

Expected: no failed checks.

---

## Syncing Checkpoints to MinIO

Run after any training job completes (Phase 07). The script needs the `mc` client on the host, which no deploy script installs; without it the script exits and prints how to install it.

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/sync-checkpoints.sh"
```

Syncs from local `/data/checkpoints/` and `/data/models/comfyui/loras/` to timestamped MinIO paths. To automate, add a webhook call to this script at the end of your n8n training pipeline workflow.

---

## Quick Reference

```bash
# MinIO — list all buckets and sizes
ssh kasemo@10.10.10.2 "docker exec minio mc du local"

# MinIO — upload a file manually
ssh kasemo@10.10.10.2 "docker exec -i minio mc pipe local/models/latest.safetensors < /data/checkpoints/axolotl/latest.safetensors"

# Qdrant — collection stats
ssh kasemo@10.10.10.2 "curl -s http://localhost:6333/collections | python3 -m json.tool"

# Qdrant — delete and recreate a collection (if switching embedding model)
ssh kasemo@10.10.10.2 "curl -sX DELETE http://localhost:6333/collections/documents"
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && python3 scripts/setup-qdrant.py"

# Postgres — connect as admin
ssh kasemo@10.10.10.2 "docker exec -it postgres psql -U admin"

# Langfuse logs
ssh kasemo@10.10.10.2 "docker logs -f langfuse"

# Restart all storage services
ssh kasemo@10.10.10.2 "docker compose -f ~/share/src/beta-workstation/docker/compose.storage.yml \
  up -d"
```

---

## Qdrant + Embedding Model Note

The 4 collections are initialised with **768-dimensional vectors** to match `nomic-embed-text`. If you ever switch embedding models, the dimensions must match or all queries will error. Procedure:

```bash
# Delete existing collections
curl -X DELETE http://localhost:6333/collections/documents
# (repeat for code, research, security)

# Edit setup-qdrant.py: change EMBEDDING_DIM to match new model
# Re-run to recreate collections
python3 scripts/setup-qdrant.py

# Re-ingest all documents (venv from Step 7)
~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py
```

---

## Recreating a collection

For a collection that `setup-qdrant.py` reports as `MISMATCH`. **Deleting it deletes everything in it**, whatever wrote it. On the workstation, in your copy of the repo, with the collection's name in place of `documents`:

```bash
# 1. Delete it, then create it again
curl -sX DELETE http://localhost:6333/collections/documents
python3 scripts/setup-qdrant.py

# 2. Ingest the /data/documents directories again (research, code, security; venv from Step 7)
~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py

# 3. Files that were ingested by name are not in that run: name each of them again
~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py /data/documents/inbox/notes.md --collection documents
```

Anything else that wrote to the collection (an n8n workflow, for example) has to run again too.

---

## Troubleshooting

| Symptom | Check |
|---------|-------|
| MinIO bucket creation fails | Re-run `bash scripts/setup-minio-buckets.sh` |
| Qdrant ingestion fails or hangs | Embedding server not up: `curl -s localhost:8003/v1/models` (`vllm-embed`, `docker/compose.inference.yml`) |
| Postgres `init.sql` not run | It runs only when the `ai-storage_postgres-data` volume is first created; follow what `deploy-phase09.sh` prints |
| Langfuse login fails | Postgres not yet initialised — `docker logs postgres` to confirm init.sql ran |
| `ERROR embedding <file> ... HTTP 400` | `vllm-embed` refused that request and gives its reason on the same line; running again will not help. The file's other chunks are stored, and its earlier version is removed (kept if no chunk was accepted) |
| `ERROR: stopped: 5 embeddings in a row failed` | `vllm-embed` is down, hanging or answering with errors, also to a short test text: `docker logs vllm-embed`. The message says what happened to the file it stopped in; files after it were not touched. Run again |
| `ERROR: stopped: Qdrant did not answer in time` | Three requests in a row got no answer within 60 s: `docker logs qdrant`. The `ERROR` lines above name the files; run again |
| Open WebUI RAG returns no results | Open WebUI does not read the collections `ingest-documents.py` fills. Upload the files to a knowledge base (Workspace → Knowledge) and reference it with `#` in the chat; `vllm-embed` must be running to embed them |
| Qdrant dimension mismatch error | Embedding model changed — delete and recreate collections (see note above) |
| `setup-qdrant.py` prints `MISMATCH` | The collection was made with another layout than `ingest-documents.py` needs: one unnamed vector, 768 wide, Cosine, float32 or float16. The script changes nothing. Follow [Recreating a collection](#recreating-a-collection): it deletes what is in the collection, and files ingested by name must be named again |
| MinIO console inaccessible | Container still starting — `docker logs minio`; first start can take 10–15s |
