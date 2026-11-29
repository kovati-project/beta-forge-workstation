# Changelog

All notable changes to the Kovati workstation (loadout-manager, UI, compose
stacks and host scripts) are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions are
`0.MINOR.PATCH` while pre-1.0; see [docs/releasing.md](docs/releasing.md).

The version in `VERSION` is the single source of truth. A running
loadout-manager reports it at `GET /api/version` and in the UI sidebar.

## [Unreleased]

## [0.2.0] - 2026-11-29

First tagged release. It is the result of the functional review and fix sweep
of 2026-11-28/29 (about 45 pull requests). The baseline is the integration
build of 2026-11-26 (#106 and the PRs merged with it, ending at #107 and #108);
this entry lists what changed after that. Numbers are pull requests. Read
**Upgrade notes** before updating a running host: several changes need a
recreate or a host step.

### Security

- API enforcement (`LOADOUT_REQUIRE_AUTH`) is default-deny: everything needs an API key or a sign-in except a short allowlist (`/health`, `/metrics`, the Alertmanager webhook, a few read-only dashboard GETs, the built UI). `/ws` is covered. Admin role (an API key, or the `LOADOUT_ADMIN_GROUP` Authentik group, default `authentik Admins`) is required for `/api/admin`, `/api/secrets`, `/api/keys`, `/api/config`, setup writes, stack update/rollback, backup restore/delete, user promote/demote/delete, storage file delete, and writes to custom loadouts and the assistant. A Host allowlist (`LOADOUT_ALLOWED_HOSTS` adds names) blocks DNS rebinding. API key scopes are enforced (`admin`, `read-only`; the inference labels in the UI are read-only on this API). First key: `POST /api/keys/bootstrap` from loopback inside the container while no key exists (#160, #178). Enforcement is still off by default.
- The identity header from Authentik is trusted only from Caddy's pinned address on `ai-loadout` (`172.29.250.254/32`, `CADDY_LOADOUT_IP`), not the whole Docker pool, and Caddy reaches loadout-manager through the `loadout-manager-caddy` alias on that network only. The Alertmanager webhook takes a bearer token (`ALERTMANAGER_WEBHOOK_TOKEN`, open until set) (#178).
- OpenHands (which holds the Docker socket) is no longer published on the LAN: port 3003 is bound to `127.0.0.1` and reached at `https://openhands.ai.local` behind forward auth. Dify `/v1` requests carrying a Bearer header skip forward auth and rely on Dify's own API key check (#192).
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

- Caddy: loadout UI under `https://ai.local/loadout/` (the UI works under a sub-path), Label Studio under `/label-studio/`, `openhands.ai.local` and `langfuse.ai.local`; old paths redirect (#178, #192, `docs/runbooks/caddy-subpaths.md`).
- Custom loadouts: create, edit and delete loadouts in the UI, plus a loadout assistant (chat, with a Confirm/Dismiss step for any action) (#140).
- Host FP8 Huihui loadout, landed from the host's unpushed branch: `vllm-huihui-fp8` and `vllm-huihui-coder-fp8` on 8004/8005, with a block-FP8 conversion runbook (#184).
- A profile's `environment:` is passed to compose, which makes `inference-4gpu-large` select different tensor/pipeline parallel sizes than `inference-4gpu` (#187). It still runs the same model slot as `inference-4gpu`.
- Optional off-box alert notifications from loadout-manager: a webhook (bearer or basic auth; JSON, or plain text that ntfy renders) and email (SMTP). Everything is off until `ALERT_*` settings are given (#189).
- Operations: stack update records the previous image and `POST /api/stack/rollback/{service}` restores it (#177). Backup now, restart service and update do the real thing or say why they cannot (#175).
- Log export with a line-count selector and visible errors, `?download=1` on the logs endpoint, and a persistent active-page indicator in the nav (#150, #157).
- `GET /api/version` and the version in the UI sidebar; `VERSION` and `CHANGELOG.md` (this release).
- `scripts/enable-gpu-persistence.sh` (dry run by default, `--apply`) (#145).
- ESLint flat config and a lint step in CI (#148). CI also gains a backup to restore cycle on scratch volumes (#167) and checks that no compose image is `:latest`/`:main` (#165).

### Changed

- A key created in the UI with the default scope (`all-inference`) is read-only on the Loadout API. Scripts that call `/activate` or `/stop` need an `admin` key (the bootstrap key is admin) (#160).
- Reaching the box by a DNS name other than an IP, `*.local`, `WORKSTATION_HOST` or a single-label name needs `LOADOUT_ALLOWED_HOSTS` (#160).
- Every compose image that tracked `:latest`, `:main` or `*-latest` is pinned to a released tag through `${X_TAG:-version}` defaults documented in `docker/.env.example`. Locally built images are exempt (#165).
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
- `deploy-ui.sh` records the git commit for `GET /api/version`.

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
3. **Auth and Caddy (#160, #178, #192).** Nothing is enforced until you set `LOADOUT_REQUIRE_AUTH=true`. Do these in order:
   1. Check that `172.29.250.0/24` is free (`docker network ls`, `docker network inspect`); otherwise set `LOADOUT_NET_SUBNET` and `CADDY_LOADOUT_IP` in `docker/.env`.
   2. Recreate the `ai-loadout` network once (Docker cannot change a subnet in place): `docker stop caddy`, `docker compose -f docker/compose.loadout.yml down`, `docker network rm ai-loadout`, `docker compose -f docker/compose.loadout.yml up -d`. Then `bash scripts/deploy-phase13.sh` (copies the Caddyfile to `/data/caddy/Caddyfile`) and `docker compose -f docker/compose.caddy.yml up -d`. The new Caddyfile must not go live before loadout-manager has the alias, or `/loadout/` answers 502.
   3. `bash scripts/init-secrets.sh --ensure-webhook-token`, then `docker compose -f docker/compose.monitoring.yml up -d alertmanager`.
   4. `docker exec loadout-manager curl -sX POST 'http://127.0.0.1:8800/api/keys/bootstrap?name=admin'`; keep the key as `LOADOUT_API_KEY` for host scripts; confirm you are in the `authentik Admins` group; check `docker logs loadout-manager | grep 'trusted proxies'` shows `172.29.250.254/32`; then set `LOADOUT_REQUIRE_AUTH=true`.
   5. Add `LOADOUT_ALLOWED_HOSTS` if you use another DNS name for the box.
   6. Add `openhands.ai.local` and `langfuse.ai.local` to the hosts entries of every client and extend the Authentik proxy provider (domain-level cookie `ai.local`) to cover them. Recreate `openhands`, `langfuse` and `label-studio`: `docker compose -f docker/compose.codegen.yml up -d openhands`, and the same for the other two in their compose files. Check from another machine that `:3003` is refused; if it was reachable before, review `/data/openhands` and the running containers.
4. **Image pins.** For each stateful container, compare what runs with the new default: `docker inspect --format '{{.Config.Image}} {{.Image}}' <container>` and `docker image inspect <id> --format '{{.RepoTags}} {{.RepoDigests}}'`. In particular Grafana, Prometheus, Alertmanager, Qdrant, Dify, Label Studio, SearXNG and InvokeAI. If the running image is newer than the pin, set the matching `*_TAG` in `docker/.env` before pulling (#165).
5. **Huihui ports.** FP8 services are on 8004/8005; the bf16 Huihui services moved to 8014/8015. Move any client that used the bf16 services by port. Grafana's datasource is deleted and re-provisioned by name, so check the dashboards afterwards (#184).
6. **Rebuild loadout-manager and the UI.** `bash scripts/deploy-ui.sh`. This recreates the container with the new `/VERSION` mount and sets the build commit; `GET /api/version` shows `unknown` until then (#193 and the rest of the manager changes).
7. **Monitoring.** Recreate Prometheus to load the new rules and scrape jobs (`docker compose -f docker/compose.monitoring.yml up -d prometheus`). Check the filesystem panels after the node-exporter change (#141).
8. **Optional alert channels.** Add the `ALERT_*` settings you want to `docker/.env` (webhook and/or email; all off by default), then `docker compose -f docker/compose.loadout.yml up -d loadout-manager` and `POST /api/alerts/channels/test`. Alertmanager does not need a recreate (#189, `docs/runbooks/alert-notifications.md`).
9. **GPU persistence.** `bash scripts/enable-gpu-persistence.sh` (dry run), then `--apply`, reboot, and check `nvidia-smi -q | grep 'Persistence Mode'` on all four GPUs (#145).
10. **Systemd.** Re-run `scripts/setup-systemd-service.sh` as root and `systemctl daemon-reload` to get the per-stack `ExecStop` lines; verify with `systemd-analyze verify`. Enable the health check timer if it is not yet: `sudo systemctl enable --now ai-workstation-healthcheck.timer` (#168, #144).
11. **API enforcement.** Once the manager enforces API keys, set `LOADOUT_API_KEY` (shell or `docker/.env`) for `healthcheck.sh` and `update-system.sh driver` (#144, #172).
12. **Backup.** Run `scripts/backup.sh` once and check `last_backup.status`, the Dify dump and the MinIO archive size. Backups now contain `docker/.env`; treat them as secrets (#146).
13. **Optional.** Langfuse trace keys (`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, runbook section 11 in `docs/runbooks/rotate-postgres-passwords.md`) (#147); `bash scripts/setup-ufw.sh --check` to audit the firewall (#183, nothing is applied by default).
14. **Version.** `curl -s http://localhost:8800/api/version` should report `0.2.0` (with enforcement on it needs `-H "Authorization: Bearer $LOADOUT_API_KEY"`).

[Unreleased]: https://github.com/kovati-project/beta-forge-workstation/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/kovati-project/beta-forge-workstation/releases/tag/v0.2.0
