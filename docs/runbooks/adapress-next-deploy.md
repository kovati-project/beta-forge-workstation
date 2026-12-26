# Adapress: next deploy (`5ab203c` to current `main`)

Takes the host `adapress` from `5ab203c` (0.3.0) to current `main`, and finishes steps 15
to 20 of the [catch-up runbook](adapress-catchup-2026-12.md) ("catch-up" below) in the
same go. It replaces the order of those steps and of the Unreleased upgrade notes in
`CHANGELOG.md`; both still hold the details.

Written against `main` at `ac67cdd` and the read-only host check of 2026-12-25 16:30 UTC
([#75](https://github.com/kovati-project/beta-forge-workstation/issues/75)). **None of it
has been run on the host.** Run it by hand as `kasemo`, from the checkout, without `sudo`
unless shown. Read this page on GitHub: the checkout does not have it until step 2.

Flags: `[DATA]` changes service data, `[SECRETS]` handles keys or passwords (do not paste
the output anywhere). **STOP** means do not go on until it is explained.

| Part | What | Interrupts |
|---|---|---|
| [A](#a-now-without-waiting-for-the-deploy) | n8n owner, API key, backup timer | nothing |
| [B](#b-before-the-window) | checks and decisions | nothing |
| [C](#c-the-window) | backup, update, OpenHands, vLLM | see [What restarts](#what-restarts) |
| [D](#d-after-the-window) | accounts, firewall, timers, close | nothing, unless you take step 10's options: the webhook recreates `loadout-manager`, catch-up 15b restarts and recreates the MCP servers. Step 14, on another day, takes each database down while it is recreated |

## A. Now, without waiting for the deploy

These work on `5ab203c` and close the most urgent gaps.

1. **Backup timer** (catch-up 19). It runs nightly at 03:30 in the host's time zone plus a
   random delay of up to 10 minutes (`OnCalendar=*-*-* 03:30:00`, `RandomizedDelaySec=10min`),
   so it starts between 03:30 and about 03:40. The host check saw the last run at 03:33 UTC, so
   read these as UTC; `list-timers` shows the next run. Install it before 03:30, so that
   tonight's run happens on time:

   ```bash
   sudo bash scripts/install-backup-timer.sh
   systemctl list-timers ai-workstation-backup.timer --no-pager
   ```

   On `5ab203c` the run still reports `label-studio` as failed; the update fixes that.

2. **n8n owner** (catch-up 15) `[SECRETS]`: open `https://ai.local/n8n/`, create the owner
   account, check that your workflows are there. Then
   `curl -s http://localhost:5678/rest/settings | grep -o '"showSetupOnFirstLoad":[a-z]*'`
   prints `false`.

3. **API authentication** `[SECRETS]`: do [catch-up step 17](adapress-catchup-2026-12.md#17-turn-on-api-authentication-secrets)
   as written. Expect `401` without the key and `200` with it.

4. **Langfuse and Dify accounts**, only if you use them. Create the first Langfuse account
   now at `https://langfuse.ai.local`: the update closes sign-up. (Later it needs
   [an extra step](caddy-subpaths.md#langfuse-accounts).) Dify's admin is created at
   `https://dify.ai.local/install`, before or after.

## B. Before the window

**Decide:**

- When vLLM may restart (step 8). Until then the models keep serving on the old, LAN-wide
  ports.
- Which LAN clients use a vLLM or whisper port, n8n webhooks or Langfuse directly. After
  the deploy those ports answer on the host only (step 9). An outside system that calls an
  n8n webhook has **no replacement route**: do not deploy until that is settled.

**Check from your own machine:** `https://ai.local/n8n/`, `https://ai.local/loadout/` and
`https://langfuse.ai.local` load and let you sign in. From step 4 on they are the only way in.

**Check on the host:**

```bash
cd /home/kasemo/share/src/beta-workstation
git status -sb                                   # main, no modified tracked files
git rev-parse --short HEAD; cat scripts/.last-applied-commit     # both 5ab203c
curl -s localhost:8800/status | grep -oE '"(switching|active_profile|last_error)":[^,}]*'
df -h / /data
for k in GF_ADMIN_PASSWORD LOADOUT_API_KEY; do
  grep -q "^$k=." docker/.env && echo "ok $k" || echo "STOP: $k is empty or missing"
done
docker compose -f docker/compose.inference.yml --profile '*' config --images | sort -u |
  while read -r i; do docker image inspect "$i" >/dev/null 2>&1 || echo "not here: $i"; done
grep -nE '^LANGFUSE_URL=' docker/.env                            # expect nothing
grep -E '^LOADOUT_.*( #|["'\''])' docker/.env | cut -d= -f1      # expect nothing
grep -E '^ALERT_WEBHOOK_URL=.*(@|:5678)' docker/.env | cut -d= -f1   # expect nothing
```

**STOP** on:

- modified tracked files, another commit, or a loadout switch in progress;
- a `STOP:` line. Set `GF_ADMIN_PASSWORD` by hand; never re-run `init-secrets.sh` in full,
  it replaces every secret;
- `not here: <image>` for vLLM or whisper: `docker pull` it now, or step 8 fails;
- a `LANGFUSE_URL=http://<host>:3002` line: remove it;
- a `LOADOUT_*` name: its quotes or trailing comment were read as part of the value and
  now are not, so check that the value is what you want;
- `ALERT_WEBHOOK_URL`: an `@` may have to be `%40`, and n8n is reached as
  `http://n8n:5678/webhook/...` (Unreleased notes, "Saved URLs with an `@`" and #474).

**Choose the commit.** Pin it, so that a merge during the window changes nothing:

```bash
git fetch origin
git log --oneline -5 origin/main
git diff ac67cdd origin/main -- CHANGELOG.md docker configs scripts \
  loadout-manager/main.py loadout-manager/api loadout-manager/profiles.yaml
```

Take a commit whose CI is green. The diff shows what was merged after this page was
written: read any new upgrade note in it, and add its step before you start.

## C. The window

Let running OpenHands tasks and n8n executions finish. Keep one shell for steps 1 to 8,
and a second SSH session open. Do not use the Loadout Manager between steps 2 and 4: the
old one would work with the new files.

```bash
cd /home/kasemo/share/src/beta-workstation
export TARGET='<commit>'                     # the full commit chosen in B
export NBK=/data/backups/pre-deploy-$(date +%Y%m%d)
# Loadout Manager API with the key from docker/.env, which stays out of the process list
api() { printf 'header = "Authorization: Bearer %s"\n' \
  "$(grep '^LOADOUT_API_KEY=' docker/.env | tail -1 | cut -d= -f2-)" | curl -sS -K - "$@"; }
```

### 1. Record the old state `[SECRETS]`

```bash
sudo install -d -m 700 -o "$USER" -g "$(id -gn)" "$NBK"
git rev-parse HEAD > "$NBK/git-head"
docker ps -a --format '{{.Names}} {{.Image}} {{.Status}}' > "$NBK/containers.txt"
sudo cp /data/caddy/Caddyfile "$NBK/Caddyfile.live"
install -m 600 docker/.env "$NBK/docker.env"
cp docker/openhands.local-override.yml "$NBK/"
docker tag loadout-manager:latest loadout-manager:pre-deploy
ls -l "$NBK"; echo "$NBK"
```

Write that path down: a new shell, or one opened after midnight, needs exactly this `NBK`.

**Do not prune images** until you are sure you will not roll back.

### 2. Move the code

```bash
git fetch origin && git merge --ff-only "$TARGET"
git rev-parse HEAD; cat scripts/.last-applied-commit
```

Expect: `$TARGET`, and still `5ab203c`. Nothing has been applied yet.

This is done by hand on purpose. The `update.sh` in `5ab203c` cannot be pinned and lacks
later fixes. After this merge step 4 runs the new one, which applies everything since the
recorded `5ab203c`.

Undo: `git reset --keep "$(cat "$NBK/git-head")"`.

### 3. Backup and preview `[DATA]` `[SECRETS]`

**Label Studio stays off** ([#24](https://github.com/kovati-project/beta-forge-workstation/issues/24)):
Kasem decided not to run it on this host. Do this first, because the backup below and
`update.sh` in step 4 read it. Look at what `docker/.env` has now:

```bash
grep -nE '^[[:space:]]*(export[[:space:]]+)?DISABLED_SERVICES[[:space:]]*=' docker/.env
```

- **No line:** add this exact line:

  ```bash
  [ -z "$(tail -c1 docker/.env)" ] || echo >> docker/.env
  echo 'DISABLED_SERVICES=label-studio' >> docker/.env
  ```

- **A line with values already**, for example `DISABLED_SERVICES=openhands`: do not add a
  second line, because only the last one counts. Add `label-studio` to the last line with
  a comma: `DISABLED_SERVICES=openhands,label-studio`. Inside quotes, it goes inside them
  (`DISABLED_SERVICES="openhands label-studio"`); a `# comment` after the value stays where
  it is. Edit the file in place with an editor such as `nano docker/.env`, and do not use
  `sed -i`, because it replaces the file and the Loadout Manager would go on reading the
  old one (#582).

Check: this prints `off`, and no line starting with `unknown:`:

```bash
bash -c 'source scripts/lib/optional-services.sh
  service_disabled label-studio && echo off
  u=$(unknown_disabled_services); [ -z "$u" ] || echo "unknown: $u"'
```

From then on `start-all.sh`, `update.sh`, `deploy-phase07.sh` and loadout switches do not
start Label Studio. The health check and `validate-phase07.sh` show it as disabled, and the
UI shows it as opted out. The backup still archives its two old volumes, which stay until
Kasem decides about them (#45), but nothing about them can fail the run. The Caddy route
stays: `https://ai.local/label-studio/` still asks for the Authentik login, then answers
`502`, because there is no container behind it. No alert watches that route.

Opting out stops nothing. If `docker ps -a --filter name=label-studio` shows a `label-studio`
container that is running, `update.sh` still updates it: stop it with
`docker stop label-studio` (its data stays in the volume). To turn Label Studio back on
later, remove `label-studio` from the line (delete the line if it was the only name), then
follow the corrected steps in #24 (`LABEL_STUDIO_PASSWORD`, the old volumes, then
`docker compose -f docker/compose.training.yml up -d --no-deps label-studio`).

The new `backup.sh` handles Label Studio's stale volumes and covers the volumes the old
one missed. It stops nothing.

```bash
sudo bash scripts/backup.sh 2>&1 | tee "$NBK/backup.log"; echo "exit=${PIPESTATUS[0]}"
sudo grep '^SKIPPED' "$(sed -n 's/^Manifest: *//p' "$NBK/backup.log")"
```

Expect `exit=0`. The console only counts what was skipped, so the `grep` lists the names from
the manifest. A database container that is not running still gives `exit=0`, with a warning.
**STOP** if anything failed, or if `n8n`, `authentik`, `postgres`, `loadout-manager`,
`openhands-state`, `caddy`, `docker-env`, `qdrant`, `postgres-dump`, `dify-db-dump` or
`authentik-db-dump` is listed. A `prometheus` line is normal.

Now the settings the new files read, in `docker/.env`. The OpenHands lines replace the
override file (catch-up 13b); this keeps the coder model through the stable address:

```bash
grep 'LLM_' docker/openhands.local-override.yml | grep -v API_KEY     # what you use now
grep -nE '^(LLM_PROXY_LAN_API_KEY|OPENHANDS_LLM_)' docker/.env | cut -d= -f1   # expect nothing; skip a line below that exists

addenv() { [ -z "$(tail -c1 docker/.env)" ] || echo >> docker/.env; printf '%s=%s\n' "$1" "$2" >> docker/.env; }
addenv LLM_PROXY_LAN_API_KEY "$(openssl rand -hex 32)"
addenv OPENHANDS_LLM_MODEL openai/huihui-qwen3.8-27b-coder390-abliterated
addenv OPENHANDS_LLM_NATIVE_TOOL_CALLING true
```

If your override sets token limits, carry them over too
([table in 13a](adapress-catchup-2026-12.md#13a-settings-in-dockerenv)). Leave
`OPENHANDS_LLM_BASE_URL` unset.

Build ahead and preview:

```bash
docker compose -f docker/compose.agentic.yml --profile code-exec build \
  mcp-filesystem mcp-fetch mcp-browser mcp-code-exec mcp-relay mcp-egress
bash scripts/predeploy-check.sh
```

The check exits 1 here, because it also lists the vLLM containers as `RECREATE`: `update.sh`
leaves those alone, step 8 does them. Expect the other `RECREATE` lines to be services from
[What restarts](#what-restarts) and their one-shot containers. With the read-only root
filesystem change (#639) in `TARGET`, that includes `minio-init-permissions`, where the
container exists: it clears at step 4, when `update.sh` runs `up -d minio`. With #639 or the
longer stop times (#643), `postgres`, `authentik-postgres`, `dify-db` and `qdrant` are listed
too, and with #639 also `qdrant-init-permissions`: expected, `update.sh` does not recreate
databases, [step 14](#14-recreate-the-databases-and-qdrant-another-day-data) does.
**STOP** on `MISMATCH`, `STALE`, `UNFINISHED WRITE`, or, with neither #639 nor #643, a
database as `RECREATE`.
For `UNFINISHED WRITE`, follow
[A `docker/.env` Write Did Not Finish](../troubleshooting-runbook.md#a-dockerenv-write-did-not-finish).

### 4. Update `[DATA]`

```bash
bash scripts/update.sh --to "$TARGET" 2>&1 | tee "$NBK/update.log"; echo "exit=${PIPESTATUS[0]}"
cat scripts/.last-applied-commit
```

Expect `exit=0`, `Update complete`, and `$TARGET` recorded. Two warnings are
expected: that GPU services were not restarted, and near the start `The last run did not
finish cleanly; retrying everything since 5ab203c`. The second shows that the whole range is
being applied.

- **It finished with errors:** fix what it names and run the same command again. It
  repeats the whole range: the Loadout Manager, n8n and Langfuse restart each time.
- **It lists a database under "Manual update needed":** "Does not run the pulled image"
  only means a newer build of the same tag was pulled; that can wait for another day. "Its
  definition changed" is expected only with #639 or #643 in `TARGET`, for `postgres`,
  `authentik-postgres`, `dify-db` and `qdrant`: do not run the printed command now,
  [step 14](#14-recreate-the-databases-and-qdrant-another-day-data) covers it. Otherwise it is
  unexpected: find out why before you run the command.

Check:

```bash
api http://localhost:8800/api/version; echo
docker ps --format '{{.Names}} {{.Status}}' | grep -iE 'unhealthy|restarting|starting'
docker port n8n; docker port langfuse                       # 127.0.0.1 only
docker logs loadout-manager 2>&1 | grep 'LLM endpoint'      # on :8801/v1
docker exec n8n wget -qO- http://loadout-manager:8801/v1/models | grep -o kovati-chat | head -1
docker logs alertmanager-init-permissions
curl -s localhost:8800/status | grep -oE '"env_write_pending":[^,}]*'    # null
```

Dify can stay `starting` for up to five minutes. Langfuse should now be healthy. **STOP** if
the Loadout Manager does not answer or a container keeps restarting.

**STOP** also if `env_write_pending` is not `null` (#577): a write of `docker/.env` did not
finish. The new Loadout Manager then applies and starts nothing (`409 env_write_pending`, and a
banner on every page), and the host scripts refuse too. Follow
[the fix](../troubleshooting-runbook.md#a-dockerenv-write-did-not-finish). If you repair the
file by hand, edit it in place or recreate the Loadout Manager afterwards (#582).

### 5. Systemd units

Before any reboot: the installed unit still removes the database containers when it stops.

```bash
sudo bash scripts/setup-systemd-service.sh
systemctl is-enabled ai-workstation.service                 # disabled: leave it so
systemctl list-timers 'ai-workstation-*' --no-pager         # backup and healthcheck
```

Ignore its "Next steps" about enabling and starting `ai-workstation`; see catch-up 19 for why.

### 6. Caddy

Use `cp`. `install` or `mv` replaces the file, and the running container would keep
reading the old one.

```bash
sudo diff /data/caddy/Caddyfile configs/caddy/Caddyfile.security    # any local edits to keep?
docker run --rm -v "$PWD/configs/caddy/Caddyfile.security:/etc/caddy/Caddyfile:ro" \
  caddy:2.11.9-alpine caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile
docker exec caddy cat /etc/caddy/Caddyfile | cmp - configs/caddy/Caddyfile.security && echo same
docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
r="--resolve ai.local:443:127.0.0.1"
curl -sk $r -o /dev/null -w '%{http_code}\n' https://ai.local/.health
curl -sk $r -o /dev/null -w '%{http_code}\n' -H 'Authorization: Bearer wrong' https://ai.local/v1/models
```

Expect `Valid configuration`, `same`, `200`, then `401`.

### 7. OpenHands `[SECRETS]`

```bash
bash scripts/deploy-phase11.sh      # writes the model and address into its saved settings
docker exec openhands printenv LLM_BASE_URL LLM_MODEL LLM_NATIVE_TOOL_CALLING
sudo grep -oE '"llm_(model|base_url)": *"[^"]*"' /data/openhands/state/settings.json
docker port openhands
```

Expect `http://loadout-manager:8801/v1`, the coder model and `true`, the same model and
address in the saved settings, and `127.0.0.1:3003` only. The script's warnings about
`vllm-4gpu` do not apply to this loadout. From now on use only `compose.codegen.yml`,
never the override as well.

### 8. vLLM and whisper (catch-up 16)

The models are down while they reload. This moves their ports to loopback and starts
whisper on GPU 2.

```bash
api -X POST http://localhost:8800/activate/inference-huihui-fp8-dual; echo
sleep 30
until curl -s http://localhost:8800/status | grep -q '"switching":false'; do sleep 15; done
curl -s http://localhost:8800/status | grep -oE '"(active_profile|last_error)":(null|"[^"]*")'
```

If the first command answers `env_write_pending`, nothing was restarted, although the two lines
after it can still look right. Fix it (step 4) and run the block again (#577).

Go on only if the profile is the same and `last_error` is null; otherwise see below. This
only means the containers were started. Now wait for the models, 30 minutes at most:

```bash
end=$((SECONDS + 1800))
for p in 8003 8004 8005 9099; do
  until curl -sf -m 5 -o /dev/null localhost:$p/health || [ $SECONDS -ge $end ]; do sleep 15; done
  curl -sf -m 5 -o /dev/null localhost:$p/health && echo "ok $p" || echo "NOT READY: $p"
done
docker ps --format '{{.Names}} {{.Ports}}' | grep -E 'vllm|whisper'
nvidia-smi --query-gpu=index,memory.used,memory.free --format=csv
```

Expect four `ok` lines and only `127.0.0.1:` ports. Do not activate again while it waits. The window ends when the models
answer.

- **`NOT READY`:** read `docker ps -a` and `docker logs <container>`. If it is only whisper
  (9099), the models still serve: go on, and note it on
  [#445](https://github.com/kovati-project/beta-forge-workstation/issues/445).
- **`last_error` is set and nothing runs:** a container that could not start (whisper
  included) stops the whole loadout. To get the models back without whisper:

  ```bash
  docker compose -f docker/compose.inference.yml up -d --no-deps \
    vllm-huihui-coder-fp8 vllm-huihui-fp8 vllm-embed
  docker restart loadout-manager      # it adopts running containers only when it starts
  sleep 20; curl -s http://localhost:8800/status | grep -oE '"active_profile":(null|"[^"]*")'
  ```

  Expect `inference-huihui-fp8-dual`; while it is null, `https://ai.local/v1` stays down.
  Then run the wait block again; 9099 stays `NOT READY`.

## D. After the window

### 9. Clients `[SECRETS]`

- **LAN clients** (Continue, Copilot Chat, the qwen MCP bridge): base URL
  `https://ai.local/v1`, API key = `LLM_PROXY_LAN_API_KEY`, same model name. They need the
  `ai.local` hosts entry and Caddy's root CA. Details: Unreleased note #213, step 4.
- **n8n credentials and Dify models** that name a `vllm-*` container or a host port:
  `http://loadout-manager:8801/v1`, model `kovati-chat` (note #290, step 4).
- **Open WebUI:** Admin Settings > Connections lists the models you expect.

Check from another machine: `curl https://ai.local/v1/models -H "Authorization: Bearer <key>"`
lists the models, and `curl -m 5 http://<workstation>:<port>/` fails to connect for 8004,
8005, 9099, 5678, 3002 and 8801.

### 10. Accounts and monitoring (catch-up 15) `[SECRETS]`

- Grafana at `https://ai.local/grafana/`: the password is not `admin`. If it is, use the
  reset command in note #404.
- Langfuse: list the accounts ([command](caddy-subpaths.md#langfuse-accounts)) and remove
  any you do not know.
- OpenHands: run one small task. Then check for containers from before the sandbox fix
  (#217): `docker ps -a --format '{{.Names}} {{.Ports}}' | grep openhands-` shows no
  `0.0.0.0` or `[::]`. Remove an old `openhands-invariant-server`, and old sandboxes you no
  longer need.
- Settings > assistant: press Test, if you use a saved provider URL (note "Saved URLs with
  an `@`").
- `http://localhost:9091/rules` on the host lists `GPURowRemapFailure`; the Monitor page
  shows the alert receivers you expect (note #401).
- `http://localhost:9091/rules` also lists `BackupLastRunFailed`, `BackupOverdue` and
  `BackupNoData`, and `http://localhost:9091/alerts` shows none of them pending or firing (#583).
- `[DATA]` If `AUTHENTIK_TOKEN` is set, check Admin > Users against the real Authentik (#573,
  [#60](https://github.com/kovati-project/beta-forge-workstation/issues/60)): create a
  throwaway user and see it under Directory > Users in Authentik. Create it again with the same
  username: that is refused, with the reason. Then edit its email and name, deactivate it,
  delete it and see that no test account is left in Authentik.
- Whisper memory: note #403, only if whisper runs.
- Optional: `ALERT_WEBHOOK_URL` so that alerts reach you (note #132). Edit `docker/.env` in
  place, so that the running Loadout Manager keeps seeing the file (#582), **and** then always
  recreate it, or the new value is not used and no alert is sent:
  `docker compose -f docker/compose.loadout.yml up -d loadout-manager`.

  The recreate interrupts the Loadout Manager until the container is healthy again (see
  `docker ps`): the UI and API on port 8800 (`https://ai.local/loadout/`) and the LLM address
  on internal port 8801 (exposed, not published; also behind `https://ai.local/v1`). Meanwhile
  the page does not load, an open
  one shows `Backend unreachable`, and model requests through that address (LAN clients, n8n,
  Dify, OpenHands) fail; a reply still streaming is cut off. The vLLM containers are not
  restarted. A model download from the UI is cut off and stays listed as incomplete until
  resumed. A backup started from the UI carries on in its helper container, but the page loses
  its output. So do it when no loadout switch, model download, OpenHands task or n8n execution
  is running. Once it is healthy, press **Send test** on the Monitor page.
- Optional: [catch-up 15b](adapress-catchup-2026-12.md#15b-retire-the-shared-mcp-token-secrets).

### 11. Firewall (catch-up 18)

Last, because fewer ports are open by now. Read the
[lockout guard](ufw-setup.md#the-lockout-guard) first, work from a plain SSH session, and
keep a second one open.

```bash
sudo ss -ltnup | grep -vE '127\.0\.0\.|docker-proxy'      # add ufw rules for what you need, e.g. SMB
bash scripts/setup-ufw.sh --allow-from <LAN CIDR> --docker-user                  # dry run
sudo bash scripts/setup-ufw.sh --allow-from <LAN CIDR> --docker-user --apply
sudo ufw status verbose
```

Check from another machine that a **new** SSH session opens and `https://ai.local/` loads,
and on the host that `http://localhost:9091/targets` shows the same as before this step.
`vllm-pair-a`, `vllm-pair-b`, `vllm-4gpu`, `vllm-huihui` and `vllm-huihui-coder` are always
down with this loadout; that is not the firewall.

### 12. Optional: GPU persistence, InvokeAI

[Catch-up 19](adapress-catchup-2026-12.md#19-timers-boot-optional-extras). Both timers are
already set by step 5.

### 13. Verify and close (catch-up 20)

```bash
LOADOUT_API_KEY=$(grep '^LOADOUT_API_KEY=' docker/.env | tail -1 | cut -d= -f2-) bash scripts/healthcheck.sh
bash scripts/predeploy-check.sh; echo "exit=$?"
sudo bash scripts/backup.sh; echo "exit=$?"
systemctl list-timers 'ai-workstation-*' --no-pager
```

Expect no failures, no `RECREATE` line, and `exit=0` twice. With #639 or #643, the three
PostgreSQL containers and `qdrant` (with #639 also `qdrant-init-permissions`) stay `RECREATE`
until step 14.

The health check's last section, just before its `Summary:`, is now `Backups:`. The check (also
from its 6-hourly unit) fails on a failed or overdue backup or a stopped timer (#583). Expect
`Last backup succeeded` and
`ai-workstation-backup.timer is active`. Then check what the alerts see:

```bash
curl -s http://localhost:8800/metrics | grep '^loadout_backup'
```

Expect four series, with `loadout_backup_data_available 1` and
`loadout_backup_last_run_success 1`, and no backup warning at the top of Settings > Backups.
Otherwise see
[Backup alerts](../troubleshooting-runbook.md#backup-alerts-failed-overdue-or-no-data).

A run you start by hand counts as a success too, so this does not prove the nightly one. After
the next nightly run (it starts between 03:30 and about 03:40, step 1), read
`journalctl -u ai-workstation-backup -n 50 --no-pager` and run the health check again.

Then:

- Remove the temporary sudo rule: `sudo rm /etc/sudoers.d/90-claude-temp`.
- With #639 or #643: recreate the databases on another day
  ([step 14](#14-recreate-the-databases-and-qdrant-another-day-data)).
- The rotation of the three Postgres role passwords is still unproven
  ([#75](https://github.com/kovati-project/beta-forge-workstation/issues/75),
  [how](rotate-postgres-passwords.md)). Do it on another day, not in this window.
- After some days without trouble, delete `$NBK` and the catch-up's `$BK`: both hold secrets.

### 14. Recreate the databases and Qdrant, another day `[DATA]`

Only with #639 or #643 in `TARGET`. The three PostgreSQL containers and `qdrant` still have
their old definitions, because no script recreates them (#233). This is the one step that
replaces database containers. Each is down while it is recreated, and with it Langfuse
(`postgres`), sign-in through Caddy (`authentik-postgres`), Dify (`dify-db`) or the knowledge
bases (`qdrant`), so do it while nobody is using them.

```bash
cd /home/kasemo/share/src/beta-workstation
git rev-parse HEAD; cat scripts/.last-applied-commit     # the same commit twice
sudo bash scripts/backup.sh 2>&1 | tee ~/step14-backup.log; echo "exit=${PIPESTATUS[0]}"
sudo grep '^SKIPPED' "$(sed -n 's/^Manifest: *//p' ~/step14-backup.log)"
```

The `grep` lists what the backup skipped; a database container that is not running still gives
`exit=0`. **STOP** if the two commits differ, unless `exit=0`, or if `postgres-dump`,
`dify-db-dump`, `authentik-db-dump`, `authentik` or `qdrant` is listed. A `prometheus` line is
normal.

**Qdrant snapshots** made so far are inside the old container, not in the volume or the
backup, and are lost with it. List them (`"result":[]` means none):

```bash
q=http://localhost:6333
curl -sS $q/snapshots; echo                              # full-storage snapshots
for c in $(curl -sS $q/collections | grep -oE '"name":"[^"]*"' | cut -d'"' -f4); do
  echo "$c: $(curl -sS $q/collections/$c/snapshots)"     # one collection's snapshots
done
```

Download each one you want to keep. Put its name from the list in the first lines and repeat
for the next one; a `curl` line you have no name for just fails with a 404:

```bash
full=NAME_OF_A_FULL_SNAPSHOT
col=COLLECTION_NAME
snap=NAME_OF_ITS_SNAPSHOT
mkdir -p ~/qdrant-snapshots; cd ~/qdrant-snapshots
curl -f -O "$q/snapshots/$full"                     # full storage
curl -f -O "$q/collections/$col/snapshots/$snap"    # one collection
cd /home/kasemo/share/src/beta-workstation
```

**Recreate**, one block at a time. Go on only after its `ok` line. Otherwise **STOP** and read
`docker logs <container>`. If `up -d` failed after the `docker stop`,
`docker start <container>` brings the old container back, as long as it has not been replaced
yet.

```bash
healthy() {
  for _ in $(seq 60); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$1")" = healthy ] && { echo "ok $1"; return 0; }
    sleep 5
  done
  echo "NOT HEALTHY: $1"; return 1
}
```

```bash
docker stop -t 60 postgres &&
  docker compose --env-file docker/.env -f docker/compose.storage.yml up -d --no-deps postgres &&
  healthy postgres
```

```bash
docker stop -t 60 authentik-postgres &&
  docker compose --env-file docker/.env -f docker/compose.auth.yml up -d --no-deps postgres &&
  healthy authentik-postgres
```

```bash
docker stop -t 60 dify-db &&
  docker compose --env-file docker/.env -f docker/compose.agentic.yml up -d --no-deps dify-db &&
  healthy dify-db
```

Qdrant goes **without** `--no-deps`, so that `qdrant-init-permissions` runs first and hands
the volume to Qdrant's user:

```bash
docker stop -t 60 qdrant &&
  docker compose --env-file docker/.env -f docker/compose.storage.yml up -d qdrant &&
  healthy qdrant
```

Then check the whole stack. Expect no failures, no `RECREATE` line and `exit=0`:

```bash
LOADOUT_API_KEY=$(grep '^LOADOUT_API_KEY=' docker/.env | tail -1 | cut -d= -f2-) bash scripts/healthcheck.sh
bash scripts/predeploy-check.sh; echo "exit=$?"
```

## What restarts

| When | Services | Effect |
|---|---|---|
| Step 4 | `loadout-manager` | UI and API away briefly; models keep serving |
| Step 4 | `n8n`, `langfuse` | short outage; ports become loopback |
| Step 4 | Dify (at least the web, sandbox and plugin containers) | short outage, up to 5 minutes until healthy |
| Step 4 | the MCP servers | clients reconnect |
| Step 4 | `authentik`, `authentik-worker` | no sign-in through Caddy until it is back |
| Step 4 | `prometheus`, `alertmanager`, `grafana` | short gap in graphs and alerts |
| Step 4 | `openhands` | settings and history are kept |
| Step 4, with #639 or #643 | `authentik-redis`, `dify-redis` | brief Authentik and Dify interruption; data is kept |
| Step 4, with #643 | `minio` | S3 API and console away briefly |
| Step 4, with #639 | `node-exporter` | short gap in host metrics |
| Step 4, with #639 | `searxng` | no web search until it is back |
| Step 4, with #639 | `caddy` | every `ai.local` address away briefly |
| Step 6 | `caddy` | reload only |
| Step 8 | the vLLM containers, `whisper` | **no models until they have loaded** |
| Step 10, only with `ALERT_WEBHOOK_URL` | `loadout-manager` | UI, API and `/v1` away until it is healthy |
| Step 10, only with catch-up 15b | `mcp-filesystem`, `mcp-browser`, `mcp-fetch`, and `mcp-code-exec` if you run it | restarted, then recreated; clients reconnect |
| Step 14, with #639 or #643 | `postgres`, `authentik-postgres`, `dify-db`, `qdrant` | each one down while it is recreated |
| Not touched in the window | the databases, `qdrant`, Open WebUI, and `minio` without #643 | not recreated |

## Rollback

No database version changes in this range, so going back needs no data restore. Prefer
fixing the one broken service; `docker logs <name>` usually says why. **Leave `docker/.env`
as it is**: the old files ignore the new lines, and the old copy may lack your API key.

Full return to `5ab203c`. Set `NBK` to the path from step 1 first. The block stops before
changing anything if that path is wrong or git refuses, and names each service that fails:

```bash
(
  set -euo pipefail
  : "${NBK:?set it to the path from step 1}"
  old=$(cat "$NBK/git-head"); test -s "$NBK/containers.txt"; test -s "$NBK/Caddyfile.live"
  git reset --keep "$old"
  test "$(git rev-parse HEAD)" = "$old"

  # alert receivers changed since the first run live in /data; the old files read the checkout
  live=/data/loadout-manager/alertmanager
  if sudo test -f "$live/alertmanager.yml" &&
     ! sudo cmp -s "$live/alertmanager.yml" "$live/.default.yml"; then
    sudo cp "$live/alertmanager.yml" configs/prometheus/alertmanager.yml
  fi

  failed=0
  sudo cp "$NBK/Caddyfile.live" /data/caddy/Caddyfile
  docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile || failed=1
  bash scripts/deploy-ui.sh || failed=1

  # back <compose file> <service>...: only services that existed before, from local images
  back() { local f=$1 s; shift; for s in "$@"; do
    grep -q "^$s " "$NBK/containers.txt" || continue
    docker compose --env-file docker/.env -f "docker/$f" up -d --no-deps --no-build --pull never "$s" ||
      { echo "FAILED: $s"; failed=1; }
  done; }
  back compose.storage.yml langfuse
  back compose.monitoring.yml prometheus alertmanager grafana
  docker rm -f mcp-relay mcp-egress 2>/dev/null || true   # new since; mcp-relay holds the names of the next ones
  back compose.agentic.yml n8n mcp-filesystem mcp-fetch mcp-browser mcp-code-exec \
    dify-plugin-daemon dify-sandbox dify-api dify-worker dify-beat dify-web
  docker compose -f docker/compose.codegen.yml -f docker/openhands.local-override.yml up -d openhands || failed=1

  [ "$failed" = 0 ] || { echo "Fix what failed above, then run this block again"; exit 1; }
  echo "$old" > scripts/.last-applied-commit; rm -f scripts/.last-applied-commit.running
  echo "back on $old"
)
bash scripts/predeploy-check.sh
```

Expect `back on 5ab203c...`. The check then still shows `RECREATE` for `authentik` and
`authentik-worker` (next point), `openhands` (override file) and the vLLM
containers (with or without step 8), which makes it exit 1; and `alertmanager-init-permissions` as `NOT-IN-REPO`.

- **Authentik stays on the new container on purpose.** It is the same build under another
  image name. The old name now holds an image for another processor type, so going back could
  end all sign-ins. So until the next attempt do not run `start-all.sh`, bring up
  `compose.auth.yml`, or update or restart Authentik from the Loadout Manager.
- `configs/prometheus/alertmanager.yml` shows as modified if you had edited the alert
  receivers. That is expected, and part B's STOP does not apply to it. The next attempt uses
  the file in `/data/loadout-manager/alertmanager`: copy receiver changes made after the
  rollback into that one by hand.
- If step 7 ran, OpenHands' saved settings still name the new address: set the model and
  base URL from the override file under Settings > LLM.
- If `deploy-ui.sh` cannot build, use the saved image:
  `docker tag loadout-manager:pre-deploy loadout-manager:latest`, then
  `docker compose -f docker/compose.loadout.yml up -d --no-build loadout-manager`. If that was
  the only failure, finish the record by hand:
  `cp "$NBK/git-head" scripts/.last-applied-commit; rm -f scripts/.last-applied-commit.running`.
- The vLLM ports return to the LAN only when the loadout is activated again (step 8's
  command). Clients moved in step 9 must be moved back too.
- With #639 or #643, the check also lists containers the block does not recreate, which keep
  what those changes gave them: `authentik-redis` and `dify-redis`; with #639 also `caddy`,
  `searxng`, `node-exporter`, `caddy-init-permissions`, `minio-init-permissions`,
  `dify-init-permissions` and `dify-plugin-db-init`; with #643 also `minio`. After step 14 it
  also lists `postgres`, `authentik-postgres`, `dify-db` and `qdrant` (with #639 also
  `qdrant-init-permissions`).
- Keep the new systemd units, the API key and the firewall. They work with the old code.
- Do not run `update.sh` afterwards: the old one goes straight to the newest `main`.
- Damaged data: restore that one archive from the step 3 run. Its `MANIFEST.txt` has the
  commands.
