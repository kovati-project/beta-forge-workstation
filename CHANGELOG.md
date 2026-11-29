# Changelog

All notable changes to the Kovati workstation (loadout-manager, UI, compose
stacks and host scripts) are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions are
`0.MINOR.PATCH` while pre-1.0; see [docs/releasing.md](docs/releasing.md).

The version in `VERSION` is the single source of truth. A running
loadout-manager reports it at `GET /api/version` and in the UI sidebar.

## [Unreleased]

### Security

- JupyterLab no longer falls back to the token `changeme` when `JUPYTER_TOKEN` is unset: the `jupyterlab` service now refuses to start (exit 1, message in `docker logs jupyterlab`) when the token is empty or `changeme`. Nothing else is affected: `compose.training.yml` still renders and `down` works without the variable. `init-secrets.sh` already generated the token on a fresh install; `bash scripts/init-secrets.sh --ensure-jupyter-token` adds it to an older `docker/.env` and never rotates an existing value, and `start-all.sh`, `update.sh` and `deploy-phase07.sh` run that step.

### Added

- UI tests: `npm run test:ui` (Vitest, Testing Library, jsdom; no browser) renders every page, the Monitor tabs and the setup wizard against a shared mock of the loadout-manager API (`ui/tools/mock-api`, shaped after the backend routes) with data, with `{"available": false}` / empty answers, and with failing requests (network, 401, 500), and checks the interactions listed in `ui/README.md`. It runs in the `ui` CI job. `npm run screenshots` (opt-in, needs an installed Chrome) writes a PNG of every page at 1440 and 900 px from the same mock.
- Monitor: GPU usage history (#198). New `GET /api/metrics/gpu/history?range=1h|4h|8h|12h|24h` and `GET /api/metrics/system/history` read utilisation, VRAM, temperature and power per GPU, and CPU, RAM and storage, from Prometheus (`query_range`, at most 289 points per series), so history exists for times the page was closed and survives a loadout-manager restart. Both need credentials when API enforcement is on, and answer `{"available": false, "reason": ...}` when Prometheus is unreachable or has no data. The graphs are plain SVG with the alert thresholds as reference lines (temperature 83/90 °C, the 230 W power limit). Host check: the PromQL has only been exercised against a stub (see the PR).

### Changed

- Monitor page layout (#198): tabs Overview (Hotspots, Resource history with a 1h/4h/8h/12h/24h selector that is remembered across reloads, and live Monitors tiles), Alerts (active alerts in full plus history), Logs and Traces. The tab is in the URL (`#/monitor/logs`). The active-alerts banner is a one-line summary that links to the Alerts tab.
- `GET /api/metrics/gpu` no longer returns `vram_history` (the 30-minute in-memory VRAM sparkline, only filled while the page was open); use `/api/metrics/gpu/history`. `GET /api/metrics/system` now also returns `cpu_cores`, the per-core load for the CPU heatmap.
- UI: a loadout switch that stopped whisper-stt for its VRAM now shows a notice on the Dashboard's active-loadout card and the Loadout page (`/status` `whisper`: stopped, restarted, or left stopped, with GPU and amount). A switch that stops whisper and then fails or aborts now reports `left_stopped` ("the switch failed, so whisper was not restarted") instead of staying at `stopped`.
- UI: the Monitor page has an "Alert Channels" panel: which email/webhook channels are configured (settings only, no secrets), the last delivery result, and a "Send test" button. Read-only; the channels stay configured in `docker/.env`.
- UI: a backup run that skipped items (a source not present, a database container not running) is shown as "completed with N skipped" with the list, not as plain success, on the Backups page and the Resources storage tab. `/api/backup/history` runs carry a new `skipped` list and `/api/backup/config` `last_backup` gains `skipped` and `failed`; `status` is unchanged.
- UI: the setup wizard's network step shows the server's error (for example a 400 for a bad jumpbox IP) instead of staying silently on the form. Deleting a dataset file or vector collection and re-embedding show the server's `detail` instead of a fixed message.
- `GET /api/metrics/containers` now returns `{"available": true, "containers": [...]}` (or `{"available": false, "reason": ...}` when Prometheus cannot be queried) instead of a bare list. `cpu_percent` comes from cAdvisor, `restarts` and `oom_killed` from Docker, and each is `null` when its source did not answer; they used to be hard-coded `0`, `0` and `false`. The Monitor container table shows a dash for `null`.

### Fixed

- Resources > Vectors showed "No vector collections" for a working Qdrant: `GET /api/vectors/collections` returned Qdrant's raw `{result: {collections: [{name}]}}` while the tab read `collections` with counts. It now returns `{"collections": [{name, count, dimension}]}` (points and vector size from each collection's info, `null` when that cannot be read, shown as a dash; Qdrant has no cheap disk size, so that column is gone).
- Resources tabs show the error when their request fails (Models, Vectors, Storage summary, backup history) instead of an empty list. Datasets and Checkpoints say "listing is not available yet" (the backend has no route for them, UI-1) and no longer request `/api/storage/buckets/{training,checkpoints}`.
- Resources > Storage "Backup Management > Schedule" was an editable box prefilled with an invented `0 6 * * *`; it now shows the real schedule from `GET /api/backup/config` (the systemd timer), "Not installed", or "Unknown", read-only.
- `POST /api/assistant/test` and `PUT /api/assistant/config` refuse backend URLs that point at link-local/cloud-metadata addresses (`169.254.0.0/16`, `fe80::/10`, `169.254.169.254`, `metadata.google.internal`, ...) or multicast, including numeric forms and names that resolve to them, with 422; loopback, LAN and hosted backends still work, and redirects are not followed. See `docs/security-api-access.md` (Refs #221).
- `/api/vectors/search` accepts Qdrant collection names with dots (`my.docs`); names made only of dots, and anything with `/`, `?`, `#`, `%` or a space, are still refused, and the name is URL-quoted (Refs #221).
- `api/secrets.py` no longer does `import main`: `main.py` binds itself with `secrets.bind_host` at import, so a second copy of the module (a test, `python main.py`) cannot end up with different state (Refs #221).
- Operations > Maintenance > Start Backup said "Backup complete" even when the run skipped items (a source not present, a database container not running). It now reads the run it just made (`GET /api/backup/history?n=1`) and shows "Backup completed with N skipped (not backed up)" with the list, in the warning colour; if the run cannot be read it says so instead of claiming a clean success, and a run with failures is shown as such.
- UI (found by the new page tests): the first-boot wizard probed the hardware in an endless loop and crashed on step 2 (the probe result was stored under the wrong name); `Btn label="..."` buttons were blank (Create New Key, Generate Key, Copy Token, MCP Test and Export, the Storage tab's Run Backup Now, checkpoint Load); the Expose page's OpenAI endpoints and MCP servers read `/api/services` as a list and never left "Loading", and a failed `/api/keys` blanked the whole UI; the Monitor log viewer read `lines` instead of `logs`, parsed the plain-text stream as JSON, threw on a half-typed regex and rendered log text as HTML; the top bar said "Dashboard" on Voice, Operations and Admin; Platform Setup asked for `/api/platform/setup`, which does not exist, and so always said "Pending"; a service card showed an invented "CPU: 0.0%". Failed requests now say so ("Unavailable: ...") instead of showing empty tables or "stopped" in API Keys, Expose, Alert History, Configuration, Stack Management, Authentik status, Platform Setup, the log viewer and the setup page.
- Monitor: the severity tags in Alert History were empty, and the CPU heatmap and RAM bars read fields the API never returned. The top bar said "Dashboard" on `#/monitor/<tab>`.
- Storage page: the partition and hardware usage bars always rendered at 0% (they passed `value` to a component that takes `pct`).
- The setup wizard's completion flag is now `/data/loadout-manager/.kovati-setup-complete`, the directory compose persists (as the reset marker already was in #166). `/data` itself is not mounted, so the old flag at `/data/.kovati-setup-complete` was lost whenever loadout-manager was recreated and the wizard came back. From this version on the flag survives recreates. The old path is still read and copied to the new one if it is found, but on the first update the old flag is already gone with the old container, so the host-derived status applies (all generated secrets in `docker/.env` plus a persisted profile); a host that finished the wizard but never activated a profile may see the wizard once. A wizard reset removes both paths. `GET /api/setup/status` `flag_path` shows the new path.
- The setup wizard's WireGuard private key is now stored at `/data/loadout-manager/wireguard/private.key` (0600, directory 0700), a path compose persists, so recreating loadout-manager no longer loses it and the wizard no longer generates a new key (which broke a tunnel already configured on the jumpbox) (#230). A key found at the old `/data/wireguard/private.key` is reused and copied over (also at startup, so a key still in the running container is saved before the next recreate); the old copy is left in place. Hosts whose old key is already gone need the new public key on the jumpbox once.

- `validate-phase03` to `08`, `deploy-phase08`, `deploy-phase13` and `deploy-ui.sh` no longer pipe `docker ps` / `docker compose config` / `docker inspect` / `docker exec ... env` into `grep -q` under `pipefail` (SIGPIPE made a running container or defined service look absent now and then). They use `container_running` and the new `output_has` from `scripts/lib/loadout-state.sh`; container checks now match the exact name. A test fails if the pattern comes back in a script that enables `pipefail`.
- `GET /api/services/{name}/logs/stream` takes an optional `tail` (0 to 20000, else 400; 0 = new lines only). Without it the whole container log is still replayed first, as before. The service card now backfills 100 lines and follows with `tail=100`, dropping the overlap by timestamp, instead of appending the entire log after the backfill; the training log view asks for `tail=200`, the most it ever keeps.
- `POST /api/stack/update` now recreates `authentik-worker` right after `authentik` (same image), so the server and worker no longer run different versions after an update. If the server's apply fails the worker is left alone. Rolling back `authentik` rolls the worker back with it; the worker cannot be rolled back on its own (409). `authentik-postgres` holds a database and is still never recreated by the update; the update now says when its pulled image is newer than the running one, with the command to apply it by hand.

- `backup.sh`: a core Docker volume (`open-webui-data`, `label-studio-data`, `postgres-data`, `qdrant-data`) that does not exist now fails the run (FAILED in the manifest, exit 1, retention skipped) instead of being SKIPPED, when its service is deployed (a container named `open-webui`, `label-studio`, `postgres` or `qdrant` exists, in any state, or docker cannot say). When no such container was ever created, the source stays SKIPPED with the reason "service not deployed". Dify, Prometheus and Grafana volumes stay optional.
- Langfuse gets its `SALT` from `LANGFUSE_SALT` in `docker/.env` (#197). `langfuse/langfuse:2` needs one and compose never passed it. `compose.storage.yml` now passes it with no default, and only the `langfuse` service refuses to start (exit 1, message in `docker logs langfuse`) while it is empty; the rest of the storage stack and the compose file are unaffected. `init-secrets.sh` generates it on a fresh install and `bash scripts/init-secrets.sh --ensure-langfuse-salt` adds it to an older `docker/.env`, never replacing an existing value. `start-all.sh`, `update.sh` and `deploy-phase09.sh` run that step.

### Documentation

- Docs refreshed after the 0.2.0 sweep: the troubleshooting runbook, README and `scripts/README.md` use profile-aware commands for GPU services (`/activate`, `--profile '*' down`) and no longer mention Ollama (except in the architecture diagram `docs/kovati-architecture.drawio`, still to be redrawn); `docs/security/access-model.md` records the MCP bearer token and the loopback OpenHands port; `docs/runbooks/caddy-subpaths.md` says OpenHands needs a recreate.

### Upgrade notes

- **JUPYTER_TOKEN.** No step is needed before pulling. After the update, a host whose `docker/.env` has no `JUPYTER_TOKEN` (or has `changeme`) gets a JupyterLab that exits at start until a token is set: `update.sh` and `start-all.sh` add a missing one, or run `bash scripts/init-secrets.sh --ensure-jupyter-token`; a literal `changeme` is never replaced automatically, edit it by hand. A running `jupyterlab` keeps its old token until it is recreated (a loadout switch does that). Because of its restart policy docker retries a refused start with growing delays until the token exists.
- **LANGFUSE_SALT.** No step is needed before pulling. `update.sh` and `start-all.sh` add a missing salt to `docker/.env`; by hand, run `bash scripts/init-secrets.sh --ensure-langfuse-salt`, then `docker compose -f docker/compose.storage.yml up -d --force-recreate langfuse`. Until a salt exists Langfuse exits at start (docker retries it with growing delays); nothing else in the storage stack is affected. **Existing Langfuse API keys keep working.** In Langfuse 2.95.11 (the image `langfuse/langfuse:2` resolves to) the salt only feeds a cache-like fast hash of the secret key (`sha256(secret + sha256(SALT))`); every key also stores a salt-independent bcrypt hash, and a request whose fast hash is not found is checked against the bcrypt hash and the fast hash is rewritten with the current salt. So a new salt costs one slower (bcrypt) request per key, not a broken key; not verified for older 2.x images. If your running container does have a SALT from somewhere outside this repo (`docker exec langfuse sh -c 'test -n "$SALT" && echo set'`), copy its value into `docker/.env` as `LANGFUSE_SALT` first to keep the fast hashes valid. `docker/.env` is part of the backup, so the salt is backed up too.

## [0.2.0] - 2026-11-29

First tagged release. It is the result of the functional review and fix sweep
of 2026-11-28/29 (about 45 pull requests). The baseline is the integration
build of 2026-11-26 (#106 and the PRs merged with it, ending at #107 and #108);
this entry lists what changed after that. Numbers are pull requests. Read
**Upgrade notes** before updating a running host: several changes need a
recreate or a host step.

### Security

- API enforcement (`LOADOUT_REQUIRE_AUTH`, still off by default) is default-deny: everything needs an API key or a sign-in except a short allowlist (`/health`, `/metrics`, the Alertmanager webhook, a few read-only dashboard GETs, the built UI). `/ws` is covered. Admin role (an API key, or the `LOADOUT_ADMIN_GROUP` Authentik group, default `authentik Admins`) is required for `/api/admin`, `/api/secrets`, `/api/keys`, `/api/config`, setup writes, stack update/rollback, backup restore/delete, user promote/demote/delete, storage file delete, and for writes to custom loadouts (`/loadouts`) and the assistant (`/api/assistant`, chat included). `/activate`, `/stop` and service start/stop stay ordinary operator actions. The first key comes from `POST /api/keys/bootstrap`, only from loopback inside the container while no key exists (#160, #178). `GET /api/admin/security-policies` changed shape: it reports `open_without_credentials` and `admin_only_prefixes` instead of `protected_read_prefixes` (#160).
- The Authentik identity header is trusted only from Caddy's pinned address on `ai-loadout` (`172.29.250.254/32`, `CADDY_LOADOUT_IP`, subnet `LOADOUT_NET_SUBNET`), not the whole Docker pool, and Caddy reaches loadout-manager through the `loadout-manager-caddy` alias on that network only. The Alertmanager webhook takes a bearer token (`ALERTMANAGER_WEBHOOK_TOKEN`; it stays open until the token exists) (#178).
- OpenHands (which holds the Docker socket and has no login) is no longer published on the LAN: port 3003 is bound to `127.0.0.1` and it is reached at `https://openhands.ai.local` behind forward auth (#192).
- API key scopes are enforced (#160). No scope or `admin` is full access. `read-only` and the four inference labels the UI offers (`all-inference`, `vllm-4gpu`, `vllm-embed`, `vllm-pair-a`) are read-only: GET/HEAD on non-admin routes, 403 on writes and admin routes. An unknown scope is rejected (400). **A key created in the UI with the default selection is therefore read-only; scripts that call `/activate`, `/stop` and the like need a key with scope `admin`.** Keys created before this release have no scope and keep full access.
- An always-on Host allowlist (also on `/ws`) blocks DNS rebinding: IP literals, names without a dot, `*.local`, `WORKSTATION_HOST` and the hosts of `LOADOUT_ALLOWED_ORIGINS` are accepted; anything else gets 400 naming `LOADOUT_ALLOWED_HOSTS`, which adds names (`*.example.com` works) (#160).
- Dify `/v1` requests that carry a Bearer header skip forward auth and rely on Dify's own API key check; the bypass also requires the raw request URI to be a plain `/v1` path (no dot segments, `%2e`, `%5c`, `%25`, `;`, `//`) (#192). Langfuse `/api/public/*` does the same for `Authorization: Basic` (SDK keys), with the same raw-path guard, and deletes client-supplied `X-Authentik-*` headers on that route; `Bearer` and everything else on Langfuse stay behind Authentik (#196). These routes rest on the app's own key check, so review Dify and Langfuse upgrades with that in mind.
- n8n's `/rest/sentry.js` is served behind forward auth (exact path, nothing else under `/rest`); Label Studio is pinned (`1.23.2`) with analytics and Sentry phone-home off (#196).
- The four MCP servers (`mcp-filesystem`, `mcp-browser`, `mcp-code-exec`, `mcp-fetch`) now require a bearer token (`MCP_AUTH_TOKEN`, 401 otherwise) and are no longer published on the host. They exit at startup if the token is missing or shorter than 16 characters. Clients reach them by container name over `ai-workstation` with the token (#163, #173, runbook `docs/runbooks/mcp-client-access.md`).
- `start-all.sh`, `update.sh` and `deploy-phase05.sh` make sure `docker/.env` has an `MCP_AUTH_TOKEN` before recreating the MCP servers or Open WebUI, so a host that predates the token does not restart-loop (#186, #191). An existing token is never rotated by this.
- Service start/stop refuses GPU services (they belong to a loadout) and matches containers by exact name, not substring. Storage delete is limited to an allowlist (`datasets/`, `outputs/`) and ignores read-only mounts when checking whether a path is in use (#151).
- Secret rotation returns 409 during a loadout switch, and if writing `.env` fails after `ALTER ROLE` the database roles are restored to the old password (#152).
- `GET /api/traces` (LLM prompts and completions) is a protected path when API enforcement is on (#147).
- The loadout assistant cannot activate or stop a loadout by itself: it only records a proposal that the user confirms in the UI. The stored model API key is only sent to the URL it was saved for (#140).
- `update-system.sh` refuses to remove a running container that belongs to another compose project (`REMOVE_ORPHAN_FORCE=1` overrides) and `model-remove` refuses a model that a running container serves (#172, #149).
- `setup-ufw.sh --check` audits the firewall read-only: UFW state, the DOCKER-USER block, expected rules, and every published compose port. It exits 3 and says "this is not a pass" when it could not read the firewall (#183). Nothing is applied by default.
- Backups copy `docker/.env` (owner-only, mode 600, never uploaded to MinIO); the backup directory is mode 700 (#146).

### Added

- Caddy: loadout UI under `https://ai.local/loadout/` (the UI works under a sub-path), Label Studio under `/label-studio/`, `openhands.ai.local` and `langfuse.ai.local`; old paths redirect (#178, #192, #196, `docs/runbooks/caddy-subpaths.md`).
- Custom loadouts: create, edit and delete loadouts in the UI, plus a loadout assistant (chat, with a Confirm/Dismiss step for any action) (#140).
- Host FP8 Huihui loadout, landed from the host's unpushed branch: `vllm-huihui-fp8` and `vllm-huihui-coder-fp8` on 8004/8005, with a block-FP8 conversion runbook (#184).
- A profile's `environment:` is passed to compose, which makes `inference-4gpu-large` select different tensor/pipeline parallel sizes than `inference-4gpu` (#187). It still runs the same model slot as `inference-4gpu`.
- Optional off-box alert notifications, sent by loadout-manager (it already receives every Alertmanager notification at `/api/alerts/webhook`): a webhook (bearer or basic auth; JSON, or plain text that ntfy renders) and email (SMTP), configured with `ALERT_*` variables in `docker/.env`, all off until set. `GET /api/alerts/channels` shows what is configured and `POST /api/alerts/channels/test` sends a test. There is no Alertmanager-side receiver and Alertmanager does not need a recreate (#189, `docs/runbooks/alert-notifications.md`).
- Operations: stack update records the previous image and `POST /api/stack/rollback/{service}` restores it (#177). Backup now, restart service and update do the real thing or say why they cannot (#175).
- Log export with a line-count selector and visible errors, `?download=1` on the logs endpoint, and a persistent active-page indicator in the nav (#150, #157).
- `GET /api/version` and the version in the UI sidebar; `VERSION` and `CHANGELOG.md` (this release).
- `scripts/enable-gpu-persistence.sh` (dry run by default, `--apply`) (#145).
- ESLint flat config and a lint step in CI (#148). CI also gains a backup to restore cycle on scratch volumes (#167) and checks that no compose image is `:latest`/`:main` (#165).

### Changed

- A key created in the UI with the default scope (`all-inference`) is read-only on the Loadout API. Scripts that call `/activate` or `/stop` need an `admin` key (the bootstrap key is admin) (#160).
- Dashboard links to Caddy-served apps use the fixed names (`https://ai.local/...`, `https://*.ai.local/`) instead of `{host}:port`, so every client machine needs the hosts entries and trust for Caddy's internal CA; OpenHands has no direct-port fallback any more (#196).
- Reaching the box by a DNS name other than an IP, `*.local`, `WORKSTATION_HOST` or a single-label name needs `LOADOUT_ALLOWED_HOSTS` (#160).
- Every compose image that tracked `:latest`, `:main` or `*-latest` is pinned to a released tag through `${X_TAG:-version}` defaults documented in `docker/.env.example`, for example whisper `0.5.0-cuda`, Grafana `13.3.2`, Prometheus `v3.16.0`, Alertmanager `v0.35.1`, Qdrant `v1.20.2`, Open WebUI `v0.13.5`, vLLM `v0.23.0`, Label Studio `1.23.2` and Dify `1.20.0` (InvokeAI by digest). Locally built images are exempt (#165).
- bf16 Huihui services (`vllm-huihui`, `vllm-huihui-coder`) moved to host ports 8014/8015 and use all four GPUs; ports 8004/8005 now belong to the FP8 services (#184).
- `vllm-4gpu`, `vllm-embed`, `kohya`, `jupyterlab` and `comfyui` sit behind compose profiles, so a bare `docker compose up -d` never starts a GPU service on top of the running loadout (#156).
- `/api/stack/images`, `/api/services` report the image reference the container was started with, not the first local tag (#165).
- The VRAM gate asks what vLLM asks for (`--gpu-memory-utilization` per GPU) instead of an even split, accounts for whisper's GPU, and names it in refusals; a switch stops whisper only when it needs the VRAM (#193).
- Whisper is budgeted on one GPU (`WHISPER_GPU`, default 2) (#189).
- `GET /api/setup/status` is derived from real host state (secrets present and a profile activated), not only from the wizard's flag file (#166).
- `/api/traces` answers `{"available": false, "reason": ...}` instead of an error when keys are missing or Langfuse is unreachable; the keys are re-read from `docker/.env` on each request (#147).
- `GET /api/models/vllm/models` defaults to the vLLM services in the active loadout and answers 503 with a reason when none is reachable (#149).
- Operations, network, backup-config, auth-users, admin and training endpoints now return real data or `{"available": false, "reason": ...}` instead of hard-coded values; training start/stop/export and `load-lora` answer 501 with the reason (#170). Mutating endpoints (stack update, secret rotation, restart, and others) report what actually happened, with non-2xx on failure (#159).
- Backup sources now also include Dify, `/data/minio` (without the `backups` and `models` buckets), loadout-manager state, OpenHands state, n8n files, Caddy data and `docker/.env`. Stale duplicate volumes no longer fail a run unless they hold core data. MinIO backup copies older than 30 days are pruned (#146).

### Fixed

- `/schedule` routes were shadowed by the UI static mount; failed scheduled switches are recorded with status and error (#142).
- UI/API contract: API key create (including the scope selector), MCP toggles, dataset preview and loadout switch errors now match the backend (#143). Failures on Loadout, Operations and Settings pages show the server's message (#143, #175, #177).
- `GET /api/services/{name}/logs` and the log stream no longer block the event loop (#157, #162). Datasets and outputs are mounted writable so delete works (#157).
- Restart errors and the storage summary are reported correctly, and `redis` maps to its real container name (#157, #151). Dockerfile copies `config.py`; `/api/vectors/search` validates the collection name (#152).
- API key `last_used` is written at most once a minute and an unwritable key store no longer fails requests (#180).
- `verify-drivers.sh` no longer fails intermittently under `pipefail` (SIGPIPE from `head`) (#195).
- GPU persistence mode was off after boot; it is now set through the distro `nvidia-persistenced` with a drop-in. The cause (an ordering cycle in the old unit) is suspected, not confirmed on the host (#145, #139).

### Operations / Scripts

- `update.sh`, `start-all.sh` and `deploy-phase03.sh` never start a GPU service over the running loadout; `update.sh` retries from the last cleanly applied commit (`scripts/.last-applied-commit`), and a failed agentic `up` in `start-all.sh` is an error with exit 1 (#156, #191).
- `update-system.sh images` pulls the unprofiled services plus the active loadout (`--all-profiles` for everything); `check` dry-runs every stack; `driver` aborts if it cannot stop the loadout (set `LOADOUT_API_KEY` when the manager enforces auth); paths are built from the repo root (#172, #191).
- `healthcheck.sh` follows the active loadout, uses `pg_isready`, treats a failed switch (`last_error`) as a failure, warns on GPUs without persistence mode, and exits non-zero on any failure (#144, #145).
- `reset-secrets.sh` and `init-secrets.sh` no longer lose keys (`.env` is backed up and unknown keys kept), the systemd unit stops every stack (`TimeoutStopSec` 300), n8n config is no longer deleted on update (#168).
- `backup.sh` hardening listed under Changed; `BACKUP_ONLY_VOLUMES` exists for the cycle test (#146, #167).

### Monitoring

- Prometheus scrapes all vLLM services including the four Huihui ones; Huihui `gpus` labels follow the new layout (#141, #184).
- Alert noise: `GPUVRAMWarning` and `GPUHighPowerDraw` removed (vLLM preallocates VRAM; the cards run at their power cap). Added `vLLMKVCacheHigh` and `GPUXidError`, and `GPUPressure` uses a 10 minute average. An optional `GPUThermalThrottling` rule ships disabled because it needs a dcgm counters change (#141).
- node-exporter reads the host root (`--path.rootfs`); node-exporter and Caddy admin healthchecks fixed (#141).

### Upgrade notes

Run on the host after pulling this release. Nothing here is done by the release itself.

1. **Preview.** `bash scripts/predeploy-check.sh` and confirm the two FP8 Huihui containers will not be recreated (#184). Do not run `deploy-integration-2026-11.sh` again.
2. **MCP token.** `bash scripts/init-secrets.sh --ensure-mcp-token` (`start-all.sh` and `update.sh` also do this and never rotate an existing token). Then recreate the consumers so they pick it up:
   `docker compose -f docker/compose.agentic.yml up -d --build mcp-fetch mcp-filesystem mcp-browser`
   `docker compose -f docker/compose.webui.yml up -d open-webui`
   External MCP clients that used host ports 3100 to 3103 must switch to container-name URLs plus the token (`docs/runbooks/mcp-client-access.md`) (#163, #173, #186).
3. **Image pins.** For each stateful container, compare what runs with the new default: `docker inspect --format '{{.Config.Image}} {{.Image}}' <container>` and `docker image inspect <id> --format '{{.RepoTags}} {{.RepoDigests}}'`. In particular Grafana, Prometheus, Alertmanager, Qdrant, Dify, Label Studio, SearXNG and InvokeAI. If the running image is newer than the pin, set the matching `*_TAG` in `docker/.env` before pulling or recreating anything (#165). Label Studio is now pinned to `1.23.2`: if the host runs something newer, set `LABEL_STUDIO_TAG`; if older, the recreate is an upgrade, so back up first (#165, #196).
4. **Auth and Caddy (#160, #178, #192, #196).** Nothing is enforced until you set `LOADOUT_REQUIRE_AUTH=true` (last step). Do these in order; `deploy-ui.sh`, `deploy-phase06.sh` and `start-all.sh` refuse to run until step b is done. Details: `docs/security-api-access.md` and `docs/runbooks/caddy-subpaths.md`.
   a. Check that `172.29.250.0/24` is free (`docker network ls`, `docker network inspect`); otherwise set `LOADOUT_NET_SUBNET` and `CADDY_LOADOUT_IP` in `docker/.env` first.
   b. Recreate the `ai-loadout` network once (Docker cannot change a subnet in place): `docker stop caddy`, `docker compose -f docker/compose.loadout.yml down`, `docker network rm ai-loadout`, `docker compose -f docker/compose.loadout.yml up -d`, `docker compose -f docker/compose.caddy.yml up -d`; then `docker logs loadout-manager 2>&1 | grep 'trusted proxies'` should show `172.29.250.254/32`. loadout-manager must have the new alias before the new Caddyfile goes live, or `/loadout/` answers 502.
   c. `bash scripts/init-secrets.sh --ensure-webhook-token`, then `docker compose -f docker/compose.monitoring.yml up -d alertmanager`.
   d. On every client machine add `openhands.ai.local` and `langfuse.ai.local` (with `auth`, `webui` and `dify.ai.local`) to the hosts entries, pointing at the workstation. In Authentik set the Caddy forward-auth proxy provider to *Forward auth (domain level)*, authentication URL `https://ai.local`, cookie domain `ai.local`. The dashboard links to Caddy-served apps now use these names.
   e. Redeploy the Caddyfile: `bash scripts/deploy-phase13.sh` (copies `configs/caddy/Caddyfile.security` to `/data/caddy/Caddyfile`), or `sudo cp` it and `docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile`.
   f. Recreate what changed. `docker compose -f docker/compose.codegen.yml up -d openhands` (port 3003 now loopback only), then check from another machine that `:3003` is refused; if it was reachable from the LAN before, treat the host as possibly exposed and review `/data/openhands` and the running containers. `langfuse` and `minio` (`compose.storage.yml`), `label-studio` and `jupyterlab` (`compose.training.yml`; recreating jupyterlab stops running kernels), `n8n`, `dify-web` and `dify-api` (`compose.agentic.yml`), and `grafana`/`prometheus` (`compose.monitoring.yml`). Do the image-pin check in item 3 first.
   g. Create the first admin key: `docker exec loadout-manager curl -sX POST 'http://127.0.0.1:8800/api/keys/bootstrap?name=admin'`. Keep it as `LOADOUT_API_KEY` for host scripts, confirm you are in the `authentik Admins` group, then set `LOADOUT_REQUIRE_AUTH=true` in `docker/.env`. Add `LOADOUT_ALLOWED_HOSTS` if you reach the box by another DNS name. Scripts that call `/activate` or `/stop` need an `admin` key.
5. **Huihui ports.** FP8 services are on 8004/8005; the bf16 Huihui services moved to 8014/8015. Move any client that used the bf16 services by port. Grafana's datasource is deleted and re-provisioned by name, so check the dashboards afterwards (#184).
6. **Rebuild loadout-manager and the UI.** `bash scripts/deploy-ui.sh`. This recreates the container with the new `/VERSION` mount; `GET /api/version` shows `unknown` until then (#193 and the rest of the manager changes).
7. **Monitoring.** Recreate Prometheus to load the new rules and scrape jobs (`docker compose -f docker/compose.monitoring.yml up -d prometheus`). Check the filesystem panels after the node-exporter change (#141).
8. **Optional alert channels.** Add the `ALERT_*` settings you want to `docker/.env` (webhook and/or email; all off by default), then `docker compose -f docker/compose.loadout.yml up -d loadout-manager` and `POST /api/alerts/channels/test`. Alertmanager does not need a recreate (#189, `docs/runbooks/alert-notifications.md`).
9. **GPU persistence.** `bash scripts/enable-gpu-persistence.sh` (dry run), then `--apply`, reboot, and check `nvidia-smi -q | grep 'Persistence Mode'` on all four GPUs (#145).
10. **Systemd.** Re-run `scripts/setup-systemd-service.sh` as root and `systemctl daemon-reload` to get the per-stack `ExecStop` lines; verify with `systemd-analyze verify`. Enable the health check timer if it is not yet: `sudo systemctl enable --now ai-workstation-healthcheck.timer` (#168, #144).
11. **API enforcement host scripts.** Once the manager enforces API keys, set `LOADOUT_API_KEY` (shell or `docker/.env`) for `healthcheck.sh` and `update-system.sh driver` (#144, #172).
12. **Backup.** Run `scripts/backup.sh` once and check `last_backup.status`, the Dify dump and the MinIO archive size. Backups now contain `docker/.env`; treat them as secrets (#146).
13. **Optional.** Langfuse trace keys (`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, runbook section 11 in `docs/runbooks/rotate-postgres-passwords.md`) (#147); `bash scripts/setup-ufw.sh --check` to audit the firewall (#183, nothing is applied by default).
14. **Version.** `curl -s http://localhost:8800/api/version` should report `0.2.0` (with enforcement on it needs `-H "Authorization: Bearer $LOADOUT_API_KEY"`).

[Unreleased]: https://github.com/kovati-project/beta-forge-workstation/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/kovati-project/beta-forge-workstation/releases/tag/v0.2.0
