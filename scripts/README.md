# Scripts

All scripts run on the workstation from the repo checkout, except `block-copilot-hosts.sh`, which runs on a Linux client, and two that run on a Windows machine: `sync-and-deploy.ps1` (repo root) and `test-coding-agent.ps1`.

## Deployment model

The workstation runs from **one git checkout**:

| Path | Notes |
| ---- | ----- |
| `/srv/src/src/beta-workstation` | the checkout; owned by `kasemo` |
| `/home/kasemo/share/src/beta-workstation` | the same directory (`~/share` links to `/srv/src`); the runbooks use this spelling |

The systemd units (`ai-workstation*.service`), the loadout-manager (`HOST_COMPOSE_DIR`) and `sync-and-deploy.ps1` all use it. It is updated with `git pull --ff-only`, by `bash scripts/update.sh` on the host or by `.\sync-and-deploy.ps1` from Windows, so changes reach the host through GitHub: push first, then pull.

`~/ai-workstation` and `/home/kasemo/ai-workstation-project` are old copies; `bash scripts/host-consolidate-checkouts.sh` reports them and, with `--apply`, archives and removes them (#281).

### From Windows: `sync-and-deploy.ps1`

```powershell
$env:WORKSTATION_HOST = 'kasemo@kovati.home.arpa'   # ssh target (user@host or an ~/.ssh/config alias)
.\sync-and-deploy.ps1 -DryRun            # show the host's branch and incoming commits; change nothing
.\sync-and-deploy.ps1                    # git pull --ff-only on the host
.\sync-and-deploy.ps1 -Deploy -Phase 06  # pull, then bash scripts/deploy-all.sh --phase 06
.\sync-and-deploy.ps1 -Deploy -DryRun    # list the phases deploy-all.sh would run
```

| Option | Default | |
| ------ | ------- | - |
| `-Host` / `-RemoteHost` | `$env:WORKSTATION_HOST` | required; ssh as the checkout's owner (`kasemo`) |
| `-RemoteDir` | `$env:WORKSTATION_REPO_DIR`, else `/srv/src/src/beta-workstation` | |
| `-Method Pull` | yes | `git pull --ff-only` on the host; local uncommitted changes are not deployed |
| `-Method Archive` | | streams `git archive HEAD` into `tar -x` on the host: committed files only, never `.env`, `init.sql` or other untracked files |
| `-Method Rsync` | | sends the working tree (needs an `rsync` on PATH); skips everything `.gitignore` lists plus host-rendered files; `-Delete` removes host files deleted locally (only in a directory that was new or empty before the first copy, else it needs `-Force`). Files go as checked out on Windows: with `core.autocrlf=true`, files without an `eol` attribute arrive with CRLF |
| `-Force` | | Archive and Rsync refuse a target that is a git checkout without it: copied files leave it dirty and the next `git pull` fails. Also allows `-Delete` in a directory that held other files before |

Every ssh, git, tar and rsync exit code is checked; the script stops at the first failure. It writes `scripts/.deployed-commit` on the host, which `healthcheck.sh` shows.

---

## First-time deployment

```bash
# 1. Clone the repo on the workstation (as kasemo)
ssh kasemo@<WORKSTATION_HOST>
git clone git@github.com:kovati-project/beta-forge-workstation.git /srv/src/src/beta-workstation
cd /srv/src/src/beta-workstation

# 2. Run the three pre-flight steps in order
bash scripts/init-secrets.sh      # write docker/.env, render init.sql and the SearXNG settings
bash scripts/setup-storage.sh     # create /data/ directory tree (requires sudo)
bash scripts/deploy-all.sh        # deploy phases 03–14
```

`deploy-all.sh` guards itself: it exits with a clear error if `docker/.env` or `/data/models/vllm` does not exist.

---

## Deployment scripts

`bash scripts/<name>.sh --help` (or `-h`) prints a usage text and changes nothing. **Not in every script yet:** those in the `NOT_DONE` list of `scripts/tests/test-script-help.sh` do not look for it, so `--help` runs them. A new script uses `scripts/lib/args.sh`; CI runs that test over every `scripts/*.sh`. It also needs a test that runs it, named in `scripts/tests/check_scripts_tested.py`, or a line there saying why it has none.

### Orchestration

| Script | Runs on | Purpose |
| ------ | ------- | ------- |
| `../sync-and-deploy.ps1` | dev machine (Windows) | `git pull` the host checkout (or copy with `-Method Archive`/`Rsync`), optionally run `deploy-all.sh`; see [Deployment model](#deployment-model) |
| `host-consolidate-checkouts.sh` | workstation (as kasemo) | report stale repo copies; `--apply` archives and removes them, except copies that a container or volume uses, `--switch-main` also puts the checkout on `main` |
| `init-secrets.sh` | workstation | generate the secrets in `docker/.env` and render `init.sql` / SearXNG settings. Re-running backs the old `.env` up to `docker/.env.bak-<time>` and keeps keys it does not generate (`AUTHENTIK_TOKEN`, `HUGGINGFACE_TOKEN`, `VLLM_TAG` ...). `--sync-db-role-passwords` sets Postgres app roles that reject their `docker/.env` password back to it, saving the old hashes first |
| `reset-secrets.sh` | workstation | stop every stack (profiled GPU services and Caddy included), back up and delete `docker/.env`, and print the real `docker volume rm` names. Deletes nothing when Docker can't be reached, `docker/.env` is a link, no stack could be stopped or it is interrupted before the deletion; exits 1 when a rendered file with secrets could not be deleted |
| `setup-sso.sh` | workstation | "Sign in with Authentik" for the apps named (`grafana`, `langfuse`, `open-webui`): client ID and secret in `docker/.env`, the provider and application in Authentik, Caddy's root certificate for the app; `--rotate` replaces the client secret. See [docs/runbooks/authentik-https.md](../docs/runbooks/authentik-https.md#single-sign-on-for-the-apps) |
| `setup-storage.sh` | workstation | create `/data/` directory tree (requires sudo). Like the two `setup-storage-phase*.sh` it gives you only directories that still belong to root, never what is inside them; see [Owners under `/data`](#owners-under-data). Marks a `/data` that is a new, empty disk of its own with `mark-data-disk.sh` |
| `authentik-tiles.sh` | workstation | make the tiles on the Authentik page match the host: apply the tiles blueprint and hide those of the apps in `DISABLED_SERVICES`. Run it after changing that line; `deploy-phase13.sh` runs it too. Also sets up [who may open which app](../docs/runbooks/authentik-https.md#who-can-open-which-app): run it after creating the forward auth application |
| `deploy-all.sh` | workstation | run all phase deploy scripts 03–14 in order |
| `convert-fp8-block.sh` | workstation | convert a BF16 model to block FP8 that loads on the A5500s (CPU only); see [docs/runbooks/fp8-block-conversion.md](../docs/runbooks/fp8-block-conversion.md) |
| `convert-fp8-block.py` | workstation (in the vLLM image) | the converter `convert-fp8-block.sh` runs: quantizes the tensors that a working FP8 reference checkpoint quantizes and copies the rest unchanged |
| `stage-hf-upload.sh` | workstation | build a Hugging Face upload folder for a converted model (hard links, card, license); see the same runbook |

### deploy-all.sh flags

```bash
bash scripts/deploy-all.sh                    # phases 03–14
bash scripts/deploy-all.sh --from 08          # resume from phase 08
bash scripts/deploy-all.sh --from 08 --to 10  # phases 08–10 only
bash scripts/deploy-all.sh --phase 13         # single phase
bash scripts/deploy-all.sh --validate         # run validate-phaseNN.sh after each phase
bash scripts/deploy-all.sh --dry-run          # list phases that would run, no exec
```

It exits 1 if a phase failed, failed `--validate`, or was skipped or not validated because its script is missing from the checkout. Phase 14 has no validate script. A run that stops at a failed phase, or is interrupted (Ctrl-C, closed terminal), names the phases that did not run and the command to go on; after a failed phase no service addresses are listed.

### Per-phase deploy + validate

Each phase has a pair of scripts. Run them directly to deploy or re-deploy a single phase.

| Phase | Deploy | Validate |
| ----- | ------ | -------- |
| 03 — Text Inference | `deploy-phase03.sh` | `validate-phase03.sh` |
| 04 — Image Inference | `deploy-phase04.sh` | `validate-phase04.sh` |
| 05 — Open WebUI | `deploy-phase05.sh` | `validate-phase05.sh` |
| 06 — Loadout Manager | `deploy-phase06.sh` | `validate-phase06.sh` |
| 07 — Training Pipeline | `deploy-phase07.sh` | `validate-phase07.sh` |
| 08 — Agentic Workflows & MCP | `deploy-phase08.sh` | `validate-phase08.sh` |
| 09 — Storage, Vector DB & RAG | `deploy-phase09.sh` | `validate-phase09.sh` |
| 10 — Monitoring | `deploy-phase10.sh` | `validate-phase10.sh` |
| 11 — Code Generation | `deploy-phase11.sh` | `validate-phase11.sh` |
| 12 — Voice I/O | `deploy-phase12.sh` | `validate-phase12.sh` |
| 13 — Security Hardening | `deploy-phase13.sh` | `validate-phase13.sh` |
| 14 — Operations Runbook | `setup-systemd-service.sh` *(sudo)* | — |

Phase 02 comes before these and `deploy-all.sh` does not run it:

| Phase | Deploy | Validate |
| ----- | ------ | -------- |
| 02 — Host OS & Driver Baseline | `deploy-phase02.sh`, reboot when it says so, then `deploy-phase02.sh --post-reboot`: packages, NVIDIA driver, CUDA, Docker with the NVIDIA toolkit, NCCL, storage layout | — |

### Phase setup scripts

| Script | Purpose |
| ------ | ------- |
| `setup-storage-phase04.sh` | Create `/data/` subdirs for ComfyUI models; run by `deploy-phase04.sh` when they are missing |
| `setup-storage-phase07.sh` | Create `/data/` subdirs for datasets, checkpoints and notebooks; run by `deploy-phase07.sh` |
| `setup-phase08.sh` | Pre-deploy setup for n8n and MCP servers; no deploy script runs it, run it by hand before `deploy-phase08.sh` |

#### Owners under `/data`

`setup-storage.sh`, `setup-storage-phase04.sh` and `setup-storage-phase07.sh` can be run again, and `deploy-phase07.sh` runs the last one every time. A directory they list gets your user only while it still belongs to root: a new one, or one left by an interrupted run, by docker or by an earlier `sudo` command. A directory with another owner keeps it (Piper's, for example), and no file changes owner. Where root owns files or folders inside, at any depth (containers that run as root make them), the script names the listed folders and prints a `sudo find ... -execdir chown` command; run it only if you need to change or delete them as yourself. To find them it reads through those folders and changes nothing, and `deploy-phase07.sh` shows the note again at its end. The one exception: phase 07 sets `/data/n8n` and `/data/n8n-files` themselves, not their content, to uid 1000, which n8n runs as; for files of root inside them it prints the same kind of command, for uid 1000.

### Run by hand

| Script | Purpose |
| ------ | ------- |
| `pull-voice-models.sh` | Optional, before phase 12: download the Whisper model and Piper voices ahead of first use (names from `docker/.env`; uses sudo). If `/data/models/piper` is a link, uid 911 (Piper's user) has to be able to write to the folder it leads to: start Piper once (`deploy-phase12.sh`) or give the folder to that user. Started with `sudo`, the Whisper download runs as the user who called it; as root without `sudo` the Whisper model is left out (Whisper downloads it on first use) |
| `migrate-network.sh` | Move this project's containers (stopped ones too) still on the `docker_default` network to `ai-workstation`, with their aliases; others are named and left; says when `docker_default` has to stay, and names containers that cannot start without it; `--check` only reports |

---

## Day-to-day operations

| Script | Purpose |
| ------ | ------- |
| `start-all.sh` | Start all services in dependency order (called by systemd on boot). GPU services are not started directly: it re-activates the loadout that was active (from the loadout-manager `/status` or `state.json`), and starts nothing on the GPUs if none is recorded. Starts Dify last and time-limited, only with `DIFY_AT_BOOT=true` in `docker/.env`. Stops on an incomplete settings file, before anything is written or started: `docker/.env` without a database password, or Authentik's secret key, of a stack that is already there (`docs/troubleshooting-runbook.md`, "start-all.sh says docker/.env is incomplete"). With a Docker older than 28 it leaves out `mcp-fetch`, `mcp-browser` and their relay and proxy, says why, and exits non-zero. Once the data disk is marked, starts no stack when `/data` does not hold the marker or is read-only |
| `update.sh` | `git pull`, or with `--to <tag or commit>` a fast-forward to exactly that commit (refused on a detached HEAD, an unknown ref, or a target that is not a descendant of HEAD); then apply what changed: rebuilds the loadout-manager, MCP and MinIO images when their sources or packages change, restarts a running container whose mounted file changed, and for copies of repo files (the Caddyfile, the systemd unit, the SearXNG and `init.sql` templates, the Open WebUI pipe) only says what to run, again in the summary. Leaves stopped a stopped service that `start-all.sh` does not start (e.g. Dify without `DIFY_AT_BOOT=true`), only pulling its image. Never starts or recreates GPU services (vLLM, training, studio, whisper); set `UPDATE_REACTIVATE_LOADOUT=1` to re-activate the active loadout through the API. With a Docker older than 28, or one that does not tell its version, stops before the pull while `mcp-fetch` or `mcp-browser` has a container (unless it is in `DISABLED_SERVICES` and not running) or an unfinished run is to start it again. Exits non-zero if any step failed. Run it as your own user: it refuses root and `sudo` before it changes anything |
| `healthcheck.sh` | Check ~30 service endpoints and the Postgres app role passwords; print GPU status and active loadout profile; fail when a service of the active loadout does not run (an Axolotl job that ended with exit code 0 only warns), when a running container's Docker healthcheck says "unhealthy" ("starting" is no failure; nothing is restarted), on a failed or overdue backup or a stopped backup timer, when Authentik has no owner account yet, or when Docker does not answer in time; warn when n8n, Open WebUI or Dify has no owner account yet, when the last `update.sh` did not finish or the checkout is not what it last applied, when Caddy or Langfuse is deployed but not running, and when the Docker health states cannot be read; once the data disk is marked, fails when `/data` does not hold the marker, is read-only or does not answer |
| `backup.sh` | Archive Docker volumes and configs to `/data/backups/YYYYMMDD-HHMMSS/`; `/data/datasets` only with `BACKUP_INCLUDE_DATASETS=true` in `docker/.env` or in mode `datasets`. Once the data disk is marked, does nothing when `/data` does not hold the marker |
| `mark-data-disk.sh` | Show what is on the data disk, ask, and mark it, so that `start-all.sh`, `backup.sh` and `healthcheck.sh` notice when it is missing or another one ([The data disk marker](../docs/troubleshooting-runbook.md#the-data-disk-marker)) |
| `update-system.sh` | `images` (pull the unprofiled services plus the active loadout; `--all-profiles` for everything), `check` (dry run of every stack), `driver` (stops the loadout first; keeps the open / proprietary kernel module flavour unless `--open` / `--proprietary`, `--dry-run` prints the package), `model-add` / `model-remove` |
| `setup-systemd-service.sh` | Install systemd units for auto-start, daily backup, and 6-hourly health check *(sudo)* |
| `security-hardening-audit.sh` | Audit container privileges, SSH config, UFW, secret exposure, Authentik and Caddy |
| `deploy-ui.sh` | Build the React UI, then rebuild and restart the loadout-manager container (`--build-only`, `--docker-only`). Does not restart it while a loadout switch or other work a restart would cut off is running (an image update, a secret rotation, ...). Run as your own user, not root; except with `--build-only` it checks `docker/.env` first, and `--docker-only` needs the UI build. If it fails after stopping the container, or with the container already stopped, it says so and gives the command |
| `test-coding-agent.ps1` | From a Windows client: smoke test of the coding stack (model and context window, tool calls, autocomplete, embeddings, speed, OpenHands settings) |
| `block-copilot-hosts.sh` | On a Linux client (not the workstation): block GitHub Copilot's host names in `/etc/hosts`; dry run by default ([runbook](../docs/runbooks/local-models.md#blocking-copilot-optional)) |
| `overseer.py` | Client of the OpenHands overseer API, from any machine (opt-in service, off by default; see `docs/runbooks/openhands-overseer.md`) |
| `setup-ufw.sh` | Host firewall: dry run / `--apply` / read-only `--check` audit against `docker/compose.*.yml` (see `docs/runbooks/ufw-setup.md`, `docs/security/access-model.md`) |
| `sync-checkpoints.sh` | Upload training checkpoints from `/data/checkpoints/` and the LoRAs in `/data/models/comfyui/loras/` to MinIO. Deletes nothing unless `--keep N` or `SYNC_CHECKPOINTS_KEEP` is set: then only the newest N checked copies of each source are kept, and **a file deleted locally is eventually deleted in MinIO too, once N newer copies exist**. `--dry-run` previews; MinIO full: `--keep 1 --prune-only`; see `--help`. Needs `mc` on the host (the script says how to copy it out of the MinIO image). Exits 1 when it uploads nothing and cannot list the bucket |
| `predeploy-check.sh` | Read-only preview: for every existing container, would `docker compose up` leave it alone, recreate it, or fail on a project mismatch; also reports a container that was made from another folder or whose image differs, and Postgres roles that reject their `docker/.env` password or could not be tested. Exits 1 on an unfinished write of `docker/.env` (a `docker/.env.bak-write-*` that differs from it), as it does for a vLLM container that would be recreated (also for its image), a project mismatch, a password that a service uses and that is rejected or could not be tested, a Docker older than 28 while `mcp-fetch` or `mcp-browser` is wanted, or anything listed as `NOT-CHECKED` (a compose file that does not render, a failed `docker ps`, or no answer about Docker's version); 2 on usage errors, an env file it cannot read or a missing docker |
| `enable-gpu-persistence.sh` | Keep NVIDIA persistence mode on through the distro `nvidia-persistenced` with a drop-in. Dry run by default, `--apply` to change the host *(sudo)* |
| `check-nvlink.sh` | Read-only: does every GPU have its 4 NVLink links up (`--links N` for another count)? Exits 0 when all are active, 1 when a link is down or a GPU's status cannot be read, 2 when nvidia-smi is missing, fails or lists no GPU. `deploy-phase02.sh --post-reboot` runs it and warns on a non-zero exit; `configs/drivers/verify-drivers.sh` check [5] runs it and fails on any non-zero exit |
| `install-backup-timer.sh` | Install the nightly `backup.sh` systemd timer; its service waits for `/data` to be mounted. Run again, it keeps the installed time and mode (`--remove` to delete it) *(sudo)* |
| `release.sh` | Release helper: `check`, `bump X.Y.Z`, `changelog` (joins `changelog.d/` into `CHANGELOG.md`), `notes`, `tag`; local only, see `docs/releasing.md` |

```bash
# Common one-liners
bash scripts/healthcheck.sh
bash scripts/backup.sh
bash scripts/backup.sh configs          # configs only (fast)
sudo bash scripts/setup-systemd-service.sh
```

---

## Data and ML scripts

| Script | Purpose |
| ------ | ------- |
| `setup-minio-buckets.sh` | Create the 5 MinIO buckets and the 90-day expiry on `outputs` (idempotent; `--check` to verify only). `OUTPUTS_EXPIRY_DAYS=N` changes the period; without it an existing rule, in days or by date, is kept. A rule added by hand with `mc` for the whole bucket with only a number of days looks like the script's own: with the variable set it is changed, or removed as an extra copy. Rules with a prefix, tags, size limits, an expiry date, other actions or a name of their own are never touched. Run by `deploy-phase09.sh` |
| `setup-qdrant.py` | Create the 4 Qdrant collections (768-dim, `nomic-embed-text`); idempotent, standard library only, `--check` to verify. An existing collection must be one `ingest-documents.py` can use (one unnamed vector, 768 wide, Cosine, float32 or float16); otherwise it says what is different, changes nothing and exits 1. Run by `deploy-phase09.sh` |
| `ingest-documents.py` | Chunk and embed documents into Qdrant: the `/data/documents/{research,code,security}` directories, or named files (`FILE... [--collection documents]`). A re-run replaces a file's chunks, and nothing of the earlier version stays next to new chunks; a file of which no chunk could be embedded keeps it. Stops after 5 failed embeddings in a row if a short test embedding fails too, or after 3 Qdrant timeouts in a row; the collection must exist. Do not run two ingests of the same files at once. Of HTML only the visible text is stored, and a chunk too long for the embedding model is cut further. Text must be UTF-8 or UTF-16 with a BOM (an HTML page may name another charset); content starting with `%PDF-` is read as a PDF. Without file names only regular files inside the three directories are read, and what is passed over is listed. Files over `--max-file-mb` (100), PDFs over `--max-pages` (2000), texts over `--max-chunks` (5000) and files whose reading and chunking take longer than `--max-file-seconds` (120, at most 86400) are passed over with a `SKIP` line and keep their earlier version (0: no limit). Output comes line by line, also through a pipe or ssh; if its reader goes away (`| head`, a dropped connection) the run goes on without it. Ctrl-C (through ssh only with `ssh -t`) or SIGTERM ends with a short summary (exit 130 or 143), also on stderr when stdout is not a terminal. Exits 1 if a file was not ingested, or if none of the three directories exists |
| `whisper-realtime.py` | Stream microphone audio to Whisper over WebSocket. Records from the system's default input; `--list-devices` shows the inputs and `--device NUMBER_OR_NAME` picks one. Whisper ends the session after a pause of about 2.5 s; Ctrl+C stops earlier and waits for the last words (a second one quits without them, exit 130); exits 1 if the microphone or the connection fails, or Whisper reports an error or ends the session in any other way than it normally does |
| `convert_labelstudio_to_alpaca.py` | Convert Label Studio JSON exports to Alpaca fine-tuning format. `--default-instruction TEXT` for exports without an instruction field (captioning); of several annotations on a task, the first non-cancelled one with textarea text is used; exits 1 if no record is produced. Needs write access to the output's directory (it writes a temporary file there and renames it); a read-only output file is refused |

```bash
python3 scripts/setup-qdrant.py          # initialise Qdrant collections

# ingest-documents.py needs packages; a venv, because PEP 668 hosts refuse pip into the system Python
python3 -m venv ~/.local/share/beta-forge/ingest-venv
~/.local/share/beta-forge/ingest-venv/bin/pip install requests qdrant-client pypdf cryptography   # pypdf: PDF files; cryptography: encrypted ones
~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py                # ingest /data/documents/
~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py notes.md report.pdf --collection documents

# whisper-realtime.py: distro packages (PEP 668 hosts refuse pip into the system Python).
# From a client machine, open the SSH tunnel described at the top of the script first.
sudo apt install -y python3-pyaudio python3-websockets
python3 scripts/whisper-realtime.py      # live speech transcription, default microphone
python3 scripts/whisper-realtime.py --list-devices
python3 scripts/whisper-realtime.py --device usb   # or its number from the list
```

---

## What still needs a browser

These steps cannot be automated — visit each URL after `deploy-all.sh` completes:

| Service | URL | Action |
| ------- | --- | ------ |
| Authentik | `http://<WORKSTATION_HOST>:9080/if/flow/initial-setup/` | Create admin account |
| n8n | `https://ai.local/n8n/` | Complete first-run owner setup at once (needs the hosts entry, see the main README) |
| Langfuse | `https://langfuse.ai.local` | Create the first account; sign-up is off by default ([how](../docs/runbooks/caddy-subpaths.md#langfuse-accounts)) |
| Grafana | `https://ai.local/grafana/` (needs the hosts entry) | Nothing required: the GPU (12239), host (1860) and vLLM dashboards are provisioned in the Kovati folder; import 893 if you want per-container panels |

---

## Model downloads (run in background while services start)

Ubuntu 26.04 refuses `pip install` into the system Python (PEP 668), so `huggingface-cli` comes from a private venv that `scripts/lib/hf-hub.sh` sets up. Source it in the shell you download from (it needs `python3-venv`):

```bash
cd /srv/src/src/beta-workstation
source scripts/lib/hf-hub.sh && ensure_hf_hub

# vLLM — Qwen3.8-27B for the default 4-GPU stack (deploy-phase03.sh does this)
huggingface-cli download Qwen/Qwen3.8-27B-FP8   --local-dir /data/models/vllm/qwen3.8-27b-fp8 --exclude '*.gguf'
ln -sfn qwen3.8-27b-fp8 /data/models/vllm/large

# vLLM — pair A (GPU 0+3, 2x24 GB): the same model fits, so there is nothing more to download.
# This replaces the model pair A serves now, if there is one: readlink /data/models/vllm/current
ln -sfn qwen3.8-27b-fp8 /data/models/vllm/current
# nomic-embed-text (vllm-embed) downloads itself into /data/models/hf-cache
```

Another model for pair A must meet all of these:
- It is quantized in advance (FP8 or AWQ), or in bf16 has about 14B parameters or fewer. Qwen2.5-32B in bf16 is about 65 GB and does not load there.
- Weights and KV cache fit together in the two 24 GB cards. About 30 GB of weights is the most, and only for a model with a small KV cache such as Qwen3.8.
- It supports a context of 131,072 tokens. Otherwise vLLM does not start until you lower `--max-model-len`.

`docker/compose.inference.yml` sets the context, the tool-call parser and the served names of `vllm-pair-a`. The first name there is that of the abliterated finetune, and any model you link is served under it. Change it to match, or use the alias `current-model`.

`bash scripts/update-system.sh model-add <org/repo> [local-name]` does the venv setup and the download in one step.
