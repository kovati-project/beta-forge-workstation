# Runbook: restore onto a new machine

The old machine is gone. You have a backup folder and the GitHub repo.

> **A copy that lies only on the lost machine is no copy.** [`backup.sh`](../../scripts/backup.sh)
> writes to `/data/backups` and to the MinIO bucket `backups`. That bucket is in `/data/minio`, on
> the same machine. Nothing in this repo sends a backup anywhere else. If the disk is gone and you
> never copied a run off it, the data is gone: install fresh with the
> [README](../../README.md#first-time-deploy).

**Every step here is untried:** nobody has restored this workstation onto a new machine.

- **[CI]**: CI runs the unpack command of this step on small made-up data (`scripts/tests/test-backup-restore-*.sh`). The checks and the order around it are untried too.
- **DANGER**: deletes, overwrites or opens something. Read the block before you paste it.

Blocks start with `# as you` (your normal user, in the repo folder) or `# root shell` (`sudo -i`).
This guide describes the code at its own date, your run's `MANIFEST.txt` the code that made it.
**A run made by an older version has commands in its `MANIFEST.txt` that must not be used.** Before
you paste anything from a manifest, see [Commands in an older MANIFEST.txt](#commands-in-an-older-manifesttxt).

**To start over** at any point, reinstall the OS and begin at step 2. Your original backup copy is
never written to. If `/data` is its own disk, format it too (**DANGER**): it still holds the
restored folders, and the steps expect it empty. Downloaded models are lost with it.

## 0. Before you start

You need:

- One backup run folder (`YYYYmmdd-HHMMSS`), off the lost machine.
- The repo: `https://github.com/kovati-project/beta-forge-workstation` (public).
- A machine with NVIDIA GPUs and console access. The loadouts are written for 4 GPUs of 24 GB, with NVLink between GPUs 0-3 and 1-2.
- Internet (OS, driver, images, models: the default model alone is about 31 GB), and disk space under `/data` for the run, the data and the models.

### Stolen machine or disk: do this now

The thief has every password and key in it. Keep the new machine on a network you trust until you
have also done [the rest](#tokens-and-keys).

- At the provider, revoke the GitHub token (`GHCR_TOKEN`), any SSH key of the old machine that another host accepts, the Hugging Face, Weights & Biases and AWS Bedrock keys, the SMTP password, and the alert webhook URL with its token or password.
- Revoke every outside credential stored in n8n, Dify, Open WebUI, OpenHands or the loadout assistant.
- If the old machine was a WireGuard peer somewhere, remove that peer on the other side. Its public key is `WIREGUARD_PUBKEY` in the run's `docker-env`.
- Remove the old Caddy root certificate from every client: its key was on the disk. To see which one it is, in the run folder: `tar xzf caddy.tar.gz -O --wildcards '*local/root.crt' | openssl x509 -noout -subject -fingerprint`

## 1. Get a backup and check it

A copy can be where you put it yourself (USB disk, NAS, another PC). The code cannot tell you
where. Or it is on the old disk, if that survived. **Never install an OS while your only copy is
attached.** Attach the old disk to another PC (or boot a live USB), and mount it like this:

```bash
# root shell. Replace sdXN with the old partition, found with: lsblk -f
mkdir -p /mnt/old && mount -o ro,noload /dev/sdXN /mnt/old && ls /mnt/old /mnt/old/backups /mnt/old/data/backups
```

`ro` alone still writes to an ext4 disk (it replays the journal), so `noload`. XFS takes
`ro,norecovery` instead. The code does not say how that disk was partitioned or encrypted. LVM,
RAID or encryption need extra steps that are not here.

A run holds passwords and keys. Do not put it on a shared place.

### Pick a run

Take the newest run that says `complete ok` and `Mode: all`, and that has `postgres-dump.sql.gz` and
`authentik-db-dump.sql.gz` (with Dify also `dify-db-dump.sql.gz`). Check that these files are there: a
run can say `ok` and only list a missing dump under `## Skipped`. Older runs do that for every database
that was not running, newer ones for a stopped `dify-db` and for a database without a container.

```bash
# root shell. B = the folder that holds the run folders (old disk: from the ls above)
B=/mnt/usb/backups
for d in "$B"/*/; do
  m="$d/MANIFEST.txt"
  [ -f "$m" ] || { echo "$d  no manifest: unfinished run"; continue; }
  c=INCOMPLETE; grep -qx '## Restore Instructions' "$m" && c=complete
  grep -q '^## Restore steps (run NOT finished' "$m" && c=STOPPED-AT-THE-END
  f=ok; grep -qx '## FAILED' "$m" && f=FAILED
  echo "$d  $(grep -m1 '^Mode:' "$m")  $c $f"
  grep -qE '^Mode: (all|volumes)' "$m" || continue
  for n in postgres-dump authentik-db-dump dify-db-dump; do
    [ -f "$d$n.sql.gz" ] || echo "    MISSING $n.sql.gz"
  done
done
ls -l "$B"/*/*-dump.sql.gz
ls -l "$B"/*/vllm-models.tar.gz "$B"/*/datasets.tar.gz
```

`MISSING` under a run means that it has no dump of that database, even if its line says `complete ok`.
Take another run. `MISSING dify-db-dump.sql.gz` is normal only if you never used Dify.

A `FAILED` run can still be useful: its `## FAILED` section names what is missing (with only
`minio-sync` there, all local files are there). With `aborted` there, the run was stopped half way: its
`## Not reached` section lists what it had not started on, so that is missing too. `STOPPED-AT-THE-END` means the run did not get past the
datasets archive or its copy to MinIO: `datasets.tar.gz` may be missing (a `datasets.tar.gz.partial`
is unfinished, do not use it), the other files in the folder were finished. `INCOMPLETE` means the
manifest itself is cut off: take another run. `vllm-models.tar.gz` is only in a `Mode: models`
run, and `datasets.tar.gz` may be in a `Mode: datasets` run. Note those run names too (the last
line finds them): check and copy them like the main run.

### Check the run

Do this now, before you install anything, for each run you need.

```bash
# root shell. Replace the path and run name
cd /mnt/usb/backups/YYYYMMDD-HHMMSS && cat MANIFEST.txt && ls -l
for f in *.tar.gz; do [ -e "$f" ] || continue; tar tzf "$f" >/dev/null && echo "ok   $f" || echo "BAD  $f"; done
for f in *.sql.gz; do
  [ -e "$f" ] || continue
  gunzip -c "$f" | tail -n 20 | grep -q 'database cluster dump complete' && echo "ok   $f" || echo "BAD  $f"
done
```

A `BAD` archive or dump is damaged or cut off. Take another run.

**No `docker-env` file** in a `Mode: all` run? Look for another run that has it. See [No docker-env](#no-docker-env).

### Runs on the old disk: copy them off now

```bash
# root shell. sdYN = the USB partition. O = the old run folders. One name per run you need
O=/mnt/old/backups
mkdir -p /mnt/usb && mount /dev/sdYN /mnt/usb
for R in YYYYMMDD-HHMMSS; do
  mountpoint -q /mnt/usb && mkdir -p "/mnt/usb/backups/$R" && cp -r "$O/$R/." "/mnt/usb/backups/$R/" &&
    diff -r "$O/$R" "/mnt/usb/backups/$R" && echo "copied $R"
done
```

Only when every run says `copied`: `umount /mnt/usb` and wait until it returns, then
`umount /mnt/old`, and unplug both. The USB disk must be ext4 or exFAT: FAT32 cannot hold files over
4 GiB. Without a USB disk, copy to another PC instead. Keep that first copy untouched. You work on a second one (step 3).

### Note the commit the old host ran

Find out now, and write the commit down for step 2. A run records it. In the run's folder:

```bash
# root shell. Replace the run name
grep -E '^(Commit|Tracked files changed|Last applied commit):' /mnt/usb/backups/YYYYMMDD-HHMMSS/MANIFEST.txt
```

Take `Last applied commit` (what `update.sh` last put into service) if there is such a line, else
`Commit` (the checkout). `Tracked files changed: yes` means that the checkout also had edits that
are in no commit: your restored code will lack them. Then go on with step 2.

If the two differ, the last update did not finish, or the checkout was changed without `update.sh`.
If a service then refuses its database as too new, check out `Commit` instead.

No output (the run was made by an older `backup.sh`), or `Commit: unknown` and no
`Last applied commit` (no `git` or no checkout where the backup ran, as with a backup started
from the UI)? Then:

- If you wrote it down somewhere off the lost machine (for example before an update), use that.
- If the old disk is readable, ask it, while it is still mounted at `/mnt/old`:

```bash
# root shell. Only reads. Prints one group for each copy of the repo on the old disk
find /mnt/old -type f -path '*/scripts/backup.sh' 2>/dev/null | while read -r f; do
  R=${f%/scripts/backup.sh}
  echo "$R"
  echo "  applied:  $(cat "$R/scripts/.last-applied-commit" 2>/dev/null || echo none)"
  echo "  checkout: $(git --git-dir="$R/.git" rev-parse HEAD 2>/dev/null || echo unreadable)"
done
```

With several groups, take the one whose folder ends in `src/beta-workstation` (where the guides
put the repo); without one, the group whose `applied` is not `none`. Each commit is 40 letters and
digits. Take `applied` (what `update.sh` last put into service).
Where it says `none`, take `checkout`. `checkout: unreadable` can mean that this PC has no `git`.
No output: no copy of the repo was found on that partition; look on the other ones.

### What is in the run, and what is not

A run holds `docker-env` (step 4), Docker volumes (step 6), `/data` folders (step 7), database dumps
and file copies (step 8) and `project-configs` (after step 9). `caddy-config` is not needed. A file is
there only if its service or folder existed: see `## Skipped` and `## Volume copies` in the manifest.

Download again, or lost (and everything after the time of the run):

- **Models** (`/data/models`, except ComfyUI LoRAs): download again (step 10). Models you merged, converted or trained yourself are lost. Which model each slot link pointed to is not recorded (only `vllm-models.tar.gz` holds the links).
- **Lost:** `/data/datasets` unless a run has `datasets.tar.gz`; checkpoint files not changed in the 7 days before the run, and MinIO bucket `models` (`sync-checkpoints.sh`); `/data/outputs`, `/data/documents`, `/data/audio`, `/data/unsloth` (InvokeAI's gallery and Label Studio tasks will list files that are not there); `/data/openhands/workspace` and `/data/openhands/overseer`; Prometheus history unless `prometheus.tar.gz` is there; logs; Dify's Redis; alert password files (`ALERT_*_FILE` in `docker/.env`) outside `/data/loadout-manager`; changes in the checkout outside `configs/`.
- **Made or set up again:** MinIO buckets `models` and `backups` (empty), Docker images, the built UI, `/etc` (network, firewall, sudoers, systemd units), your home folder, SSH keys, the [data-disk marker](../troubleshooting-runbook.md#the-data-disk-marker) (step 12). No run holds the marker and a new clone records none, so no script stops a restore because of it.

## 2. The new machine

1. Install **Ubuntu 26.04 LTS Server** (the version the scripts are written for). While you install, attach only the target disk (and the `/data` disk, if separate). Create your user as the first user, so its uid is 1000: restored files keep their numeric owners, and n8n runs as uid 1000.
2. If `/data` is to be a separate disk, mount it at `/data` now, with a line in `/etc/fstab`: without one it is not mounted after the reboot below, and everything you restore goes onto the system disk. The code does not set this up.
3. Set your time zone: `sudo timedatectl set-timezone Area/City`.
4. Give your user passwordless sudo, which phase 02 requires. **DANGER:** this is full root without a password. You remove it in step 12.

```bash
# as you. In the editor add this line, with your user name:  NAME ALL=(ALL) NOPASSWD: ALL
sudo visudo -f /etc/sudoers.d/90-restore
```

```bash
# as you
sudo apt-get update && sudo apt-get install -y git
sudo mkdir -p /srv/src/src && sudo chown "$USER" /srv/src/src
git clone https://github.com/kovati-project/beta-forge-workstation.git /srv/src/src/beta-workstation
cd /srv/src/src/beta-workstation
cp docs/runbooks/restore-new-machine.md ~/
```

The last line keeps this guide: an older commit may not have it.

### Choose the commit

Newer code migrates the data; older code can fail on it. So use the commit the old host ran:
the one you [noted in step 1](#note-the-commit-the-old-host-ran). Only if you have none, the
block below takes the last commit on `main` before the run's time. That can be far newer than
what the host ran, if it had not been updated for a while.

```bash
# as you. Replace the run name. Put the commit from step 1 after C=, or leave C= empty
cd /srv/src/src/beta-workstation
R=YYYYMMDD-HHMMSS
C=
WHEN="${R:0:4}-${R:4:2}-${R:6:2} ${R:9:2}:${R:11:2}:${R:13:2}"
[ -n "$C" ] || C=$(git log --first-parent -1 --format=%H --before="$WHEN" origin/main)
git log -1 --format='%h %cd %s' "$C"
[ -n "$C" ] && [ -z "$(git status --porcelain)" ] && git reset --keep "$C"
git log -1 --format='now at %h'
```

The two commits shown must be the same. If they are not, nothing changed: see `git status`, or
check that you copied the whole commit. `git pull` returns to the newest code.

### Driver and Docker

[`deploy-phase02.sh`](../../scripts/deploy-phase02.sh) installs the NVIDIA driver (branch 595;
580 is the minimum), Docker, the container toolkit and base folders. Do not install Docker first.
Docker must be **28 or newer**. The script also sets the host name to `adapress` and disables `snapd`.

```bash
# as you
bash scripts/deploy-phase02.sh
sudo reboot
```

If `/data` is a separate disk, check after the reboot that it is there. **No output: stop** and
mount it first.

```bash
# as you
findmnt /data
```

```bash
# as you, after the reboot
cd /srv/src/src/beta-workstation
bash scripts/deploy-phase02.sh --post-reboot
```

On a new machine the first run stops at `Docker GPU test failed`: you are not in the `docker`
group yet. Log out and in, and run the last block again. **Go on only when it says
`Phase 02 complete`.** Then check the GPUs:

```bash
# as you
nvidia-smi --query-gpu=index,name,pci.bus_id,memory.total,driver_version --format=csv
nvidia-smi topo -m
bash scripts/check-nvlink.sh
```

Fewer GPUs, less memory or other NVLink pairs: see [GPUs](#gpus) before step 9.

## 3. Copy the runs to the new machine

Use `/data/restore`, not `/data/backups`: a later backup run can delete runs in `/data/backups` that
are more than 30 days old.

```bash
# root shell. sdYN = the USB partition (lsblk -f). S = the folder that holds the run folders
mkdir -p /mnt/usb && mount -o ro /dev/sdYN /mnt/usb
S=/mnt/usb/backups
for R in YYYYMMDD-HHMMSS; do    # one name per run you need
  install -d -m 700 /data/restore "/data/restore/$R"
  cp -a "$S/$R/." "/data/restore/$R/" && diff -r "$S/$R" "/data/restore/$R" && echo "copied $R"
done
chown -R root:root /data/restore && chmod -R go= /data/restore
```

**Go on only when every run says `copied`.** If one does not, run the block again. Then run the
two check loops of [step 1](#check-the-run) in `/data/restore/<run>`.

## 4. `docker/.env` first

`docker/.env` holds the passwords your data was made with. Restore it before any script or container.

**Never run** `bash scripts/init-secrets.sh` without an option or with `--force` (makes new
passwords), or `bash scripts/reset-secrets.sh` (deletes `docker/.env`). Deploy scripts and
`start-all.sh` are safe: they only add keys that are missing, and render files from `docker/.env`.

```bash
# as you. Replace the run name. An existing docker/.env is not touched
cd /srv/src/src/beta-workstation
R=YYYYMMDD-HHMMSS
[ -e docker/.env ] || sudo install -m 600 -o "$(id -un)" -g "$(id -gn)" "/data/restore/$R/docker-env" docker/.env
stat -c '%a %U' docker/.env     # 600, your user
for k in AUTHENTIK_SECRET_KEY AUTHENTIK_PG_PASSWORD POSTGRES_ADMIN_PASSWORD MINIO_ROOT_PASSWORD WEBUI_SECRET_KEY; do
  grep -q "^$k=." docker/.env && echo "ok      $k" || echo "MISSING $k"
done
grep -nE '^(WORKSTATION_HOST|KOVATI_OS_LAN_IP|LOADOUT_ALLOWED|LOADOUT_NET|CADDY_LOADOUT_IP|NODE_EXPORTER_DOCKER_GATEWAY|OPENHANDS_SANDBOX_BIND_IP|WEBUI_OIDC_HOST|[A-Z_]*_TAG)' docker/.env
```

The last command shows settings tied to the old machine or pinning image versions (keep the `_TAG`
lines). If the address changes, set `WORKSTATION_HOST` now, before a container mounts the file:

```bash
# as you. Replace NEW_ADDRESS. If there is no WORKSTATION_HOST line, add one
sed -i 's/^WORKSTATION_HOST=.*/WORKSTATION_HOST=NEW_ADDRESS/' docker/.env
```

An existing `docker/.env` was left as it was, also if it is not the one of this run. Compare the
two. Only the names of settings are printed, never their values:

```bash
# as you. Replace the run name
cd /srv/src/src/beta-workstation
R=YYYYMMDD-HHMMSS
old=$(sudo cat "/data/restore/$R/docker-env") && now=$(cat docker/.env) &&
  {
    n=0
    for k in $(printf '%s\n' "$old" "$now" | sed -nE 's/^(export )?([A-Z][A-Z0-9_]*)=.*/\2/p' | LC_ALL=C sort -u); do
      a=$(printf '%s\n' "$old" | grep -E "^(export )?$k=" | tail -n 1)
      b=$(printf '%s\n' "$now" | grep -E "^(export )?$k=" | tail -n 1)
      [ "$a" = "$b" ] || { echo "differs: $k"; n=$((n + 1)); }
    done
    echo "$n setting(s) differ"
  }
unset old now a b
```

Of a value that spans several lines, only the first line is compared, and names with small letters (`http_proxy`) are left out: look at those yourself. Expect `0 setting(s) differ`, or only the ones you changed on purpose, such as `WORKSTATION_HOST`.
Any other name: **stop**. This `docker/.env` is not the one your data was made with. Keep it aside
and copy the run's:

```bash
# as you. Replace the run name. Only if the block above named settings you did not change
cd /srv/src/src/beta-workstation
R=YYYYMMDD-HHMMSS
sudo test -f "/data/restore/$R/docker-env" &&
  { [ ! -e docker/.env ] || mv -n docker/.env "docker/.env.bak-before-restore-$(date +%Y%m%d-%H%M%S)"; } &&
  sudo install -m 600 -o "$(id -un)" -g "$(id -gn)" "/data/restore/$R/docker-env" docker/.env && echo copied
```

Expect `copied`. If nothing at all is printed, there is no `docker-env` for that run and nothing
was changed: check the run name. After an error, `docker/.env` may be missing or incomplete, and the
old one is then in `docker/.env.bak-before-restore-*`. Fix the cause and run the block again. Start
nothing until it says `copied`.

**Go back:** `docker/.env` is a copy. Delete it and copy `docker-env` again.

## 5. Folders and owners

```bash
# as you
bash scripts/setup-storage.sh
bash scripts/setup-storage-phase04.sh
bash scripts/setup-storage-phase07.sh
ls -ld /data /data/n8n /data/models /data/datasets
```

`/data/n8n` belongs to uid 1000, the others to you. `*-init-permissions` containers fix other owners.
The scripts change the owner of a folder only while it is root's (the two n8n folders aside), and
never of what is inside. A folder that another user owns, say on a disk you kept, stays that user's:
[Owners under `/data`](../../scripts/README.md#owners-under-data).

## 6. Docker volumes

**[CI]** (unpacking). Volumes are filled **before** the containers that use them exist (`docker ps`
lists nothing). First make the helper file, and load it in your root shell:

```bash
# root shell. Replace the run name in the first line
echo 'RUN=YYYYMMDD-HHMMSS' > /root/restore-env.sh
cat >> /root/restore-env.sh <<'EOF'
SRC=/data/restore/$RUN

restore_volume() {  # <docker volume> <archive name without .tar.gz>
    if [ ! -f "$SRC/$2.tar.gz" ]; then
        if ls "$SRC/$2".*.tar.gz >/dev/null 2>&1; then
            echo "NOT restored: $2 has several copies in this run. Pick one (see below):"
            ls "$SRC/$2".*.tar.gz
        else
            echo "no $2.tar.gz in this run: skipped"
        fi
        return 0
    fi
    if docker volume inspect "$1" >/dev/null 2>&1; then
        echo "STOP: volume $1 exists. See 'Go back' in step 6 of the restore guide"
        return 1
    fi
    docker run --rm -v "$SRC":/source:ro alpine tar tzf "/source/$2.tar.gz" >/dev/null &&
    docker volume create "$1" >/dev/null &&
    docker run --rm -v "$1":/target -v "$SRC":/source:ro alpine tar xzf "/source/$2.tar.gz" -C /target &&
    echo "restored $1"
}

restore_dir() {  # <archive name without .tar.gz> <folder>
    local up
    [ -f "$SRC/$1.tar.gz" ] || { echo "no $1.tar.gz in this run: skipped"; return 0; }
    up=$(docker ps -q) || { echo "STOP: docker does not answer"; return 1; }
    [ -z "$up" ] || { echo "STOP: containers are running. Stop them first"; return 1; }
    tar tzf "$SRC/$1.tar.gz" >/dev/null || { echo "STOP: $1.tar.gz does not read"; return 1; }
    if [ -d "$2" ] && [ -n "$(ls -A "$2")" ]; then
        [ ! -e "$2.before-restore" ] || { echo "STOP: $2.before-restore exists"; return 1; }
        mv "$2" "$2.before-restore" || return 1
    fi
    docker run --rm -v "$2":/target -v "$SRC":/source:ro alpine tar xzf "/source/$1.tar.gz" -C /target &&
    echo "restored $2"
}

load_dump() {  # <dump name> <container> <db user>
    local f="$SRC/$1.sql.gz" log="/root/restore-$1.log" dbs busy=
    [ -f "$f" ] || { echo "STOP: no $1.sql.gz in this run"; return 1; }
    gunzip -c "$f" | tail -n 20 | grep -q 'database cluster dump complete' ||
        { echo "STOP: $1.sql.gz is cut off. Do not load it"; return 1; }
    dbs=$(docker exec "$2" psql -U "$3" -d postgres -Atc "select datname from pg_database where datallowconn order by datname") &&
        [ -n "$dbs" ] &&
        busy=$(printf '%s\n' "$dbs" | while IFS= read -r db; do
            [ "$(docker exec -e PGDATABASE="$db" "$2" psql -U "$3" -Atc "select count(*) from pg_tables where schemaname not in ('pg_catalog','information_schema')")" = 0 ] || printf ' %s' "$db"
        done) && [ -z "$busy" ] ||
        { echo "STOP: nothing was loaded. $2 cannot be asked, or has databases with tables, or that cannot be read${busy:+:$busy}"; return 1; }
    ( umask 077; gunzip -c "$f" | docker exec -i "$2" psql -U "$3" -d postgres > "$log" 2>&1 ) ||
        { echo "STOP: psql failed, see $log. Use 'Go back' in step 8 before you load again"; return 1; }
    echo "errors other than 'already exists' (expected: none):"
    grep -E '(ERROR|FATAL|PANIC):|invalid command' "$log" | grep -v 'already exists' || echo none
}
EOF
. /root/restore-env.sh && ls "$SRC"
```

```bash
# root shell
. /root/restore-env.sh
docker ps
restore_volume ai-webui_open-webui-data        open-webui
restore_volume ai-storage_qdrant-data          qdrant
restore_volume ai-training_label-studio-data   label-studio
restore_volume ai-studio_invokeai-db           invokeai-db
restore_volume ai-studio_comfyui-custom-nodes  comfyui-custom-nodes
restore_volume ai-monitoring_grafana-data      grafana
restore_volume ai-monitoring_alertmanager-data alertmanager
restore_volume ai-agentic_dify-storage         dify-storage
restore_volume ai-agentic_dify-plugin-storage  dify-plugin-storage
restore_volume ai-monitoring_prometheus-data   prometheus
```

`NOT restored: ... several copies` (Label Studio, InvokeAI): the run has one archive per volume,
named `<name>.<volume>.tar.gz`. Restore the one you want into the volume the service uses, by its
full name. `MANIFEST.txt` says under `## Volume copies` which copy a container used. For Label Studio:

```bash
# root shell
. /root/restore-env.sh
restore_volume ai-training_label-studio-data label-studio.ai-training_label-studio-data
```

Do not restore `postgres` or `dify-db` here (step 8). Compose may warn that it did not create a volume.

**Check:** one `restored` line for each archive the run has; `docker volume ls`. The archives are
file copies of running services: if Qdrant or a SQLite database (Open WebUI, Label Studio, InvokeAI,
Grafana) reports corruption, redo that volume from an older run.

**Go back.** Only for a volume you made on this machine:

```bash
# root shell
V=VOLUME_NAME
docker ps -a --filter volume="${V:?}"           # must list nothing
docker volume inspect -f '{{.CreatedAt}}' "$V"  # must be today
```

**DANGER: deletes the volume.** Only if both checks passed. Then run `restore_volume` again.

```bash
# root shell
docker volume rm "${V:?}"
```

## 7. Folders under `/data`

**[CI]** (unpacking).

```bash
# root shell
. /root/restore-env.sh
restore_dir n8n             /data/n8n
restore_dir n8n-files       /data/n8n-files
restore_dir authentik       /data/authentik
restore_dir loadout-manager /data/loadout-manager
restore_dir openhands-state /data/openhands/state
restore_dir notebooks       /data/notebooks
restore_dir minio           /data/minio
# datasets may be in another run: if so, put that run's name instead of $RUN
D=$RUN
SRC=/data/restore/$D restore_dir datasets /data/datasets
```

Caddy. **Stolen machine: skip this block.** The archive holds the key of your certificate
authority. Without it Caddy makes a new one.

```bash
# root shell
. /root/restore-env.sh
restore_dir caddy /data/caddy
```

Models, LoRA adapters and recent checkpoints. **DANGER:** the checkpoints unpack at `/` and
overwrite files with the same path.

Is `/data/models/vllm` or `/data/models/comfyui/loras` a symlink to another disk? The `tar` lines for
them below replace the link with an ordinary folder on this disk. To keep the link, unpack that
archive in an empty folder on the other disk instead, and move what is inside the unpacked `vllm/` or
`loras/` (files whose name starts with a dot too) to where the link leads.

```bash
# root shell. M = the "Mode: models" run, if you have one
M=/data/restore/YYYYMMDD-HHMMSS
. /root/restore-env.sh
[ ! -f "$M/vllm-models.tar.gz" ] || tar xpzf "$M/vllm-models.tar.gz" -C /data/models
[ ! -f "${SRC:?}/lora-adapters.tar.gz" ] || tar xpzf "$SRC/lora-adapters.tar.gz" -C /data/models/comfyui
C=${SRC:?}/recent-checkpoints.tar.gz
[ ! -f "$C" ] || if tar tzf "$C" | grep -qv '^data/checkpoints/'; then
  echo "STOP: paths outside data/checkpoints in $C"
else
  # P: also when /data/checkpoints is a symlink. A folder in it that is one stays one
  tar --keep-directory-symlink -xpPzf "$C" -C /
fi
```

`Cannot create symlink ... File exists`: a folder with files is there now, where the run has a link.
Everything else was unpacked, and nothing in that folder was changed.

Set aside four things before anything starts: the old active loadout and schedule (else the GPUs
start before the models are there), alert messages that were still to be sent (out of date by now),
Authentik's database files (step 8 loads the dump) and
Authentik's Redis (sessions and cache: do not restore it, everyone signs in again).

```bash
# root shell
for f in state.json schedule.json alert-queue.json; do
  [ ! -f "/data/loadout-manager/$f" ] || mv -n "/data/loadout-manager/$f" "/data/loadout-manager/$f.from-backup"
done
[ ! -d /data/authentik/postgres ] || [ -e /data/authentik/postgres.filecopy ] ||
  mv /data/authentik/postgres /data/authentik/postgres.filecopy
[ ! -d /data/authentik/redis ] || [ -e /data/authentik/redis.from-backup ] ||
  mv /data/authentik/redis /data/authentik/redis.from-backup
ls /data/loadout-manager /data/authentik
```

**Go back:** move the restored folder aside (`mv /data/NAME /data/NAME.bad-1`), then run its
`restore_dir` line again. Delete nothing yet.

### Owners after unpacking

- **Links** in restored volumes and folders belong to `root`: the `tar` of the `alpine` image does
  not restore a link's owner. That owner does not decide who may read or write through a link; the
  file it leads to and the folders do, and theirs come back. It counts only for a link in a sticky
  folder (mode `drwxrwxrwt`, like `/tmp`), where the kernel lets only certain users follow, rename
  or remove it, and for a program that checks owners itself. So there is normally nothing to
  repair. If a service does complain about a link, this gives every link of one archive the owner
  recorded in it. Name the archive and the folder it went into:

```bash
# root shell
. /root/restore-env.sh
fix_links() { # <archive name without .tar.gz> <folder>
  tar --numeric-owner --quoting-style=literal -tvzf "${SRC:?}/$1.tar.gz" |
    sed -nE 's|^l[^ ]+ ([0-9]+)/([0-9]+) [^:]*:[0-9]{2} (\./)?(.*) -> .*|\1:\2 \4|p' |
    while read -r owner path; do
      [ -L "${2:?}/$path" ] || { echo "not a link, left alone: $2/$path"; continue; }
      chown -h "$owner" "$2/$path" && echo "$owner $2/$path"
    done
}
fix_links n8n /data/n8n
fix_links open-webui "$(docker volume inspect -f '{{.Mountpoint}}' ai-webui_open-webui-data)"
```

It prints one line for each link it changed, and nothing for an archive without links. A link with
a line break in its name is not handled.

- **Checkpoint folders**, links and empty folders come back with their owners and modes. A link
  there points where it did; an older checkpoint that it leads to is not in the run. An archive
  made by an older `backup.sh` (its `MANIFEST.txt` says
  nothing about empty folders) holds files only: links and empty folders are not restored, and the
  folders the unpacking made belong to `root`. List those:

```bash
# as you
sudo find /data/checkpoints/ -mindepth 1 -type d -user root
```

If a training run may not write into one of them, give that folder and its content to your user
(replace the path): `sudo chown -R "$(id -un):$(id -gn)" /data/checkpoints/TRAINER/RUN`.

## 8. Databases

CI loads a dump into a real PostgreSQL with the command of `MANIFEST.txt`. `load_dump` below makes
the same check, but the tests run it only against a stand-in for `docker`.

A database comes **either** from its dump **or** from its file copy, never both. Use the dump (a copy
of a running database may not start), into a new, empty database of the same PostgreSQL version (the
compose files pin it). Take the dumps and `docker-env` from the **same run**: a dump sets role passwords.

Start only the database containers:

```bash
# as you
cd /srv/src/src/beta-workstation
docker network inspect ai-workstation >/dev/null 2>&1 || docker network create ai-workstation
bash scripts/init-secrets.sh --render-postgres-init && chmod 644 configs/postgres/init.sql &&
  docker compose --env-file docker/.env -f docker/compose.storage.yml up -d postgres
docker compose --env-file docker/.env -f docker/compose.auth.yml up -d postgres
```

Only if the run has `dify-db-dump.sql.gz`:

```bash
# as you
docker compose --env-file docker/.env -f docker/compose.agentic.yml up -d dify-db
```

Wait until each says `accepting connections`. The last line closes `init.sql` again, only once
`postgres` is ready:

```bash
# as you
docker exec authentik-postgres pg_isready -h 127.0.0.1 -U authentik
docker exec dify-db pg_isready -h 127.0.0.1 -U dify      # only with Dify
docker exec postgres pg_isready -h 127.0.0.1 -U admin && chmod 600 configs/postgres/init.sql
```

Load the dumps. A dump loads into every database it holds, so `load_dump` loads only while no
database of that server has tables. A database that is not there yet is created by the load.

```bash
# root shell
. /root/restore-env.sh
load_dump postgres-dump     postgres           admin
load_dump authentik-db-dump authentik-postgres authentik
```

Only with Dify:

```bash
# root shell
. /root/restore-env.sh
load_dump dify-db-dump      dify-db            dify
```

Each must end with `none`. If it says `STOP: nothing was loaded`, nothing was changed: check with
`docker ps` that the container runs. A database it names that has tables is not new: see
[Go back](#go-back). If it says `psql failed` or lists errors, use **Go back** before you
load it again. If it says `no ... .sql.gz in this run`, best take an older run that has all your
dumps, and take every dump and `docker-env` from it (copy it as in step 3, check it, compare
`docker/.env` as in step 4, and put `SRC=/data/restore/THAT-RUN` in front of each `load_dump`
line; a server already loaded from the newer run needs [Go back](#go-back) first). With no such run, use the file copy, as under
[If a dump does not load](#if-a-dump-does-not-load). Then check the role passwords of the apps:

```bash
# as you
bash scripts/init-secrets.sh --sync-db-role-passwords
```

An older commit (step 2) may not have this option: it then says `Unknown argument` and changes
nothing. Set the passwords by hand instead. `psql` asks for each one twice; type the value from
`docker/.env`: `LANGFUSE_DB_PASSWORD`, `N8N_DB_PASSWORD`, `DIFY_DB_PASSWORD`, and in the second
command `DIFY_DB_PASSWORD` again:

```bash
# as you. Only if the block above said "Unknown argument"
docker exec -it postgres psql -U admin -d postgres -c '\password langfuse' -c '\password n8n' -c '\password dify'
docker exec -it dify-db psql -U dify -d postgres -c '\password dify'    # only with Dify
```

The option sets the `langfuse`, `n8n` and `dify` passwords that do not match `docker/.env`, not `admin` or
`authentik`. If a service later rejects one of those two, type the value from `docker/.env` here:

```bash
# as you
docker exec -it postgres psql -U admin -d postgres -c '\password admin'
docker exec -it authentik-postgres psql -U authentik -d postgres -c '\password authentik'
```

### Go back

Deletes the database you just loaded. Only before step 9. **Shared postgres:**

```bash
# as you
docker compose --env-file docker/.env -f docker/compose.storage.yml rm -sf postgres
docker volume inspect -f '{{.CreatedAt}}' ai-storage_postgres-data   # must be today
```

**DANGER: deletes the database.** Only if that date is today:

```bash
# as you
docker volume rm ai-storage_postgres-data
```

To load the dump again, start it with `init.sql` readable, then run its `load_dump` line again:

```bash
# as you. Waits until postgres is ready. If it goes on for minutes: Ctrl-C, docker logs postgres
chmod 644 configs/postgres/init.sql
docker compose --env-file docker/.env -f docker/compose.storage.yml up -d postgres
until docker exec postgres pg_isready -h 127.0.0.1 -U admin; do sleep 3; done; chmod 600 configs/postgres/init.sql
```

**Dify:** the same with `compose.agentic.yml`, `dify-db` and `ai-agentic_dify-db-data` (no
`chmod`).

**Authentik:** remove the container, move its files aside, start it with its `up -d` line, load.

```bash
# as you
docker compose --env-file docker/.env -f docker/compose.auth.yml rm -sf postgres
```

```bash
# root shell
[ -z "$(docker ps -q --filter 'name=^authentik-postgres$')" ] &&
  mv /data/authentik/postgres "/data/authentik/postgres.bad-$(date +%Y%m%d-%H%M%S)" || echo "STOP: nothing changed"
```

### If a dump does not load

Use the file copy. Go back as above, but do not start the container.
For the shared postgres run `. /root/restore-env.sh && restore_volume ai-storage_postgres-data postgres`,
for Dify `. /root/restore-env.sh && restore_volume ai-agentic_dify-db-data dify-db` (both in a root
shell), and for Authentik:

```bash
# root shell
[ -f /data/authentik/postgres.filecopy/PG_VERSION ] && [ ! -e /data/authentik/postgres ] &&
  mv /data/authentik/postgres.filecopy /data/authentik/postgres && echo ready || echo "STOP: nothing changed"
```

Then start it with its `up -d` line.

## 9. Services

[`deploy-all.sh`](../../scripts/deploy-all.sh) builds and starts the rest. Stop at phase 13: phase
14 starts the nightly backup, which comes last. Phase 03 downloads the default model and needs
the GPUs.

```bash
# as you
cd /srv/src/src/beta-workstation
bash scripts/deploy-all.sh --from 3 --to 13 --validate
```

Only if you use Dify (it is not in `deploy-all.sh`):

```bash
# as you
docker compose --env-file docker/.env -f docker/compose.agentic.yml up -d dify-api dify-worker dify-beat dify-web dify-plugin-daemon dify-sandbox dify-ssrf-proxy dify-db dify-redis
```

**Check:** `bash scripts/healthcheck.sh` (with `LOADOUT_REQUIRE_AUTH=true`, `export LOADOUT_API_KEY=...`
first), and `docker ps -a --filter status=exited --filter status=restarting`.

If the loadout manager shows the setup wizard, do not run it. Your settings are already there.
**Go back:** a phase can be run again after you fix the cause: `bash scripts/deploy-all.sh --phase N`.
Do not use `docker compose down -v`: `-v` deletes volumes.

### Optional: compare the old configs

`project-configs` is the old `configs/` folder. Do not unpack it over the checkout: copy back only what
you know you changed (for example a training config), then restart what reads it.

```bash
# as you. Replace the run name. Delete the temporary folder when you are done
T=$(mktemp -d) && sudo tar xzf /data/restore/YYYYMMDD-HHMMSS/project-configs.tar.gz -C "$T"
sudo diff -rq "$T/configs" configs
echo "$T"
```

Differences in files that the scripts render are normal. Many other differences can mean a
wrong commit (step 2). When done: **DANGER**
`sudo rm -rf -- "${T:?}"`.

## 10. Models and loadout

Put models in `/data/models/vllm` and point the slot links at them. The comments in
[`compose.inference.yml`](../../docker/compose.inference.yml) name each slot's model. Phase 03 set `large`.

```bash
# as you. Replace ORG/REPO and NAME. Use current-b for the second pair slot
bash scripts/update-system.sh model-add ORG/REPO NAME
ln -sfn NAME /data/models/vllm/current
```

The `huihui` loadouts name their folders in `compose.inference.yml`: the folder names must match.
Speech: `bash scripts/pull-voice-models.sh`. ComfyUI and InvokeAI models: download them again
(`deploy-phase04.sh` prints commands).

Then activate a loadout on the Loadout page (`http://<workstation>:8800`), or:

```bash
# as you. With LOADOUT_REQUIRE_AUTH=true add: -H "Authorization: Bearer YOUR_KEY"
curl -X POST http://localhost:8800/activate/inference-4gpu
curl -s http://localhost:8800/status
```

When every model your schedule uses is there and no switch is running, bring the schedule back:

```bash
# root shell
[ -f /data/loadout-manager/schedule.json.from-backup ] &&
  mv -n /data/loadout-manager/schedule.json.from-backup /data/loadout-manager/schedule.json &&
  docker restart loadout-manager
```

**Go back:** `curl -X POST http://localhost:8800/stop` frees the GPUs.

## 11. What was bound to the old machine

### Names and addresses

- Clients use `ai.local` and `*.ai.local`. Change their `hosts` entries to the new address ([README](../../README.md#changing-the-workstation-host)), and `WORKSTATION_HOST` (step 4).
- Authentik stores the outpost's `authentik_host`. If it was an address, change it ([Authentik over HTTPS](authentik-https.md)). n8n, Dify and Open WebUI may hold the old address in their own settings.
- Firewall rules are not in the backup: [UFW runbook](ufw-setup.md). The same for your router, DNS and DHCP.

### Certificate authority

With `caddy` restored, clients keep trusting the server. Fingerprint:
`sudo openssl x509 -noout -fingerprint -sha256 -in /data/caddy/certs/caddy/pki/authorities/local/root.crt`.

Without it (stolen machine), Caddy has made a new one. Add the new root to every client, and redo
the CA bundle for Open WebUI single sign-on if you used it
([section 3 there](authentik-https.md#3-let-the-container-reach-and-trust-authailocal)).

### GPUs

The compose files select GPUs by **index** (`0` to `3`), not by UUID or bus id. Some services set
`CUDA_VISIBLE_DEVICES=0,3,1,2`, which assumes NVLink between 0-3 and 1-2 (`nvidia-smi topo -m`).
With other pairs or fewer GPUs, edit `device_ids` and `CUDA_VISIBLE_DEVICES` in the compose files.
The loadouts may not fit, the code does not adapt this, and phase 03 expects four GPUs.

### Tokens and keys

Only for a stolen machine or disk. First do [step 0](#stolen-machine-or-disk-do-this-now). After
the restore:

- Authentik, admin interface: end all sessions. Delete every MFA device and enrol again. Give each OAuth2 provider a new client secret (for Grafana, Langfuse and Open WebUI `bash scripts/setup-sso.sh --rotate <app>` does that and puts it into `docker/.env`; for another app put it in by hand) and a new signing key. Delete its tokens and app passwords.
- Settings, Secrets section: rotate the passwords and tokens it lets you rotate.
- By hand in the app: Grafana admin, Open WebUI admin, and all user passwords (Authentik, n8n, Dify, Label Studio, InvokeAI, Langfuse).
- Delete and create again: Loadout Manager API keys, `AUTHENTIK_TOKEN`, Langfuse keys, and the API keys made in Open WebUI, n8n and Dify.
- By hand in `docker/.env`, then recreate the service: `LLM_PROXY_API_KEY`, `LLM_PROXY_LAN_API_KEY`, `LOADOUT_API_KEY`, `OVERSEER_API_TOKEN`, `JUPYTER_TOKEN`, `UNSLOTH_*_PASSWORD`, `MINIO_PROMETHEUS_TOKEN`.
- WireGuard: `/data/loadout-manager/wireguard/private.key` came back with the backup. Move it away. Only the setup wizard's network step makes a new key; give the other side its new public key.
- `AUTHENTIK_SECRET_KEY` and `DIFY_SECRET_KEY`: the Settings page refuses to rotate them. Dify loses its stored credentials with a new key. The code does not give a safe way to change them.
- `LANGFUSE_SALT`: the Settings page refuses this one too, but you can change it by hand in `docker/.env` and recreate Langfuse. Existing keys are hashed again on their next use.

## 12. Final check, boot service and backup

Run `bash scripts/healthcheck.sh`. Then look at your data (a healthy container can be empty): sign in to
Authentik and `https://ai.local/`, old chats in Open WebUI, a chat that answers, an n8n workflow that
uses a credential, your Label Studio, Langfuse and Dify projects, MinIO buckets, Qdrant collections.

Then start the services at boot and the nightly backup:

```bash
# as you
sudo bash scripts/setup-systemd-service.sh && sudo systemctl enable ai-workstation
sudo systemctl start ai-workstation-backup.service
systemctl status ai-workstation-backup.service --no-pager
```

If `/data` is its own disk, mark it, so that the scripts notice when it is missing (an older commit
does not have the script). It asks a question, so run it on its own:

```bash
# as you
bash scripts/mark-data-disk.sh
```

**Copy that new run off this machine today.** Reboot once and run `healthcheck.sh` again.

Remove the passwordless sudo and the helper file:

```bash
# as you
sudo rm /etc/sudoers.d/90-restore /root/restore-env.sh
sudo -k && sudo true    # must ask for your password
```

Keep `/data/restore`, `*.before-restore`, `*.filecopy` and `*.from-backup` for a few weeks. They
hold secrets. Delete them by full name, one at a time, when you are sure.

## Commands in an older MANIFEST.txt

`MANIFEST.txt` holds the restore commands of the version that made the run. Older versions print
commands that lose data, or that end without an error and restore nothing. You can tell from the
text itself. In the run's folder:

```bash
# root shell. Replace the run name
cd /data/restore/YYYYMMDD-HHMMSS
m=MANIFEST.txt
test -r "$m" && {
  grep -q 'run these five' "$m"                                   || echo "DO NOT USE: volume commands"
  grep -q 'from pg_database where datallowconn' "$m"              || echo "DO NOT USE: database command"
  grep -q 'openhands-state is the exception' "$m"                 || echo "DO NOT USE: openhands-state as <dir>"
  grep -q 'extract the archive into the PARENT' "$m"              || echo "DO NOT USE: 'To restore a directory'"
  grep -qF '<dir>.before-restore' "$m"                            || echo "DO NOT USE: directory command without moving aside"
  echo "checked"
}
```

Run folder somewhere else (an old disk, a USB disk): `cd` there. Only `checked`: nothing known is
wrong with its commands. For each `DO NOT USE`:

| Line | What goes wrong | Use instead |
|---|---|---|
| volume commands (`docker volume create`, then `tar`) | Unpacks over a volume that has data: old and new files stay mixed | New machine: [step 6](#6-docker-volumes). Working machine: [Docker Volume Corruption](../troubleshooting-runbook.md#docker-volume-corruption) |
| database command (`gunzip ... \| docker exec ... psql`, with no `if`, or with an `if` that looks at one database only) | Over a database that has data (with the `if`: another database of the same server), rows are doubled and no error is shown | New machine: [step 8](#8-databases). Working machine: [PostgreSQL volumes](../troubleshooting-runbook.md#postgresql-volumes) |
| directory command (`/data/<dir>`, no `mv` line) | Unpacks over the folder: old and new files stay mixed | Move the folder aside first, or `restore_dir <name> /data/<name>` ([step 6](#6-docker-volumes) defines it) |
| `openhands-state` listed as a `<dir>` | Makes a new folder `/data/openhands-state`; the real one, `/data/openhands/state`, is not touched | `restore_dir openhands-state /data/openhands/state` (step 6 defines it, step 7 uses it) |
| `To restore a directory` with `<target-directory>` | The archive holds the folder itself. Unpacked into that folder, the files end up one level too deep | Unpack into the **parent**, listed below. Checkpoints: the block in [step 7](#7-folders-under-data) |

Parents: `lora-adapters` goes into `/data/models/comfyui`, `vllm-models` into `/data/models`,
`training-configs` into `/data`, `recent-checkpoints` into `/`. Do not unpack `project-configs`
over the repo: see [compare the old configs](#optional-compare-the-old-configs).

Older manifests also leave out two things: work from a root shell (`sudo -i`), and the database
names, which are `postgres-dump` in `postgres` (user `admin`), `authentik-db-dump` in
`authentik-postgres` (user `authentik`) and `dify-db-dump` in `dify-db` (user `dify`).

## No `docker-env`

A copy taken from MinIO has none. Try, in this order:

1. Another run that has it.
2. `docker/.env` from the old disk's checkout, if the disk is readable.
3. New secrets: `[ ! -e docker/.env ] && bash scripts/init-secrets.sh`, only on the new machine. Then follow this guide. In step 8 the dumps bring back the old database passwords: run `--sync-db-role-passwords`, and the two `\password` commands. Authentik is meant to keep its old secret key, and Dify encrypts stored credentials with its key: expect losses there. The code does not say exactly which.
