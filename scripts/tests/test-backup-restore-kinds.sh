#!/bin/bash
# Backup -> restore of every archive kind that test-backup-restore-cycle.sh does
# not cover, using the restore commands printed in MANIFEST.txt, literally, with
# only their <placeholders> filled in:
#
#   host part (no Docker daemon; a stub `docker` that fails is put on PATH):
#     project-configs, lora-adapters, vllm-models   "To restore a host directory"
#     recent-checkpoints                             (its own line, extracted at / over
#                                                    the current dir, older files kept)
#     docker-env                                     "## Secrets" (current .env saved,
#                                                    mode 600, owner, inode kept)
#   docker part (real daemon, like the cycle test; skipped with --host-only):
#     bind-mounted service dirs (dir:)               "To restore a bind-mounted dir"
#     several copies of one volume (copies:)         "## Volume copies" + volume steps
#     a pg_dumpall dump (postgres:)                  "To restore a PostgreSQL dump"
#
# Each kind is archived by backup.sh, wiped, restored with the manifest's steps and
# compared: content, file modes, symlinks and (docker part) ownership.
#
# Everything lives in one mktemp dir, and in Docker objects named brc-test-<random>
# (volumes and containers this run creates); an EXIT trap removes exactly those.
# Usage: bash scripts/tests/test-backup-restore-kinds.sh [--host-only]
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP_SH="$SCRIPT_DIR/../backup.sh"
IMAGE=alpine
PG_IMAGE=postgres:16.16-alpine   # the shared postgres of docker/compose.storage.yml

HOST_ONLY=0
case "${1:-}" in
    --host-only) HOST_ONLY=1 ;;
    "") ;;
    *) echo "Usage: bash $0 [--host-only]" >&2; exit 2 ;;
esac
if [ "$HOST_ONLY" -eq 0 ]; then
    command -v docker >/dev/null || { echo "ERROR: docker not installed (or use --host-only)" >&2; exit 2; }
    docker info >/dev/null 2>&1 || { echo "ERROR: docker daemon not reachable (or use --host-only)" >&2; exit 2; }
fi

RAND="$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
P="brc-test-$RAND"
COPIES_BASE="$P-copies"
COPY_VOLS=("$COPIES_BASE" "stale_$COPIES_BASE")
COPY_DSTS=("$P-dst1" "$P-dst2")
PG_SRC="$P-pg-src"
PG_DST="$P-pg-dst"
WORK=""
CREATED_VOLS=()
CREATED_CTRS=()
FAIL=0

cleanup() {
    local rc=$?
    trap - EXIT
    local x
    # Safety: only ever remove names this run generated
    for x in ${CREATED_CTRS[@]+"${CREATED_CTRS[@]}"}; do
        case "$x" in
            "$PG_SRC"|"$PG_DST") docker rm -fv "$x" >/dev/null 2>&1 || echo "WARN: could not remove container $x" >&2 ;;
            *) echo "REFUSING to remove unexpected container: $x" >&2 ;;
        esac
    done
    for x in ${CREATED_VOLS[@]+"${CREATED_VOLS[@]}"}; do
        case "$x" in
            "${COPY_VOLS[0]}"|"${COPY_VOLS[1]}"|"${COPY_DSTS[0]}"|"${COPY_DSTS[1]}") docker volume rm -f "$x" >/dev/null 2>&1 || echo "WARN: could not remove volume $x" >&2 ;;
            *) echo "REFUSING to remove unexpected volume: $x" >&2 ;;
        esac
    done
    if [ -n "$WORK" ] && [ -f "$WORK/.brc-test-owned" ]; then
        # The docker part leaves root-owned files in $WORK/ddata: remove them as root.
        if [ "$HOST_ONLY" -eq 0 ] && [ -d "$WORK/ddata" ]; then
            docker run --rm -v "${WORK:?}/ddata":/d "$IMAGE" sh -c 'rm -rf /d/* /d/.[!.]* 2>/dev/null; true' >/dev/null 2>&1 || true
        fi
        rm -rf -- "${WORK:?}"
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail() { echo "FAIL: $*" >&2; FAIL=1; }
die() { echo "ERROR: $*" >&2; exit 1; }

WORK="$(mktemp -d "${TMPDIR:-/tmp}/brc-kinds.XXXXXX")"
case "$WORK" in *[[:space:]]*|/|"") die "refusing work dir '$WORK'" ;; esac
touch "$WORK/.brc-test-owned"

# manifest_steps <manifest> <regex>: the commands of the block opened by the comment
# line matching <regex>: the non-comment lines up to the next blank line.
manifest_steps() {
    awk -v re="$2" '
        !on && $0 ~ re {on=1; next}
        on && /^#/ {next}
        on && NF==0 {exit}
        on {print}
    ' "$1"
}

# run_step <cwd> <command> [<placeholder>=<value>...]: fill in the placeholders, refuse
# a command with any left over, and run it from <cwd> (the run directory: the steps
# mount $(pwd) as /source).
run_step() {
    local cwd=$1 cmd=$2 kv
    shift 2
    for kv in "$@"; do cmd=${cmd//"${kv%%=*}"/"${kv#*=}"}; done
    case "$cmd" in *"<"*">"*) die "unsubstituted placeholder left in: $cmd" ;; esac
    echo "  \$ $cmd"
    (cd "$cwd" && eval "$cmd") || die "MANIFEST restore step failed: $cmd"
}

# host_snap <dir>: path|type|mode|size|mtime|sha256 of everything below <dir>, except
# .env files (project-configs excludes them on purpose). Directory mtimes are left
# out (extracting children changes them).
host_snap() {
    (
        cd "$1"
        find . -mindepth 1 ! -name .env -print0 | LC_ALL=C sort -z | while IFS= read -r -d '' p; do
            case "$(stat -c %F "$p")" in
                "symbolic link") printf '%s|link|%s\n' "$p" "$(readlink "$p")" ;;
                directory) printf '%s|dir|%s\n' "$p" "$(stat -c %a "$p")" ;;
                regular*) printf '%s|file|%s|%s\n' "$p" "$(stat -c %a:%s:%Y "$p")" "$(sha256sum < "$p" | cut -d' ' -f1)" ;;
                *) printf '%s|other\n' "$p" ;;
            esac
        done
    )
}

compare() { # compare <what> <before-file> <after-file>
    if diff -u "$2" "$3"; then
        echo "  $1: identical ($(wc -l < "$2") entries)"
    else
        fail "$1 differs after the restore (see the diff above)"
    fi
}

# ── host part ─────────────────────────────────────────────────────────────────
echo "== host part: project-configs, lora-adapters, vllm-models, recent-checkpoints, docker-env"
REPO="$WORK/repo"
DATA="$WORK/data"
mkdir -p "$REPO/scripts" "$REPO/docker" "$WORK/stub"
cp "$BACKUP_SH" "$REPO/scripts/backup.sh"
cp -R "$SCRIPT_DIR/../lib" "$REPO/scripts/"
# No Docker in this part: any docker call fails, so no MinIO sync can happen.
printf '#!/bin/sh\nexit 1\n' > "$WORK/stub/docker"
chmod +x "$WORK/stub/docker"

mkdir -p "$REPO/configs/prometheus/rules" "$REPO/configs/caddy" "$REPO/configs/empty"
echo "global: {}"   > "$REPO/configs/prometheus/prometheus.yml"
echo "groups: []"   > "$REPO/configs/prometheus/rules/a.yml"
echo ":80 {}"       > "$REPO/configs/caddy/Caddyfile"
echo "#!/bin/sh"    > "$REPO/configs/caddy/hook.sh"; chmod 755 "$REPO/configs/caddy/hook.sh"
echo "private"      > "$REPO/configs/caddy/key.pem"; chmod 600 "$REPO/configs/caddy/key.pem"
echo "SECRET=1"     > "$REPO/configs/caddy/.env"   # excluded by backup.sh
ln -s Caddyfile "$REPO/configs/caddy/Caddyfile.link"
chmod 750 "$REPO/configs/empty"
printf 'AUTHENTIK_SECRET_KEY=brc-test-not-a-secret\nPOSTGRES_ADMIN_PASSWORD=x y\n' > "$REPO/docker/.env"
chmod 644 "$REPO/docker/.env"   # backup.sh's copy is 600 regardless

mkdir -p "$DATA/models/comfyui/loras/sdxl" "$DATA/models/vllm/org/model-a" "$DATA/checkpoints/run 1/step-10" "$DATA/checkpoints/old"
head -c 20000 /dev/urandom > "$DATA/models/comfyui/loras/sdxl/style.safetensors"
echo "lora"            > "$DATA/models/comfyui/loras/readme.txt"
head -c 30000 /dev/urandom > "$DATA/models/vllm/org/model-a/model.safetensors"
echo '{"a":1}'         > "$DATA/models/vllm/org/model-a/config.json"
head -c 10000 /dev/urandom > "$DATA/checkpoints/run 1/step-10/adapter.bin"
mkdir "$DATA/checkpoints/run 1/empty"
ln -s step-10 "$DATA/checkpoints/run 1/latest"
chmod 700 "$DATA/checkpoints/run 1"
echo "state"           > "$DATA/checkpoints/run 1/trainer_state.json"; chmod 640 "$DATA/checkpoints/run 1/trainer_state.json"
echo "too old"         > "$DATA/checkpoints/old/stale.bin"
touch -d '2020-01-01 00:00:00' "$DATA/checkpoints/old/stale.bin"   # outside the 7-day window
touch -d '2024-05-06 07:08:09' "$DATA/models/comfyui/loras/readme.txt"

run_host_backup() { # run_host_backup <mode> <backup-root>; sets RUN_DIR
    mkdir -p "$2"
    if ! env PATH="$WORK/stub:$PATH" DISABLED_SERVICES="" MINIO_CONTAINER="$P-no-minio" \
         DATA_ROOT="$DATA" BACKUP_ROOT="$2" BACKUP_MIN_FREE_GB=0 \
         bash "$REPO/scripts/backup.sh" "$1" > "$WORK/backup-$1.log" 2>&1; then
        cat "$WORK/backup-$1.log" >&2
        die "backup.sh $1 failed"
    fi
    RUN_DIR="$(find "$2" -mindepth 1 -maxdepth 1 -type d)"
    [ "$(printf '%s\n' "$RUN_DIR" | wc -l)" -eq 1 ] || die "expected one run directory in $2"
}

host_snap "$REPO/configs"              > "$WORK/configs.before"
host_snap "$DATA/models/comfyui/loras" > "$WORK/loras.before"
host_snap "$DATA/models/vllm"          > "$WORK/vllm.before"
(cd "$DATA/checkpoints" && find . -type f -mtime -7 -print0 | LC_ALL=C sort -z | while IFS= read -r -d '' p; do
    printf '%s|%s|%s\n' "$p" "$(stat -c %a:%s:%Y "$p")" "$(sha256sum < "$p" | cut -d' ' -f1)"; done) > "$WORK/ckpt.before"
[ "$(wc -l < "$WORK/ckpt.before")" -eq 2 ] || die "expected 2 recent checkpoint files"
host_snap "$DATA/checkpoints/run 1" | cut -d'|' -f1-3 > "$WORK/ckpt-tree.before"
cp "$REPO/docker/.env" "$WORK/env.before"

run_host_backup configs "$WORK/backups-configs"
CONF_RUN=$RUN_DIR
run_host_backup models "$WORK/backups-models"
MODELS_RUN=$RUN_DIR
for f in "$CONF_RUN/project-configs.tar.gz" "$CONF_RUN/lora-adapters.tar.gz" \
         "$CONF_RUN/recent-checkpoints.tar.gz" "$CONF_RUN/docker-env" "$MODELS_RUN/vllm-models.tar.gz"; do
    [ -f "$f" ] || { ls -l "$CONF_RUN" "$MODELS_RUN" >&2; die "missing $f"; }
done

mapfile -t DIR_STEPS < <(manifest_steps "$CONF_RUN/MANIFEST.txt" '^# To restore a host directory')
[ "${#DIR_STEPS[@]}" -eq 2 ] || { printf '%s\n' ${DIR_STEPS[@]+"${DIR_STEPS[@]}"} >&2; die "expected 2 host-directory restore commands, got ${#DIR_STEPS[@]}"; }
case "${DIR_STEPS[0]}" in "tar "*"<file>.tar.gz"*"<parent-directory>"*) ;; *) die "unexpected command: ${DIR_STEPS[0]}" ;; esac
case "${DIR_STEPS[1]}" in "tar "*"recent-checkpoints.tar.gz -C /") ;; *) die "unexpected command: ${DIR_STEPS[1]}" ;; esac

# The restoring shell's umask must not change the modes (prometheus reads its
# configs as another user): tar has to restore them as archived.
umask 077

echo "-- project-configs -> <repo>"
rm -rf -- "${REPO:?}/configs"
run_step "$CONF_RUN" "${DIR_STEPS[0]}" "<file>=project-configs" "<parent-directory>=$REPO"
host_snap "$REPO/configs" > "$WORK/configs.after"
compare project-configs "$WORK/configs.before" "$WORK/configs.after"
[ ! -e "$REPO/configs/caddy/.env" ] || fail "project-configs restored a .env file it should exclude"
[ ! -e "$REPO/configs/configs" ] || fail "project-configs was restored one level too deep"

echo "-- lora-adapters -> \$DATA_ROOT/models/comfyui"
rm -rf -- "${DATA:?}/models/comfyui/loras"
run_step "$CONF_RUN" "${DIR_STEPS[0]}" "<file>=lora-adapters" "<parent-directory>=$DATA/models/comfyui"
host_snap "$DATA/models/comfyui/loras" > "$WORK/loras.after"
compare lora-adapters "$WORK/loras.before" "$WORK/loras.after"

echo "-- vllm-models -> \$DATA_ROOT/models"
mapfile -t M_STEPS < <(manifest_steps "$MODELS_RUN/MANIFEST.txt" '^# To restore a host directory')
[ "${M_STEPS[0]:-}" = "${DIR_STEPS[0]}" ] || die "models-mode manifest prints another host-directory step: ${M_STEPS[0]:-}"
rm -rf -- "${DATA:?}/models/vllm"
run_step "$MODELS_RUN" "${M_STEPS[0]}" "<file>=vllm-models" "<parent-directory>=$DATA/models"
host_snap "$DATA/models/vllm" > "$WORK/vllm.after"
compare vllm-models "$WORK/vllm.before" "$WORK/vllm.after"

echo "-- recent-checkpoints -> /"
if [ "$(uname -s)" != Linux ]; then
    # Outside Linux (Git Bash) the archived paths are not host paths (d/src/...).
    echo "  SKIPPED: extracting at / is only tested on Linux"
else
    # Extracting at / is only safe if every member is below our scratch DATA_ROOT
    prefix="${DATA#/}/checkpoints/"
    if grep -qv -- "^$prefix" < <(tar tzf "$CONF_RUN/recent-checkpoints.tar.gz"); then
        tar tzf "$CONF_RUN/recent-checkpoints.tar.gz" >&2
        die "recent-checkpoints has members outside $prefix; not extracting it at /"
    fi
    # The manifest says: keep the current directory (the archive holds only the last
    # 7 days) and extract over it. Change a backed-up file and remove another; the
    # file outside the window must survive the restore.
    echo "changed after the backup" > "$DATA/checkpoints/run 1/step-10/adapter.bin"
    rm -f -- "${DATA:?}/checkpoints/run 1/trainer_state.json"
    run_step "$CONF_RUN" "${DIR_STEPS[1]}"
    cmp -s <(echo "too old") "$DATA/checkpoints/old/stale.bin" || fail "the checkpoint outside the 7-day window was lost"
    (cd "$DATA/checkpoints" && find . -type f -mtime -7 -print0 | LC_ALL=C sort -z | while IFS= read -r -d '' p; do
        printf '%s|%s|%s\n' "$p" "$(stat -c %a:%s:%Y "$p")" "$(sha256sum < "$p" | cut -d' ' -f1)"; done) > "$WORK/ckpt.after"
    compare recent-checkpoints "$WORK/ckpt.before" "$WORK/ckpt.after"
    # onto a new machine: the run folder, its empty folder and its link come back too
    rm -rf -- "${DATA:?}/checkpoints/run 1"
    run_step "$CONF_RUN" "${DIR_STEPS[1]}"
    host_snap "$DATA/checkpoints/run 1" | cut -d'|' -f1-3 > "$WORK/ckpt-tree.after"
    compare "recent-checkpoints (folders and links)" "$WORK/ckpt-tree.before" "$WORK/ckpt-tree.after"
    [ "$(stat -c %a "$DATA/checkpoints/run 1")" = 700 ] || fail "the run folder did not get its mode back"
fi

echo "-- docker-env -> <repo>/docker/.env"
mapfile -t ENV_STEPS < <(manifest_steps "$CONF_RUN/MANIFEST.txt" '^# Restore docker-env to')
[ "${#ENV_STEPS[@]}" -eq 2 ] || { printf '%s\n' ${ENV_STEPS[@]+"${ENV_STEPS[@]}"} >&2; die "expected 2 docker-env restore commands (save, restore), got ${#ENV_STEPS[@]}"; }
case "${ENV_STEPS[1]}" in *"chown --reference=<repo>/docker <repo>/docker/.env"*) ;; *) die "the docker-env step does not hand the file to the owner of <repo>/docker: ${ENV_STEPS[1]}" ;; esac
umask 022   # a usual login umask: the steps themselves must make the files 600
saved_envs() { find "$REPO/docker" -maxdepth 1 -name '.env.bak-before-restore-*' | wc -l; }
# a) docker/.env is gone: nothing to save
rm -f -- "${REPO:?}/docker/.env"
for step in "${ENV_STEPS[@]}"; do run_step "$CONF_RUN" "$step" "<repo>=$REPO"; done
[ "$(saved_envs)" -eq 0 ] || fail "a copy of a missing docker/.env was saved"
cmp -s "$WORK/env.before" "$REPO/docker/.env" || fail "docker/.env content differs after the restore"
[ "$(stat -c %a "$REPO/docker/.env")" = 600 ] || fail "restored docker/.env is mode $(stat -c %a "$REPO/docker/.env"), not 600"
[ "$(stat -c %u:%g "$REPO/docker/.env")" = "$(stat -c %u:%g "$REPO/docker")" ] || fail "restored docker/.env is not owned like <repo>/docker"
# b) docker/.env exists (a bind-mounted file): saved first, then restored in place, same inode
echo "ROTATED=1" > "$REPO/docker/.env"; chmod 644 "$REPO/docker/.env"
inode=$(stat -c %i "$REPO/docker/.env")
for step in "${ENV_STEPS[@]}"; do run_step "$CONF_RUN" "$step" "<repo>=$REPO"; done
[ "$(saved_envs)" -eq 1 ] || fail "the current docker/.env was not saved before the restore"
saved=$(find "$REPO/docker" -maxdepth 1 -name '.env.bak-before-restore-*' | head -n 1)
if [ -n "$saved" ]; then
    [ "$(cat "$saved")" = "ROTATED=1" ] || fail "the saved copy does not hold the current docker/.env"
    [ "$(stat -c %a "$saved")" = 600 ] || fail "the saved copy of docker/.env is mode $(stat -c %a "$saved"), not 600"
fi
cmp -s "$WORK/env.before" "$REPO/docker/.env" || fail "docker/.env content differs after restoring over an existing file"
[ "$(stat -c %a "$REPO/docker/.env")" = 600 ] || fail "docker/.env restored over an existing file is mode $(stat -c %a "$REPO/docker/.env"), not 600"
[ "$(stat -c %i "$REPO/docker/.env")" = "$inode" ] || fail "restoring docker/.env replaced the file (new inode), so a bind mount of it would keep the old one"
echo "  docker-env: current .env saved (600), content and mode 600 restored (new file, and in place)"

if [ "$HOST_ONLY" -eq 1 ]; then
    [ "$FAIL" -eq 0 ] || { echo "RESULT: FAIL" >&2; exit 1; }
    echo "RESULT: PASS (host part only)"
    exit 0
fi

# ── docker part ───────────────────────────────────────────────────────────────
echo "== docker part: bind-mounted dirs, volume copies, PostgreSQL dump"
for v in "${COPY_VOLS[@]}" "${COPY_DSTS[@]}"; do
    docker volume inspect "$v" >/dev/null 2>&1 && die "volume $v already exists; refusing to touch it"
done
for c in "$PG_SRC" "$PG_DST"; do
    docker container inspect "$c" >/dev/null 2>&1 && die "container $c already exists; refusing to touch it"
done
DDATA="$WORK/ddata"
mkdir -p "$DDATA" "$WORK/dbackups"

# Bind-mounted service data, created as root: owners other than us, a 0700
# Postgres-style data dir, 0600 files, symlinks, a name with spaces.
docker run --rm -v "$DDATA":/d "$IMAGE" sh -ec '
    mkdir -p /d/authentik/postgres/base /d/authentik/media/public /d/notebooks/"my project"
    echo "PG_VERSION 15" > /d/authentik/postgres/PG_VERSION
    head -c 50000 /dev/urandom > /d/authentik/postgres/base/16384
    chmod 600 /d/authentik/postgres/PG_VERSION /d/authentik/postgres/base/16384
    chown -R 70:70 /d/authentik/postgres; chmod 700 /d/authentik/postgres /d/authentik/postgres/base
    echo "logo" > /d/authentik/media/public/logo.png; chown -R 1000:1000 /d/authentik/media
    echo "{}" > "/d/notebooks/my project/a b.ipynb"
    ln -s "my project/a b.ipynb" /d/notebooks/latest
    chown -R 1000:100 /d/notebooks; chmod 2775 /d/notebooks
    chmod 750 /d/authentik
    touch -d "2021-02-03 04:05:06" /d/authentik/postgres/PG_VERSION "/d/notebooks/my project/a b.ipynb"
'

# Two volumes match one name, none mounted: backup.sh archives each separately
for i in 0 1; do
    CREATED_VOLS+=("${COPY_VOLS[$i]}")
    docker volume create "${COPY_VOLS[$i]}" >/dev/null
    docker run --rm -v "${COPY_VOLS[$i]}":/v "$IMAGE" sh -ec '
        cd /v
        echo "copy $1" > marker.txt
        mkdir -p db && head -c 20000 /dev/urandom > db/data.sqlite && chmod 600 db/data.sqlite
        chown -R 1000:1000 db
    ' sh "$i"
done

# A Postgres with two roles, two databases and data
wait_pg() {
    local i
    for i in $(seq 1 60); do
        # Over TCP: the entrypoint's temporary init server listens on the socket
        # only, and is shut down (dropping connections) once init is done.
        if docker exec -e PGPASSWORD=brc-test "$1" psql -h 127.0.0.1 -U admin -d postgres -tAc 'select 1' >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    docker logs "$1" >&2 || true
    die "postgres $1 did not become ready"
}
pg_start() {
    CREATED_CTRS+=("$1")
    docker run -d --name "$1" -e POSTGRES_USER=admin -e POSTGRES_PASSWORD=brc-test "$PG_IMAGE" >/dev/null
    wait_pg "$1"
}
psql_in() { local c=$1; shift; docker exec -i "$c" psql -v ON_ERROR_STOP=1 -U admin -q "$@"; }
pg_start "$PG_SRC"
psql_in "$PG_SRC" -d postgres <<'SQL'
CREATE ROLE app LOGIN PASSWORD 'brc-app';
CREATE DATABASE app OWNER app;
CREATE DATABASE other;
SQL
psql_in "$PG_SRC" -d app <<'SQL'
SET ROLE app;
CREATE TABLE items (id serial PRIMARY KEY, name text NOT NULL, created timestamptz DEFAULT now());
INSERT INTO items (name) SELECT 'item ' || g FROM generate_series(1, 500) g;
CREATE INDEX items_name ON items (name);
CREATE VIEW item_names AS SELECT name FROM items;
SQL
psql_in "$PG_SRC" -d other <<'SQL'
CREATE TABLE notes (k text PRIMARY KEY, v jsonb);
INSERT INTO notes VALUES ('a', '{"x": 1}'), ('b', '{"y": [1, 2]}');
GRANT SELECT ON notes TO app;
SQL

echo "-- run backup.sh (test hook: dir:, copies:, postgres:)"
if ! DATA_ROOT="$DDATA" BACKUP_ROOT="$WORK/dbackups" BACKUP_MIN_FREE_GB=0 BACKUP_TEST_HOOK=brc-test \
     BACKUP_ONLY_VOLUMES="dir:authentik dir:notebooks copies:$COPIES_BASE postgres:$PG_SRC:admin" \
     bash "$BACKUP_SH" volumes > "$WORK/backup-docker.log" 2>&1; then
    cat "$WORK/backup-docker.log" >&2
    die "backup.sh (docker part) failed"
fi
D_RUN="$(find "$WORK/dbackups" -mindepth 1 -maxdepth 1 -type d)"
[ "$(printf '%s\n' "$D_RUN" | wc -l)" -eq 1 ] || die "expected one run directory"
D_MAN="$D_RUN/MANIFEST.txt"
if grep -q '^## FAILED' "$D_MAN"; then cat "$D_MAN" >&2; die "MANIFEST reports failures"; fi
for f in authentik.tar.gz notebooks.tar.gz "$PG_SRC-dump.sql.gz" \
         "$COPIES_BASE.${COPY_VOLS[0]}.tar.gz" "$COPIES_BASE.${COPY_VOLS[1]}.tar.gz"; do
    [ -f "$D_RUN/$f" ] || { ls -l "$D_RUN" >&2; die "missing $f"; }
done

# A symlink's owner is not compared: busybox tar (the alpine of the restore steps)
# restores a symlink owned by root, whoever owned it. Linux ignores a symlink's
# owner for access, except fs.protected_symlinks in sticky world-writable dirs,
# which service data does not use. Its target is compared.
SNAP_SH='
cd /v
find . -exec sh -c '"'"'
    for p; do
        t=$(stat -c %F "$p")
        case "$t" in
            "symbolic link") printf "%s|%s|->%s\n" "$p" "$t" "$(readlink "$p")" ;;
            "regular"*file) printf "%s|%s|%s|%s|%s\n" "$p" "$t" "$(stat -c %a:%u:%g:%s "$p")" "$(stat -c %Y "$p")" "$(sha256sum < "$p")" ;;
            *) printf "%s|%s|%s\n" "$p" "$t" "$(stat -c %a:%u:%g "$p")" ;;
        esac
    done'"'"' sh {} +
'
snapshot() { docker run --rm -v "$1":/v:ro "$IMAGE" sh -ec "$SNAP_SH" | LC_ALL=C sort; }

echo "-- bind-mounted dirs -> \$DATA_ROOT/<dir>"
mapfile -t BIND_STEPS < <(manifest_steps "$D_MAN" '^# To restore a bind-mounted dir')
[ "${#BIND_STEPS[@]}" -eq 1 ] || { printf '%s\n' ${BIND_STEPS[@]+"${BIND_STEPS[@]}"} >&2; die "expected 1 bind-mount restore command, got ${#BIND_STEPS[@]}"; }
case "${BIND_STEPS[0]}" in "docker run "*"\"$DDATA/<dir>\":/target"*) ;; *) die "bind-mount step does not use DATA_ROOT ($DDATA): ${BIND_STEPS[0]}" ;; esac
for d in authentik notebooks; do
    snapshot "$DDATA/$d" > "$WORK/$d.before"
    docker run --rm -v "$DDATA":/d "$IMAGE" rm -rf "/d/$d"   # the manifest says: move it aside
    [ ! -e "$DDATA/$d" ] || die "could not wipe $DDATA/$d"
    run_step "$D_RUN" "${BIND_STEPS[0]}" "<dir>=$d" "<file>=$d"
    snapshot "$DDATA/$d" > "$WORK/$d.after"
    compare "$d (bind-mounted dir)" "$WORK/$d.before" "$WORK/$d.after"
done
grep -q '^\./postgres|directory|700:70:70$' "$WORK/authentik.after" || fail "authentik/postgres is not 0700 70:70 after the restore"
grep -q '^\.|directory|750:0:0$' "$WORK/authentik.after" || fail "the top of authentik did not get its mode back"
grep -q '^\.|directory|2775:1000:100$' "$WORK/notebooks.after" || fail "the top of notebooks did not get its owner and mode back"

echo "-- volume copies -> new volumes"
mapfile -t VOL_STEPS < <(manifest_steps "$D_MAN" '^# To restore a volume')
[ "${#VOL_STEPS[@]}" -eq 5 ] || die "expected 5 volume restore commands, got ${#VOL_STEPS[@]}"
grep -q '^# Use the volume steps under Restore Instructions, with <file> = <name>.<volume>' "$D_MAN" \
    || fail "the Volume copies section does not say how to restore a copy"
for i in 0 1; do
    line="$COPIES_BASE.${COPY_VOLS[$i]}.tar.gz <- volume ${COPY_VOLS[$i]} (not mounted)"
    grep -qxF "$line" "$D_MAN" || fail "Volume copies does not list: $line"
    archive=${line%% <- *}
    CREATED_VOLS+=("${COPY_DSTS[$i]}")
    for step in "${VOL_STEPS[@]}"; do
        run_step "$D_RUN" "$step" "<volume-name>=${COPY_DSTS[$i]}" "<file>=${archive%.tar.gz}"
    done
    snapshot "${COPY_VOLS[$i]}" > "$WORK/copy$i.before"
    snapshot "${COPY_DSTS[$i]}" > "$WORK/copy$i.after"
    compare "volume copy ${COPY_VOLS[$i]}" "$WORK/copy$i.before" "$WORK/copy$i.after"
done
grep -q "copy 1" <(docker run --rm -v "${COPY_DSTS[1]}":/v:ro "$IMAGE" cat /v/marker.txt) \
    || fail "the second copy did not restore the second volume's data"

echo "-- PostgreSQL dump -> a fresh container"
mapfile -t PG_STEPS < <(manifest_steps "$D_MAN" '^# To restore a PostgreSQL dump')
[ "${#PG_STEPS[@]}" -eq 2 ] || die "expected 2 PostgreSQL restore commands (check, restore), got ${#PG_STEPS[@]}"
# The completeness check passes on the real dump and fails on a cut-off one
run_step "$D_RUN" "${PG_STEPS[0]}" "<file>=$PG_SRC-dump"
gunzip -c "$D_RUN/$PG_SRC-dump.sql.gz" > "$WORK/full-dump.sql"
head -n 40 "$WORK/full-dump.sql" | gzip > "$WORK/cut-dump.sql.gz"
cmd=${PG_STEPS[0]//<file>/cut-dump}
if (cd "$WORK" && eval "$cmd") >/dev/null 2>&1; then fail "the dump check passed a cut-off dump"; fi
pg_start "$PG_DST"
# Like configs/postgres/init.sql on a fresh shared postgres: the roles and
# databases of the services exist, empty, before the dump is restored.
psql_in "$PG_DST" -d postgres <<'SQL'
CREATE ROLE app LOGIN PASSWORD 'another';
CREATE DATABASE app OWNER app;
SQL
run_step "$D_RUN" "${PG_STEPS[1]} 2> $WORK/pg-restore.err" \
    "<file>=$PG_SRC-dump" "<container>=$PG_DST" "<user>=admin"
# The manifest says "already exists" errors are expected and no other is
if grep -qv 'already exists' < <(grep -i 'error' "$WORK/pg-restore.err"); then
    cat "$WORK/pg-restore.err" >&2
    fail "the dump restore printed errors other than \"already exists\""
fi
# pg_dumpall of both clusters must match (\restrict lines carry a random key)
dumpall() { docker exec "$1" pg_dumpall -U admin | grep -v -e '^\\restrict ' -e '^\\unrestrict '; }
dumpall "$PG_SRC" > "$WORK/pg.before"
dumpall "$PG_DST" > "$WORK/pg.after"
compare "postgres (pg_dumpall)" "$WORK/pg.before" "$WORK/pg.after"
[ "$(psql_in "$PG_DST" -d app -tAc 'select count(*) from items')" = 500 ] || fail "app.items does not have its 500 rows"
[ "$(psql_in "$PG_DST" -d other -tAc "select v->>'x' from notes where k = 'a'")" = 1 ] || fail "other.notes lost its data"
# Loaded again it would double rows and still end without an error: it must stop instead
load_again() { # load_again <databases it has to name>
    run_step "$D_RUN" "${PG_STEPS[1]} > $WORK/pg-again.out 2>&1" \
        "<file>=$PG_SRC-dump" "<container>=$PG_DST" "<user>=admin"
    cat "$WORK/pg-again.out"
    grep -q "^STOP: nothing was loaded\. $PG_DST .*cannot be read: $1\$" "$WORK/pg-again.out" \
        || fail "the dump step did not stop at the tables of: $1"
}
load_again "app other"
dumpall "$PG_DST" > "$WORK/pg.again"
compare "postgres after a second try" "$WORK/pg.before" "$WORK/pg.again"
# The database that is restored is gone: tables in another one still stop the load
psql_in "$PG_DST" -d postgres -c 'DROP DATABASE app'
load_again "other"
# With no tables left anywhere it loads, and creates the databases that are missing
psql_in "$PG_DST" -d postgres -c 'DROP DATABASE other'
run_step "$D_RUN" "${PG_STEPS[1]} 2> $WORK/pg-restore.err" \
    "<file>=$PG_SRC-dump" "<container>=$PG_DST" "<user>=admin"
dumpall "$PG_DST" > "$WORK/pg.absent"
compare "postgres restored where the databases were missing" "$WORK/pg.before" "$WORK/pg.absent"

if [ "$FAIL" -ne 0 ]; then
    echo "RESULT: FAIL" >&2
    exit 1
fi
echo "RESULT: PASS (these archive kinds restored with the MANIFEST steps)"
