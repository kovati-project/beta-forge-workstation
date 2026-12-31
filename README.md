# AI Workstation

Self-hosted AI stack running on a Threadripper Pro 5955WX / 512GB RAM / 4× RTX A5500 (24 GiB each, 96 GiB VRAM; GPUs 0+3 and 1+2 are NVLink pairs).

**Access:** `kasemo@<WORKSTATION_HOST>`; the host address is set once in `docker/.env`, see [Changing the workstation host](#changing-the-workstation-host)

**Version:** see `VERSION`, [CHANGELOG.md](CHANGELOG.md) (what changed, and the upgrade notes for a running host) and [docs/releasing.md](docs/releasing.md) (a pull request adds its entry to [changelog.d/](changelog.d/README.md), not to `CHANGELOG.md`); a running host reports it at `GET /api/version`

**Docs:** [docs/README.md](docs/README.md) lists the runbooks and other pages in `docs/`.

---

## What's running

| Layer | Services |
|---|---|
| Inference | vLLM Qwen3.8-27B (8002, default, all 4 GPUs) + embeddings (8003); optional vLLM pair A/B (8000/8001), Huihui finetunes (FP8 8004/8005, bf16 8014/8015); ComfyUI (8188), InvokeAI (9090), rembg (8190) |
| UI | Open WebUI (3000), SearXNG (8080) |
| Orchestration | Loadout Manager (8800) — VRAM-aware GPU profile switching |
| Agentic | n8n (`ai.local/n8n/`), Dify (`dify.ai.local`), MCP servers |
| Training | Kohya_ss (7860), Axolotl, Unsloth, JupyterLab (`ai.local/jupyter/`; 8888), Label Studio (`ai.local/label-studio/`; 8081 is not usable for the UI, its pages link to `ai.local`) |
| Storage | MinIO (9000/9001), Qdrant (6333), PostgreSQL, Langfuse (`langfuse.ai.local`) |
| Monitoring | Prometheus (9091), Grafana (3001), DCGM GPU metrics ([what is collected](docs/runbooks/metrics.md)) |
| Auth | Authentik (9080), Caddy reverse proxy |
| Voice | Whisper STT (9099, only in loadouts that include it), Piper TTS (5000) |
| Code | OpenHands (`https://openhands.ai.local`; port 3003 is loopback only), Continue.dev |

Host ports on all interfaces: 80, 443, 3000, 8800, 9000, 9080, 9443.
(80/443 are Caddy, 9443 is Authentik's HTTPS port.) Every other port above is published on `127.0.0.1` only (#213); from another machine use the
Caddy names (`ai.local/...`, `*.ai.local`) or an SSH tunnel. A host can leave out the optional
services `langfuse`, `label-studio`, `mcp-filesystem`, `mcp-fetch`, `mcp-browser` and `openhands`
with `DISABLED_SERVICES` in `docker/.env`. The port list in
[plan/PROJECT_PLAN.md](plan/PROJECT_PLAN.md#key-ports-reference) is from planning and partly out of date.

---

## First-time deploy

The workstation runs from one git checkout, `/srv/src/src/beta-workstation`
(also reached as `/home/kasemo/share/src/beta-workstation`), updated with `git pull`.
See [scripts/README.md](scripts/README.md#deployment-model).

```bash
# 1. Clone the repo on the workstation (as kasemo)
ssh kasemo@<WORKSTATION_HOST>
git clone git@github.com:kovati-project/beta-forge-workstation.git /srv/src/src/beta-workstation
cd /srv/src/src/beta-workstation

# 2. First-time setup

bash scripts/init-secrets.sh       # generate all secrets
sudo bash scripts/setup-storage.sh # create /data/ directory tree

bash scripts/deploy-all.sh         # deploy phases 03–14
```

`deploy-all.sh` won't run until secrets and `/data/` exist.

If `/data` is a disk of its own, mount it (with a line in `/etc/fstab`) before `setup-storage.sh`:
a new, empty one then gets a [data-disk marker](docs/troubleshooting-runbook.md#the-data-disk-marker),
so that the scripts notice when it is missing. For a disk already in use, run
`bash scripts/mark-data-disk.sh`.

Phase 06 builds the web UI (`ui/`, with Node.js from phase 02) into `loadout-manager/static/` before it builds the loadout-manager image; after a UI-only change, `bash scripts/deploy-ui.sh` rebuilds and restarts just that.

### deploy-all.sh flags

```bash
bash scripts/deploy-all.sh                    # all phases (03–14)
bash scripts/deploy-all.sh --from 08          # resume from phase 08
bash scripts/deploy-all.sh --from 08 --to 10  # range
bash scripts/deploy-all.sh --phase 13         # single phase
bash scripts/deploy-all.sh --validate         # run validate-phaseNN.sh after each phase
bash scripts/deploy-all.sh --dry-run          # list phases without executing
```

---

## On-server development

### Sync a code change from Windows

Push the change to GitHub first; the script runs `git pull --ff-only` in the host checkout.

```powershell
$env:WORKSTATION_HOST = 'kasemo@kovati.home.arpa'   # ssh target

# Pull only (no deploy); -DryRun shows the incoming commits and changes nothing
.\sync-and-deploy.ps1

# Pull and redeploy a specific phase
.\sync-and-deploy.ps1 -Deploy -Phase 06
```

### Apply changes directly on the server

```bash
ssh kasemo@<WORKSTATION_HOST>
cd /srv/src/src/beta-workstation

# Redeploy a single phase
bash scripts/deploy-phase06.sh

# Or restart a specific compose stack manually
docker compose -f docker/compose.webui.yml up -d --force-recreate
# GPU services (vLLM, Kohya, ComfyUI, trainers) sit behind compose profiles, so a
# bare `up -d` on compose.inference.yml / compose.training.yml / compose.studio.yml
# starts nothing; re-activate the loadout instead:
curl -X POST http://localhost:8800/activate/<active-profile>
```

---

## Restarting services

### Restart everything

```bash
bash scripts/start-all.sh
```

Services start in dependency order: storage → monitoring → auth (Authentik) → loadout manager → Caddy (unless `CADDY_ENABLED=false` or its Caddyfile is not deployed yet) → the GPU loadout that was active before (re-activated through the loadout manager; no inference stack is started directly, and none if there was no active loadout) → Label Studio → Open WebUI and SearXNG → agentic (n8n, MCP servers) → code generation (OpenHands) → voice (Piper; Whisper comes with its loadout) → Dify, only with `DIFY_AT_BOOT=true`. Services listed in `DISABLED_SERVICES` are skipped.

The systemd unit's stop step stops Dify. To have it started again after a reboot or a restart of `ai-workstation.service`, set `DIFY_AT_BOOT=true` in `docker/.env`. Before turning it on, deploy Dify once by hand (the command below), or at least pull its images: the setting also creates a Dify that was never deployed, and a pull does not fit in the time the boot has. Its database is started but never recreated; if it (or Dify's Redis) is not healthy, the services that need it are not started. The Dify step is time-limited (300 s by default, less when the boot has used up most of the unit's 600 s). If Dify fails or has not started by then, services that were still waiting (on `dify-api`, say) stay stopped; the script says what to run, finishes with its health check and summary, and exits non-zero. Without the setting, start Dify by hand with the command `deploy-phase08.sh` prints (`docker compose -f docker/compose.agentic.yml up -d dify-api dify-worker …`).

### Restart a single stack

```bash
docker compose -f docker/compose.<stack>.yml restart
```

Stack files in `docker/`:

| File | Services |
|---|---|
| `compose.inference.yml` | vLLM (4-GPU default + embeddings, pair A/B and Huihui profiles), Whisper; every service is behind a compose profile |
| `compose.webui.yml` | Open WebUI, SearXNG |
| `compose.loadout.yml` | Loadout Manager |
| `compose.storage.yml` | MinIO, Qdrant, PostgreSQL, Langfuse |
| `compose.monitoring.yml` | Prometheus, Grafana, Alertmanager, DCGM exporter, Node Exporter, cAdvisor |
| `compose.auth.yml` | Authentik |
| `compose.caddy.yml` | Caddy |
| `compose.agentic.yml` | n8n, Dify, MCP servers (`mcp-code-exec` is behind a compose profile) |
| `compose.training.yml` | Kohya_ss, Axolotl, Unsloth, JupyterLab, Label Studio (all but Label Studio are behind compose profiles; JupyterLab uses GPU 0) |
| `compose.studio.yml` | ComfyUI, InvokeAI, rembg (ComfyUI and InvokeAI are behind compose profiles) |
| `compose.codegen.yml` | OpenHands |
| `compose.voice.yml` | Piper (CPU, always on; `piper-openai` serves it on 5000). Whisper is not here: it uses GPU memory, so it lives in `compose.inference.yml` and runs with the loadouts that include it |

### Restart a single container

```bash
docker restart vllm-4gpu
docker restart open-webui
docker restart loadout-manager
```

### Check what's failing

```bash
bash scripts/healthcheck.sh        # full health check + GPU status + active loadout
docker ps -a                       # see stopped containers
docker logs <container> --tail 50  # recent logs
```

---

## Updating what's running

### Pull latest Docker images and restart

```bash
bash scripts/update-system.sh images               # unprofiled services plus the active loadout
bash scripts/update-system.sh images --all-profiles # every image, GPU ones included
bash scripts/update-system.sh images compose.inference.yml  # one stack
```

Running containers keep their old image until recreated. GPU services are recreated
by re-activating the loadout (it reloads its models):

```bash
curl -X POST http://localhost:8800/activate/<active-profile>
```

Other stacks: `docker compose -f docker/compose.<stack>.yml up -d <service>`.

### Add / remove models

Models are Hugging Face checkpoints under `/data/models/vllm/`; a vLLM service
serves whichever one its slot symlink (`current`, `current-b`, `large`) points at.
The loadout manager's Resources page (Models tab) does the same as:

```bash
bash scripts/update-system.sh model-add <org>/<repo> <name>
ln -sfn <name> /data/models/vllm/current     # pair A slot
bash scripts/update-system.sh model-remove <old-name>
```

A link must stay inside `/data/models/vllm/`, the only model directory the vLLM
containers see. The Loadout page warns before a switch when a slot holds no model they
can load.

A slot's vLLM flags in `compose.inference.yml` are written for the model it holds now
(see the comments on `vllm-pair-a` there): a pair slot fits a pre-quantized model or a
bf16 one of about 14B or less, `--max-model-len` (131072 for the pair slots) must not be
more than the new model's own context length or vLLM does not start, and
`--served-model-name` is the name clients ask for. Change them with the symlink.

The default slot `large` holds Qwen3.8-27B-FP8, which VS Code Copilot Chat,
Continue.dev, OpenHands, Open WebUI, n8n and Dify all use while `inference-4gpu` is active (`configs/continue/`,
`configs/vscode/chatLanguageModels.json`). `vllm-4gpu`'s flags are specific to
that model family; check them before pointing `large` elsewhere.

### Update NVIDIA drivers

```bash
bash scripts/update-system.sh driver latest --dry-run   # print the package, change nothing
bash scripts/update-system.sh driver latest
```

The installed kernel module flavour (open or proprietary) is kept; `--open` or `--proprietary` changes it. Blackwell and newer GPUs (RTX 50xx, RTX PRO Blackwell, B-series) only work with the open modules, so the proprietary flavour is refused while one is in the machine. With no driver installed, the proprietary flavour is chosen unless such a GPU is present.

This stops GPU services, upgrades the driver, and reboots. It aborts before installing anything if the GPU services cannot be confirmed stopped (a refused or failed `/stop`, a failed `compose down`, or a process still on a GPU); add `--force` to install anyway. If the loadout manager enforces auth, set `LOADOUT_API_KEY` (environment or `docker/.env`). After reboot: `bash scripts/start-all.sh`.

The install scripts, `scripts/deploy-phase02.sh` and `configs/drivers/install-nvidia.sh`, follow the same flavour rules when they are run again on a host that has a driver; `DRIVER_FLAVOUR=open` or `proprietary` takes the place of the options. They install `DRIVER_VERSION` (default 595); when it is not set and the installed branch is newer, that branch is kept. `install-nvidia.sh` has to be run from a checkout of the repository, because it uses `scripts/lib/nvidia-driver.sh`.

### Check for available updates

```bash
bash scripts/update-system.sh check
```

### Dependency security scan

`.github/workflows/dependency-scan.yml` checks the lock files for known advisories: `pip-audit` on every `requirements*.txt` (and any other `*.txt` lock with hashes), and `npm audit` on every `package-lock.json`. It runs weekly (Mondays), by hand (Actions → dependency scan → Run workflow) and on pull requests that change a `*requirements*.txt`, a file in `.github/requirements/`, a `package-lock.json` or the workflow. It blocks no merge: on a pull request, findings are a warning on the run and the jobs pass; the weekly and manual runs fail. The run's summary lists the results per file.

`pip-audit` fails on any advisory, and on a pin it cannot audit (`--strict`); until such a pin is dealt with, it hides the other findings in its lock. `npm audit` fails on high or critical ones in the shipped dependencies; dev tools and lower severities are listed only.

Limits:

- Pins whose platform marker does not match the Linux runner (`sys_platform == 'win32'`, for example) are not audited.
- The `npm install -g` in the MCP filesystem image (`docker/mcp/filesystem/Dockerfile`) has no lock file and is outside the scan.

To act on a finding:

1. Note the package, the advisory ID and the fixed version from the summary.
2. Python: the lock scripts (`loadout-manager/lock.sh`, `overseer/lock.sh`, `docker/mcp/lock.sh`, `.github/requirements/lock.sh`) ignore releases newer than their `EXCLUDE_NEWER` date, so move that date past the fixed release, raise the version in the `.in` file if it is pinned there, run the script and commit the result. Never edit a lock by hand. `loadout-manager/requirements-uv.txt` is regenerated as its header describes.
3. npm: in `ui/`, run `npm update <package>` (or `npm audit fix`) and commit `package-lock.json`.
4. No fixed version, or the flaw cannot be reached from this code: record that in an issue. The weekly run stays red until it is fixed.

---

## Loadout profiles

The Loadout Manager allocates GPUs between workloads. Switch profiles via:

```bash
curl -X POST http://localhost:8800/activate/inference-pair-a
curl http://localhost:8800/status
```

The API controls Docker on the host. Turn on `LOADOUT_REQUIRE_AUTH=true` and
create an API key (then add `-H "Authorization: Bearer nk_..."` to the writes above;
`-H "X-API-Key: nk_..."` is accepted too). `/activate` and `/stop` are admin-only, like
the other routes that change what runs on the host: use an `admin`-scope (or legacy
unscoped) API key, or sign in as a member of the admin group (`LOADOUT_ADMIN_GROUP`,
default `authentik Admins`). A read-only-scoped key (any other scope, which includes the
UI's default selection) and an ordinary Authentik user get 403. `/status` needs no
credentials. See [docs/security-api-access.md](docs/security-api-access.md) for the
lockout-safe steps, the full list of admin routes and the CSRF rules. A running loadout
manager lists every route at `http://<WORKSTATION_HOST>:8800/docs` (OpenAPI JSON at
`/openapi.json`; with enforcement on, both need credentials too).

| Profile | GPUs | VRAM (GiB) | Use case |
|---|---|---|---|
| `inference-4gpu` | all | 90 | **Default.** Qwen3.8-27B (coding + chat) + embeddings, speech-to-text |
| `inference-4gpu-large` | all | 98 | Same `vllm-4gpu` container with its own TP/PP setting, a slot for 130B+ models; speech-to-text, no embeddings |
| `inference-huihui-4gpu` | all | 90 | Huihui Qwen3.8-27B abliterated, bf16 (8014) + embeddings, speech-to-text |
| `inference-huihui-coder-4gpu` | all | 90 | Huihui Qwen3.8-27B Coder390 abliterated, bf16 (8015) + embeddings, speech-to-text |
| `inference-huihui-fp8-dual` | 0+3 / 1+2 | 92 | Two models at once, one per NVLink pair (FP8; 8005 coder, 8004 base) + embeddings, speech-to-text |
| `inference-pair-a` | GPU 0+3 | 44 | 32B–40B vLLM TP=2 (+ embeddings on GPU 1) |
| `inference-pair-b` | GPU 1+2 | 44 | Second parallel model |
| `image-studio` | GPU 0 / 1+2 | 72 | ComfyUI (+ rembg) on GPU 0, the pair B model on GPU 1+2 |
| `training-lora-image` | GPU 1+2 | 48 | Kohya image LoRA (+ Label Studio) |
| `training-lora-text` | all | 90 | Axolotl FSDP fine-tune |
| `training-unsloth` | GPU 0+3 | 48 | Unsloth LoRA fine-tune |
| `idle` | none | 0 | No GPU services |

VRAM is the profile's `vram_required_gb` in
[loadout-manager/profiles.yaml](loadout-manager/profiles.yaml): GiB in total over the
loadout's own GPUs, despite the field's name. Whisper's 2 GiB is added on top in the loadouts that
include it, which is how `inference-4gpu-large` reaches 98 on 96 GiB of cards; the activation gate
checks the free memory per GPU, not this total.

---

## Backup and recovery

```bash
sudo bash scripts/backup.sh             # full backup to /data/backups/YYYYMMDD-HHMMSS/
sudo bash scripts/backup.sh configs     # configs, docker/.env, LoRA adapters, recent checkpoints
sudo BACKUP_PROMETHEUS=1 bash scripts/backup.sh   # also archive the Prometheus TSDB
```

Systemd units (installed by `deploy-all.sh` phase 14) run a daily backup automatically (03:30).
A failed run, no successful run for more than 26 hours, or no run to read raises a Prometheus
alert and shows on Settings → Backups; `healthcheck.sh` reports these and a stopped timer (see
[Backup alerts](docs/troubleshooting-runbook.md#backup-alerts-failed-overdue-or-no-data)).

The backup service waits for `/data` to be mounted. With a
[data-disk marker](docs/troubleshooting-runbook.md#the-data-disk-marker) set, `backup.sh` also refuses
to run when `/data` does not hold it, and then writes and removes nothing.

The Prometheus TSDB is not archived by default — it is the bulk of every nightly backup and a tar
of a live TSDB is not crash-consistent; `BACKUP_PROMETHEUS=1` archives it anyway. Optional
sources that are not present (Dify when it is not deployed, Grafana data, the service directories
under `/data`) are listed as `SKIPPED` in the run's `MANIFEST.txt`; a skip never fails the run.
The core Docker volumes (`open-webui-data`, `label-studio-data`,
`postgres-data`, `qdrant-data`, `invokeai-db`) are different: if one does not exist (renamed, removed)
while its service is deployed (a container named `open-webui`, `label-studio`, `postgres`, `qdrant`
or `invokeai` exists, in any state) the run is marked FAILED, retention is skipped and the log names the volume. If no such
container was ever created on the host, the source is `SKIPPED` ("service not deployed") instead. A volume whose name matches several
leftover volumes with none mounted by a container (typical after `docker compose down` with a
duplicate from an older project name) is a **failure** for `open-webui-data`, `postgres-data` and
`qdrant-data`: the live volume cannot be identified, so the run is marked FAILED,
retention is skipped and the log names the volume. Start the stack or remove the stale volume
and re-run. The other sources differ: several unmounted `label-studio-data` copies are all archived
(as `label-studio.<volume>.tar.gz`; still a failure if a `label-studio` container exists and mounts
none of them); a `label-studio` listed in `DISABLED_SERVICES` never fails the run (what is left of
its volume is archived, a missing one is `SKIPPED`); several `invokeai-db` copies are all archived whether mounted or not
(`invokeai-db.<volume>.tar.gz`); the optional ones (Dify, Prometheus, Grafana, `alertmanager-data`,
`comfyui-custom-nodes`) are `SKIPPED`. `MANIFEST.txt` says which volume each copy holds. The MinIO archive leaves out the `backups` bucket (the copies of these runs) and
the `models` bucket (weights are not part of `all`). Dify's database gets a logical dump
(`dify-db-dump.sql.gz`) next to its volume copy, like the other Postgres instances. If the `postgres`
or `authentik-postgres` container exists but is not running, its dump is FAILED like a missing core
volume; without a container, or for a stopped `dify-db`, the dump is `SKIPPED`.
Caddy's `caddy-config` volume (`ai-caddy_caddy-config`, only Caddy's `autosave.json`, which it
writes again at every start) is optional: a missing volume, or only stale copies, is `SKIPPED`.
Its certificates and local CA are in `/data/caddy`, archived as `caddy`. JupyterLab's notebooks
(`/data/notebooks`) are archived as `notebooks`; a host that has no such directory skips them.
`/data/datasets` is **not** backed up by default (it can be large): each `all` run lists it as
`SKIPPED datasets` with how to turn it on. Set `BACKUP_INCLUDE_DATASETS=true` in `docker/.env`
(`true`/`false`; any other value marks the run FAILED) and `all` also writes `datasets.tar.gz`;
`bash scripts/backup.sh datasets` archives it alone whatever the setting. `volumes`, `configs` and
`models` never include it.
No mode archives `/data/documents`, `/data/outputs` (generated images), `/data/audio`,
`/data/unsloth`, `/data/openhands/workspace` or `/data/openhands/overseer`: `all` and `volumes`
list each one that holds files as `SKIPPED`. Copy them yourself if you need them. The same goes
for models that cannot be downloaded again (merged, converted or trained here): `all` and
`models` list `/data/models/comfyui` (`all` and `configs` archive its LoRAs) and
`/data/models/invokeai`, and `all` also `/data/models/vllm` (`bash scripts/backup.sh models`
archives it).

Every run is also copied to the MinIO bucket `local/backups`. If the `mc` alias in the container is
gone (recreating MinIO drops it), the backup saves it again from the container's own keys. Where the
`minio` container exists, running or not, a copy that cannot be made marks the run FAILED
(`minio-sync`); a host that never created it lists the copy as `SKIPPED`. While files are being
copied the run reads as incomplete, so one that is killed outright then is never a success.
A failed MinIO copy does not stop the pruning of old local runs, as the local run is complete;
the MinIO copies are pruned only after a complete copy. If it says the bucket `backups` is
missing, run `bash scripts/setup-minio-buckets.sh`.

In an `all` run the datasets come last, after the other archives, `MANIFEST.txt`, the MinIO sync and
the pruning of old runs, so an archive that takes hours or fills the disk costs none of those.
Until the archive is made and verified, `MANIFEST.txt` lists the datasets as not finished and the
API and health checks read the run as incomplete, never as a success (so also for good after a
power loss or `SIGKILL`); then it is written again and copied to MinIO with `datasets.tar.gz`.

A datasets step that fails (including the timer's 6 h timeout, or a setting that is neither `true`
nor `false`) marks the run FAILED and leaves no partial `datasets.tar.gz`, but old runs are still
pruned: only a failure to back up one of the other sources stops that. So if the datasets keep failing, after
30 days no copy of them is left. A run that is killed outright can leave `datasets.tar.gz.partial`
in its directory, which is not a usable archive. In mode `datasets`, where they are the whole run,
a failure prunes nothing.

The archive is a full gzip copy with nothing excluded, pruned after 30 days like every run (the newest 7 full backups stay) and
copied to MinIO like the other archives, so plan for up to 30 copies (after a long pause
up to 7 older ones as well) under `/data/backups` plus as
many in MinIO; `BACKUP_MIN_FREE_GB` (default 20) is only checked before the run starts and does not
estimate the dataset size. Its restore command is in the run's `MANIFEST.txt`.
`/data/configs` is no longer read:
nothing writes there (training configs live in the repository's `configs/`, which is archived
as `project-configs`).

**Backups contain secrets and must be stored accordingly.** `docker/.env` (Authentik secret key,
database passwords, API keys) is copied to `docker-env` in every run, and the n8n, Authentik
and database archives hold credentials too. Run directories are created mode 700 and every file
inside mode 600 (whatever the umask or the mode of `/data/backups`); `docker-env` is not
uploaded to MinIO, the other archives are. Keep `/data/backups` on a disk only the owner can
read, encrypt any copy that leaves the host, and do not put a run in a shared location, a
ticket or a chat. Restore `docker-env` to `docker/.env` with mode 600. MinIO copies under
`local/backups/` are pruned with the same 30-day retention as local runs, by a run whose own copy
is complete.

The newest 7 full backups are never pruned, however old they are, here and in MinIO. So the first
good run after a long pause, or after a wrong clock, does not remove every older backup. A full
backup is a run in mode `all` in which nothing failed or was cut off but the datasets or, for the
local run, its MinIO copy. Runs in the other modes are pruned by age alone, and a run dated in the
future (made while the clock was wrong) is kept but does not count as one of the 7. When an older run cannot be
read, nothing is pruned in that place, and the log says so.

The UI (Settings → Backups, Storage → Run Backup Now) runs the same `backup.sh all` in a
short-lived helper container and lists the runs found under `/data/backups/`. Restore is
manual: follow the steps in the run's `MANIFEST.txt`, stopping the affected services first.

A run kept only on this machine is lost with it: the MinIO copy is on the same machine. Copy runs
off the host yourself. If the machine is gone, follow
[Restore onto a new machine](docs/runbooks/restore-new-machine.md).

Delete (Settings → Backups) removes the local run, not its MinIO copy. It is refused, with the
reason, while the run may still be in use, also when the nightly timer started it: as long as
`backup.sh` is working on it (it holds a lock on the run directory until it ends, MinIO sync
included), and, for a run with no complete `MANIFEST.txt`, until nothing in it has been written
for 6 hours. A link in place of a run directory is not deleted either.

---

## Manual browser steps after first deploy

These cannot be automated — visit after `deploy-all.sh` finishes:

| Service | URL | Action |
|---|---|---|
| Authentik | `http://<WORKSTATION_HOST>:9080/if/flow/initial-setup/` | Create admin account |
| n8n | `https://ai.local/n8n/` | Complete owner setup at once (needs the hosts entry below) |
| Langfuse | `https://langfuse.ai.local` | Create the first account: sign-up is off by default, [open it first](docs/runbooks/caddy-subpaths.md#langfuse-accounts) (needs the hosts entry below) |
| Grafana | `https://ai.local/grafana/` (port 3001 is loopback only; needs the hosts entry below) | The GPU (12239), Node Exporter Full (1860) and [vLLM](docs/runbooks/metrics.md#vllm-dashboard) dashboards are provisioned in the Kovati folder; import 893 (Docker container stats) if you want it |
| Authentik | `https://auth.ai.local/if/admin/` | Set the embedded outpost's `authentik_host` to `https://auth.ai.local/` so the SSO login stays on HTTPS ([runbook](docs/runbooks/authentik-https.md)) |

Clients reach the proxied services through Caddy by name. Add the names to the
client's hosts file (`/etc/hosts`, or `C:\Windows\System32\drivers\etc\hosts`).
`webui.ai.local` (Open WebUI), `dify.ai.local` (Dify), `openhands.ai.local` (OpenHands)
`langfuse.ai.local` (Langfuse), and `comfyui.ai.local`, `invokeai.ai.local`, `kohya.ai.local`
and `unsloth.ai.local` (their host ports are loopback only, #213) cannot live under a path prefix and need the Authentik
step in [docs/runbooks/caddy-subpaths.md](docs/runbooks/caddy-subpaths.md). `overseer.ai.local` is the OpenHands
overseer API (loopback-only port 3004, #291; [runbook](docs/runbooks/openhands-overseer.md)):

```text
<workstation-ip>  ai.local auth.ai.local webui.ai.local dify.ai.local openhands.ai.local langfuse.ai.local comfyui.ai.local invokeai.ai.local kohya.ai.local unsloth.ai.local overseer.ai.local
```

---

## Configuration

Settings and secrets live in `docker/.env`; [`docker/.env.example`](docker/.env.example)
describes them. Environment settings of the Loadout Manager and MCP servers that
`docker/.env` does not reach are listed in [docs/configuration.md](docs/configuration.md).

---

## Changing the workstation host

Every browser-facing URL that carries the host (the SearXNG `base_url`, OAuth
redirect URIs shown by the loadout manager, and the URLs the deploy/validate
scripts print) comes from one value, `WORKSTATION_HOST` in `docker/.env`. It can be an IP or a hostname such as
`kovati.lan`; when unset it falls back to `10.10.10.2`. Service-to-service
traffic (Open WebUI, Caddy, Prometheus, n8n/Dify to vLLM) uses container names
on the Docker networks and does not depend on it. n8n, Dify and OpenHands reach the
active loadout's model at `http://loadout-manager:8801/v1`, model `kovati-chat`, which
follows a loadout switch ([docs/runbooks/stable-llm-endpoint.md](docs/runbooks/stable-llm-endpoint.md)).

To move the workstation to a new address:

```bash
# on the workstation
install -m 600 docker/.env docker/.env.bak-host &&             # a copy; delete it when all is well
  printf '\nWORKSTATION_HOST=<new-address>\n' >> docker/.env   # the last such line counts
bash scripts/init-secrets.sh --render-searxng          # re-renders base_url, keeps the key
docker compose -f docker/compose.monitoring.yml up -d  # Grafana
docker compose -f docker/compose.webui.yml up -d       # SearXNG
docker compose -f docker/compose.loadout.yml up -d     # loadout manager
```

`up -d` recreates only the containers whose configuration changed. Do not use
`docker compose restart`; it does not re-read `docker/.env`.

Client machines use two names for the workstation. The Continue.dev configs in
`configs/continue/` and `scripts/test-coding-agent.ps1` reach the models at
`https://ai.local/v1`, with an API key
([stable LLM endpoint](docs/runbooks/stable-llm-endpoint.md)). The script checks
OpenHands only through an SSH tunnel to port 3003, as its header explains.
Add one hosts entry per client, and an IP change is then a one-line edit there:

```text
# Windows: C:\Windows\System32\drivers\etc\hosts   Linux/macOS: /etc/hosts
<WORKSTATION_IP>  ai.local kovati.lan
```

If you set `WORKSTATION_HOST=kovati.lan` on the workstation too, give the
workstation itself the same hosts entry (or a local DNS record).

---

## Troubleshooting

See [docs/troubleshooting-runbook.md](docs/troubleshooting-runbook.md).

Quick triage:

```bash
bash scripts/healthcheck.sh        # identify failing services
docker logs <container>            # check error output
docker compose -f docker/compose.<stack>.yml config --quiet  # validate compose config (without --quiet it prints every secret)
```

Common fixes:

| Symptom | Fix |
|---|---|
| Docker not running | `sudo systemctl start docker` |
| Port already in use | `sudo ss -ltnp \| grep :<port>` shows what holds it; `docker stop <name>` if it is a container you don't need |
| GPU not visible | `nvidia-smi` — if fails, reboot and check driver |
| Secrets missing | `bash scripts/init-secrets.sh` |
| `/data/` missing | `sudo bash scripts/setup-storage.sh` |
| `/data` does not hold the data-disk marker | mount the disk; see [The data disk marker](docs/troubleshooting-runbook.md#the-data-disk-marker) |
| Container keeps restarting | `docker logs <name> --tail 100` |
