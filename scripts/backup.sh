#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 14 — Operations Runbook: Backup Script
# Backs up critical Docker volumes and configurations
# Usage: bash scripts/backup.sh [all|volumes|configs|models|datasets]
#
# Exit codes: 0 = everything requested was backed up (or skipped because an
#                 OPTIONAL source does not exist, or is regenerable data whose
#                 volume is ambiguous; skips are listed in the summary and the
#                 manifest, and are never a failure). A CORE data volume
#                 (open-webui-data, label-studio-data, postgres-data,
#                 qdrant-data, invokeai-db) that does not exist is a failure when its
#                 service is deployed (a container of that name exists, in any
#                 state): a renamed or deleted volume must not make the nightly
#                 run look green with that data missing. If the service was
#                 never created on this host, there is nothing to back up and
#                 the source is SKIPPED, with that reason. The SQL dumps of
#                 postgres and authentik-postgres are judged the same way: a
#                 container that exists but is not running is a failure.
#                 Leftover copies of
#                 label-studio-data (none mounted) and of invokeai-db are not
#                 guessed between: each is archived as <name>.<volume>.tar.gz
#                 and listed under "## Volume copies" in the manifest.
#                 An optional service the host opted out of (DISABLED_SERVICES
#                 in docker/.env, scripts/lib/optional-services.sh; label-studio
#                 here) never fails the run: whatever volume is left of it is
#                 still archived (each copy separately when there are several),
#                 and a missing volume or an archive that cannot be made is
#                 listed as skipped, with the reason.
#                 The MinIO copy of a run is judged like a core volume: once the
#                 minio container exists (any state), a copy that cannot be made is
#                 a failure (minio-sync); without one it is SKIPPED. A lost mc
#                 alias (recreating the container drops it) is saved again. A
#                 minio-sync failure does not stop the pruning of old local runs.
#             1 = at least one backup/verification step failed, or nothing was
#                 backed up at all
#             2 = bad usage / missing prerequisite (docker, free disk space, the data
#                 disk)
#
# Once mark-data-disk.sh has marked the data disk, a DATA_ROOT without that marker
# (the disk not mounted, or another one) ends the run before anything is made or
# removed (scripts/lib/data-disk.sh). The marker is in no archive.
#
# Environment:
#   DATA_ROOT            service data root           (default /data)
#   BACKUP_ROOT          destination root            (default $DATA_ROOT/backups)
#   BACKUP_MIN_FREE_GB   abort if less free space    (default 20, 0 = no check)
#   BACKUP_ONLY_VOLUMES  space-separated EXACT Docker volume names. When set
#                        (default: unset = normal behaviour) only these volumes
#                        are archived, each as <volume-name>.tar.gz; no compose
#                        volume lookup, service dirs, Postgres dumps, configs,
#                        MinIO sync or old-run pruning. Needs mode 'volumes'.
#                        Used by scripts/tests/test-backup-restore-cycle.sh, which
#                        must also set BACKUP_TEST_HOOK=brc-test (else exit 2).
#                        Entries with a prefix take the other code paths
#                        (scripts/tests/test-backup-restore-kinds.sh):
#                        dir:<name> archives $DATA_ROOT/<name> as a service dir,
#                        copies:<base> every volume matching <base> as
#                        <base>.<volume>.tar.gz, postgres:<container>:<user> a
#                        pg_dumpall of <container> as <container>-dump.sql.gz.
#   BACKUP_PROMETHEUS    archive the Prometheus TSDB volume (default: unset =
#                        skip it; it is the bulk of every nightly backup and a
#                        tar of a live TSDB is not crash-consistent)
#   BACKUP_INCLUDE_DATASETS
#                        true = mode 'all' also archives $DATA_ROOT/datasets
#                        (default false). Read from docker/.env; an exported
#                        variable wins. Any other value than true/false/1/0 marks
#                        the run FAILED. Mode 'datasets' archives it regardless.
#
# Folders with user data that no mode archives ($DATA_ROOT/documents, outputs,
# audio, unsloth, openhands/workspace and openhands/overseer): modes 'all' and
# 'volumes' list each one that holds files as skipped, so that a complete run does
# not look as if it had them. An absent or empty one is not mentioned.
# The same goes for models, most of which can be downloaded again, but not those you
# merged, converted or trained: 'all' and 'models' list models/comfyui (without the
# LoRAs, which 'all' and 'configs' archive) and models/invokeai, and 'all' lists
# models/vllm, which only mode 'models' archives.
#
# Order in mode 'all' with datasets included: the core archives, the manifest,
# the MinIO sync and the pruning of old runs all finish before the datasets are
# archived, so a slow or failed datasets archive (it can take hours; the timer
# allows 6 h) costs none of them. Until the archive is made and verified, the
# manifest reads as "incomplete" to the API and health checks, not as a success.
# The manifest is then written again and the
# datasets archive and the new manifest are copied to MinIO. A failed datasets
# step (or an invalid setting) still ends in exit 1 but does not stop the
# pruning; in mode 'datasets', where it is the whole run, it does. So does a
# datasets folder behind a broken link, which is noticed before the pruning.
#
# Pruning removes runs older than 30 days, but never one of the newest 7 full
# backups (mode 'all', nothing missing but the datasets or the MinIO copy), here
# or in MinIO: after a long time without a good run, or a clock that jumped, the
# next good run would otherwise remove every older backup.
#
# While files are being copied to MinIO, in any mode, the manifest reads as
# "incomplete" too, so a run killed outright then is never a success.

set -Eeuo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DATA_ROOT="${DATA_ROOT:-/data}"
BACKUP_ROOT="${BACKUP_ROOT:-$DATA_ROOT/backups}"
BACKUP_MIN_FREE_GB="${BACKUP_MIN_FREE_GB:-20}"
BACKUP_MODE="${1:-all}"
DATE=$(date +%Y%m%d-%H%M%S)
BACKUP_DIR="$BACKUP_ROOT/$DATE"
# shellcheck source=lib/optional-services.sh
source "$SCRIPT_DIR/lib/optional-services.sh"   # service_disabled (DISABLED_SERVICES, #24)
                                                # and env_file_pending, from env-file.sh
# shellcheck source=lib/data-disk.sh
source "$SCRIPT_DIR/lib/data-disk.sh"           # data_disk_check

# Results, reported in the summary and reflected in the exit code
FAILED=()
SKIPPED=()
WARNINGS=() # "WARNING <name>: <what>": archived, but not exactly as on disk (not a failure)
COPIES=()   # "<archive> <- volume <name>" where one source has several volumes
NOT_REACHED=()  # what a run that was stopped had still to do
CREATED=0
# What a run goes through, in this order, for NOT_REACHED. scripts/tests/test-backup.sh
# compares it with what a complete run says it archived or skipped.
SOURCES=()
case "$BACKUP_MODE" in all|volumes)
    SOURCES+=(open-webui label-studio invokeai-db n8n authentik n8n-files loadout-manager
              openhands-state caddy caddy-config notebooks minio postgres dify-db dify-storage
              dify-plugin-storage postgres-dump dify-db-dump authentik-db-dump prometheus
              grafana alertmanager comfyui-custom-nodes qdrant) ;;
esac
case "$BACKUP_MODE" in all|configs)
    SOURCES+=(project-configs docker-env lora-adapters recent-checkpoints) ;;
esac
case "$BACKUP_MODE" in models) SOURCES+=(vllm-models) ;; esac
case "$BACKUP_MODE" in all|datasets) SOURCES+=(datasets) ;; esac
# The datasets step of mode 'all', which runs after everything else (see below)
DATASETS_PENDING=""   # the manifest's Skipped line while the archive is not made yet
DATASETS_STEP=""      # "archive", "upload" or "report" while that step runs; read by on_exit
DATASETS_INVALID=0    # 1: BACKUP_INCLUDE_DATASETS has an unusable value
# "files" while this run's MinIO copy is owed, "report" while its manifest is uploaded
MINIO_STEP=""
# Why this run has no docker-env, for the manifest's Secrets note
case "$BACKUP_MODE" in
    all|configs) NO_ENV_COPY="the run stopped before copying it" ;;
    *)           NO_ENV_COPY="mode '$BACKUP_MODE' does not copy it" ;;
esac

log_step() { echo -e "${GREEN}[$(date +%H:%M:%S)]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }

usage() {
    cat <<'USAGE'
Usage: bash scripts/backup.sh [all|volumes|configs|models|datasets]   (default: all)

  all      Docker volumes, bind-mounted service data, Postgres dumps and configs
  volumes  Docker volumes, bind-mounted service data and Postgres dumps only
  configs  project configs, docker/.env, LoRA adapters, recent checkpoints
  models   vLLM model weights (large; never part of 'all')
  datasets $DATA_ROOT/datasets only (large)

BACKUP_INCLUDE_DATASETS=true (in docker/.env; default false) makes 'all' archive
$DATA_ROOT/datasets too, last: after the manifest, the MinIO sync and the pruning
of old runs, none of which a failed datasets archive undoes (it still exits 1).

Not archived by any mode: $DATA_ROOT/documents, outputs, audio, unsloth,
openhands/workspace and openhands/overseer. The ones that hold files are listed as
skipped; copy them yourself if you need them. The same goes for the models in
$DATA_ROOT/models/comfyui (except its LoRAs) and models/invokeai.

BACKUP_PROMETHEUS=1 also archives the Prometheus TSDB (skipped by default: it
is the bulk of every nightly backup, and a tar of a live TSDB is not
crash-consistent).

Writes $BACKUP_ROOT/<YYYYmmdd-HHMMSS>/: one archive per source plus MANIFEST.txt,
and copies them to the MinIO bucket 'backups' when the minio container exists (its
mc alias is saved again if it was lost). A copy that cannot be made is a failure.
After mark-data-disk.sh: no backup, and nothing made or removed, when $DATA_ROOT
does not hold the data-disk marker.
Exit: 0 ok, 1 something failed, 2 bad usage or missing prerequisite.
USAGE
}

case "$BACKUP_MODE" in
    -h|--help)
        usage
        exit 0
        ;;
    all|volumes|configs|models|datasets) ;;
    *)
        log_error "Unknown mode: '$BACKUP_MODE'"
        usage >&2
        exit 2
        ;;
esac
# A partial backup that exits 0 is dangerous if the variable leaks into the
# timer's environment, so the hook only works together with an explicit marker.
if [ -n "${BACKUP_ONLY_VOLUMES:-}" ] && [ "${BACKUP_TEST_HOOK:-}" != "brc-test" ]; then
    log_error "BACKUP_ONLY_VOLUMES is a test-only hook and also needs BACKUP_TEST_HOOK=brc-test; refusing to run a partial backup"
    exit 2
fi
if [ -n "${BACKUP_ONLY_VOLUMES:-}" ] && [ "$BACKUP_MODE" != "volumes" ]; then
    log_error "BACKUP_ONLY_VOLUMES needs mode 'volumes', got '$BACKUP_MODE'"
    exit 2
fi
if [ "$#" -gt 1 ]; then
    log_error "Too many arguments: $*"
    usage >&2
    exit 2
fi
if ! [[ "$BACKUP_MIN_FREE_GB" =~ ^[0-9]+$ ]]; then
    log_error "BACKUP_MIN_FREE_GB must be a whole number of GB, got '$BACKUP_MIN_FREE_GB'"
    exit 2
fi
BACKUP_MIN_FREE_GB=$((10#$BACKUP_MIN_FREE_GB))     # 08 is not octal

# Before anything is made under the storage root: a data disk that is not mounted
# leaves empty folders, which would be saved as a good backup. A read-only disk can
# still be read, so that alone does not stop a run.
if ! data_disk_check "$DATA_ROOT"; then
    log_error "$DATA_DISK_SAYS"
    log_error "No backup was made, and no old run was removed."
    exit 2
fi
[ -z "$DATA_DISK_SAYS" ] || log_warn "$DATA_DISK_SAYS"

# Prerequisites. Volume and dataset backups use docker; configs/models are plain tar.
if [ "$BACKUP_MODE" = "all" ] || [ "$BACKUP_MODE" = "volumes" ] || [ "$BACKUP_MODE" = "datasets" ]; then
    if ! command -v docker &>/dev/null; then
        log_error "docker is not installed (needed for mode '$BACKUP_MODE')"
        exit 2
    fi
    if ! docker_err=$(docker info 2>&1 >/dev/null); then
        log_error "docker daemon is not reachable (is it running, and is this user in the docker group?)"
        if [ -n "$docker_err" ]; then echo "$docker_err" >&2; fi
        exit 2
    fi
fi

# Backups contain credentials (n8n, Authentik, databases, docker/.env) — keep
# them private
umask 077

# Create backup directory
mkdir -p "$BACKUP_DIR" || {
    log_error "Failed to create backup directory: $BACKUP_DIR"
    exit 1
}
# The run directory holds docker-env (the secrets file): owner-only, whatever
# the mode of BACKUP_ROOT and the umask of the caller.
chmod 700 "$BACKUP_DIR"

# A lock on the run directory, held until this script exits. The loadout-manager
# API (loadout-manager/api/backup.py) does not delete a run while it is held. File
# times alone cannot tell: the MinIO sync below writes nothing here.
if ! { exec 9< "$BACKUP_DIR" && flock -x -w 10 9; }; then
    log_warn "Could not lock $BACKUP_DIR; the backup goes on. Do not delete this run before it has ended"
fi

# The run directories directly under BACKUP_ROOT
RUN_DIR_GLOB='[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]'

# run_is_full <names>: is the manifest on stdin that of an 'all' run in which
# nothing failed, apart from <names>? A run that was cut off while only the
# datasets or the MinIO copy were still owed is one too: everything else was
# complete by then (and a manifest that owes the MinIO copy never gets there).
run_is_full() {
    awk -v allowed=" $1 " '
        /^## / {
            section = $0
            if ($0 == "## Restore Instructions" ||
                $0 == "## Restore steps (run NOT finished: the datasets are still owed)" ||
                $0 == "## Restore steps (run NOT finished: the MinIO copy is still owed)") complete = 1
            next
        }
        section == "" && $0 == "Mode: all" { all = 1 }
        section == "## FAILED" && NF && index(allowed, " " $0 " ") == 0 { failed = 1 }
        END { exit !(all && complete && !failed) }'
}

# free_mb: MB free on the backup disk, nothing if df cannot say
free_mb() { df -Pk "$BACKUP_ROOT" 2>/dev/null | awk 'NR==2 {print int($4 / 1024)}'; }

# When the disk is (nearly) full: say which runs could be deleted. Nothing is deleted
# here. Only runs that failed or never finished are named, and of those only the ones
# with nothing in them that a newer run does not have too. So not the one good copy of
# the databases because its last archive failed, and nothing after a row of failed nights.
# A run that cannot be read, or may still be going on, is only counted.
name_deletable_runs() {
    local r dir text why names files f only_copy size shown=0 more=0 kept=0 unknown=0
    local -a lines=()
    local -A newer=()   # the finished files of the newer runs that are not named
    while read -r r; do
        [ -n "$r" ] && [ "$r" != "$DATE" ] || continue
        dir="$BACKUP_ROOT/$r"
        if ! flock -n -s "$dir" true 2>/dev/null \
            || ! files=$(ls -A "$dir" 2>/dev/null) \
            || { [ -e "$dir/MANIFEST.txt" ] && ! text=$(cat "$dir/MANIFEST.txt" 2>/dev/null); }; then
            unknown=$((unknown + 1))
            continue
        fi
        [ -e "$dir/MANIFEST.txt" ] || text=""
        # What stops a run from being whole: not a copy to MinIO that failed
        names=$(printf '%s\n' "$text" | awk '
            /^## / { f = ($0 == "## FAILED"); next }
            f && NF && $0 != "minio-sync" && $0 != "datasets-minio-sync" && $0 != "manifest" {
                printf "%s%s", sep, $0; sep = ", " }')
        why=""
        if [[ $'\n'"$text" != *$'\n## Restore '* ]]; then
            why="never finished"
            # The container of a killed run can go on writing for hours
            if [ -n "$(find "$dir" -mmin -360 -print -quit 2>/dev/null)" ]; then
                unknown=$((unknown + 1))
                continue
            fi
        elif [ -n "$names" ] && ! printf '%s\n' "$text" | run_is_full "datasets datasets-minio-sync minio-sync"; then
            why="failed: $names"
        fi
        files=$(printf '%s\n' "$files" | grep -E '(\.(tar|sql)\.gz|^docker-env)$' || true)
        if [ -n "$why" ]; then
            only_copy=""
            while read -r f; do
                if [ -n "$f" ] && [ -z "${newer[$f]:-}" ]; then only_copy=1; fi
            done < <(printf '%s\n' "$files")
            if [ -z "$only_copy" ]; then
                if [ "$shown" -ge 10 ]; then more=$((more + 1)); continue; fi
                size=$(du -sh "$dir" 2>/dev/null | cut -f1)
                lines+=("  $dir (${size:-size unknown}, $why)")
                shown=$((shown + 1))
                continue
            fi
            kept=$((kept + 1))
        fi
        # Not to be relied on: a run from a clock that was ahead may not be newer, and one
        # that was killed can hold half a dump or archive under its final name
        if [[ "$r" > "$DATE" || "$why" == "never finished" ]]; then continue; fi
        while read -r f; do
            # A newer recent-checkpoints has other files in it: those of its own 7 days
            if [ -n "$f" ] && [ "$f" != recent-checkpoints.tar.gz ]; then newer[$f]=1; fi
        done < <(printf '%s\n' "$files")
    done < <(find "$BACKUP_ROOT/" -mindepth 1 -maxdepth 1 -type d -name "$RUN_DIR_GLOB" -printf '%f\n' 2>/dev/null | sort -r)
    if [ "$shown" -gt 0 ]; then
        log_warn "These older backups failed or never finished, and newer ones have everything that is in them. Delete them for more space:"
        printf '%s\n' "${lines[@]}"
        if [ "$more" -gt 0 ]; then echo "  and $more older ones"; fi
    else
        log_warn "No older backup can be deleted without a loss. Make room elsewhere on that disk."
    fi
    if [ "$kept" -gt 0 ]; then
        log_warn "$kept failed or unfinished backup(s) are not named: they hold something that no newer backup has."
    fi
    if [ "$unknown" -gt 0 ]; then
        log_warn "$unknown backup(s) could not be judged: not readable for this user, or perhaps still being written."
    fi
}

# After a failure: was it the disk? Below the limit this run started with, or below 1 GB
warn_if_disk_low() {
    local free limit=$BACKUP_MIN_FREE_GB
    [ "$limit" -gt 0 ] || limit=1
    free=$(free_mb)
    [ -n "$free" ] && [ "$free" -lt "$((limit * 1024))" ] || return 0
    log_warn "Only $free MB free on $BACKUP_ROOT now. That may be why this run failed."
    name_deletable_runs
}

if [ "$BACKUP_MIN_FREE_GB" -gt 0 ]; then
    free_kb=$(df -Pk "$BACKUP_DIR" | awk 'NR==2 {print $4}')
    if [ "$((free_kb / 1024 / 1024))" -lt "$BACKUP_MIN_FREE_GB" ]; then
        log_error "Less than ${BACKUP_MIN_FREE_GB} GB free on $BACKUP_ROOT ($((free_kb / 1024 / 1024)) GB) — aborting"
        rmdir "$BACKUP_DIR" 2>/dev/null || true
        name_deletable_runs || true
        exit 2
    fi
fi

# The code that makes this run, for the manifest: a restore checks out the same
# (docs/runbooks/restore-new-machine.md). Only reads. The timer runs as root on a
# checkout of another user, which git refuses without safe.directory (given for these
# calls only); --no-optional-locks: else 'status' can write a root-owned index.
# What cannot be said is "unknown", and the backup goes on.
COMMIT=unknown
CHANGED=unknown     # do tracked files differ from COMMIT: yes, no or unknown
APPLIED=""          # what update.sh last applied, when that is not COMMIT
read_commit() {
    local root head status state=${UPDATE_STATE_FILE:-$SCRIPT_DIR/.last-applied-commit} applied=""
    root=$(cd "$REPO_ROOT" && pwd -P) || return 0    # git compares the real path
    git_here() {
        timeout 60 git -c safe.directory="$root" -c core.fsmonitor=false --no-optional-locks \
            -C "$root" "$@" 2>/dev/null
    }
    # without its own .git, git would answer for a repository further up
    if [ -e "$root/.git" ] && head=$(git_here rev-parse --verify HEAD); then
        COMMIT=$head
        if status=$(git_here status --porcelain --untracked-files=no); then
            if [ -n "$status" ]; then CHANGED=yes; else CHANGED=no; fi
        fi
    fi
    if [ -f "$state" ] && [ -r "$state" ]; then
        read -r applied < "$state" || true
    fi
    if [[ "$applied" =~ ^[0-9a-f]{40,64}$ && "$applied" != "$COMMIT" ]]; then APPLIED=$applied; fi
}
read_commit

# MANIFEST.txt is what the loadout-manager API reads to tell a good run from a
# bad one: no manifest = "incomplete", a "## FAILED" section (one name per
# line) = "fail". It is written on every exit path past this point.
manifest="$BACKUP_DIR/MANIFEST.txt"
MANIFEST_WRITTEN=0
manifest_body() {
    {
        echo "# Backup Manifest"
        echo "Date: $(date)"
        echo "Mode: $BACKUP_MODE"
        echo "Commit: $COMMIT"
        echo "Tracked files changed: $CHANGED"
        if [ -n "$APPLIED" ]; then echo "Last applied commit: $APPLIED"; fi
        echo ""
        echo "## Files"
        # Said aloud, because `set -e` is off in the $(...) this runs in
        (cd "$BACKUP_DIR" && ls -lh | awk 'NR>1 && $9 != "MANIFEST.txt" {printf "%s  %s\n", $5, $9}') || return 1
        if [ "${#COPIES[@]}" -gt 0 ]; then
            echo ""
            echo "## Volume copies"
            echo "# Several Docker volumes matched one name, so each was archived separately. Restore into"
            echo "# the volume the service mounts now, after checking which copy holds the data you want:"
            echo "#   docker inspect <container> --format '{{range .Mounts}}{{.Name}} -> {{.Destination}}{{println}}{{end}}'"
            echo "# Use the volume steps under Restore Instructions, with <file> = <name>.<volume>."
            printf '%s\n' "${COPIES[@]}"
        fi
        if [ "${#SKIPPED[@]}" -gt 0 ] || [ -n "$DATASETS_PENDING" ]; then
            echo ""
            echo "## Skipped (not a failure)"
            if [ "${#SKIPPED[@]}" -gt 0 ]; then printf '%s\n' "${SKIPPED[@]}"; fi
            if [ -n "$DATASETS_PENDING" ]; then echo "$DATASETS_PENDING"; fi
        fi
        if [ "${#WARNINGS[@]}" -gt 0 ]; then
            echo ""
            echo "## Warnings (not a failure)"
            printf '%s\n' "${WARNINGS[@]}"
        fi
        if [ "${#FAILED[@]}" -gt 0 ]; then
            echo ""
            echo "## FAILED"
            printf '%s\n' "${FAILED[@]}"
        fi
        if [ "${#NOT_REACHED[@]}" -gt 0 ]; then
            echo ""
            echo "## Not reached (the run stopped before these, so they are NOT in it)"
            printf '%s\n' "${NOT_REACHED[@]}"
        fi
        echo ""
        echo "## Secrets"
        if [ -f "$BACKUP_DIR/docker-env" ]; then
            echo "# docker-env is a copy of docker/.env (Authentik secret key, DB passwords). It is"
            echo "# mode 600 inside this owner-only (700) run directory and is NOT uploaded to MinIO."
            echo "# Restore docker-env to <repo>/docker/.env: this REPLACES the content of the current"
            echo "# .env with the backed-up one. A password rotated after this backup is only in the"
            echo "# current .env, so the first command saves it (mode 600, skipped if there is no .env)."
            echo "# The cp writes into the existing file (the loadout manager bind-mounts it), makes it"
            echo "# mode 600 and gives it to the owner of <repo>/docker (run from a root shell):"
            echo "[ ! -f <repo>/docker/.env ] || install -m 600 <repo>/docker/.env <repo>/docker/.env.bak-before-restore-\$(date +%Y%m%d-%H%M%S)"
            echo "cp docker-env <repo>/docker/.env && chmod 600 <repo>/docker/.env && chown --reference=<repo>/docker <repo>/docker/.env"
        else
            echo "# This backup has no copy of docker/.env: $NO_ENV_COPY."
        fi
        echo "# The archives (n8n, authentik, databases) hold credentials. Treat the whole"
        echo "# run as secret: do not copy it to shared or unencrypted storage."
        echo ""
        # The API and health checks (loadout-manager/api/backup.py) count a run as a
        # success only with this exact heading, else as incomplete. So while the
        # datasets or a MinIO copy are owed it is worded differently: a run killed
        # outright then (power loss, OOM, SIGKILL) never reads as a success.
        if [ -n "$DATASETS_PENDING" ] || [ "$DATASETS_STEP" = "upload" ]; then
            echo "## Restore steps (run NOT finished: the datasets are still owed)"
        elif [ "$MINIO_STEP" = "files" ]; then
            echo "## Restore steps (run NOT finished: the MinIO copy is still owed)"
        else
            echo "## Restore Instructions"
        fi
        # The order of docs/runbooks/restore-new-machine.md, for more than one archive
        echo "# To restore one volume or directory, go to its step below. This is the order for"
        echo "# restoring EVERYTHING in this run; <repo>/docs/runbooks/restore-new-machine.md (the guide)"
        echo "# has it in detail. To restore only some parts, keep the order, but do only what is"
        echo "# about those parts: leave the rest as it is, docker/.env and the other databases too."
        echo "#   1. docker-env (see Secrets above), before any container starts: the data was made"
        echo "#      with the passwords in it."
        echo "#   2. Stop all containers."
        echo "#   3. The volumes, but not postgres and dify-db if this run has their dumps."
        echo "#   4. The directories under $DATA_ROOT: bind-mounted dirs, datasets, models, checkpoints."
        echo "#      Then, before anything starts, rename what came back with them and must not be used:"
        echo "#      with authentik: authentik/redis (old sessions), and authentik/postgres if you load"
        echo "#      authentik-db-dump (it needs an empty one); with loadout-manager: its state.json and"
        echo "#      schedule.json (else the old loadout starts on the GPUs)."
        echo "#   5. Start only the databases whose dump you load (postgres, authentik-postgres, dify-db),"
        echo "#      each with an empty volume or directory, and load the dumps with the commands below."
        echo "#      Step 8 of the guide has the start commands, and the ones for a password that does"
        echo "#      not match docker/.env afterwards (also after restoring a database's volume or"
        echo "#      directory while keeping a newer docker/.env)."
        echo "#   6. Start the other services. When the models are there, put schedule.json back and"
        echo "#      restart loadout-manager. Compare project-configs with <repo>/configs last, and copy"
        echo "#      back only what you need: it can be older than the code."
        echo "#"
        echo "# Work from a root shell (sudo -i): the run directory of a nightly backup is root-owned"
        echo "# (mode 700), and tar -p restores the archived owners and modes. Run every restore"
        echo "# command below from inside this backup directory (the one that holds MANIFEST.txt):"
        echo "# they mount \$(pwd) as /source. <file> is the archive name without .tar.gz (without"
        echo "# .sql.gz for a dump), as listed under Files."
        echo "# First check that the archive reads to the end (no output and exit 0 = good):"
        echo "#   tar tzf <file>.tar.gz >/dev/null"
        echo "# Restore into an EMPTY volume or directory, with the containers that use it stopped:"
        echo "# tar adds files and deletes none, so files newer than the backup would stay mixed in"
        echo "# (for a database, a corrupt mix). Never delete the only copy of the current data: MOVE it"
        echo "# aside (rename it; a volume is copied, below) and keep it until the restore is checked."
        echo "# recent-checkpoints is the exception: see its step at the end."
        # As docs/troubleshooting-runbook.md, "Docker Volume Corruption": copy, remove,
        # create, unpack. 'docker volume create' succeeds for a volume that exists, so on
        # its own it would unpack over the data in it. Each command is one line without
        # variables. The last one deletes, so it checks again for itself that the archive
        # reads (wrong directory or name) and that there is a copy of what it deletes.
        echo "# To restore a volume (name is the real Docker volume, see 'docker volume ls'):"
        echo "# run these five one at a time, and stop when one fails. First list the containers"
        echo "# that use the volume, and note their names: the last command removes them:"
        echo "docker ps -a --filter volume=<volume-name>"
        echo "# Stop them:"
        echo "docker ps -q --filter volume=<volume-name> | xargs -r docker stop"
        echo "# Copy what the volume holds now to a file beside this backup directory. Go on only if"
        echo "# it says 'copied'. If it says 'no such volume', go on only if there should be none"
        echo "# (a new machine): else the name is wrong. A .partial file left there is a failed copy:"
        echo "docker volume ls >/dev/null && if docker volume inspect <volume-name> >/dev/null; then docker run --rm -v <volume-name>:/source:ro -v \"\$(dirname \"\$(pwd)\")\":/copy alpine sh -c 'umask 077; f=/copy/before-restore-<volume-name>-\$(date +%Y%m%d-%H%M%S).tar.gz; tar czf \"\$f.partial\" -C /source . && mv \"\$f.partial\" \"\$f\"' && echo copied; else echo 'no such volume'; fi"
        echo "# Check the archive. Go on only if it says 'readable':"
        echo "docker run --rm -v \"\$(pwd)\":/source:ro alpine tar tzf /source/<file>.tar.gz >/dev/null && echo readable"
        echo "# DANGER: this DELETES the volume and the stopped containers that use it, then fills a"
        echo "# new, empty volume from the archive. It stops before that if there is no copy from the"
        echo "# last 24 hours. It is done only if it says 'restored':"
        echo "docker run --rm -v \"\$(pwd)\":/source:ro alpine tar tzf /source/<file>.tar.gz >/dev/null && { ! docker volume inspect <volume-name> >/dev/null 2>&1 || find \"\$(dirname \"\$(pwd)\")\" -maxdepth 1 -name 'before-restore-<volume-name>-[0-9]*.tar.gz' -mmin -1440 | grep . || { echo 'STOP: no copy of <volume-name> from the last 24 hours. Nothing was changed'; false; }; } && docker ps -aq --filter volume=<volume-name> | xargs -r docker rm && { ! docker volume inspect <volume-name> >/dev/null 2>&1 || docker volume rm <volume-name>; } && docker volume create <volume-name> && docker run --rm -v <volume-name>:/target -v \"\$(pwd)\":/source:ro alpine tar xzf /source/<file>.tar.gz -C /target && echo restored"
        echo "# Then start the services again from <repo>: 'Docker Volume Corruption' in"
        echo "# <repo>/docs/troubleshooting-runbook.md, step 5. The before-restore file can hold"
        echo "# credentials, and nothing deletes it: do that yourself once the restore is checked."
        echo "# To go back to it, run these commands from its directory, with its name"
        echo "# without .tar.gz as <file>."
        echo ""
        echo "# To restore a bind-mounted dir (n8n, authentik, minio, loadout-manager,"
        echo "# n8n-files, caddy, notebooks; stop the containers first; the minio archive excludes the backups and models buckets):"
        echo "#   mv \"$DATA_ROOT/<dir>\" \"$DATA_ROOT/<dir>.before-restore\""
        echo "docker run --rm -v \"$DATA_ROOT/<dir>\":/target -v \"\$(pwd)\":/source alpine tar xzf /source/<file>.tar.gz -C /target"
        echo "# For minio, then move the backups and models buckets back from <dir>.before-restore."
        echo "# openhands-state is the exception: its <dir> is openhands/state."
        echo "# caddy-config is the Docker volume ai-caddy_caddy-config (Caddy's autosave.json; optional)."
        echo "# caddy, caddy-config, minio and the qdrant-data volume belong to non-root users (#68); an archive from"
        echo "# before that restores root-owned files. Start those three again WITHOUT --no-deps, so"
        echo "# their <service>-init-permissions container hands the files back first:"
        echo "#   docker compose --env-file <repo>/docker/.env -f <repo>/docker/compose.caddy.yml up -d caddy"
        echo "#   docker compose --env-file <repo>/docker/.env -f <repo>/docker/compose.storage.yml up -d minio qdrant"
        echo ""
        if [ -f "$BACKUP_DIR/datasets.tar.gz" ]; then
            echo "# To restore the datasets (first stop the containers that mount them: label-studio,"
            echo "# jupyterlab, kohya, axolotl, unsloth, mcp-filesystem, loadout-manager):"
            echo "docker run --rm -v \"$DATA_ROOT/datasets\":/target -v \"\$(pwd)\":/source alpine tar xzf /source/datasets.tar.gz -C /target"
            echo ""
        fi
        echo "# A database is restored EITHER from its dump (below) OR from its data directory (the"
        echo "# bind-mounted dir or volume above), never both: the dump goes into a fresh, empty one"
        echo "# (how to empty a volume: 'PostgreSQL volumes' in <repo>/docs/troubleshooting-runbook.md)."
        echo "# To restore a PostgreSQL dump into a fresh, running container: the first command checks"
        echo "# that the dump is complete (it prints the line; no output = cut off, do not restore it,"
        echo "# psql would restore part of it without failing):"
        echo "gunzip -c <file>.sql.gz | tail -n 20 | grep 'database cluster dump complete'"
        echo "# The second loads it, but only while no database of that server has tables: over existing"
        echo "# data, psql would double rows and keep changed ones, and still end without an error. A"
        echo "# database that is not there yet is created by the load."
        # One database is not enough: the dump loads into every database it holds. One line,
        # so that no part is left out.
        # shellcheck disable=SC2028  # the \n stays in the printed command
        echo "busy=; if dbs=\$(docker exec <container> psql -U <user> -d postgres -Atc \"select datname from pg_database where datallowconn order by datname\") && [ -n \"\$dbs\" ] && busy=\$(printf '%s\n' \"\$dbs\" | while IFS= read -r db; do [ \"\$(docker exec -e PGDATABASE=\"\$db\" <container> psql -U <user> -Atc \"select count(*) from pg_tables where schemaname not in ('pg_catalog','information_schema')\")\" = 0 ] || printf ' %s' \"\$db\"; done) && [ -z \"\$busy\" ]; then gunzip -c <file>.sql.gz | docker exec -i <container> psql -U <user> -d postgres; else echo \"STOP: nothing was loaded. <container> cannot be asked, or has databases with tables, or that cannot be read\${busy:+:\$busy}\"; fi"
        echo "# <file> <container> <user>: postgres-dump postgres admin, dify-db-dump dify-db dify,"
        echo "# authentik-db-dump authentik-postgres authentik."
        echo "# Restore before the services that use the database start (they would create their tables"
        echo "# first). Errors that a role or database \"already exists\" are expected (the container's"
        echo "# init made them); others are not."
        echo ""
        echo "# To restore a host directory (project-configs, lora-adapters, vllm-models): the archive"
        echo "# holds the directory itself (configs/, loras/, vllm/), so move the current one aside and"
        echo "# extract the archive into the PARENT: project-configs -> <repo>,"
        echo "# lora-adapters -> $DATA_ROOT/models/comfyui, vllm-models -> $DATA_ROOT/models"
        echo "# Move <repo>/configs aside to a place OUTSIDE the repo (it holds secrets, and git does"
        echo "# not ignore a moved copy inside the checkout), e.g. mv <repo>/configs /root/configs.before-restore"
        echo "tar xpzf <file>.tar.gz -C <parent-directory>"
        echo "# recent-checkpoints is NOT a full copy: of $DATA_ROOT/checkpoints it holds the"
        echo "# files changed in the 7 days before the backup, the folders they are in, and the links"
        echo "# and empty folders. Leave the current checkpoints directory in place (do not move or"
        echo "# remove it, or every older checkpoint is lost) and extract over it: files and links"
        echo "# with the same path are overwritten by their backed-up version, and folders get the"
        echo "# backed-up owner and mode. Members are full paths without the leading /"
        echo "# (${DATA_ROOT#/}/checkpoints/...). P: also when that directory is a symlink (tar refuses"
        echo "# to write through one without it). --keep-directory-symlink: a folder in it that is"
        echo "# now a symlink stays one."
        echo "tar --keep-directory-symlink -xpPzf recent-checkpoints.tar.gz -C /"
    }
}

# In one piece: on a full disk every line of its own would fail with a message of its
# own. What did get written is removed, as the first half could pass for a good run.
write_manifest() {
    local body free
    if ! body=$(manifest_body); then
        log_error "Could not list the files of this run for MANIFEST.txt"
        return 1
    fi
    if ! printf '%s\n' "$body" 2>/dev/null > "$manifest"; then
        rm -f "$manifest" || true
        free=$(free_mb)
        if [ "${free:-1}" -eq 0 ]; then
            log_error "The backup disk is full ($BACKUP_ROOT): could not write MANIFEST.txt"
        else
            log_error "Could not write $manifest (${free:-?} MB free on that disk)"
        fi
        return 1
    fi
    MANIFEST_WRITTEN=1
}

# Replace a manifest that is already in place, and only by a complete one. The
# MinIO and datasets steps need this: a disk that is full by then must not cost the
# core backup its manifest, as writing over the file would.
update_manifest() {
    local tmp="$BACKUP_DIR/.MANIFEST.txt.new" body
    if body=$(manifest_body) && printf '%s\n' "$body" > "$tmp" && mv -f "$tmp" "$manifest"; then
        return 0
    fi
    rm -f "$tmp" || true
    log_error "Could not update $manifest; it still describes the run as it was before the last step"
    return 1
}

# The script stopped (timeout, Ctrl-C, an unexpected error) after the manifest was
# written, with a MinIO copy or the datasets still owed. The core backup and its
# manifest stay; what was not finished is marked FAILED. Nothing is removed from
# MinIO: a cut-off upload never becomes an object (MC_PIPE_SH), so one that is
# there is complete, also when the signal only reached this script and the upload
# went on to its end.
abort_unfinished_run() {
    local names=() name
    if [ -n "$MINIO_STEP" ]; then names+=(minio-sync); fi
    if [ "$DATASETS_STEP" = "upload" ] || [ "$DATASETS_STEP" = "report" ]; then
        names+=(datasets-minio-sync)
    elif [ -n "$DATASETS_PENDING$DATASETS_STEP" ]; then
        rm -f "$BACKUP_DIR/datasets.tar.gz.partial"
        names+=(datasets)
    fi
    MINIO_STEP=""
    DATASETS_PENDING=""
    DATASETS_STEP=""
    for name in "${names[@]}"; do
        log_error "backup.sh stopped before it finished ($name marked FAILED)"
        [[ " ${FAILED[*]} " == *" $name "* ]] || FAILED+=("$name")
    done
    update_manifest || true
}

# Is the source the run is at not in this run, while nothing says so yet? It counts as
# there only with its file under the final name, so stopping between two copies of one
# source (<name>.<volume>.tar.gz) marks that source as FAILED.
current_is_missing() {
    [ -n "$CURRENT" ] || return 1
    [[ " ${FAILED[*]} " != *" $CURRENT "* ]] || return 1
    ! grep -q "^SKIPPED $CURRENT:" <<< "$(printf '%s\n' "${SKIPPED[@]}")" || return 1
    [ ! -e "$BACKUP_DIR/$CURRENT" ] && [ ! -e "$BACKUP_DIR/$CURRENT.tar.gz" ] && [ ! -e "$BACKUP_DIR/$CURRENT.sql.gz" ]
}

# Fill NOT_REACHED with the sources after the one the run is at. With the test hook
# BACKUP_ONLY_VOLUMES the names are others, and nothing is listed.
set_not_reached() {
    local name found=""
    [ -z "${BACKUP_ONLY_VOLUMES:-}" ] || return 0
    if [ -z "$CURRENT" ]; then found=1; fi
    for name in "${SOURCES[@]}"; do
        if [ -n "$found" ]; then
            case "$name" in
                prometheus) [ "${BACKUP_PROMETHEUS:-}" = "1" ] || continue ;;
                datasets) [ "$BACKUP_MODE" = datasets ] || name="datasets (if BACKUP_INCLUDE_DATASETS is on)" ;;
            esac
            NOT_REACHED+=("$name")
        elif [ "$name" = "$CURRENT" ]; then
            found=1
        fi
    done
}

# If anything aborts the script from here on (an unexpected error under set -e,
# SIGTERM from systemd, Ctrl-C), remove the archive that was being written and
# still leave a MANIFEST.txt marking the run FAILED, so a partial run never
# looks like a good backup and retention never runs. Once the manifest is written,
# only the MinIO copy and the datasets of mode 'all' can still be left undone.
IN_PROGRESS=""
CURRENT=""              # the source this run is at, as named in SOURCES
CHECKPOINTS_TMP=""
ERR_LINE=""
on_exit() {
    local rc=$?
    # Nothing may stop the cleanup: not a second signal, and not a log line that cannot
    # be written (Ctrl-C ends the `tee` behind this script too, a hang-up the terminal).
    set +e
    trap '' INT TERM HUP PIPE
    trap - EXIT
    if [ -n "$ARCHIVE_CONTAINER" ]; then
        log_error "backup.sh is stopping: ending the archive that is being written ($(basename "$IN_PROGRESS" .tar.gz.partial))"
        stop_archive
    fi
    if [ -n "$CHECKPOINTS_TMP" ]; then
        # stopped while archiving the checkpoints: show what find and tar said
        cat "$CHECKPOINTS_TMP/find.err" "$CHECKPOINTS_TMP/tar.err" >&2 2>/dev/null || true
        rm -rf "${CHECKPOINTS_TMP:?}"
    fi
    if [ "$MANIFEST_WRITTEN" -eq 0 ]; then
        [ "$rc" -eq 0 ] && rc=1
        log_error "backup.sh aborted (exit $rc${ERR_LINE:+, near line $ERR_LINE}); marking this run FAILED"
        FAILED+=("aborted")
        if [ -n "$IN_PROGRESS" ]; then
            rm -f "$IN_PROGRESS"
        fi
        if current_is_missing; then FAILED+=("$CURRENT"); fi
        set_not_reached
        write_manifest || log_error "This run has no manifest, so it does not count as a backup"
        warn_if_disk_low || true
    elif [ -n "$MINIO_STEP$DATASETS_PENDING$DATASETS_STEP" ]; then
        [ "$rc" -eq 0 ] && rc=1
        abort_unfinished_run
    fi
    exit "$rc"
}
trap 'ERR_LINE=$LINENO' ERR
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

log_step "=== AI Workstation Backup ==="
log_step "Backup directory: $BACKUP_DIR"
log_step "Backup mode: $BACKUP_MODE"
echo ""

# Verify a freshly written archive is a readable gzip stream; drop it if not,
# so a truncated file (disk full, killed tar) never looks like a good backup.
# The optional third argument is the name a good archive is then renamed to.
finish_archive() {
    local file=$1
    local name=$2
    local dest=${3:-}
    local size err

    if ! err=$(gzip -t "$file" 2>&1); then
        log_error "Archive failed integrity check: $name"
        if [ -n "$err" ]; then echo "$err" >&2; fi
        rm -f "$file"
        IN_PROGRESS=""
        FAILED+=("$name")
        return 0
    fi
    if [ -n "$dest" ]; then
        if ! mv -f "$file" "$dest"; then
            log_error "Could not give the archive its final name: $name"
            rm -f "$file"
            IN_PROGRESS=""
            FAILED+=("$name")
            return 0
        fi
        file=$dest
    fi
    IN_PROGRESS=""

    size=$(du -sh "$file" | cut -f1)
    log_step "  → $(basename "$file") ($size)"
    CREATED=$((CREATED + 1))
}

# Resolve a compose volume to its real Docker name. Compose prefixes volumes
# with the project name (e.g. open-webui-data -> ai-webui_open-webui-data), so
# fall back to a unique "<project>_<name>" match. Several matches (leftovers
# from an older project name, e.g. docker_postgres-data) are narrowed to the
# ones a container, running or stopped, actually mounts.
# Prints the name; returns 1 if absent, 2 if ambiguous (several mounted
# volumes), 3 if several match and none is mounted (stale leftovers: the
# caller skips the source, it is not an error).
resolve_volume() {
    local base=$1
    local matches

    if docker volume inspect "$base" &>/dev/null; then
        echo "$base"
        return 0
    fi

    matches=$(docker volume ls -q | grep -E -- "_${base}\$" || true)
    if [ -z "$matches" ]; then
        return 1
    fi
    if [ "$(printf '%s\n' "$matches" | wc -l)" -gt 1 ]; then
        local m in_use=""
        for m in $matches; do
            if [ -n "$(docker ps -aq --filter "volume=$m")" ]; then
                in_use+="$m"$'\n'
            fi
        done
        matches=${in_use%$'\n'}
        if [ -z "$matches" ]; then
            return 3
        fi
        if [ "$(printf '%s\n' "$matches" | wc -l)" -gt 1 ]; then
            return 2
        fi
    fi
    echo "$matches"
}

# Tar a Docker volume or an absolute host path from inside a root container
# (bind-mounted service data such as /data/authentik/postgres is not readable
# by the invoking user). The container reads the source as root but must not
# leave a root-owned archive behind: the invoking user could not delete it when
# retention prunes the run directory. So it writes the archive with mode 600
# (the host's umask 077 does not reach inside the container) and chowns it to
# HOST_UID:HOST_GID, which are this script's invoker.
# Extra arguments after the archive name are passed to tar (e.g. --exclude).
TAR_IN_CONTAINER_SH='umask 077 && f=$1 && shift && tar czf "/backup/$f" "$@" -C /source . && chown "$HOST_UID:$HOST_GID" "/backup/$f"'

# docker runs in the background, because bash handles a signal at once only while it
# waits: a foreground `docker run` would hold back Ctrl-C and TERM until the archive is
# done (the shell in the container ignores them). The archive has a .partial name until
# it is complete, so not even SIGKILL leaves a half file that looks like the archive.
ARCHIVE_CONTAINER=""    # the container that is writing an archive, for stop_archive
ARCHIVE_PID=""          # and its docker client
tar_in_container() {
    local source=$1
    local name=$2
    shift 2
    local file="$BACKUP_DIR/${name}.tar.gz"
    local partial="$file.partial"
    local rc=0

    log_step "Backing up: $name..."
    IN_PROGRESS=$partial
    ARCHIVE_PID=""
    ARCHIVE_CONTAINER="ai-backup-${name//[^a-zA-Z0-9_.-]/-}-$DATE-$$"
    docker run --rm --name "$ARCHIVE_CONTAINER" \
        -e "HOST_UID=$(id -u)" -e "HOST_GID=$(id -g)" \
        -v "$source":/source:ro \
        -v "$BACKUP_DIR":/backup \
        alpine sh -c "$TAR_IN_CONTAINER_SH" sh "${name}.tar.gz.partial" "$@" &
    ARCHIVE_PID=$!
    wait "$ARCHIVE_PID" || rc=$?
    if [ "$rc" -ne 0 ]; then
        # Usually gone already; not when only the docker client died
        timeout -k 5 30 docker rm -f "$ARCHIVE_CONTAINER" >/dev/null 2>&1 || true
    fi
    ARCHIVE_CONTAINER=""
    if [ "$rc" -ne 0 ]; then
        log_error "Failed to backup: $name"
        rm -f "$partial"
        IN_PROGRESS=""
        FAILED+=("$name")
        return 0
    fi

    finish_archive "$partial" "$name" "$file"
}

# End the container that is writing an archive, when the script stops. It runs under
# dockerd and would go on filling the disk. Its client goes first: it could still be
# about to start the container.
stop_archive() {
    local pid=${ARCHIVE_PID:-${!:-}}    # empty: stopped just before it was set
    [ -n "$ARCHIVE_CONTAINER" ] || return 0
    if [ -n "$pid" ]; then
        kill -KILL "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    fi
    timeout -k 5 30 docker rm -f "$ARCHIVE_CONTAINER" >/dev/null 2>&1 \
        || log_error "Could not end the container $ARCHIVE_CONTAINER; if it is still there: docker rm -f $ARCHIVE_CONTAINER"
    ARCHIVE_CONTAINER=""
}

# Does a container with exactly this name exist, in any state? An interrupted recreate
# leaves it renamed to <hash>_<name>, which counts too. The list is
# captured first (not `docker ps | grep -q`, which can die of SIGPIPE under
# pipefail). Returns 0 yes, 1 no, 2 when docker cannot say.
container_exists_any() {
    local names
    names=$(docker ps -a --format '{{.Names}}') || return 2
    grep -Exq -- "([0-9a-f]{12}_)?$1" <<< "$names"
}

# Every volume that is <base> itself or "<project>_<base>", one per line.
matching_volumes() {
    docker volume ls -q | grep -E -- "^(.*_)?$1\$" || true
}

# Archive every volume matching <base> as <name>.<volume>.tar.gz, and record in
# the manifest which file holds which volume. Used where picking one of several
# copies would be a guess.
backup_volume_copies() {
    local base=$1
    local name=$2
    local v state

    log_warn "Several volumes match $base: archiving each one (docker volume ls | grep $base)"
    for v in $(matching_volumes "$base"); do
        state="not mounted"
        if [ -n "$(docker ps -aq --filter "volume=$v")" ]; then state="mounted by a container"; fi
        tar_in_container "$v" "$name.$v"
        if [ -f "$BACKUP_DIR/$name.$v.tar.gz" ]; then
            COPIES+=("$name.$v.tar.gz <- volume $v ($state)")
        fi
    done
}

# Is <service> an optional service (OPTIONAL_SERVICES) that the host opted out of?
# Only those: DISABLED_SERVICES does not turn off a service that cannot be left out.
optional_service_disabled() {
    [[ " $OPTIONAL_SERVICES " == *" $1 "* ]] && service_disabled "$1"
}

# The volume of a service the host opted out of (DISABLED_SERVICES, #24). It may
# still hold data (Label Studio's two leftover volumes, #45), so whatever exists is
# archived: one volume as <name>.tar.gz, several as <name>.<volume>.tar.gz each
# (listed under "## Volume copies"), without guessing which one was live. Nothing
# here fails the run: the service is off on purpose, so no volume at all is a skip,
# and so is an archive that cannot be made (it is named under "## Skipped", and the
# log says why). Nothing is deleted.
backup_disabled_volume() {
    local vol=$1
    local name=$2
    local owner=$3
    local count failed_before entry

    count=$(matching_volumes "$vol" | wc -l)
    if [ "$count" -eq 0 ]; then
        log_warn "$owner is in DISABLED_SERVICES and no volume matches $vol (skipping)"
        SKIPPED+=("SKIPPED $name: $owner is disabled (DISABLED_SERVICES) and has no volume")
        return 0
    fi
    log_step "$owner is in DISABLED_SERVICES: archiving the data left in its volume; this cannot fail the run"
    failed_before=${#FAILED[@]}
    if [ "$count" -gt 1 ]; then
        backup_volume_copies "$vol" "$name"
    else
        tar_in_container "$(matching_volumes "$vol")" "$name"
    fi
    if [ "${#FAILED[@]}" -gt "$failed_before" ]; then
        for entry in "${FAILED[@]:$failed_before}"; do
            log_warn "Could not archive $entry; $owner is disabled, so this is not counted as a failure"
            SKIPPED+=("SKIPPED $entry: could not be archived (see the log); $owner is disabled (DISABLED_SERVICES), so this is not a failure")
        done
        FAILED=("${FAILED[@]:0:$failed_before}")
    fi
}

# Function to backup Docker volume. The optional third argument "optional"
# marks data that may legitimately not exist or can be regenerated (metrics,
# dashboards, Dify, which is not always deployed). Such a source is SKIPPED when
# no volume matches at all, or when several leftover volumes match and none is
# mounted. Two variants of "core" never guess between copies (#381, #382):
# "keep-stale" archives every copy when none is mounted (still a FAILURE if the
# owner container exists, because then the live data may be in none of them),
# and "keep-all" archives every copy whenever there is more than one, mounted or
# not. For everything else ("core") both states are a FAILURE: the live
# volume cannot be identified (typically after a `docker compose down` with a
# duplicate left from an older project name), or it is gone (renamed, removed),
# so the run must not report success for a backup that is missing e.g. the
# vector DB. The gone case is only a failure when the service is deployed: the
# fourth argument is the container that owns the volume, and when no container
# of that name exists (in any state) nothing was ever created for it, so the
# source is SKIPPED with that reason. If docker cannot say, it is a failure.
backup_volume() {
    local vol=$1
    local name=$2
    local kind=${3:-core}
    local owner=${4:-}
    local resolved rc=0 deployed=0

    CURRENT=$name
    if [ -n "$owner" ] && optional_service_disabled "$owner"; then
        backup_disabled_volume "$vol" "$name" "$owner"
        return 0
    fi
    if [ "$kind" = "keep-all" ] && [ "$(matching_volumes "$vol" | wc -l)" -gt 1 ]; then
        backup_volume_copies "$vol" "$name"
        return 0
    fi

    resolved=$(resolve_volume "$vol") || rc=$?
    if [ "$rc" -eq 1 ]; then
        if [ "$kind" = "optional" ]; then
            log_warn "Volume not found: $vol (skipping)"
            SKIPPED+=("SKIPPED $name: volume not found")
            return 0
        fi
        if [ -n "$owner" ]; then
            container_exists_any "$owner" || deployed=$?
            if [ "$deployed" -eq 1 ]; then
                log_warn "Volume not found: $vol, and no container '$owner' exists: $name was never deployed on this host (skipping)"
                SKIPPED+=("SKIPPED $name: volume not found and container $owner never created (service not deployed)")
                return 0
            fi
        fi
        if [ "$deployed" -eq 2 ]; then
            log_error "Core volume not found: $vol, and docker could not say whether '$owner' is deployed, so $name is treated as NOT backed up."
        else
            log_error "Core volume not found: $vol, but its service is deployed${owner:+ (container $owner exists)}, so $name is NOT backed up. Was the volume renamed or removed? Check: docker volume ls | grep $vol"
        fi
        FAILED+=("$name")
        return 0
    elif [ "$rc" -eq 3 ]; then
        if [ "$kind" = "optional" ]; then
            log_warn "Several stale volumes match $vol and none is in use (skipping $name; regenerable data)"
            SKIPPED+=("SKIPPED $name: several stale volumes match, none in use")
        elif [ "$kind" = "keep-stale" ]; then
            backup_volume_copies "$vol" "$name"
            container_exists_any "$owner" || deployed=$?
            if [ "$deployed" -ne 1 ]; then
                log_error "None of the volumes matching $vol is mounted, but container '$owner' exists (or docker could not say), so the live data may not be among the copies ($name marked FAILED)"
                FAILED+=("$name")
            fi
        else
            log_error "Several volumes match $vol and none is mounted by a container, so the live one cannot be identified ($name NOT backed up). Start the stack, or remove the stale volume(s) (docker volume ls | grep $vol)"
            FAILED+=("$name")
        fi
        return 0
    elif [ "$rc" -ne 0 ]; then
        log_error "Volume name is ambiguous: $vol matches several volumes in use"
        FAILED+=("$name")
        return 0
    fi

    tar_in_container "$resolved" "$name"
}

# note_not_archived <dir under DATA_ROOT> <name> [<text>] [<subdir>]: list a folder that
# this run does not archive as skipped when it holds files outside <subdir> (which is
# archived). One that cannot be read in full is listed too.
note_not_archived() {
    local dir="$DATA_ROOT/$1" found
    local text=${3:-"is not part of the backup; copy it yourself if you need it"}
    local except="./${4:-}" link
    if link=$(broken_link "$dir"); then
        log_warn "$dir $text ($link)"
        SKIPPED+=("SKIPPED $2: $dir $text ($link)")
        return 0
    fi
    [ -d "$dir" ] || return 0
    # From inside the folder: -path takes a pattern, and $dir may hold [ or \.
    # Without a <subdir>, "./" is a path that find never prints.
    if found=$(cd -- "$dir" >/dev/null 2>&1 && find . -path "$except" -prune -o ! -type d -print -quit 2>/dev/null) \
        && [ -z "$found" ]; then
        return 0
    fi
    log_warn "$dir $text"
    SKIPPED+=("SKIPPED $2: $dir $text")
}

# Function to backup a bind-mounted service directory (read as root). Extra
# args are passed to tar inside the container (e.g. --exclude).
backup_service_dir() {
    local source=$1
    local name=$2
    shift 2

    CURRENT=$name
    ! leads_nowhere "$source" "$name" || return 0
    if [ ! -d "$source" ]; then
        log_warn "Directory not found: $source (skipping)"
        SKIPPED+=("SKIPPED $name: $source not present")
        return 0
    fi

    tar_in_container "$source" "$name" "$@"
}

# broken_link <path>: true when <path>, or a folder above it, is a symlink whose target
# cannot be reached (a disk that is not mounted, say). Prints which one, and where it leads.
broken_link() {
    local p=$1
    while :; do
        while [[ "$p" == ?*/ ]]; do p=${p%/}; done     # -L follows a link with a / after it
        if [ -L "$p" ] && [ ! -e "$p" ]; then
            printf '%s is a symlink to %s, which is not there or not readable' "$p" "$(readlink -- "$p")"
            return 0
        fi
        case "$p" in
            /|.|"") return 1 ;;
        esac
        p=$(dirname -- "$p")
    done
}

# leads_nowhere <path> <name>: true for a source behind a broken link. That is a
# failure, not an absent folder: there was data. With a failure no old run is removed.
leads_nowhere() {
    local link
    link=$(broken_link "$1") || return 1
    log_error "Failed to backup $2: $link. Mount the disk, or remove the link if the data is gone for good"
    if [ -e /.dockerenv ]; then     # the UI's helper container, which mounts only DATA_ROOT
        log_error "A backup started from the UI sees only what is under $DATA_ROOT: if the link leads elsewhere, run scripts/backup.sh on the host"
    fi
    FAILED+=("$2")
}

# Function to backup directory (extra args are passed to tar, e.g. --exclude)
backup_directory() {
    local source=$1
    local name=$2
    shift 2
    local file="$BACKUP_DIR/${name}.tar.gz"
    local rc=0 base from
    CURRENT=$name
    base=$(basename "$source")
    from=(-C "$(dirname "$source")" "$base")

    ! leads_nowhere "$source" "$name" || return 0
    if [ ! -d "$source" ]; then
        log_warn "Directory not found: $source (skipping)"
        SKIPPED+=("SKIPPED $name: $source not present")
        return 0
    fi
    # Of a symlink tar would store only the link: archive what it leads to, under
    # the same names (S: not in the targets of symlinks).
    if [ -L "$source" ]; then
        from=(--transform "s,^\\.,$base,S" -C "$source" .)
    fi

    log_step "Backing up directory: $name..."
    IN_PROGRESS=$file
    tar czf "$file" "$@" "${from[@]}" || rc=$?
    # tar exit 1 = "file changed as we read it": archive is usable
    if [ "$rc" -eq 1 ]; then
        log_warn "Files changed while archiving $name"
        WARNINGS+=("WARNING $name: files changed while being read (tar exit 1); their archived copy may be inconsistent")
    elif [ "$rc" -ne 0 ]; then
        log_error "Failed to backup directory: $name"
        rm -f "$file"
        IN_PROGRESS=""
        FAILED+=("$name")
        return 0
    fi

    finish_archive "$file" "$name"
}

# Recent training checkpoints: the files under $DATA_ROOT/checkpoints changed in
# the last 7 days, the folders they are in, and every link and empty folder there,
# so that owners, modes and links come back too. tar runs with --no-recursion: a
# listed folder brings none of its older files, a link only itself. A training job
# may write them, or rotate (remove or rename) old ones, while this runs. Neither
# fails the backup; both go to "## Warnings" in the manifest:
#   tar exit 1 ("file changed as we read it"): the archive is usable, as in
#     backup_directory, but that file's copy may be inconsistent.
#   a file find listed that tar no longer finds ("Cannot stat: No such file or
#     directory", tar exit 2; "File removed before we read it", exit 1): it is
#     not in the archive (it was removed, or renamed after it was listed).
# An exit other than 0 is accepted only with the messages that prove it was
# one of those (an exit with no messages, e.g. because the temporary
# filesystem was full, fails). Any other error, tar's "File shrank ...; padding
# with zeros" included, fails the source, and so does an archive that holds
# none of the recent files.

# with_parent_folders <top>: each path from stdin (NUL-ended), and once each the
# folders it is in below <top>. Never <top> itself or above: tar unpacks at /.
with_parent_folders() {
    local path LC_ALL=C
    local -A seen=()
    while IFS= read -r -d '' path; do
        printf '%s\0' "$path"
        path=${path%/*}
        while [[ "$path" == "$1"/* && -z "${seen[$path]:-}" ]]; do
            seen[$path]=1
            printf '%s\0' "$path"
            path=${path%/*}
        done
    done
}

backup_checkpoints() {
    local src="$DATA_ROOT/checkpoints" name=recent-checkpoints
    local file="$BACKUP_DIR/recent-checkpoints.tar.gz"
    local list members added find_err tar_err find_rc=0 tar_rc=0 list_rc=0 archived changed removed what=""
    local why=""

    if [ -d "$src" ]; then CURRENT=$name; fi    # without the folder it is not missing
    ! leads_nowhere "$src" "$name" || return 0
    [ -d "$src" ] || return 0
    # find -H: $src may be a symlink to another disk
    if [ -z "$(find -H "$src" -type f -mtime -7 -print -quit 2>/dev/null)" ]; then
        log_warn "No checkpoints modified in the last 7 days (skipping)"
        SKIPPED+=("SKIPPED $name: none modified in the last 7 days")
        return 0
    fi

    log_step "Backing up recent training checkpoints..."
    if ! CHECKPOINTS_TMP=$(mktemp -d); then
        CHECKPOINTS_TMP=""
        log_error "Failed to backup checkpoints: could not create a temporary directory"
        FAILED+=("$name")
        return 0
    fi
    list="$CHECKPOINTS_TMP/list"
    members="$CHECKPOINTS_TMP/members"
    added="$CHECKPOINTS_TMP/added"
    find_err="$CHECKPOINTS_TMP/find.err"
    tar_err="$CHECKPOINTS_TMP/tar.err"
    IN_PROGRESS=$file
    # C locale: the messages below are matched as text
    LC_ALL=C find -H "$src" -mindepth 1 \( -type f -mtime -7 -o -type l -o -type d -empty \) \
        -print0 > "$list" 2> "$find_err" || find_rc=$?
    # sorted, so that a folder comes before what is in it
    with_parent_folders "$src" < "$list" | LC_ALL=C sort -z -u > "$members" || list_rc=$?
    # -vv: a line for each member as it is added, starting with its type
    LC_ALL=C tar cvvzf "$file" --no-recursion --null -T "$members" > "$added" 2> "$tar_err" || tar_rc=$?
    cat "$find_err" "$tar_err" >&2

    # tar and find may print themselves with their path (e.g. /usr/bin/tar:)
    local re_gone=': Cannot stat: No such file or directory$'
    local re_removed=': File removed before we read it$'
    local re_changed=': file changed as we read it$'
    local re_find_gone='^[^ ]*find: .*: No such file or directory$'
    local re_leading='^[^ ]*tar: Removing leading .* from [a-z ]*$'
    local re_exiting='^[^ ]*tar: Exiting with failure status due to previous errors$'
    changed=$(grep -c -e "$re_changed" "$tar_err" || true)
    removed=$(grep -c -e "$re_gone" -e "$re_removed" "$tar_err" || true)
    archived=$(grep -c '^[-h]' "$added" || true)   # files, not folders or links

    if [ "$find_rc" -eq 1 ]; then
        # only "No such file or directory" (a directory rotated away while listed)
        if ! grep -q -e "$re_find_gone" "$find_err" ||
           grep -q -v -e "$re_find_gone" "$find_err"; then
            why="find exit 1 without only 'No such file or directory' messages"
        fi
    elif [ "$find_rc" -ne 0 ]; then
        why="find exit $find_rc"
    fi
    # The list is whole only if it ends with a NUL (a full disk cuts it off)
    if [ -z "$why" ] && [ -s "$list" ] && [ "$(tail -c 1 "$list" | tr '\0' 'z')" != z ]; then
        why="the file list was cut off"
    fi
    if [ -z "$why" ] && [ "$list_rc" -ne 0 ]; then
        why="could not list the folders of the files"
    fi
    if [ -z "$why" ]; then
        case "$tar_rc" in
            0|1) ;;
            2)
                if [ "$(grep -c -e "$re_gone" "$tar_err" || true)" -eq 0 ] ||
                   grep -q -v -e "$re_gone" -e "$re_removed" -e "$re_changed" \
                           -e "$re_leading" -e "$re_exiting" "$tar_err" ||
                   ! grep -q -e "$re_exiting" <<<"$(tail -n 1 "$tar_err")"; then
                    why="tar exit 2 not explained by files removed while it ran"
                fi ;;
            *) why="tar exit $tar_rc" ;;
        esac
    fi
    if [ -z "$why" ] && [ "$archived" -eq 0 ]; then
        why="no recent file is in the archive (moved or removed during the backup)"
    fi

    rm -rf "${CHECKPOINTS_TMP:?}"
    CHECKPOINTS_TMP=""

    if [ -n "$why" ]; then
        log_error "Failed to backup checkpoints: $why"
        rm -f "$file"
        IN_PROGRESS=""
        FAILED+=("$name")
        return 0
    fi

    if [ "$changed" -gt 0 ]; then
        what="$changed file(s) changed while being read, their archived copy may be inconsistent"
    elif [ "$tar_rc" -eq 1 ] && [ "$removed" -eq 0 ]; then
        what="files changed while being read (tar exit 1), their archived copy may be inconsistent"
    fi
    if [ "$removed" -gt 0 ]; then
        what="${what:+$what; }$removed file(s) removed or renamed after they were listed, not in the archive"
    fi
    if [ "$find_rc" -eq 1 ]; then
        what="${what:+$what; }a directory was removed or renamed while being listed, its files are not in the archive"
    fi
    if [ -n "$what" ]; then
        log_warn "Checkpoints changed during the backup: $what"
        WARNINGS+=("WARNING $name: $what")
    fi

    finish_archive "$file" "$name"
}

# Consistent logical dump of a running PostgreSQL container. A file-level copy
# of a live data directory is not guaranteed to be restorable on its own.
# A container that exists but is not running, or that docker cannot say anything about,
# is a FAILURE, so a run without this dump never removes older backups. Without a
# container (never deployed, or removed with `docker compose down`) the dump is SKIPPED.
# With the fourth argument "optional" (Dify, which is not always deployed) it is SKIPPED
# in all these cases.
backup_postgres() {
    local container=$1
    local pguser=$2
    local name=$3
    local kind=${4:-core}
    local file="$BACKUP_DIR/${name}.sql.gz"
    local running deployed=0 why

    CURRENT=$name
    running=$(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null) || running=""
    if [ "$running" != "true" ]; then
        if [ "$running" = "false" ]; then
            why="container $container not running"
        else
            container_exists_any "$container" || deployed=$?
            if [ "$deployed" -eq 1 ]; then
                log_warn "No container named '$container' (skipping SQL dump)"
                SKIPPED+=("SKIPPED $name: no container named $container")
                return 0
            fi
            why="docker could not say whether container $container is running"
        fi
        if [ "$kind" = "optional" ]; then
            log_warn "No SQL dump: $why (skipping)"
            SKIPPED+=("SKIPPED $name: $why")
        elif [ "$running" = "false" ]; then
            log_error "No SQL dump ($name marked FAILED): $why. Start it and run the backup again: docker start $container"
            FAILED+=("$name")
        else
            log_error "No SQL dump ($name marked FAILED): $why. Look at 'docker ps -a': an interrupted update can leave it renamed to <hash>_$container"
            FAILED+=("$name")
        fi
        return 0
    fi

    log_step "Dumping PostgreSQL: $container..."
    IN_PROGRESS=$file
    if ! docker exec "$container" pg_dumpall -U "$pguser" | gzip > "$file"; then
        log_error "Failed to dump PostgreSQL: $container"
        rm -f "$file"
        IN_PROGRESS=""
        FAILED+=("$name")
        return 0
    fi

    finish_archive "$file" "$name"
}

# Copy docker/.env to <dst>. It is rewritten in place, never renamed over (it is a
# single-file bind mount), by the host scripts (env_file_write) and by the loadout
# manager (set_env_values), so one read can catch part of a write. The copy is read
# into a temporary file and kept only if the source did not change meanwhile and no
# write is unfinished (env_file_pending); else it is tried again, as a running write
# takes moments. Returns 0 copied, 1 could not copy, 2 unfinished write, 3 the file
# kept changing.
copy_env_file() {
    local src=$1 dst=$2 tmp=$2.tmp try before after rc=3

    IN_PROGRESS=$tmp
    for try in 1 2 3 4 5; do
        if [ "$try" -gt 1 ]; then sleep 1; fi
        if env_file_pending "$src"; then continue; fi
        if ! { before=$(stat -c '%i %s %y %z' "$src") && cat "$src" > "$tmp" \
               && after=$(stat -c '%i %s %y %z' "$src"); }; then
            rc=1
            break
        fi
        if [ "$before" = "$after" ] && cmp -s "$src" "$tmp" && ! env_file_pending "$src"; then
            rc=0
            chmod 600 "$tmp" && mv -f "$tmp" "$dst" || rc=1
            break
        fi
    done
    rm -f "$tmp"
    IN_PROGRESS=""
    if [ "$rc" -eq 3 ] && env_file_pending "$src"; then rc=2; fi
    return "$rc"
}

# Backup critical Docker volumes
if [ "$BACKUP_MODE" = "all" ] || [ "$BACKUP_MODE" = "volumes" ]; then
    echo -e "${BLUE}Docker Volumes:${NC}"
    if [ -n "${BACKUP_ONLY_VOLUMES:-}" ]; then
        # Exact names only: no "<project>_<name>" fallback matching
        for v in $BACKUP_ONLY_VOLUMES; do
            case "$v" in
                dir:?*) backup_service_dir "$DATA_ROOT/${v#dir:}" "${v#dir:}"; continue ;;
                copies:?*) backup_volume_copies "${v#copies:}" "${v#copies:}"; continue ;;
                postgres:?*:?*)
                    pg=${v#postgres:}
                    backup_postgres "${pg%%:*}" "${pg#*:}" "${pg%%:*}-dump"
                    continue ;;
            esac
            if docker volume inspect "$v" &>/dev/null; then
                tar_in_container "$v" "$v"
            else
                log_error "Volume not found: $v"
                FAILED+=("$v")
            fi
        done
    else
        # Application data. Volumes without the "optional" marker are core: absent = FAILED.
        backup_volume "open-webui-data" "open-webui" core open-webui
        # Optional (DISABLED_SERVICES): when opted out, its leftovers are archived but
        # cannot fail the run (backup_disabled_volume).
        backup_volume "label-studio-data" "label-studio" keep-stale label-studio
        # InvokeAI boards and image database; cannot be regenerated (#382). An
        # older install has it under another project prefix (docker_invokeai-db).
        backup_volume "invokeai-db" "invokeai-db" keep-all invokeai
        # Bind mounts, not Docker volumes (docker/compose.agentic.yml, compose.auth.yml)
        backup_service_dir "$DATA_ROOT/n8n" "n8n"
        backup_service_dir "$DATA_ROOT/authentik" "authentik"
        backup_service_dir "$DATA_ROOT/n8n-files" "n8n-files"
        # Active-profile state and API keys
        backup_service_dir "$DATA_ROOT/loadout-manager" "loadout-manager"
        backup_service_dir "$DATA_ROOT/openhands/state" "openhands-state"
        # Caddy local CA and certs (compose.caddy.yml)
        backup_service_dir "$DATA_ROOT/caddy" "caddy"
        # Caddy's /config: the caddy-config volume of compose.caddy.yml (Docker
        # names it ai-caddy_caddy-config). It holds only autosave.json, the config
        # Caddy last loaded, which Caddy writes again from /data/caddy/Caddyfile at
        # every start; its certificates and local CA are in /data/caddy/certs (the
        # caddy archive above). Regenerable, so optional: no volume, or only stale
        # copies, is a skip with the reason, never a failure.
        backup_volume "caddy-config" "caddy-config" optional
        # JupyterLab notebooks (compose.training.yml bind-mounts /data/notebooks).
        # JupyterLab is started by a loadout, never by start-all.sh, so a host may
        # never have used it: no directory is a skip, not a failure. It is not in
        # OPTIONAL_SERVICES, so DISABLED_SERVICES cannot opt out of it (#24): a
        # directory that exists holds user work, and an archive of it that cannot be
        # made fails the run like any other service directory.
        backup_service_dir "$DATA_ROOT/notebooks" "notebooks"
        # /data/datasets is not part of 'volumes': see "Datasets" below.
        # User data that no mode archives: said in the manifest, never a failure.
        note_not_archived "documents" "documents"
        note_not_archived "outputs" "outputs"
        note_not_archived "audio" "audio"
        note_not_archived "unsloth" "unsloth"
        note_not_archived "openhands/workspace" "openhands-workspace"
        note_not_archived "openhands/overseer" "openhands-overseer"
        # MinIO object data. Two top-level buckets are skipped:
        #   backups - holds the MinIO copies of these very runs (mc pipe ->
        #             local/backups/<run>/), so including it would nest every run
        #             inside the next one;
        #   models  - model weights, which are never part of 'all' (see 'models'
        #             mode), and the archive is uploaded back into MinIO on the same
        #             disk, so including them would roughly double the space needed.
        # The patterns are anchored ("./name", the path as tar sees it from
        # `-C /source .`): an unanchored "backups" would also drop any directory of
        # that name deeper inside another bucket. Verified against the busybox tar
        # of alpine (1.37): "./name" excludes only the top-level directory.
        backup_service_dir "$DATA_ROOT/minio" "minio" --exclude=./backups --exclude=./models
        # Shared Postgres (Langfuse, Dify): volume copy plus logical dump
        backup_volume "postgres-data" "postgres" core postgres
        # Dify's own database and file storage (absent when Dify is not deployed).
        # Like the other Postgres instances, the data directory copy is backed up
        # next to a logical dump: a tar of a live data directory is not guaranteed
        # to be restorable on its own.
        backup_volume "dify-db-data" "dify-db" optional
        backup_volume "dify-storage" "dify-storage" optional
        # Installed plugins (model providers, tools; #244). Their records are in the
        # dify_plugin database that the dump below covers (pg_dumpall).
        backup_volume "dify-plugin-storage" "dify-plugin-storage" optional
        backup_postgres "postgres" "admin" "postgres-dump"
        backup_postgres "dify-db" "dify" "dify-db-dump" optional
        backup_postgres "authentik-postgres" "authentik" "authentik-db-dump"

        # Observability data (can be regenerated but useful). The Prometheus
        # TSDB is skipped by default: it is the bulk of every nightly backup
        # and a tar of a live TSDB is not crash-consistent. BACKUP_PROMETHEUS=1
        # restores the old behaviour.
        if [ "${BACKUP_PROMETHEUS:-}" = "1" ]; then
            backup_volume "prometheus-data" "prometheus" optional
        else
            log_warn "Skipping the Prometheus TSDB (most of every nightly backup, and a tar of a live TSDB is not crash-consistent); set BACKUP_PROMETHEUS=1 to include it"
            SKIPPED+=("SKIPPED prometheus: not archived by default (set BACKUP_PROMETHEUS=1)")
        fi
        backup_volume "grafana-data" "grafana" optional
        # Alertmanager silences and notification state
        backup_volume "alertmanager-data" "alertmanager" optional

        # Installed ComfyUI custom nodes
        backup_volume "comfyui-custom-nodes" "comfyui-custom-nodes" optional

        # Vector DB (high value, slow to repopulate)
        backup_volume "qdrant-data" "qdrant" core qdrant
    fi

    echo ""
fi

# Backup configurations and training artifacts
if [ "$BACKUP_MODE" = "all" ] || [ "$BACKUP_MODE" = "configs" ]; then
    echo -e "${BLUE}Configuration & Artifacts:${NC}"

    # Project configs (resolved from the script location, not the caller's cwd).
    # .env files are excluded: init-secrets.sh keeps plaintext secrets out of backups.
    backup_directory "$REPO_ROOT/configs" "project-configs" --exclude=.env

    # docker/.env is the one secrets file a restore cannot do without (Authentik
    # secret key, DB passwords). It is copied on purpose, mode 600, into the
    # owner-only run directory, and kept out of the MinIO upload below.
    # While a write of it is unfinished it may be cut short or gone: saving it would
    # report success for a backup that lost secrets, so docker-env is FAILED then.
    env_file="$REPO_ROOT/docker/.env"
    CURRENT="docker-env"
    if leads_nowhere "$env_file" "docker-env"; then
        NO_ENV_COPY="docker-env FAILED, it is behind a link to a file that is not there (see the log)"
    elif [ -f "$env_file" ] || env_file_pending "$env_file"; then
        log_step "Backing up: docker-env (secrets, mode 600)..."
        env_rc=0
        copy_env_file "$env_file" "$BACKUP_DIR/docker-env" || env_rc=$?
        case "$env_rc" in
            0) CREATED=$((CREATED + 1)) ;;
            2)
                log_error "docker/.env NOT backed up: a write of it did not finish, so it may be cut short or empty. Leftover:"
                printf '  %s\n' "${ENV_FILE_PENDING[@]}" >&2
                log_error "$(env_file_pending_note "$env_file")"
                FAILED+=("docker-env")
                NO_ENV_COPY="docker-env FAILED, a write of docker/.env did not finish"
                ;;
            3)
                log_error "docker/.env NOT backed up: it kept changing while it was read. Run the backup again."
                FAILED+=("docker-env")
                NO_ENV_COPY="docker-env FAILED, docker/.env kept changing while it was read"
                ;;
            *)
                log_error "Failed to back up docker/.env"
                FAILED+=("docker-env")
                NO_ENV_COPY="docker-env FAILED, it could not be copied (see the log)"
                ;;
        esac
    else
        log_warn "File not found: $env_file (skipping)"
        SKIPPED+=("SKIPPED docker-env: $env_file not present")
        NO_ENV_COPY="docker/.env was not present"
    fi

    # LoRA adapters
    backup_directory "$DATA_ROOT/models/comfyui/loras" "lora-adapters"

    # Training checkpoints (selective — last 7 days only)
    backup_checkpoints

    echo ""
fi

# Backup model weights (large, but redownloadable)
if [ "$BACKUP_MODE" = "all" ] || [ "$BACKUP_MODE" = "models" ]; then
    echo -e "${BLUE}Model Weights (Large):${NC}"
    log_warn "Model backups are large. Consider using MinIO instead for long-term storage."

    # Only backup if explicitly requested
    # (The old find -maxdepth 1 | tar -T - listed the vllm dir *and* each
    # subdirectory, so tar recursed into every model twice.)
    if [ "$BACKUP_MODE" = "models" ]; then
        backup_directory "$DATA_ROOT/models/vllm" "vllm-models"
    else
        note_not_archived "models/vllm" "vllm-models" \
            "is not part of mode 'all'; 'bash scripts/backup.sh models' archives it"
    fi
    note_not_archived "models/comfyui" "comfyui-models" \
        "is not part of the backup, except its loras folder (in modes 'all' and 'configs'); copy the models that cannot be downloaded again" "loras"
    note_not_archived "models/invokeai" "invokeai-models" \
        "is not part of the backup; copy the models that cannot be downloaded again"
    echo ""
fi

# Datasets (large, off by default). Read as root in a container, like the service
# directories: Label Studio and JupyterLab write there under their own users.
# In mode 'all' only the setting is judged here; the archive is made at the very
# end of the script, so that neither the time it takes nor the disk it fills
# costs the rest of the backup.
DATASETS_STATUS=""   # reported in the summary; empty = the mode is not about them
if [ "$BACKUP_MODE" = "all" ] || [ "$BACKUP_MODE" = "datasets" ]; then
    include=true
    if [ "$BACKUP_MODE" = "all" ]; then
        env_rc=0
        if [ -n "${BACKUP_INCLUDE_DATASETS+set}" ]; then
            include=$BACKUP_INCLUDE_DATASETS
        else
            include=$(env_file_value "$REPO_ROOT/docker/.env" BACKUP_INCLUDE_DATASETS) || env_rc=$?
        fi
        case "${include,,}" in
            true|1) include=true ;;
            false|0|"") include=false ;;
            *) include=invalid ;;
        esac
        [ "$env_rc" -eq 0 ] || include=invalid
        if [ "$include" = true ] && [ -d "$DATA_ROOT/datasets" ]; then
            include=last
            DATASETS_PENDING="SKIPPED datasets: archived after the rest of the backup and not finished when this was written; if this line is still here after the run ended, the datasets step never finished"
        fi
    fi

    if [ "$include" != last ]; then echo -e "${BLUE}Datasets:${NC}"; fi
    case "$include" in
        last) ;;
        true)
            # mode 'datasets', or 'all' with no directory (recorded as skipped)
            backup_service_dir "$DATA_ROOT/datasets" "datasets"
            if [ -f "$BACKUP_DIR/datasets.tar.gz" ]; then
                DATASETS_STATUS="included (datasets.tar.gz)"
            else
                DATASETS_STATUS="NOT included (see the skipped or failed list)"
            fi
            ;;
        false)
            DATASETS_STATUS="NOT included (set BACKUP_INCLUDE_DATASETS=true in docker/.env to back up $DATA_ROOT/datasets)"
            log_warn "Datasets are $DATASETS_STATUS"
            SKIPPED+=("SKIPPED datasets: not included in this backup (set BACKUP_INCLUDE_DATASETS=true in docker/.env to back up $DATA_ROOT/datasets)")
            ;;
        *)
            DATASETS_STATUS="NOT included (BACKUP_INCLUDE_DATASETS is invalid)"
            log_error "BACKUP_INCLUDE_DATASETS must be true or false (docker/.env or the environment): datasets NOT backed up"
            DATASETS_INVALID=1
            ;;
    esac
    if [ "$include" != last ]; then echo ""; fi
fi

# Judged on the core backup alone: datasets still to come do not count
if [ "$CREATED" -eq 0 ] && [ "${#FAILED[@]}" -eq 0 ]; then
    log_error "Nothing was backed up (mode: $BACKUP_MODE) — every source was missing"
    FAILED+=("nothing-backed-up")
fi
if [ "$DATASETS_INVALID" -eq 1 ]; then FAILED+=("datasets"); fi

# Sync backups to MinIO. The only mc is the one inside the minio container
# (docker/minio/Dockerfile; there is no host install), with an alias named "local"
# (scripts/setup-minio-buckets.sh; saved again here when lost). Archives are
# streamed in with `mc pipe` rather than docker-cp'd: a copy would first land
# in the container's writable layer, doubling the disk a large run needs.
# The MinIO password is never read or printed here.
MINIO_CONTAINER="${MINIO_CONTAINER:-minio}"
MINIO_AVAILABLE=0   # the sync can be tried (the datasets step uses it again)
MINIO_SYNCED=0

# The alias lives in the container (MC_CONFIG_DIR=/tmp/.mc), so recreating MinIO
# drops it. It is saved again from the keys the server itself runs with: they stay
# inside the container and reach mc on stdin, never on a command line (#407).
read -r -d '' MC_ALIAS_SH <<'SH' || true
mc alias set local http://localhost:9000 >/dev/null 2>&1 <<KEYS
$MINIO_ROOT_USER
$MINIO_ROOT_PASSWORD
KEYS
SH

# Runs inside the minio container: <target> <size in bytes>, the file on stdin.
# `mc pipe` completes the object when its input ends, also when only the docker CLI
# died (Ctrl-C, systemd stop), as the process in the container lives on. So mc reads
# a fifo that this shell holds open: it sees the end only after the whole size has
# arrived, and is killed first when it has not.
read -r -d '' MC_PIPE_SH <<'SH' || true
d=$(mktemp -d) || exit 1
trap 'rm -rf "$d"' EXIT
mkfifo "$d/in" || exit 1
mc pipe "$1" < "$d/in" &
pid=$!
trap 'kill -9 "$pid" 2>/dev/null; exit 1' HUP INT TERM
exec 3> "$d/in"
# tee writes to fd 3, never opening the fifo again (that open would hang if mc had
# already given up); /dev/fd/4 is the pipe to wc
n=$(tee /dev/fd/4 4>&1 >&3 3>&- | wc -c)
if ! [ "$n" -eq "$2" ]; then
    # The docker CLI is usually gone by now: a write to it must not end this shell,
    # which would skip the EXIT trap and leave the temporary directory behind
    trap '' PIPE
    kill -9 "$pid" 2>/dev/null
    wait "$pid"
    echo "upload stopped after $n of $2 bytes; no object was stored" >&2
    exit 1
fi
exec 3>&-
wait "$pid"
SH

# Stream one file of this run into MinIO
minio_upload() {
    local size
    size=$(stat -c %s "$1") || return 1
    docker exec -i "$MINIO_CONTAINER" sh -c "$MC_PIPE_SH" sh "local/backups/$DATE/$(basename "$1")" "$size" < "$1"
}

minio_skip() {
    log_warn "$1 (skipping sync)"
    SKIPPED+=("SKIPPED minio-sync: $1")
}

# Is MinIO part of this backup? Judged like a core volume: a container that exists,
# in any state, means MinIO is deployed, so a copy that cannot be made fails the
# run; a host that never created it has nothing to copy to. Sets MINIO_STEP=files
# when the copy is to be made.
check_minio_container() {
    local deployed=0

    if ! command -v docker &>/dev/null; then
        minio_skip "docker is not installed"
    elif [ "$(docker inspect -f '{{.State.Running}}' "$MINIO_CONTAINER" 2>/dev/null || true)" = "true" ]; then
        MINIO_STEP=files
    else
        container_exists_any "$MINIO_CONTAINER" || deployed=$?
        if [ "$deployed" -eq 1 ]; then
            minio_skip "MinIO container '$MINIO_CONTAINER' is not running: it was never created (service not deployed)"
        elif [ "$deployed" -eq 2 ] && { [ "$BACKUP_MODE" = "configs" ] || [ "$BACKUP_MODE" = "models" ]; } \
                && ! docker info &>/dev/null; then
            # These two modes work without docker
            minio_skip "docker cannot be reached, so MinIO was not looked for"
        else
            log_error "MinIO container '$MINIO_CONTAINER' is not running (or docker could not say): this run has NO MinIO copy (local backup is intact)"
            FAILED+=("minio-sync")
        fi
    fi
}

# Does mc's alias work? If not, save it again and look once more. mc's own output
# is dropped: it is about keys.
minio_alias_ready() {
    docker exec "$MINIO_CONTAINER" mc ls local &>/dev/null && return 0
    log_warn "MinIO alias 'local' does not work in '$MINIO_CONTAINER' (recreating the container drops it): saving it again"
    docker exec "$MINIO_CONTAINER" sh -c "$MC_ALIAS_SH" \
        && docker exec "$MINIO_CONTAINER" mc ls local &>/dev/null
}

echo -e "${BLUE}MinIO Sync:${NC}"
if [ -n "${BACKUP_ONLY_VOLUMES:-}" ]; then
    log_warn "BACKUP_ONLY_VOLUMES is set (skipping MinIO sync)"
else
    check_minio_container
fi

# Generate backup manifest, before anything is asked of MinIO, so that a MinIO
# that hangs cannot cost the run its manifest
write_manifest

if [ "$MINIO_STEP" = "files" ]; then
    minio_failed=()
    minio_problem=""   # why nothing can be copied at all
    if ! minio_alias_ready; then
        minio_problem="MinIO alias 'local' could not be saved in '$MINIO_CONTAINER': this run has NO MinIO copy (local backup is intact; 'bash scripts/setup-minio-buckets.sh --check' shows why)"
    elif ! docker exec "$MINIO_CONTAINER" mc ls local/backups &>/dev/null; then
        # Every upload would fail, one "upload failed" line each, without saying why
        minio_problem="MinIO bucket 'backups' is missing or cannot be listed in '$MINIO_CONTAINER': this run has NO MinIO copy (local backup is intact). Create it with: bash scripts/setup-minio-buckets.sh"
    fi
    if [ -z "$minio_problem" ]; then
        log_step "Syncing backup to MinIO..."
        MINIO_AVAILABLE=1
        for f in "$BACKUP_DIR"/*; do
            [ -f "$f" ] || continue
            # Secrets stay out of the object store (see the manifest's Secrets note).
            # The manifest goes last, when it says how the others went.
            case "$(basename "$f")" in docker-env|MANIFEST.txt) continue ;; esac
            if ! minio_upload "$f"; then
                log_error "  MinIO upload failed: $(basename "$f")"
                minio_failed+=("$(basename "$f")")
            fi
        done
        if [ "${#minio_failed[@]}" -gt 0 ]; then FAILED+=("minio-sync"); fi
        MINIO_STEP=report
    else
        log_error "$minio_problem"
        FAILED+=("minio-sync")
        MINIO_STEP=""
    fi
    update_manifest || FAILED+=("manifest")

    if [ "$MINIO_STEP" = "report" ]; then
        if ! minio_upload "$manifest"; then
            log_error "  MinIO upload failed: MANIFEST.txt"
            minio_failed+=("MANIFEST.txt")
            [[ " ${FAILED[*]} " == *" minio-sync "* ]] || FAILED+=("minio-sync")
            update_manifest || true
        fi
        if [ "${#minio_failed[@]}" -eq 0 ]; then
            log_step "  → Synced to MinIO: local/backups/$DATE/"
            MINIO_SYNCED=1
        else
            # mc works, so a failed upload means no offsite copy: not a silent warning
            log_error "MinIO sync failed for ${#minio_failed[@]} file(s) (local backup is intact)"
        fi
        MINIO_STEP=""
    fi
fi

echo ""

# How many of the newest full backups are kept whatever their age (this run is one
# of them in mode 'all'). Partial runs do not count: a few 'configs' runs must not
# take the place of the full ones.
KEEP_FULL_RUNS=7
FULL_RUNS_NOW=0
if [ "$BACKUP_MODE" = "all" ]; then FULL_RUNS_NOW=1; fi

# The file names, and the manifest, of a run on disk or in MinIO
run_files_disk() { ls "$BACKUP_ROOT/$1/" 2>/dev/null; }
run_manifest_disk() { cat "$BACKUP_ROOT/$1/MANIFEST.txt" 2>/dev/null; }
run_files_minio() { docker exec "$MINIO_CONTAINER" mc ls "local/backups/$1/" 2>/dev/null | awk '{print $NF}'; }
run_manifest_minio() { docker exec "$MINIO_CONTAINER" mc cat "local/backups/$1/MANIFEST.txt" 2>/dev/null; }

# find_full_runs disk|minio <names> <run>...: the newest full backups among <run>...
# (newest first), as keys of KEEP; <names> as for run_is_full. A run that cannot be
# read ends the search and is named in UNREAD: nothing may be pruned then, as it
# must not pass for one that is not full.
declare -A KEEP=()
UNREAD=""
find_full_runs() {
    local where=$1 allowed=$2 full=$FULL_RUNS_NOW r files text
    shift 2
    KEEP=()
    UNREAD=""
    for r in "$@"; do
        [ "$full" -lt "$KEEP_FULL_RUNS" ] || break
        # Made while the clock was ahead: kept, but it must not take the place of a
        # real one for years
        if [[ "$r" > "$DATE" ]]; then KEEP[$r]=1; continue; fi
        if ! files=$("run_files_$where" "$r"); then UNREAD=$r; break; fi
        grep -qx MANIFEST.txt <<< "$files" || continue
        if ! text=$("run_manifest_$where" "$r"); then UNREAD=$r; break; fi
        if run_is_full "$allowed" <<< "$text"; then
            KEEP[$r]=1
            full=$((full + 1))
        fi
    done
}

# Cleanup old local backups (keep last 30 days, and the newest full ones). Only
# timestamped run directories directly under BACKUP_ROOT are eligible, and nothing is pruned
# when this run failed to back something up (don't trade good old backups for a
# bad new one). The optional datasets of mode 'all' are not part of that, and
# neither is the MinIO copy (minio-sync), which leaves the local run complete:
# keeping every old run because of them would fill the disk. (Datasets behind a broken
# link do count: their disk is missing, which wants mending.) The MinIO copies are
# pruned only after a complete sync, below.
echo -e "${BLUE}Cleanup:${NC}"
local_failures=0
for name in "${FAILED[@]}"; do
    [ "$name" = "minio-sync" ] || local_failures=$((local_failures + 1))
done
if [ -n "${BACKUP_ONLY_VOLUMES:-}" ]; then
    log_warn "BACKUP_ONLY_VOLUMES is set (skipping pruning)"
elif [ "$((local_failures - DATASETS_INVALID))" -eq 0 ]; then
    log_step "Removing backups older than 30 days..."
    # -mindepth 1: never BACKUP_ROOT itself; -name: only <YYYYmmdd-HHMMSS> run
    # directories; never this run's directory.
    all_runs=()
    old_runs=()
    removed=0
    kept=0
    if listing=$(find "$BACKUP_ROOT/" -mindepth 1 -maxdepth 1 -type d -name "$RUN_DIR_GLOB" ! -name "$DATE" \
                      \( -mtime +30 -printf '%f old\n' -o -printf '%f recent\n' \)); then
        while read -r r age; do
            [ -n "$r" ] || continue
            all_runs+=("$r")
            if [ "$age" = "old" ]; then old_runs+=("$r"); fi
        done < <(sort -r <<< "$listing")
        if [ "${#old_runs[@]}" -gt 0 ]; then
            find_full_runs disk "datasets datasets-minio-sync minio-sync" "${all_runs[@]}"
        fi
        if [ -n "$UNREAD" ]; then
            log_warn "Old backups are kept: could not read $BACKUP_ROOT/$UNREAD"
        else
            for r in "${old_runs[@]}"; do
                if [ -n "${KEEP[$r]:-}" ]; then
                    kept=$((kept + 1))
                elif rm -rf -- "${BACKUP_ROOT:?}/$r"; then
                    removed=$((removed + 1))
                else
                    log_warn "Could not remove old backup: $BACKUP_ROOT/$r"
                fi
            done
            if [ "$kept" -gt 0 ]; then
                log_step "  → Kept $kept older backup(s): among the newest $KEEP_FULL_RUNS full ones"
            fi
            if [ "${#old_runs[@]}" -gt "$kept" ]; then
                log_step "  → Removed $removed of $((${#old_runs[@]} - kept)) old backup(s)"
            else
                log_step "  → No old backups to remove"
            fi
        fi
    else
        log_warn "Old backups are kept: could not list $BACKUP_ROOT"
    fi

    # Same retention for the MinIO copies, judged by the run name's date. Only
    # when this run reached MinIO, so a broken MinIO is never pruned blind.
    if [ "$MINIO_SYNCED" -eq 1 ]; then
        cutoff=$(date -d '30 days ago' +%Y%m%d)
        minio_removed=0
        if minio_runs=$(docker exec "$MINIO_CONTAINER" mc ls local/backups/ 2>/dev/null); then
            all_runs=()
            old_runs=()
            while read -r r; do
                r=${r%/}
                # shellcheck disable=SC2053  # RUN_DIR_GLOB is a glob on purpose
                [[ "$r" == $RUN_DIR_GLOB ]] || continue
                [ "$r" != "$DATE" ] || continue
                all_runs+=("$r")
                if [ "${r%%-*}" -lt "$cutoff" ]; then old_runs+=("$r"); fi
            done < <(printf '%s\n' "$minio_runs" | awk 'NF {print $NF}' | sort -r)

            # As above. A copy whose upload failed (minio-sync) is not a full one here.
            UNREAD=""
            if [ "${#old_runs[@]}" -gt 0 ]; then
                find_full_runs minio "datasets datasets-minio-sync" "${all_runs[@]}"
            fi
            minio_kept=0
            if [ -n "$UNREAD" ]; then
                log_warn "Old MinIO backups are kept: could not read local/backups/$UNREAD"
                old_runs=()
            fi
            for r in "${old_runs[@]}"; do
                if [ -n "${KEEP[$r]:-}" ]; then
                    minio_kept=$((minio_kept + 1))
                elif docker exec "$MINIO_CONTAINER" mc rm --recursive --force "local/backups/$r/" >/dev/null; then
                    minio_removed=$((minio_removed + 1))
                else
                    log_warn "Could not remove old MinIO backup: $r"
                fi
            done
            if [ "$minio_kept" -gt 0 ]; then
                log_step "  → Kept $minio_kept older MinIO backup(s): among the newest $KEEP_FULL_RUNS full ones"
            fi
            log_step "  → Removed $minio_removed old MinIO backup(s)"
        else
            log_warn "Could not list local/backups in MinIO (skipping MinIO cleanup)"
        fi
    elif [[ " ${FAILED[*]} " == *" minio-sync "* ]]; then
        log_warn "Old MinIO backups are kept: this run has no complete copy there"
    fi
else
    log_warn "Skipping cleanup because this run had failures"
fi

echo ""

# Datasets of mode 'all', the second step: everything above is complete and on
# disk (and in MinIO), so whatever happens here costs only the datasets.
if [ -n "$DATASETS_PENDING" ]; then
    echo -e "${BLUE}Datasets:${NC}"
    DATASETS_STEP=archive
    tar_in_container "$DATA_ROOT/datasets" "datasets"
    DATASETS_PENDING=""
    if [ -f "$BACKUP_DIR/datasets.tar.gz" ]; then
        DATASETS_STATUS="included (datasets.tar.gz)"
    else
        DATASETS_STATUS="NOT included (see the skipped or failed list)"
    fi
    # The copy of the archive in MinIO is owed until it is uploaded
    if [ "$MINIO_AVAILABLE" -eq 1 ] && [ -f "$BACKUP_DIR/datasets.tar.gz" ]; then
        DATASETS_STEP=upload
    fi
    update_manifest || FAILED+=("manifest")

    if [ "$MINIO_AVAILABLE" -eq 1 ]; then
        if [ "$DATASETS_STEP" = "upload" ]; then
            if ! minio_upload "$BACKUP_DIR/datasets.tar.gz"; then
                log_error "  MinIO upload failed: datasets.tar.gz (local backup is intact)"
                FAILED+=("datasets-minio-sync")
            fi
            DATASETS_STEP=report
            update_manifest || FAILED+=("manifest")
        fi
        # Last, so that the copy in MinIO says how the datasets step went
        DATASETS_STEP=report
        if ! minio_upload "$manifest"; then
            log_error "  MinIO upload failed: MANIFEST.txt"
            [[ " ${FAILED[*]} " == *" datasets-minio-sync "* ]] || FAILED+=("datasets-minio-sync")
            update_manifest || true
        fi
    fi
    DATASETS_STEP=""
    echo ""
fi

# Summary
total_size=$(du -sh "$BACKUP_DIR" | cut -f1)
file_count=$(ls -1 "$BACKUP_DIR" | wc -l)

if [ "${#FAILED[@]}" -eq 0 ]; then
    echo -e "${GREEN}=== Backup Complete ===${NC}"
else
    echo -e "${RED}=== Backup FAILED ===${NC}"
    printf '  failed: %s\n' "${FAILED[@]}"
fi
echo "Location:   $BACKUP_DIR"
echo "Size:       $total_size"
echo "Files:      $file_count"
echo "Skipped:    ${#SKIPPED[@]}"
if [ -n "$DATASETS_STATUS" ]; then echo "Datasets:   $DATASETS_STATUS"; fi
echo "Manifest:   $manifest"
echo ""
echo "Nightly runs: ai-workstation-backup.timer (scripts/install-backup-timer.sh; its time: systemctl list-timers ai-workstation-backup.timer)."
echo "Without systemd, cron equivalent:"
echo "  30 3 * * * $SCRIPT_DIR/backup.sh >> /var/log/ai-backup.log 2>&1"

if [ "${#FAILED[@]}" -gt 0 ]; then
    warn_if_disk_low || true
    exit 1
fi
