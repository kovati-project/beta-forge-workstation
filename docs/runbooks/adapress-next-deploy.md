# Adapress: next deploy (`5ab203c` to current `main`)

Takes the host `adapress` from `5ab203c` (0.3.0) to current `main`, and finishes steps 15
to 20 of the [catch-up runbook](adapress-catchup-2026-12.md) ("catch-up" below) in the
same go. It replaces the order of those steps and of the unreleased upgrade notes
(`CHANGELOG.md` and `changelog.d/`); those still hold the details.

Checked on paper against `main` at `2cb0420c` (2026-12-27). The host facts are from the
read-only host check of 2026-12-25 16:30 UTC
([#75](https://github.com/kovati-project/beta-forge-workstation/issues/75)). **None of it
has been run on the host.** The commit you deploy must contain `2cb0420c`: the expected
outputs below assume it (part B). Run everything by hand as `kasemo`, from the checkout,
without `sudo` unless shown. Read this page on GitHub: the checkout does not have it until
step 2.

Flags: `[DATA]` changes service data, `[SECRETS]` handles keys or passwords (do not paste
the output anywhere), `[IRREVERSIBLE]` deletes something that cannot be brought back.
**STOP** means do not go on until it is explained.

| Part | What | Interrupts |
|---|---|---|
| [A](#a-now-without-waiting-for-the-deploy) | n8n owner, API key, backup timer | nothing |
| [B](#b-before-the-window) | checks and decisions | nothing |
| [C](#c-the-window) | backup, update, OpenHands, vLLM | see [What restarts](#what-restarts) |
| [D](#d-after-the-window) | accounts, firewall, timers, close | nothing, unless you take step 10's options (webhook, MinIO metrics, catch-up 15b). Step 13b (your choice) restarts everything. Step 14, on another day, takes each database down while it is recreated |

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

   On `5ab203c` the run still reports `label-studio` as failed; the update fixes that. A
   failed run deletes no old one; step 3 is where that starts.

2. **n8n owner** (catch-up 15) `[SECRETS]`: open `https://ai.local/n8n/`, create the owner
   account, check that your workflows are there. Then
   `curl -s http://localhost:5678/rest/settings | grep -o '"showSetupOnFirstLoad":[a-z]*'`
   prints `false`.

3. **API authentication** `[SECRETS]`: first check that you can sign in at
   `https://ai.local/loadout/` (catch-up step 11), then do
   [catch-up step 17](adapress-catchup-2026-12.md#17-turn-on-api-authentication-secrets)
   as written. Expect `401` without the key and `200` with it.

4. **Langfuse and Dify accounts** `[SECRETS]`, only if you use them. Create the first
   Langfuse account now at `https://langfuse.ai.local`: the update closes sign-up. (Later it
   needs [an extra step](caddy-subpaths.md#langfuse-accounts).) Dify's admin is created at
   `https://dify.ai.local/install`, before or after; the page first asks for
   `DIFY_INIT_PASSWORD` from `docker/.env`, if that line is set.

## B. Before the window

**Decide:**

- When vLLM may restart (step 8). Until then the models keep serving on the old, LAN-wide
  ports.
- Which LAN clients use a vLLM or whisper port, n8n webhooks, Langfuse, Grafana's API
  (`:3001`), Label Studio (`:8081`), JupyterLab (`:8888`) or the MinIO console (`:9001`)
  directly. After the deploy those ports answer on the host only (step 9). An outside
  system that calls an n8n webhook has **no replacement route**: do not deploy until that
  is settled. A program that needs the port of Grafana, Label Studio, JupyterLab or the
  console can use an SSH tunnel; S3 on `:9000` is not affected.
- Whether a page under another name (a dashboard, a wiki) shows an `ai.local` app in a frame:
  after step 6 that frame stays blank ([Response headers](caddy-subpaths.md#response-headers)).
- Whether backups include `/data/datasets` (#707). They do not unless you set it in step 3,
  and they never did on this host. Each run then keeps a full copy for 30 days under
  `/data/backups`, and a second one in MinIO.
- Whether to limit container log size ([step 13b](#13b-optional-container-log-limit-kasems-choice-data-irreversible)).
  It restarts Docker and every container, so it is not part of the window.

**Check from your own machine:** `https://ai.local/n8n/`, `https://ai.local/loadout/` and
`https://langfuse.ai.local` load and let you sign in. So do `https://ai.local/grafana/`,
`https://ai.local/minio/` and, while JupyterLab runs, `https://ai.local/jupyter/` (Label Studio
stays off, step 3). The deploy closes the direct ports of these apps to the LAN, except the
Loadout Manager's.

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
node --version                                                   # v20 or newer
docker version --format '{{.Server.Version}}'                    # 28 or newer
sudo du -sh /data/datasets                                       # only for the datasets decision
```

**STOP** on:

- modified tracked files (one exception below), another commit, or a loadout switch in progress;
- Node older than 20: the update builds the UI on the host, and `react-router` 7 declares
  Node 20 or newer (`deploy-ui.sh` itself only refuses below 18). Update Node first;
- a Docker older than 28, or no answer, unless `mcp-fetch` and `mcp-browser` are both in
  `DISABLED_SERVICES` and stopped (#68): they cannot start on it, and once they have a container
  step 4's `update.sh` stops in the middle of the window. Upgrade Docker first (that restarts
  every container), or put both in `DISABLED_SERVICES` and `docker stop` them;
- a `STOP:` line. Set `GF_ADMIN_PASSWORD` by hand; never re-run `init-secrets.sh` in full,
  it replaces every secret;
- `not here: <image>` for vLLM or whisper: `docker pull` it now, or step 8 fails;
- a `LANGFUSE_URL=http://<host>:3002` line: remove it;
- a `LOADOUT_*` name: its quotes or trailing comment were read as part of the value and
  now are not, so check that the value is what you want;
- `ALERT_WEBHOOK_URL`: an `@` may have to be `%40`, and n8n is reached as
  `http://n8n:5678/webhook/...` (Unreleased notes, "Saved URLs with an `@`" and #474).

**Only `configs/prometheus/alertmanager.yml` is modified?** That is no STOP: the old UI saves
changes to the alert routing in this file. Leave it as it is, and do not commit, stash or
restore it. No commit in this range changes it, so the merge in step 2 keeps your version, and
step 4 copies it to the new live config, with its receivers.

**Choose the commit.** Pin it, so that a merge during the window changes nothing:

```bash
git fetch origin
git log --oneline -5 origin/main
git merge-base --is-ancestor 2cb0420c origin/main && echo ok            # ok
git diff 2cb0420c origin/main -- CHANGELOG.md changelog.d docker configs scripts \
  loadout-manager/main.py loadout-manager/api loadout-manager/profiles.yaml ui/package.json
```

Take a commit whose CI is green. The diff shows what was merged after this page was
checked: read any new upgrade note in it, and add its step before you start. Notes of
unreleased changes are files in `changelog.d/` (`*.upgrade-notes.md`), not yet lines in
`CHANGELOG.md`.

**If these merge first.** These pull requests were not decided, and are not in `2cb0420c`.
Each line says what changes on this page if
`git log --first-parent --oneline 2cb0420c..origin/main` shows one:

- #759 (ComfyUI, InvokeAI, JupyterLab state): a new step **before step 2** copies that state
  out of the old containers, with the Loadout Manager stopped; follow its upgrade note.
- #372 (non-root vLLM): before step 8, check that `sudo find /data/models/vllm ! -perm -o+r`
  prints nothing; step 8's `up -d` fallback then runs without `--no-deps`.
- #750 (memory limits): before step 4, compare `docker stats --no-stream` with its limits and
  set the ones that are too low; step 4 also recreates more than
  [What restarts](#what-restarts) lists.
- #861 (backup): checkpoint files that change during the backup only warn (steps 3, 13, 14).
- #370 (Authentik upgrade): this deploy stays on 2025.2.4; run its upgrade script later, in
  a window of its own.

## C. The window

Let running OpenHands tasks and n8n executions finish, and also any model download, image
update or secret rotation: step 4 restarts the Loadout Manager, which cuts these off, and the
one in `5ab203c` cannot tell the script that they run. Keep one shell for steps 1 to 8,
and a second SSH session open. Do not use the Loadout Manager between steps 2 and 4: the
old one would work with the new files. For the same reason, no scheduled loadout switch may
be due from step 2 until the models answer in step 8; the checks below show the schedule.

```bash
cd /home/kasemo/share/src/beta-workstation
export TARGET='<commit>'                     # the full commit chosen in B
export NBK=/data/backups/pre-deploy-$(date +%Y%m%d)
# Loadout Manager API with the key from docker/.env, which stays out of the process list
api() { printf 'header = "Authorization: Bearer %s"\n' \
  "$(grep '^LOADOUT_API_KEY=' docker/.env | tail -1 | cut -d= -f2-)" | curl -sS -K - "$@"; }
```

Before step 1, look at the schedule and at downloads:

```bash
api http://localhost:8800/schedule; echo                             # "schedule":[] means none
api http://localhost:8800/api/models/vllm/download/status; echo      # not "running" or "cancelling"
```

**STOP** if a download runs, or if an entry is due during the window. Its times are in the
`timezone` of the answer; in `days`, 0 is Monday and `null` is every day. Move the window, or
write the entry down and remove it:

```bash
api -X DELETE http://localhost:8800/schedule/ENTRY_ID; echo
```

After the window, add it again (leave out `days` for every day):

```bash
api -X POST http://localhost:8800/schedule -H 'Content-Type: application/json' \
  -d '{"profile": "LOADOUT", "time": "HH:MM", "days": [0, 1]}'; echo
```

Two kinds of entry no longer work after the update (Unreleased notes, #18 and `image-studio`):

- one for `dual-stack`, which is gone: remove it, or it fails each time and raises
  `ScheduledSwitchFailed`. The replacement is `inference-huihui-fp8-dual`;
- one that switches directly between `image-studio` and `inference-pair-a` or
  `training-unsloth`: schedule `idle` at least a minute before it.

### If a step stops half-way

A dropped SSH session, Ctrl-C or an error. In a new shell, run the first block of part C again (`cd`,
`TARGET`, `NBK`, `api`) with the same `TARGET`, then `export NBK=<the path you wrote down>`. Do not reboot before step 5.

- **Step 1:** run it again only while step 2 has not run. Later it would record the new commit
  as the old one, and the rollback would be lost.
- **Step 2:** `git rev-parse HEAD` shows whether the merge happened. If not, run it again.
- **Step 3:** the backup and the builds can run again. Each line for `docker/.env` goes in
  once: look first, and add only what is missing. A new shell needs the `addenv` line again.
- **Step 4:** run the same `update.sh --to` line again. It starts from the recorded commit and
  brings back what was running. Do not delete `scripts/.last-applied-commit*`.
  Do not press Ctrl-C to abort it: that ends it in the middle of a stack, without a summary or
  an `exit=` line, and can leave the Loadout Manager stopped until the next run.
  `Another update.sh is running`: wait for it. `Already up to date`: the first run finished,
  so do the checks.
- **Steps 5 to 7:** run the step again.
- **Step 8:** did the Loadout Manager, Docker or the machine restart during the switch, or can
  you not tell? Then do not go by `/status` or by the ports: `/status` can show the old profile
  or none, with `last_error` null, whatever runs. First list and copy out as in step 8 (a Stop
  removes the same containers as the switch). Then send a Stop and wait for it:

  ```bash
  api -X POST http://localhost:8800/stop; echo
  until curl -s http://localhost:8800/status | grep -q '"switching":false'; do sleep 5; done
  docker ps -a --format '{{.Names}}' | grep -E '^(vllm-|whisper$)'      # nothing
  ```

  **STOP** unless the first line has `"status":"stopping"` and the last one shows nothing. A
  `curl:` error means that the Loadout Manager is still starting, `409` that a switch was still
  running: run the block again. Then run the switch block of step 8, and go on from there.

  If nothing restarted, read `curl -s localhost:8800/status` first and wait while `switching` is
  `true`. The profile is the same before and after the switch, so it does not show whether the
  switch ran. Look at `docker ps --format '{{.Names}} {{.Ports}}' | grep -E 'vllm|whisper'`
  instead:
  - every port shown is `127.0.0.1:`: it ran. Go on with the checks and the wait block.
  - one shows `0.0.0.0`: it did not run. Do step 8 again, from the copy-out on.
  - nothing is listed: see "`last_error` is set and nothing runs" in step 8.
- **No way forward:** [Rollback](#rollback) works at any point after step 2.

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
cat "$NBK/git-head"; docker image inspect -f ok loadout-manager:pre-deploy
```

Expect these five files (after a second run also the copies below), none of size 0, a commit that starts with `5ab203c`, and `ok`. **STOP**
otherwise: the rollback needs all of them.

Then copy the Loadout Manager's own files, and what it shows now, to compare after step 4:

```bash
sudo cp -aT /data/loadout-manager "$NBK/loadout-manager"
sudo cp configs/prometheus/alertmanager.yml "$NBK/alertmanager.yml.old"
api http://localhost:8800/schedule > "$NBK/schedule.txt"
api http://localhost:8800/status > "$NBK/status.txt"
api http://localhost:8800/api/keys > "$NBK/keys.txt"          # names, not the keys
api http://localhost:8800/api/assistant/configs | grep -o '"name":"[^"]*"' > "$NBK/assistants.txt"
sudo ls "$NBK/loadout-manager"; head -c 300 "$NBK"/{schedule,status,keys,assistants}.txt
```

Expect the folder's files (`state.json` and others), JSON without `"detail"` for the first three,
and the names of your assistant configs, if you have any. **STOP** otherwise: step 4 and a rollback use these copies.

**Who may read `$NBK`:** only you and root (mode 700). Keep it that way, and do not copy it to
another machine or a share: it holds `docker/.env`, the hashes of the API keys, the API keys of
the assistants and the WireGuard key. Step 13 says when to delete it.

Write that path down: a new shell, or one opened after midnight, needs exactly this `NBK`.

**Write the old commit down somewhere off this server** (`cat "$NBK/git-head"`, 40 letters and
digits). A backup run does not record it, and a restore onto a new machine needs it.

**Do not prune images** until you are sure you will not roll back.

`[IRREVERSIBLE]` **Old backups.** From step 2 on, `backup.sh` (also the nightly run) deletes
runs older than 30 days: in `/data/backups` once its own copy on disk is complete (also if it
then exits 1 for MinIO), and in MinIO once the copy there is complete too. To keep an old run,
link it now into a folder that is not pruned:

```bash
sudo ls /data/backups                        # a run is named YYYYmmdd-HHMMSS
RUN=NAME_OF_THE_RUN
sudo install -d -m 700 /data/backups-keep
sudo cp -al "/data/backups/${RUN:?}" /data/backups-keep/    # hard links, takes hardly any space
```

If `cp` says `Invalid cross-device link`, remove what it left of that run in
`/data/backups-keep` and use `cp -a` instead.

Set aside, before step 2, at least the newest run that has all its dumps: `sudo ls
"/data/backups/RUN"` lists `postgres-dump.sql.gz`, `authentik-db-dump.sql.gz` and, with Dify,
`dify-db-dump.sql.gz`.

### 2. Move the code

```bash
docker version --format '{{.Server.Version}}'   # before the merge: 28 or newer, or see B
git fetch origin && git merge --ff-only "$TARGET"
git rev-parse HEAD; cat scripts/.last-applied-commit
```

Expect: `$TARGET`, and still `5ab203c`. Nothing has been applied yet. **STOP** if the record is
missing or shows the new commit: step 4 would say `Already up to date` and `Nothing to do` with
`exit=0`, and apply nothing. `cp "$NBK/git-head" scripts/.last-applied-commit` puts it back.

This is done by hand on purpose. The `update.sh` in `5ab203c` cannot be pinned, lacks
later fixes and would record some changed files as applied without acting on them. After
this merge step 4 runs the new one, which applies everything since the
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

**Datasets**, only if you chose in part B to back them up. Set it now, so that the backup
below already has them:

```bash
[ -z "$(tail -c1 docker/.env)" ] || echo >> docker/.env
echo 'BACKUP_INCLUDE_DATASETS=true' >> docker/.env
```

The new `backup.sh` handles Label Studio's stale volumes and covers the volumes the old
one missed. It stops nothing.

`[IRREVERSIBLE]` It deletes runs older than 30 days: what you want to keep was set aside in
step 1. Check both before you start it, the runs set aside and the databases:

```bash
sudo ls /data/backups-keep                     # the run(s) you set aside: not empty
for c in postgres authentik-postgres dify-db; do
  printf '%s: ' "$c"; docker inspect -f '{{.State.Status}}' "$c"
done
```

Expect a run name from the first command and `running` three times (`dify-db` only if you use
Dify). **STOP** otherwise. With no run listed, go back to step 1 and set one aside. Start a
database that is not running before you go on, because a run without its dump may still remove
older runs.

See which backup fixes the version you just moved to contains (it is checked out since step 2):

```bash
for c in 0dae2f75 717d1baf ebae3c3b; do
  git merge-base --is-ancestor "$c" HEAD && echo "has   $c" || echo "lacks $c"
done
```

- `lacks 0dae2f75`: a stopped database is only listed as skipped, the run says `Backup Complete`
  and older runs are removed. Check the nightly runs by hand (step 13).
- `lacks 717d1baf`: the database load command in a run's `MANIFEST.txt` doubles rows over a
  database that has data, without an error.
- `lacks ebae3c3b`: the volume commands in a run's `MANIFEST.txt` unpack over what is there.

```bash
sudo bash scripts/backup.sh 2>&1 | tee "$NBK/backup.log"; echo "exit=${PIPESTATUS[0]}"
sudo grep '^SKIPPED' "$(sed -n 's/^Manifest: *//p' "$NBK/backup.log")"
```

Expect `exit=0`. The console only counts what was skipped, so the `grep` lists the names from
the manifest. A missing database dump can still give `exit=0`, with a warning.
**STOP** if anything failed, or if `n8n`, `authentik`, `postgres`, `loadout-manager`,
`openhands-state`, `caddy`, `docker-env`, `qdrant`, `postgres-dump`, `dify-db-dump` or
`authentik-db-dump` is listed. A `prometheus` line is normal, and so is a `datasets` line
unless you turned datasets on: then the console says `Datasets:   included
(datasets.tar.gz)`.

Then look at the run itself, not only at the exit code:

```bash
B=$(sed -n 's/^Manifest: *//p' "$NBK/backup.log"); B=${B%/MANIFEST.txt}
for n in postgres-dump authentik-db-dump dify-db-dump; do
  if sudo gunzip -c "${B:?}/$n.sql.gz" 2>/dev/null | tail -n 20 | grep -q 'database cluster dump complete'
  then echo "ok $n"; else echo "MISSING or cut off: $n"; fi
done
sudo ls "${B:?}"
```

Expect three `ok` lines (`dify-db-dump` only if you use Dify). **STOP** on `MISSING or cut off`
for a database you use: do not go on to step 4. Set `NBK` again if this is a new shell, start the
database, run the backup again and repeat this check. The list also has, for each service
you have used, `invokeai-db.tar.gz`, `comfyui-custom-nodes.tar.gz`, `alertmanager.tar.gz`,
`notebooks.tar.gz` and Label Studio's `label-studio*.tar.gz`. Runs made by the old version have no
InvokeAI, custom node, Alertmanager or notebook archive, so this is the first run with them.
**STOP** if one that you need is missing.

`minio-sync` under `## FAILED` in the manifest means the run on disk is complete but has no
copy in MinIO (#824). If `docker ps -a --filter name=minio` shows `minio` stopped, run
`docker start minio`. If the console says the bucket `backups` is missing, see the MinIO
paragraph of step 4. Then back up again.

Now the settings the new files read, in `docker/.env`. The OpenHands lines replace the
override file (catch-up 13b); this keeps the coder model through the stable address:

```bash
grep 'LLM_' docker/openhands.local-override.yml | grep -v API_KEY     # what you use now
grep -nE '^(LLM_PROXY_LAN_API_KEY|OPENHANDS_LLM_)' docker/.env | cut -d= -f1   # expect nothing; skip a line below that exists

addenv() { [ -z "$(tail -c1 docker/.env)" ] || echo >> docker/.env; printf '%s=%s\n' "$1" "$2" >> docker/.env; }
addenv LLM_PROXY_LAN_API_KEY "$(openssl rand -hex 32)"
addenv OPENHANDS_LLM_MODEL openai/huihui-qwen3.8-27b-coder390-abliterated
addenv OPENHANDS_LLM_NATIVE_TOOL_CALLING true
addenv OPENHANDS_LLM_MAX_INPUT_TOKENS 98304
```

The token limit matters. This model's window is 131,072 (`--max-model-len` of
`vllm-huihui-coder-fp8`) and input plus output must fit in it. OpenHands' defaults are
229,376 in and 32,768 out, so without a limit a long conversation is refused. `98304` plus
the default `32768` out is the whole window. If your override sets limits that add up to
131,072 or less, use those instead
([table in 13a](adapress-catchup-2026-12.md#13a-settings-in-dockerenv)). Leave
`OPENHANDS_LLM_BASE_URL` unset.

Build ahead and preview. The builds show a Node or download problem now, instead of in the
middle of step 4. Authentik's image is the same build under a new name (`beryju/authentik`),
so it has to be fetched. MinIO is built from source, which takes long if the build cache was
pruned:

```bash
bash scripts/deploy-ui.sh --build-only                  # ends with "Deploy complete"
docker compose -f docker/compose.loadout.yml build loadout-manager
docker compose -f docker/compose.agentic.yml --profile code-exec build \
  mcp-filesystem mcp-fetch mcp-browser mcp-code-exec mcp-relay mcp-egress
docker compose -f docker/compose.storage.yml build minio
docker compose -f docker/compose.auth.yml pull authentik authentik-worker
bash scripts/predeploy-check.sh
```

If `deploy-ui.sh` fails or is interrupted, run that line again until it prints `Deploy complete`
before the Loadout Manager image is built; `--docker-only` would build from what is left.

`predeploy-check.sh` of `2cb0420c` and `eb2a1411` differs in three ways from later `main` (which
names `IMAGE` in its `--help`; these two do not):

- `unknown` in a database line means the password was not tested, and the exit code ignores it.
  For `postgres/langfuse` or `dify-db/dify` that is a **STOP**: do what the line says (a database
  that is starting: run the check again once it is up; a password with other characters: it
  cannot be tested here, so ask before you go on). Later `main` prints `NOT-CHECKED` for a
  role that is used, and exits 1;
- `unchanged` does not compare images: `up` also recreates a container whose image was rebuilt
  or pulled anew. Later `main` prints these as `IMAGE`, expected here for what you just built;
- a container made from another folder counts as `unchanged` although `up` from this checkout
  may recreate it (later `main` says `RECREATE`). List those; nothing of this stack should show:

  ```bash
  docker ps -a --format '{{.Names}} {{.Label "com.docker.compose.project.working_dir"}}' | grep -vE ' (/home/kasemo/share/src/beta-workstation/docker)?$'
  ```

Those two commits also give Docker no time limit: if the check prints nothing for long, run
`timeout 20 docker ps` in a second shell.

**STOP** if a build or the pull fails. If it is the pull, look for an `AUTHENTIK_TAG` in
`docker/.env`: the new name has no release after 2025.6, so a newer tag needs the old image name
again (comment in `docker/compose.auth.yml`). The check exits 1 here, because it
also lists the vLLM containers as `RECREATE`: `update.sh` leaves those alone, step 8 does
them. Expect the other `RECREATE` lines to be:

- services from [What restarts](#what-restarts) and their one-shot containers
  (`minio-init-permissions` among them);
- `postgres`, `authentik-postgres`, `dify-db`, `qdrant` and `qdrant-init-permissions`:
  `update.sh` does not recreate databases,
  [step 14](#14-recreate-the-databases-and-qdrant-another-day-data-irreversible) does;
- any `jupyterlab`, `kohya`, `axolotl` or `unsloth` container: GPU services, left alone.

Its list of keys missing from `docker/.env` and its owner accounts section are for
information. **STOP** on `MISMATCH`, `STALE`, `UNFINISHED WRITE`, `DOCKER TOO OLD` or `NOT-CHECKED`
(a compose file does not render, a database password could not be tested (later `main`), or
`docker ps` or Docker's version could not be read: the
check prints the command that shows why, and the error of a compose file can quote secrets,
so do not paste it). The expected exit 1 hides these, so look for
the words. For `UNFINISHED WRITE`, follow
[A `docker/.env` Write Did Not Finish](../troubleshooting-runbook.md#a-dockerenv-write-did-not-finish).

### 4. Update `[DATA]`

```bash
bash scripts/update.sh --to "$TARGET" 2>&1 | tee -a "$NBK/update.log"; echo "exit=${PIPESTATUS[0]}"
cat scripts/.last-applied-commit
```

Expect `exit=0`, `Update complete`, and `$TARGET` recorded: all three, and then the checks
below. `Update complete` does not show that the new containers keep running, and
`healthcheck.sh` can be green after an update that failed: it does not read the record.
These warnings are expected:

- GPU stack files changed, and running GPU services were not restarted (so a running
  JupyterLab keeps `:8888` open to the LAN until step 8 removes it);
- near the start, `The last run did not finish cleanly; retrying everything since 5ab203c`,
  which shows that the whole range is being applied;
- `Manual update needed` for `postgres`, `authentik-postgres`, `dify-db` and `qdrant`
  (below), each with a line on recovering a failed recreate, which is for step 14;
- the installed `ai-workstation.service` still removes the database containers at shutdown:
  step 5 fixes it;
- services `not created, so not started here`, or `left stopped`, for ones you do not run;
- under `Changed, but not applied by this script`, files whose copies you update by hand.
  Do not run those commands here: step 5 covers the systemd units and step 6 the
  Caddyfile; for the Open WebUI pipe see [mcp-client-access.md](mcp-client-access.md).

- **It finished with errors:** fix what it names and run the same command again. It
  repeats the whole range: the Loadout Manager, n8n, Langfuse and Grafana restart each
  time, and `piper-openai` and OpenHands if they run. That ends running OpenHands sessions.
- **The UI or Loadout Manager rebuild failed:** the manager can be left stopped. Look with
  `docker ps -a --filter name=loadout-manager`; the same `update.sh` line starts it again.
  After a good run, open `https://ai.local/loadout/`: the API answers also without the page.
- Run no other script from the checkout until this one ends: only `update.sh` takes a lock.
- **No output for a long time:** builds and pulls can take minutes. `update.sh` has no time
  limit, so see from a second shell whether Docker still answers: `timeout 20 docker ps`.
- **A database under "Manual update needed":** "it does not run the pulled image" only
  means a newer build of the same tag was pulled. "its definition changed" is expected for
  those four (read-only root and longer stop times). Do not run the printed command now,
  [step 14](#14-recreate-the-databases-and-qdrant-another-day-data-irreversible) covers it.
  Any other database there is unexpected: find out why before you run its command.

The containers this step replaces are stopped with their old 10 s timeout one last time;
the longer stop times apply to the new ones.

Check:

```bash
api http://localhost:8800/api/version; echo
docker ps --format '{{.Names}} {{.Status}}' | grep -iE 'unhealthy|restarting|starting'
docker ps -a --format '{{.Names}} {{.Status}}' | grep -v ' Up '   # stopped or restarting; again after a minute
docker port n8n; docker port langfuse                       # 127.0.0.1 only
docker logs loadout-manager 2>&1 | grep 'LLM endpoint'      # on :8801/v1
docker exec n8n wget -qO- http://loadout-manager:8801/v1/models | grep -o kovati-chat | head -1
docker logs alertmanager-init-permissions       # created the live config from configs/alertmanager/... (or see below)
curl -s localhost:8800/status | grep -oE '"env_write_pending":[^,}]*'    # null
bash scripts/setup-minio-buckets.sh --check                  # [SECRETS] MinIO buckets: OK
docker ps --format '{{.Names}} {{.Status}}' | grep '^mcp-'   # mcp-relay, mcp-egress: healthy
bash scripts/validate-phase08.sh                             # "0 failed", "Phase 08 READY"
```

Then check that the Loadout Manager reads its old files. Compare with the copies from step 1:

```bash
for p in schedule api/keys api/assistant/configs api/operations/alert-routing; do
  echo "$p $(api -o /dev/null -w '%{http_code}' "http://localhost:8800/$p")"       # 200, four times
done
names() { grep -oE '"(id|name|profile|time)":"[^"]*"' "$@"; }
diff <(api http://localhost:8800/schedule | names) <(names "$NBK/schedule.txt") && echo same schedule
diff <(api http://localhost:8800/api/keys | names) <(names "$NBK/keys.txt") && echo same keys
diff <(api http://localhost:8800/api/assistant/configs | names) <(names "$NBK/assistants.txt") && echo same assistants
pick() { grep -oE '"(active_profile|last_error)":("[^"]*"|null)' "$@"; }
pick "$NBK/status.txt"                                                             # before the update
api http://localhost:8800/status | pick                                            # the same now, last_error null
sudo find /data/loadout-manager -name '*.damaged*'                                 # nothing
```

**STOP** on an entry that is missing, a `503`, a `*.damaged` file, another
`active_profile` or a `last_error`, and do not go back to `5ab203c` before you have read
[Rollback](#rollback): the old version overwrites a damaged file.

If the log of `alertmanager-init-permissions` says that `configs/prometheus/alertmanager.yml` was
changed on this host, the live config is your old file, with its receivers and also with its old
inhibit rule. Open `/data/loadout-manager/alertmanager/alertmanager.yml` with `sudo nano`, replace
only its `inhibit_rules` block with the one in `configs/alertmanager/alertmanager.yml`, and run
`curl -fsS -X POST http://127.0.0.1:9093/-/reload`. Do not use "Go back to the default" in
`configs/alertmanager/README.md`: it drops your receivers.

`mcp-fetch` and `mcp-browser` now sit on an internal network (#68): clients reach them
through `mcp-relay`, and they reach the internet through `mcp-egress`. This `update.sh`
creates both with the two servers, so the extra `up -d` of their upgrade note is not needed.
If `mcp-relay` or `mcp-egress` is missing all the same, run
`docker compose -f docker/compose.agentic.yml up -d mcp-browser mcp-fetch` (name only the
servers you run). If the last line fails right after the update, run it again after a minute.
It also fails for a server this host never ran: name that one in `DISABLED_SERVICES`.

The `docker ps -a` line may show one-shot containers with `Exited (0)` (names ending in `-init`
or `-init-permissions`), whatever was already stopped in `$NBK/containers.txt`, and
`label-studio` if you stopped it in step 3. Anything else did not stay up, `caddy` and
`langfuse` included: read `docker logs <container>`.

Open WebUI and Dify can stay `starting` for up to five minutes. Langfuse should now be
healthy. Until step 6 the new Prometheus job `caddy` is down and `ServiceDown` fires for
it. **STOP** if the Loadout Manager does not answer, a container keeps restarting, or the
first command answers `Access settings are unavailable` (a 503:
[`docker/.env` cannot be read](../security-api-access.md#when-dockerenv-cannot-be-read-503)).

The MinIO line is needed: this step recreates MinIO, which drops the `mc` alias `local`
that `backup.sh` copies runs into MinIO with. The backup saves the alias again itself; if it
cannot, or MinIO is stopped, or the `backups` bucket is missing, it exits 1 and its manifest
lists `minio-sync` as FAILED. `--check` restores the alias and creates nothing else; if it cannot log in yet, run it again after a minute. If it says `MISSING`,
running it without `--check` creates what is missing; `[DATA]` `[IRREVERSIBLE]` that
includes a rule that deletes objects in the `outputs` bucket 90 days after they were
written.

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

### 6. Caddy (re-run of phase 13)

`deploy-phase13.sh` installs the new Caddyfile, which adds Caddy's metrics listener (#713).
It validates the file, saves the old one as `/data/caddy/Caddyfile.bak.<time>`, copies the
new one into place and reloads Caddy. It also gives Authentik's empty media and template
directories to uid 1000 (#627). If you ever copy the file by hand, use `cp`: `install` or
`mv` replaces it, and the running container would keep reading the old one.

Do not press Ctrl-C: during Caddy's start the script carries on and ends `Setup Complete`. If
you did, run it again. After a `cp:` error, free the space and run it again, and do not restart
Caddy or the host until
`sudo cmp /data/caddy/Caddyfile configs/caddy/Caddyfile.security` prints nothing.

```bash
df -h /data                                                      # a full disk cuts the Caddyfile short
sudo diff /data/caddy/Caddyfile configs/caddy/Caddyfile.security    # any local edits to keep?
sudo bash scripts/deploy-phase13.sh
docker exec caddy cat /etc/caddy/Caddyfile | cmp - configs/caddy/Caddyfile.security && echo same
docker ps -a --format '{{.Names}} {{.Status}}' | grep -E '^(caddy|authentik)'   # again after the sleep
r="--resolve ai.local:443:127.0.0.1"
curl -sk $r -o /dev/null -w '%{http_code}\n' https://ai.local/.health
curl -sk $r -o /dev/null -w '%{http_code}\n' -H 'Authorization: Bearer wrong' https://ai.local/v1/models
sleep 60
curl -sG http://localhost:9091/api/v1/query --data-urlencode 'query=up{job=~"alertmanager|caddy|qdrant"}'; echo
```

Expect `✓ Caddyfile.security validates`, `✓ Caddy configuration reloaded` and
`=== Setup Complete ===`, then `same`, `200`, `401`, and three results (`alertmanager`,
`caddy`, `qdrant`) whose value is `"1"`. In the container list all are `Up`, except
`caddy-init-permissions`, a one-shot: `Exited (0)`. Look at `authentik-worker` there: the script
prints a check mark for it even while it keeps restarting. It also repeats `Manual update needed` for
`authentik-postgres` and ends with a `WARNING: not recreated` line for it (step 14). Its "Next
steps" are for a fresh install: skip them.
A warning that a directory `has files and is not owned by uid 1000` does not stop the
deploy; see "Authentik cannot save uploads or read custom templates" in the
[troubleshooting runbook](../troubleshooting-runbook.md) later. **STOP** on `ERROR`, or if
the script says Caddy was not started, failed to start or failed to reload.

**Not part of this step**, only to go back to the old Caddyfile: use the copy from step 1. The
newest `.bak` is the cut file after a `cp:` error and a second run.

```bash
sudo cp "$NBK/Caddyfile.live" /data/caddy/Caddyfile && sudo cmp "$NBK/Caddyfile.live" /data/caddy/Caddyfile \
  && docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
```

The new file also sends response headers (#760) and adds `overseer.ai.local`, which answers
`502` after sign-in while there is no overseer. Open the apps you use in a browser; if one
breaks, see [Response headers](caddy-subpaths.md#response-headers).

### 7. OpenHands `[SECRETS]`

```bash
bash scripts/deploy-phase11.sh      # writes the model and address into its saved settings
docker exec openhands printenv LLM_BASE_URL LLM_MODEL LLM_NATIVE_TOOL_CALLING \
  LLM_MAX_INPUT_TOKENS LLM_MAX_OUTPUT_TOKENS
sudo grep -oE '"llm_(model|base_url)": *"[^"]*"' /data/openhands/state/settings.json
docker port openhands
docker ps -a --filter 'name=^openhands$' --format '{{.Names}} {{.Status}}'   # Up, not Restarting
```

Expect `http://loadout-manager:8801/v1`, the coder model, `true`, `98304` and `32768` (or
the limits you carried over), the same model and address in the saved settings, and
`127.0.0.1:3003` only. The script's warnings about `vllm-4gpu` do not apply to this loadout:
**do not** activate `inference-4gpu` as it suggests, that would stop your models.
`Overseer skipped: no OVERSEER_API_TOKEN` is expected: the overseer is opt-in (if a container
`openhands-overseer` exists from its old branch, see its upgrade note in `changelog.d/`).
If it says that OpenHands has no saved settings yet, do what it prints, then look again; if
it could not read them, run it again after a minute.
**STOP** if anything differs: OpenHands would not reach the model, would have long
conversations refused, or would be open to the network. From now on use only
`compose.codegen.yml`, never the override as well.

### 8. vLLM and whisper (catch-up 16) `[DATA]` `[IRREVERSIBLE]`

The models are down while they reload. This moves their ports to loopback and starts
whisper on GPU 2. Until the switch has ended, do not restart the Loadout Manager, Docker or the
machine: it would stop halfway, and the Loadout Manager would not know what runs. If it happens,
see [If a step stops half-way](#if-a-step-stops-half-way).

A loadout switch also **removes** every container of the inference, training and studio
stacks, running or stopped (`down --remove-orphans`), and starts only what the loadout names:
ComfyUI, InvokeAI, rembg, JupyterLab, Kohya, Unsloth and the like are gone afterwards.
**Only what is in a mounted directory or volume survives.** Anything else a container wrote
is deleted, for example:

- ComfyUI's `user/` directory, with your saved workflows (only models, output and custom
  nodes are mounted), uploaded `input/` images, and Python packages its nodes installed;
- in JupyterLab, `pip install`ed packages and every file outside `/home/jovyan/work`,
  `models` and `datasets`.

List those containers, and what one of them has written:

```bash
docker ps -a --format '{{.Names}} {{.Status}} {{.Label "com.docker.compose.project"}}' |
  grep -E ' ai-(training|studio)$'
docker diff <container> | less               # A = added, C = changed
```

Copy out what you want to keep, running or not, for example:

```bash
docker cp comfyui:/opt/ComfyUI/user ~/comfyui-user
# EDIT ME: put the path you want to keep in place of FILE_OR_DIRECTORY
docker cp jupyterlab:/home/jovyan/FILE_OR_DIRECTORY ~/
```

**STOP** here until the list is empty, or you have copied what you need and accept that the
rest is deleted. Then switch; start what you still need again from the Loadout Manager
afterwards.

```bash
api -X POST http://localhost:8800/activate/inference-huihui-fp8-dual; echo
sleep 30
until curl -s http://localhost:8800/status | grep -q '"switching":false'; do sleep 15; done
curl -s http://localhost:8800/status | grep -oE '"(active_profile|last_error)":(null|"[^"]*")'
```

If the first command answers `env_write_pending`, nothing was restarted, although the two lines
after it can still look right. Fix it (step 4) and run the block again (#577).

Go on only if the profile is the same and `last_error` is null; otherwise see below. This
only means the containers were started: a model that keeps crashing looks the same here. Now
wait for the models, 30 minutes at most:

```bash
end=$((SECONDS + 1800))
for p in 8003 8004 8005 9099; do
  until curl -sf -m 5 -o /dev/null localhost:$p/health || [ $SECONDS -ge $end ]; do sleep 15; done
  curl -sf -m 5 -o /dev/null localhost:$p/health && echo "ok $p" || echo "NOT READY: $p"
done
docker ps --format '{{.Names}} {{.Ports}}' | grep -E 'vllm|whisper'
docker ps -a --format '{{.Names}} {{.Status}}' | grep -v ' Up '   # as in step 4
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
- **Open WebUI:** Admin Settings > Connections lists the models you expect. If you
  use the MCP tools, fetch a public web page and open one in the browser.

Check from another machine: `curl https://ai.local/v1/models -H "Authorization: Bearer <key>"`
lists the models, and `curl -m 5 http://<workstation>:<port>/` fails to connect for 8003,
8004, 8005, 9099, 5678, 3002, 8801, 3001, 9001, 8081 and 8888.

`scripts/test-coding-agent.ps1` (Windows client), with a tunnel to OpenHands open, is
expected to fail its check 7 (`OpenHands LLM settings`) on this host: it wants
`openai/kovati-chat`, and step 3 pins OpenHands to the coder model by name. That line is
not a deploy fault. Without the tunnel the check is skipped.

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
- `http://localhost:9091/rules` also lists `BackupLastRunFailed`, `BackupOverdue`,
  `BackupNoData`, `AlertmanagerNotificationsFailing` and `AlertmanagerConfigReloadFailed`,
  and `http://localhost:9091/alerts` shows none of these five pending or firing (#583).
  `NetworkInterfaceDown` now watches every network port (wired, Wi-Fi, bonded and others)
  that was up in the last 7 days: for one you unplugged on purpose, silence it or wait.
- The rules page also lists `ContainerRestartLoop`, `ContainerOOMKilled`, `HostOOMKill`,
  `ContainerStateNoData` and `ScheduledSwitchFailed`. After 20 minutes none should be pending
  or firing; the first two name a container, so read its `docker logs`. `FilesystemCritical`
  now counts root's reserved blocks as used, so it can fire when `df` shows about 85 %.
- GPU error alert (#927):
  `curl -s http://localhost:9400/metrics | grep '^DCGM_FI_DEV_XID_ERRORS{'` prints one line per
  GPU (`nvidia-smi -L` lists them). A value other than `0` is the last XID code: read
  `sudo dmesg -T | grep -i xid`. No line at all means the alert cannot fire: note it.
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
  its output. An image update (**Update Images**) is cut off and its result is lost. So do it
  when no loadout switch, image update, model download, OpenHands task or n8n execution is
  running. Once it is healthy, press **Send test** on the Monitor page.
- Optional `[SECRETS]`: MinIO metrics in Prometheus (#713,
  [metrics](metrics.md#minio)). This adds the token without printing it:

  ```bash
  grep -c '^MINIO_PROMETHEUS_TOKEN=.' docker/.env        # 0; if not, it is set: skip this
  bash scripts/setup-minio-buckets.sh --check            # restores the mc alias used below
  t=$(docker exec minio mc admin prometheus generate local | sed -n 's/^ *bearer_token: *//p')
  if [ -n "$t" ]; then
    [ -z "$(tail -c1 docker/.env)" ] || echo >> docker/.env
    printf 'MINIO_PROMETHEUS_TOKEN=%s\n' "$t" >> docker/.env
  else
    echo "no token: copy it by hand, see the metrics runbook"
  fi
  unset t
  docker compose --env-file docker/.env -f docker/compose.monitoring.yml up -d prometheus
  sleep 60
  curl -sG http://localhost:9091/api/v1/query --data-urlencode 'query=up{job="minio"}'; echo
  ```

  Expect one result with the value `"1"`. Without a token MinIO is simply not scraped. A new
  `MINIO_ROOT_PASSWORD` needs a new token.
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

Expect no failures and `exit=0` twice; `unknown` for `postgres/langfuse` or `dify-db/dify` is
no pass (step 3). On a later `main`, an `IMAGE` line changes the exit code only for a vLLM
container. The three PostgreSQL containers, `qdrant` and
`qdrant-init-permissions` stay `RECREATE` until step 14; no other line says `RECREATE`, apart
from services step 4 listed as left stopped. The health check now also requires the MCP
browser server, `mcp-relay`, `mcp-egress`, Alertmanager and the Authentik worker. The
backup prints `Synced to MinIO: local/backups/<run>/`. It saves a lost alias `local` again by
itself; if it says there is `NO MinIO copy`, run `bash scripts/setup-minio-buckets.sh --check`
and back up again.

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

If the version lacks `0dae2f75` (step 3), also look each morning, until a later update, for a dump
that was left out:

```bash
sudo sh -c 'ls /data/backups/*/MANIFEST.txt | tail -n 3 | while read -r m; do
  echo "$m"; grep "^SKIPPED .*-dump" "$m" || echo "  no dump skipped"
done'
```

Under each of the last three runs, expect `no dump skipped` (`dify-db-dump` may be listed if you
do not use Dify). Otherwise start the stopped database and run the backup again.

Then:

- Remove the temporary sudo rule: `sudo rm /etc/sudoers.d/90-claude-temp`.
- Recreate the databases on another day
  ([step 14](#14-recreate-the-databases-and-qdrant-another-day-data-irreversible)). If you
  want the log limit, do [step 13b](#13b-optional-container-log-limit-kasems-choice-data-irreversible)
  just before it.
- The rotation of the three Postgres role passwords is still unproven
  ([#75](https://github.com/kovati-project/beta-forge-workstation/issues/75),
  [how](rotate-postgres-passwords.md)). Do it on another day, not in this window.
- After a week without trouble, once you are sure that you will not roll back, delete `$NBK`
  (`sudo rm -r "${NBK:?}"`) and the catch-up's `$BK`: both hold secrets. So do the runs in
  `/data/backups-keep`. Nothing deletes any of them for you.

### 13b. Optional: container log limit (Kasem's choice) `[DATA]` `[IRREVERSIBLE]`

Docker keeps every line a container prints until the container is removed, unless
`/etc/docker/daemon.json` sets a size. This step sets 100 MB and three files per container.
Do it on a quiet day, in one sitting with step 14, before step 14.

**What it costs:** Docker restarts, so every container stops; the models reload; the UI,
sign-in and all apps are away meanwhile; OpenHands sandboxes and running n8n executions
stop. The training and studio containers are removed, as in
[step 8](#8-vllm-and-whisper-catch-up-16-data-irreversible), and almost every other container
is removed and created again. **Each one loses its old logs and everything else it wrote
outside a mounted directory or volume.** Do step 8's copy and **STOP** again before you
start; `docker diff <container>` shows what any container has written.

**To skip it,** do nothing: no other step needs it. Logs keep growing. The largest ones:

```bash
sudo sh -c 'du -h "$(docker info -f "{{.DockerRootDir}}")"/containers/*/*-json.log* | sort -h | tail -5'
```

Check first, from the checkout:

```bash
cd /home/kasemo/share/src/beta-workstation
docker info --format '{{.LoggingDriver}}'      # json-file; anything else: skip this step
systemctl is-active ai-workstation.service     # inactive
sudo cat /etc/docker/daemon.json               # what is there now
# the running containers that have no size limit
nolimit() {
  docker ps --format '{{.Names}}' | while read -r c; do
    [ "$(docker inspect -f '{{.HostConfig.LogConfig.Type}} {{index .HostConfig.LogConfig.Config "max-size"}}' "$c")" = "json-file " ] && echo "$c"
  done
}
nolimit                                        # nothing listed: nothing to do
```

**STOP** if `ai-workstation.service` is `active`: restarting Docker would restart it too,
which takes the stacks down and runs `start-all.sh`.

Then run the backup block at the start of
[step 14](#14-recreate-the-databases-and-qdrant-another-day-data-irreversible), with its
**STOP** rules. Add the two settings, keeping everything else in the file. A file that is
there is backed up first, and a second run does not overwrite that backup:

```bash
f=/etc/docker/daemon.json
{ sudo test ! -f $f || sudo test -e $f.bak-logs || sudo cp -p $f $f.bak-logs; } &&
sudo python3 - <<'EOF' &&
import json, os
path = "/etc/docker/daemon.json"
conf = json.load(open(path)) if os.path.exists(path) else {}
if conf.setdefault("log-driver", "json-file") == "json-file":
    opts = conf.setdefault("log-opts", {})
    opts.setdefault("max-size", "100m")
    opts.setdefault("max-file", "3")
with open(path, "w") as f:
    json.dump(conf, f, indent=2)
    f.write("\n")
EOF
sudo cat $f &&
sudo dockerd --validate --config-file=$f || echo "FAILED: put the old file back"
```

**STOP** unless it ends with `configuration OK`, and put the file back:
`sudo cp -p /etc/docker/daemon.json.bak-logs /etc/docker/daemon.json` (if there was no file
before, `sudo rm` the new one). A `dockerd` that does not know `--validate` counts too: put
the file back and skip this step, rather than restart Docker with an unchecked file.

Define `api()` as in [part C](#c-the-window). Note which loadout is active, then stop it:

```bash
active=$(curl -s http://localhost:8800/status | grep -oE '"active_profile":(null|"[^"]*")' |
  cut -d'"' -f4)
# a second run, with nothing active any more, keeps the name from the first
[ -z "$active" ] && [ -e ~/step13b-loadout ] || echo "$active" > ~/step13b-loadout
echo "recorded loadout: $(cat ~/step13b-loadout)"      # empty: none was active
api -X POST http://localhost:8800/stop; echo            # "status":"stopping"
```

**STOP** unless the answer has `"status":"stopping"`: `409` means a switch is running, `401`
that the key is wrong. Going on would leave the old vLLM containers in place, and they would
keep running without a log limit. Then wait for it:

```bash
sleep 10
until curl -s http://localhost:8800/status | grep -q '"switching":false'; do sleep 10; done
curl -s http://localhost:8800/status | grep -oE '"last_error":(null|"[^"]*")'    # null
docker ps -a --format '{{.Names}}' | grep -E '^(vllm-|whisper$)'                 # nothing
```

**STOP** if `last_error` is not null or a container is listed. Otherwise stop the databases
and restart Docker:

```bash
docker stop -t 60 postgres authentik-postgres dify-db qdrant
sudo systemctl restart docker
docker start postgres authentik-postgres dify-db qdrant     # stopped by hand: they stay down
```

If Docker does not come back, put the old file back, then
`sudo systemctl reset-failed docker; sudo systemctl restart docker`, and run the
`docker start` line.

Start the recorded loadout again (skip this only if the recorded name, in
`~/step13b-loadout`, is empty):

```bash
active=$(cat ~/step13b-loadout)
api -X POST "http://localhost:8800/activate/$active"; echo
sleep 30
until curl -s http://localhost:8800/status | grep -q '"switching":false'; do sleep 15; done
curl -s http://localhost:8800/status | grep -oE '"(active_profile|last_error)":(null|"[^"]*")'
```

Then wait for the models with the last block of
[step 8](#8-vllm-and-whisper-catch-up-16-data-irreversible); its ports are those of
`inference-huihui-fp8-dual`. The vLLM containers and whisper are new, so they have the
limit. A container keeps the log settings it was created with, so create the others again:

```bash
skip='^(postgres|authentik-postgres|dify-db|qdrant|vllm-.*|whisper|openhands-runtime-.*)$'
for c in $(nolimit | grep -vE "$skip"); do
  IFS='|' read -r files svc < <(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}|{{index .Config.Labels "com.docker.compose.service"}}' "$c")
  # /compose/ is how the Loadout Manager sees docker/
  case "$files" in "$PWD"/docker/*|/compose/*) ;; *) echo "SKIP $c: not from this checkout"; continue ;; esac
  args=(); for f in ${files//,/ }; do args+=(-f "docker/$(basename "$f")"); done
  docker compose --env-file docker/.env "${args[@]}" up -d --no-deps --force-recreate \
    --no-build --pull never "$svc" || echo "FAILED $c"
done
sleep 60
nolimit                                              # only the four databases
bash scripts/setup-minio-buckets.sh --check          # MinIO was recreated
docker ps --format '{{.Names}} {{.Status}}' | grep -iE 'unhealthy|restarting'
```

For a `SKIP` or `FAILED` line, create that container again the way it was made. Then do
step 14, which gives the four databases the limit. If you did step 14 earlier, run its four
blocks again with `--force-recreate` added to each `up -d`.

### 14. Recreate the databases and Qdrant, another day `[DATA]` `[IRREVERSIBLE]`

The three PostgreSQL containers and `qdrant` still have their old definitions, because no
script recreates them (#233). This is the one step for the new ones (read-only root #639,
longer stop times #643). Each is down while it is recreated, and with it Langfuse
(`postgres`), sign-in through Caddy (`authentik-postgres`), Dify (`dify-db`) or the knowledge
bases (`qdrant`), so do it while nobody is using them.

```bash
cd /home/kasemo/share/src/beta-workstation
git rev-parse HEAD; cat scripts/.last-applied-commit     # the same commit twice
sudo bash scripts/backup.sh 2>&1 | tee ~/step14-backup.log; echo "exit=${PIPESTATUS[0]}"
sudo grep '^SKIPPED' "$(sed -n 's/^Manifest: *//p' ~/step14-backup.log)"
```

The `grep` lists what the backup skipped; a missing database dump can still give
`exit=0`. **STOP** if the two commits differ, unless `exit=0`, or if `postgres-dump`,
`dify-db-dump`, `authentik-db-dump`, `authentik` or `qdrant` is listed. A `prometheus` line is
normal, and a `datasets` line is unless you turned datasets on.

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
yet (if it has, this starts the new one). If there is no such container, it was removed (its
data is kept outside it) or `docker ps -a` lists it as `<hash>_<container>`. Fix the error,
then run the block again from its `docker compose` line, without the `docker stop`.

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

Then check the whole stack. Expect no failures, no `RECREATE` line (services left stopped
aside) and `exit=0`:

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
| Step 4 | the MCP servers; `mcp-relay` and `mcp-egress` are new | clients reconnect |
| Step 4 | `authentik`, `authentik-worker` | no sign-in through Caddy until it is back |
| Step 4 | `prometheus`, `alertmanager`, `grafana` | short gap in graphs and alerts; Grafana's port becomes loopback |
| Step 4 | `openhands` | settings and history are kept |
| Step 4 | `open-webui` | away, up to 5 minutes until healthy |
| Step 4 | `searxng` | no web search until it is back |
| Step 4 | `authentik-redis`, `dify-redis` | brief Authentik and Dify interruption; data is kept |
| Step 4 | `minio` | S3 API and console away briefly; the console's port becomes loopback |
| Step 4 | `node-exporter` | short gap in host metrics |
| Step 4 | `caddy` | every `ai.local` address away briefly |
| Step 4 | `piper-openai`, if it runs | restarted; no speech output for a moment |
| Step 6 | `caddy` | reload only |
| Step 8 | the vLLM containers, `whisper` | **no models until they have loaded** |
| Step 8 | every training and studio container (ComfyUI, JupyterLab, ...), stopped ones too | **removed**, with all it wrote outside mounted directories and volumes; not started again |
| Step 10, only with `ALERT_WEBHOOK_URL` | `loadout-manager` | UI, API and `/v1` away until it is healthy |
| Step 10, only with MinIO metrics | `prometheus` | short gap in graphs and alerts |
| Step 10, only with catch-up 15b | `mcp-filesystem`, `mcp-browser`, `mcp-fetch`, and `mcp-code-exec` if you run it | restarted, then recreated; clients reconnect |
| Step 13b, only if you choose it | every container | Docker restarts; **all apps and models away**; containers removed or recreated, so logs and other unmounted files are deleted |
| Step 14 | `postgres`, `authentik-postgres`, `dify-db`, `qdrant` | each one down while it is recreated |
| Not touched in the window | the databases, `qdrant` | not recreated |

## Rollback

No database version changes in this range, so going back needs no data restore. Prefer
fixing the one broken service; `docker logs <name>` usually says why. **Leave `docker/.env`
as it is**: the old files ignore the new lines, and the old copy may lack your API key.

**First check the Loadout Manager's files.** `5ab203c` takes a damaged file for an empty one and
overwrites it at the next change. Set `NBK` to the path from step 1, then:

```bash
sudo test -d "${NBK:?}/loadout-manager" || echo "STOP: NBK is wrong: $NBK"
for f in api_keys schedule assistant alert-history state; do
  if ! sudo test -e "/data/loadout-manager/$f.json"; then
    sudo test ! -e "${NBK:?}/loadout-manager/$f.json" || echo "missing: $f.json"
  else
    sudo cat "/data/loadout-manager/$f.json" | python3 -m json.tool >/dev/null 2>&1 || echo "damaged: $f.json"
  fi
done
sudo find /data/loadout-manager -name '*.json.damaged*'
```

Put the copy from step 1 back for each file that this names (for `NAME.json.damaged` that is
`NAME.json`), and for a store that answers `503` in the checks of step 4, even if nothing is printed
here: `schedule` is `schedule.json`, `api/keys` is `api_keys.json`, `api/assistant/configs` is
`assistant.json`. If all of them answer `503`, `docker/.env` is the cause (step 4), not these files. If all of them answer `401`
with a key that worked in step 1, it is `api_keys.json`.

```bash
f=NAME.json
sudo test -s "${NBK:?}/loadout-manager/$f" &&
  docker stop loadout-manager &&
  { ! sudo test -e "/data/loadout-manager/$f" ||
    sudo mv "/data/loadout-manager/$f" "/data/loadout-manager/$f.before-putback-$(date +%H%M%S)"; } &&
  sudo cp -a "$NBK/loadout-manager/$f" "/data/loadout-manager/$f" && echo "put back $f"
```

No `put back` line means that nothing was changed, or that the copy failed: find out why before
you go on. What changed in that file since step 1 is lost, such as a new API key, and a key you
deleted since then works again: delete it again. The block below starts the Loadout Manager.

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
`authentik-worker` (next point), `openhands` (override file), after step 8 `whisper`, and the
vLLM containers (with or without step 8), which make it exit 1. It shows
`alertmanager-init-permissions` as `NOT-IN-REPO`.
This is the `5ab203c` script, which does not fail on what it cannot check, so look: there must
be no `warning: ... does not render` line, and the table must list the containers you expect
(an empty or cut-off table means `docker ps` or a render failed).

- **Switched-off services can start again.** The Loadout Manager of `5ab203c` ignores
  `DISABLED_SERVICES`: a loadout you activate, or a scheduled switch, starts the services in that
  line too if they are part of it, such as `label-studio` in `training-lora-image`. Stop them
  afterwards with `docker stop <name>`, after every such switch.
- **Schedule entries you removed before the window** are not back. Add them again
  ([part C](#c-the-window)); `$NBK/schedule.txt` has those that were left at step 1.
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
- The check also lists containers the block does not recreate, which keep their new
  definitions: `authentik-redis`, `dify-redis`, `caddy`, `searxng`, `node-exporter`, `minio`,
  `open-webui`, `caddy-init-permissions`, `minio-init-permissions`, `dify-init-permissions` and
  `dify-plugin-db-init`. After step 14 it also lists `postgres`, `authentik-postgres`,
  `dify-db`, `qdrant` and `qdrant-init-permissions`.
- If step 4 restarted `piper-openai`, restart it again: it runs a file from the checkout.
- Keep the new systemd units, the API key and the firewall. They work with the old code.
- Do not run `update.sh` afterwards: the old one goes straight to the newest `main`.
- Damaged data: restore that one archive from the step 3 run. **Do not paste its `MANIFEST.txt`
  volume or database commands over existing data.** For a Docker volume follow
  [Docker Volume Corruption](../troubleshooting-runbook.md#docker-volume-corruption), for a
  database [PostgreSQL volumes](../troubleshooting-runbook.md#postgresql-volumes) there (after the
  rollback the checkout holds the old pages: read the current one with
  `git show origin/main:docs/troubleshooting-runbook.md | less`). Before any load into a database,
  every line this prints must end in `: 0` (for the other two servers use
  `C=authentik-postgres; U=authentik` or `C=dify-db; U=dify`). Another number, `cannot be read`, an
  error or no output at all: do not load.

  ```bash
  C=postgres; U=admin
  for db in $(docker exec "$C" psql -U "$U" -d postgres -Atc "select datname from pg_database where datallowconn order by datname"); do
    printf '%s: ' "$db"
    docker exec -e PGDATABASE="$db" "$C" psql -U "$U" -Atc "select count(*) from pg_tables where schemaname not in ('pg_catalog','information_schema')" || echo "cannot be read"
  done
  ```

  For a directory under `/data`, use the manifest, and move the directory aside first. For
  `openhands-state` that directory is `/data/openhands/state`.
