#!/usr/bin/env bash
# Test harness for scripts/backup.sh. Runs the real script against a stub
# `docker` / `mc` on PATH and a temporary DATA_ROOT / BACKUP_ROOT, so it needs
# no Docker daemon, no root and no /data. What it can NOT prove: that the real
# docker CLI, alpine image, pg_dumpall or mc behave the way the stubs do.
#
# Usage: bash scripts/tests/test-backup.sh      (exit 0 = all tests passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "$HERE/.." && pwd)/backup.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}

# ── stubs ─────────────────────────────────────────────────────────────────────
STUB="$WORK/bin"
mkdir -p "$STUB"

# docker stub. Knobs (env):
#   STUB_DOCKER_DOWN=1        `docker info` fails like a stopped daemon
#   STUB_CONTAINERS="a b"     containers `docker ps -a --format {{.Names}}` lists (exist, any state)
#   STUB_PS_FAIL=1            `docker ps -a --format` fails (docker cannot say)
#   STUB_VOLUMES="a b"        names `docker volume ls -q` prints / inspect knows
#   STUB_FAIL_SOURCES="x y"   `docker run` for these sources writes half an
#                             archive, prints to stderr and exits 1
#   STUB_PG_RUNNING="c d"     containers `docker inspect` reports running; so are the two core
#                             databases when they are in STUB_CONTAINERS
#   STUB_STOPPED="c d"        containers that exist and are not running, whatever the others say
#   STUB_MC_ALIAS=1          `docker exec <c> mc ls local` succeeds (alias configured)
#   STUB_MC_ALIAS_FILE=file  `mc alias set` with the container's keys succeeds and creates
#                            <file>; the alias works once it exists. Unset: it is refused
#   STUB_MC_PIPE_FAIL=name   `mc pipe` of that file name fails
#   STUB_MC_PIPE_EARLY=name  `mc pipe` of that file name fails without reading anything
#   STUB_MC_PIPE_TERM=name   `mc pipe` of that file name sends SIGTERM to the script only
#                            (a manual kill): the upload itself goes on to its end
#   STUB_MC_PIPE_KILL=name   same with SIGKILL, and nothing is stored (power loss)
#   STUB_MC_REPORT_TERM=1    as PIPE_TERM, for the manifest upload after the datasets
#   STUB_CUT=name            the docker CLI dies while it sends that file (Ctrl-C, systemd
#                            stop): stdin ends early and the script gets SIGTERM
#   STUB_CUT_DEAF=1          with STUB_CUT: what the container then prints goes nowhere
#                            either (writing it raises SIGPIPE)
#   STUB_MC_LS_FAIL=run      `mc ls` of that run's directory fails; STUB_MC_CAT_FAIL=run:
#                            reading its manifest does
#   STUB_MC_NO_BUCKET=1      MinIO has no 'backups' bucket
#   STUB_MINIO_STORE=dir     where `mc pipe` stores objects (<dir>/local/backups/...)
#   STUB_MINIO_LOG=file      mc invocations are appended here
#   STUB_DOCKER_LOG=file      `docker run` and `docker kill` append their arguments
#   STUB_CHOWN_LOG=file       the container-side chown appends its arguments
#   STUB_SNAPSHOT_SOURCE=src  before archiving <src>, copy the run directory, the list
#   STUB_SNAPSHOT_DIR=dir     of BACKUP_ROOT and STUB_MINIO_STORE into <dir>
#   STUB_HANG_SOURCE=src      `docker run` for <src> writes half an archive, puts its pid
#   STUB_HANG_PIDFILE=file    into <file> and hangs until `docker rm -f` ends it, also when
#                             the docker client is killed
#   STUB_HANG_LS=1            the first `docker volume ls` takes 3 s (STUB_HANG_PIDFILE as above)
#   STUB_RM_SIGNAL=1          `docker rm` sends SIGTERM to the script: a second signal
#   STUB_CORRUPT_SOURCE=src   `docker run` for <src> succeeds, but its archive is not readable
#   STUB_FULL_MANIFEST=src    `docker run` for <src> makes the first write of the manifest fail as
#                             on a full disk
#   STUB_BLOCK_UPDATE=src     `docker run` for <src> makes the manifest unreplaceable
#   STUB_LOCK_LOG=file        each `docker run` and `mc pipe` appends whether the run
#                             directory is locked at that moment
cat > "$STUB/docker" <<'EOF'
#!/usr/bin/env bash
in_list() { local x; for x in $2; do [ "$x" = "$1" ] && return 0; done; return 1; }
lock_state() { # lock_state <what> <run dir>
  [ -n "${STUB_LOCK_LOG:-}" ] || return 0
  if flock -n -s "$2" true; then echo "$1 free"; else echo "$1 held"; fi >> "$STUB_LOCK_LOG"
}
case "$1" in
  info)
    if [ -n "${STUB_DOCKER_DOWN:-}" ]; then
      echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock" >&2
      exit 1
    fi
    echo "Server Version: stub" ;;
  volume)
    case "$2" in
      inspect) in_list "$3" "${STUB_VOLUMES:-}" ;;
      ls)
        if [ -n "${STUB_HANG_LS:-}" ] && [ ! -e "$STUB_HANG_PIDFILE" ]; then echo $$ > "$STUB_HANG_PIDFILE"; sleep 3; fi
        for v in ${STUB_VOLUMES:-}; do echo "$v"; done ;;
    esac ;;
  ps)
    # `docker ps -a --format {{.Names}}`: the containers in STUB_CONTAINERS (any state)
    case " $* " in *" --format "*) [ -n "${STUB_PS_FAIL:-}" ] && exit 1; for c in ${STUB_CONTAINERS:-} ${STUB_STOPPED:-}; do echo "$c"; done; exit 0 ;; esac
    # `docker ps -aq --filter volume=<v>`: prints an id when v is in STUB_VOLUMES_IN_USE
    for a in "$@"; do case "$a" in volume=*) in_list "${a#volume=}" "${STUB_VOLUMES_IN_USE:-}" && echo "container-id" ;; esac; done ;;
  inspect)
    c=${!#}
    running=${STUB_PG_RUNNING:-}
    for d in postgres authentik-postgres; do in_list "$d" "${STUB_CONTAINERS:-}" && running+=" $d"; done
    if in_list "$c" "${STUB_STOPPED:-}"; then echo false
    elif in_list "$c" "$running"; then echo true; else
      echo "Error: No such object: $c" >&2; exit 1; fi ;;
  exec)
    shift
    while [ $# -gt 0 ]; do case "$1" in -i|-t|-it) shift ;; -e) shift 2 ;; *) break ;; esac; done
    container=$1; shift
    if [ "$1" = mc ] || [ "$1" = sh ]; then
      # Run "inside the minio container": its own keys, and the mc stub below on PATH
      export STUB_CONTAINER=$container STUB_SCRIPT_PID=$PPID
      export MINIO_ROOT_USER=fake-root-user MINIO_ROOT_PASSWORD=fake-root-secret
      if [ -n "${STUB_CUT:-}" ] && [[ " $* " == *"/$STUB_CUT "* ]]; then
        if [ -n "${STUB_CUT_DEAF:-}" ]; then exec 2> >(:); wait "$!"; fi   # a pipe nobody reads
        head -c 5 | TMPDIR="$STUB_CONTAINER_TMP" PATH="$STUB_CONTAINER_BIN:$PATH" "$@"
        kill -TERM "$PPID"
        exit 143
      fi
      TMPDIR="$STUB_CONTAINER_TMP" PATH="$STUB_CONTAINER_BIN:$PATH" exec "$@"
    else
      echo "-- stub dump of $container"
    fi ;;
  run)
    shift
    src="" dst="" script="" file=""
    echo "docker run $*" >> "${STUB_DOCKER_LOG:-/dev/null}"
    while [ $# -gt 0 ]; do
      case "$1" in
        -v) case "$2" in
              *:/source:ro) src=${2%:/source:ro} ;;
              *:/backup) dst=${2%:/backup} ;;
            esac
            shift 2 ;;
        -e) export "${2?}"; shift 2 ;;
        --rm) shift ;;
        alpine) shift; break ;;
        *) shift ;;
      esac
    done
    lock_state run "$dst"
    # remaining: sh -c '<script>' sh <name>.tar.gz   (script uses /source, /backup)
    script=$3 file=$5
    out="$dst/$file"
    if [ -n "${STUB_SNAPSHOT_SOURCE:-}" ] && [ "$src" = "$STUB_SNAPSHOT_SOURCE" ]; then
      mkdir -p "$STUB_SNAPSHOT_DIR"
      cp -R "$dst" "$STUB_SNAPSHOT_DIR/run"
      ls "$(dirname "$dst")" > "$STUB_SNAPSHOT_DIR/root-list"
      [ -d "${STUB_MINIO_STORE:-}" ] && cp -R "$STUB_MINIO_STORE" "$STUB_SNAPSHOT_DIR/minio"
    fi
    if [ -n "${STUB_HANG_SOURCE:-}" ] && [ "$src" = "$STUB_HANG_SOURCE" ]; then
      printf 'partial' > "$out"
      setsid sleep 60 > /dev/null 2>&1 &    # bounded, so a run that never ends it fails instead of hanging
      echo $! > "$STUB_HANG_PIDFILE.tmp" && mv "$STUB_HANG_PIDFILE.tmp" "$STUB_HANG_PIDFILE"
      wait "$!"; exit
    fi
    if [ -n "${STUB_CORRUPT_SOURCE:-}" ] && [ "$src" = "$STUB_CORRUPT_SOURCE" ]; then
      echo "not gzip" > "$out"; exit 0
    fi
    if [ -n "${STUB_FULL_MANIFEST:-}" ] && [ "$src" = "$STUB_FULL_MANIFEST" ]; then
      ln -s /dev/full "$dst/MANIFEST.txt"
    fi
    if [ -n "${STUB_BLOCK_UPDATE:-}" ] && [ "$src" = "$STUB_BLOCK_UPDATE" ]; then
      mkdir "$dst/.MANIFEST.txt.new"
    fi
    if in_list "$src" "${STUB_FAIL_SOURCES:-}"; then
      printf 'partial' > "$out"
      echo "tar: /source/big.db: Read error at byte 0: Input/output error" >&2
      exit 1
    fi
    # Run the script for real against a throwaway source tree. The container's
    # chown is replaced by a recorder (the test user cannot chown to others, and
    # an unprivileged chown to oneself proves nothing). umask 022 stands in for
    # root's default inside the container, which the host's umask 077 never reaches.
    tree=$(mktemp -d)
    echo "stub archive of $src" > "$tree/data.txt"
    script=${script//\/source/$tree}
    script=${script//\/backup\//$dst/}
    umask 022
    PATH="$STUB_CONTAINER_BIN:$PATH" sh -c "$script" sh "$file" "${@:6}"
    rc=$?
    rm -rf "$tree"
    exit $rc ;;
  rm)   # docker rm -f <name>
    echo "docker rm $3" >> "${STUB_DOCKER_LOG:-/dev/null}"
    # the parent is `timeout`, its parent the script
    [ -z "${STUB_RM_SIGNAL:-}" ] || kill -TERM "$(ps -o ppid= -p "$PPID" | tr -d ' ')"
    # "ended" is logged only if the container was still running
    [ -s "${STUB_HANG_PIDFILE:-}" ] && kill "$(cat "$STUB_HANG_PIDFILE")" 2>/dev/null &&
      echo "ended $3" >> "${STUB_DOCKER_LOG:-/dev/null}" ;;
  *) echo "stub docker: unhandled: $*" >&2; exit 99 ;;
esac
EOF

# `chown` and `mc` as seen inside the stub containers
mkdir -p "$WORK/container-bin"
STUB_CONTAINER_BIN="$WORK/container-bin"
export STUB_CONTAINER_BIN
# /tmp of the minio container: every upload has to leave it empty
export STUB_CONTAINER_TMP="$WORK/container-tmp"
mkdir -p "$STUB_CONTAINER_TMP"

# mc inside the minio container. As with the real one, `mc pipe` creates the object
# only when its input ends.
cat > "$STUB_CONTAINER_BIN/mc" <<'EOF'
#!/usr/bin/env bash
echo "docker exec $STUB_CONTAINER mc $*" >> "${STUB_MINIO_LOG:-/dev/null}"
alias_works() { [ -n "${STUB_MC_ALIAS:-}" ] || [ -f "${STUB_MC_ALIAS_FILE:-/nonexistent}" ]; }
case "$1" in
  alias)   # alias set <name> <url>: the two keys come on stdin
    read -r user; read -r password
    if [ -n "${STUB_MC_ALIAS_FILE:-}" ] && [ "$user" = "$MINIO_ROOT_USER" ] &&
       [ "$password" = "$MINIO_ROOT_PASSWORD" ]; then
      : > "$STUB_MC_ALIAS_FILE"
    else
      echo "mc: <ERROR> Unable to initialize new alias from the provided credentials." >&2; exit 1
    fi ;;
  ls)
    alias_works || exit 1
    if [ -n "${STUB_MC_NO_BUCKET:-}" ] && [[ "$2" == local/backups* ]]; then
      echo "mc: <ERROR> Unable to list folder. Bucket \`backups\` does not exist." >&2; exit 1
    fi
    if [[ "$2" == */* ]]; then   # mc ls local/backups/: one line per stored run
      for d in "$STUB_MINIO_STORE/$2"*/; do
        [ -d "$d" ] && echo "[2026-01-01 00:00:00 UTC]     0B $(basename "$d")/"
      done
    fi
    # mc ls local/backups/<run>/: its files
    if [[ "$2" == local/backups/?* ]]; then
      if [ "$(basename "$2")" = "${STUB_MC_LS_FAIL:-}" ]; then echo "mc: <ERROR> Unable to list folder." >&2; exit 1; fi
      for f in "$STUB_MINIO_STORE/$2"*; do
        [ -f "$f" ] && echo "[2026-01-01 00:00:00 UTC]   123B STANDARD $(basename "$f")"
      done
    fi
    exit 0 ;;
  cat)
    if [ "$(basename "$(dirname "$2")")" = "${STUB_MC_CAT_FAIL:-}" ]; then echo "mc: <ERROR> Unable to read." >&2; exit 1; fi
    cat "$STUB_MINIO_STORE/$2" ;;
  rm)
    target=${!#}
    echo "removed $target" >> "${STUB_MINIO_LOG:-/dev/null}"
    rm -rf "$STUB_MINIO_STORE/${target%/}" ;;
  pipe)
    name=$(basename "$2")
    if [ -n "${STUB_LOCK_LOG:-}" ]; then
      if flock -n -s "$BACKUP_ROOT/$(basename "$(dirname "$2")")" true; then echo "pipe free"; else echo "pipe held"; fi >> "$STUB_LOCK_LOG"
    fi
    if [ "$name" = "${STUB_MC_PIPE_EARLY:-}" ]; then
      echo "mc: <ERROR> Unable to initialize." >&2; exit 1
    fi
    if [ -n "${STUB_MC_NO_BUCKET:-}" ] || [ "$name" = "${STUB_MC_PIPE_FAIL:-}" ]; then
      echo "mc: <ERROR> Unable to write to bucket." >&2; cat > /dev/null; exit 1
    fi
    if [ "$name" = "${STUB_MC_PIPE_KILL:-}" ]; then
      kill -KILL "$STUB_SCRIPT_PID"; cat > /dev/null; exit 1
    fi
    [ "$name" != "${STUB_MC_PIPE_TERM:-}" ] || kill -TERM "$STUB_SCRIPT_PID"
    if [ -n "${STUB_MC_REPORT_TERM:-}" ] && [ "$name" = MANIFEST.txt ] &&
       [ -f "$STUB_MINIO_STORE/$(dirname "$2")/datasets.tar.gz" ]; then kill -TERM "$STUB_SCRIPT_PID"; fi
    part=$(mktemp "$STUB_CONTAINER_BIN.part.XXXXXX")   # not in the container's /tmp
    cat > "$part" && mkdir -p "$STUB_MINIO_STORE/$(dirname "$2")" && mv "$part" "$STUB_MINIO_STORE/$2" ;;
  *) echo "stub mc: unhandled: $*" >&2; exit 99 ;;
esac
EOF

# `chown`: record, do not act
cat > "$STUB_CONTAINER_BIN/chown" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "${STUB_CHOWN_LOG:-/dev/null}"
EOF

# Host mc stub. There is no host mc any more (mc runs inside the minio
# container), so this only records that backup.sh wrongly called it.
cat > "$STUB/mc" <<EOF
#!/usr/bin/env bash
touch "$WORK/host-mc-called"
exit 0
EOF

# du stub: STUB_DU_FAIL=1 makes it fail, forcing an unexpected set -e abort
REAL_DU="$(command -v du)"
cat > "$STUB/du" <<EOF
#!/usr/bin/env bash
if [ -n "\${STUB_DU_FAIL:-}" ]; then echo "du: stub failure" >&2; exit 1; fi
exec "$REAL_DU" "\$@"
EOF
chmod +x "$STUB"/* "$STUB_CONTAINER_BIN"/*

# ── helpers ───────────────────────────────────────────────────────────────────
ALL_VOLUMES="ai-webui_open-webui-data ai-training_label-studio-data ai-storage_postgres-data ai-monitoring_prometheus-data ai-monitoring_grafana-data ai-storage_qdrant-data"
# The core volumes (absent = FAILED) without the optional prometheus / grafana ones.
CORE_CONTAINERS="open-webui label-studio postgres qdrant"
CORE_VOLUMES="ai-webui_open-webui-data ai-training_label-studio-data ai-storage_postgres-data ai-storage_qdrant-data"
N=0

# new_env: fresh DATA_ROOT/BACKUP_ROOT for one test case
new_env() {
    N=$((N + 1))
    DATA="$WORK/case$N/data"
    ROOT="$WORK/case$N/backups"
    mkdir -p "$DATA/n8n" "$DATA/authentik" "$ROOT"
    echo "n8n" > "$DATA/n8n/database.sqlite"
}

# make_repo: a throwaway repo layout (scripts/backup.sh, configs/, docker/.env)
# so a test can control REPO_ROOT, which backup.sh derives from its own path.
make_repo() {
    REPO="$WORK/case$N/repo"
    mkdir -p "$REPO/scripts/lib" "$REPO/configs" "$REPO/docker"
    cp "$SCRIPT" "$REPO/scripts/backup.sh"
    cp -R "$(dirname "$SCRIPT")/lib" "$REPO/scripts/"
    echo "x: 1" > "$REPO/configs/a.yml"
    printf 'AUTHENTIK_SECRET_KEY=s3cret\n' > "$REPO/docker/.env"
    chmod 644 "$REPO/docker/.env"
}

# run_backup <args...>: runs backup.sh; sets RC and OUT, and RUN to the new run dir.
# DISABLED_SERVICES and BACKUP_INCLUDE_DATASETS are passed on, empty by default, so the
# checkout's own docker/.env is never read; DISABLED_FROM_FILE=1 / DATASETS_FROM_FILE=1
# unset one, so the script reads it from docker/.env.
run_backup() {
    # `env` wants its -u options before the first NAME=value
    local unset=() set=()
    if [ -n "${DISABLED_FROM_FILE:-}" ]; then unset+=(-u DISABLED_SERVICES)
    else set+=(DISABLED_SERVICES="${DISABLED_SERVICES:-}"); fi
    # same for BACKUP_INCLUDE_DATASETS / DATASETS_FROM_FILE=1
    if [ -n "${DATASETS_FROM_FILE:-}" ]; then unset+=(-u BACKUP_INCLUDE_DATASETS)
    else set+=(BACKUP_INCLUDE_DATASETS="${BACKUP_INCLUDE_DATASETS:-}"); fi
    OUT=$(env ${unset[@]+"${unset[@]}"} ${set[@]+"${set[@]}"} \
          PATH="$STUB:$PATH" DATA_ROOT="$DATA" BACKUP_ROOT="$ROOT" BACKUP_MIN_FREE_GB="${BACKUP_MIN_FREE_GB:-0}" \
          bash "${BACKUP_SH:-$SCRIPT}" "$@" 2>&1)
    RC=$?
    RUN=$(find "$ROOT" -mindepth 1 -maxdepth 1 -type d -newer "$WORK/stamp$N" 2>/dev/null | head -1)
}
stamp() { touch "$WORK/stamp$N"; sleep 1; }

# make_old <dir>: create a directory dated 2020
make_old() { mkdir -p "$1"; touch -d '2020-01-01 00:00:00' "$1"; }

manifest_failed() { # names listed under "## FAILED" in the manifest
    awk '/^## FAILED/{f=1; next} /^##/{f=0} f && NF' "$RUN/MANIFEST.txt"
}

# ── tests ─────────────────────────────────────────────────────────────────────
echo "backup.sh: unknown mode"
new_env
run_backup volume
check "exits 2" [ "$RC" -eq 2 ]
check "prints usage" grep -q "Usage:" <<<"$OUT"
check "names the bad mode" grep -q "Unknown mode: 'volume'" <<<"$OUT"
check "creates no run directory" [ -z "$(ls -A "$ROOT")" ]

echo "backup.sh: --help"
new_env
run_backup --help
check "exits 0" [ "$RC" -eq 0 ]
check "prints usage" grep -q "Usage:" <<<"$OUT"

echo "backup.sh: extra argument"
new_env
run_backup volumes extra
check "exits 2" [ "$RC" -eq 2 ]

# fake_run <run> <mode> <files> [<failed name>...]: a run of some days ago with its manifest;
# mode "none": without one. <files>: names without .tar.gz, or with an ending of their own
fake_run() {
    local dir="$ROOT/$1" mode=$2 files=$3 f
    shift 3
    mkdir -p "$dir"
    for f in $files; do case "$f" in *.*|docker-env) ;; *) f+=.tar.gz ;; esac; echo x > "$dir/$f"; done
    if [ "$mode" != none ]; then
        { echo "# Backup Manifest"; echo "Mode: $mode"; echo ""; echo "## Files"; echo "x.tar.gz"
          if [ $# -gt 0 ]; then echo ""; echo "## FAILED"; printf '%s\n' "$@"; fi
          echo ""; echo "## Restore Instructions"; echo "text"; } > "$dir/MANIFEST.txt"
    fi
    find "$dir" -exec touch -d '3 days ago' {} +
}
# disk_with <MB free>: a df that says so, for run_backup with PATH="$DF:$PATH"
disk_with() {
    DF="$WORK/case$N/df-bin"; mkdir -p "$DF"
    printf '#!/bin/sh\necho "Filesystem 1024-blocks Used Available Capacity Mounted"\necho "/dev/x 1 1 %s 99%% /b"\n' "$(($1 * 1024))" > "$DF/df"
    chmod +x "$DF/df"
}
listed() { sed -n "s|^  $ROOT/\([0-9-]*\) (.*|\1|p" <<<"$OUT" | tr '\n' ' '; }

low_space() { BACKUP_MIN_FREE_GB=${LIMIT:-20} PATH="$DF:$PATH" run_backup volumes; }
CORE="open-webui postgres qdrant postgres-dump.sql.gz"

echo "backup.sh: too little space -> stops, says which runs could be deleted, deletes none"
new_env
disk_with 5120
fake_run 20260101-000000 all "qdrant docker-env" open-webui postgres-dump
fake_run 20260102-000000 none "open-webui postgres.tar.gz.partial"
fake_run 20260103-000000 all "$CORE docker-env"
fake_run 20260104-000000 none ""
mkdir -p "$ROOT/keep-me"
before=$(ls -R "$ROOT")
low_space
check "exits 2" [ "$RC" -eq 2 ]
check "says why" grep -q "Less than 20 GB free on $ROOT (5 GB)" <<<"$OUT"
check "lists the failed and the unfinished runs, not the good one" \
    [ "$(listed)" = "20260104-000000 20260102-000000 20260101-000000 " ]
check "says what failed in them" grep -q "20260101-000000 (.*, failed: open-webui, postgres-dump)" <<<"$OUT"
check "or that they never finished" grep -q "20260102-000000 (.*, never finished)" <<<"$OUT"
check "nothing is deleted or added" [ "$(ls -R "$ROOT")" = "$before" ]
LIMIT=08 low_space
check "a limit of 08 is 8" grep -q "Less than 8 GB free" <<<"$OUT"

echo "backup.sh: ...a run that is still going on is only counted"
exec 8< "$ROOT/20260102-000000"; flock -x 8
low_space
exec 8<&-
check "not listed" [ "$(listed)" = "20260104-000000 20260101-000000 " ]
check "counted" grep -q "1 backup(s) could not be judged" <<<"$OUT"
touch "$ROOT/20260104-000000"
low_space
check "nor is an unfinished one that was written to in the last hours" [ "$(listed)" = "20260102-000000 20260101-000000 " ]

if [ "$(id -u)" -ne 0 ]; then
    chmod 000 "$ROOT/20260101-000000/MANIFEST.txt"
    low_space
    check "nor one whose manifest cannot be read" [ "$(listed)" = "20260102-000000 " ]
    chmod 600 "$ROOT/20260101-000000/MANIFEST.txt"
fi

for mode in datasets models volumes configs all; do
    echo "backup.sh: a run of mode '$mode' that only did not reach MinIO is a good one"
    new_env
    disk_with 5120
    fake_run 20260101-000000 "$mode" x minio-sync
    fake_run 20260102-000000 "$mode" x datasets-minio-sync
    fake_run 20260103-000000 all "x $CORE"
    low_space
    check "names no run" [ -z "$(listed)" ]
    check "and does not call them failed" bash -c '! grep -q "are not named" <<<"$1"' _ "$OUT"
done

echo "backup.sh: each night got less far -> the run with the most in it is not named"
new_env
disk_with 5120
fake_run 20260101-000000 all "open-webui postgres-dump.sql.gz" qdrant
fake_run 20260102-000000 all open-webui aborted
fake_run 20260103-000000 configs project-configs docker-env
fake_run 20260104-000000 all "" aborted
low_space
check "only the empty one is" [ "$(listed)" = "20260104-000000 " ]
check "says that others hold something" grep -q "3 failed or unfinished backup(s) are not named" <<<"$OUT"

echo "backup.sh: the newer full run has no datasets -> the failed one that has them is not named"
new_env
disk_with 5120
fake_run 20260101-000000 all "open-webui datasets" qdrant
fake_run 20260102-000000 all "open-webui qdrant" datasets
low_space
check "names no run" [ -z "$(listed)" ]
check "says that nothing can go" grep -q "No older backup can be deleted without a loss" <<<"$OUT"

echo "backup.sh: a newer run that was killed can hold half a dump -> it replaces nothing"
new_env
disk_with 5120
fake_run 20260101-000000 all "open-webui postgres-dump.sql.gz" qdrant
fake_run 20260102-000000 none "open-webui postgres-dump.sql.gz"
low_space
check "names no run" [ -z "$(listed)" ]

echo "backup.sh: the only docker-env, and checkpoints of other days, are not in a newer run"
for only in docker-env recent-checkpoints; do
    new_env
    disk_with 5120
    fake_run 20260101-000000 all "open-webui $only" qdrant
    fake_run 20260102-000000 volumes "$CORE recent-checkpoints"
    low_space
    check "names no run ($only)" [ -z "$(listed)" ]
done

echo "backup.sh: a run dated in the future, good or failed, does not count as newer"
for failed in "" qdrant; do
    new_env
    disk_with 5120
    fake_run 20260101-000000 all open-webui qdrant
    # shellcheck disable=SC2086  # no argument when nothing failed
    fake_run 20990101-000000 all "open-webui qdrant" $failed
    low_space
    check "names no run (future one: ${failed:-good})" [ -z "$(listed)" ]
done

echo "backup.sh: more than ten -> the rest is counted"
new_env
disk_with 5120
for i in $(seq 10 21); do fake_run "202601$i-000000" none ""; done
low_space
check "ten are listed" [ "$(listed | wc -w)" -eq 10 ]
check "and the number of the others" grep -q "and 2 older ones" <<<"$OUT"

echo "backup.sh: a source fails and the disk is nearly full by then"
new_env
disk_with 300
fake_run 20260101-000000 volumes "" qdrant
fake_run 20260103-000000 all "$CORE"
stamp
PATH="$DF:$PATH" STUB_FAIL_SOURCES=ai-storage_postgres-data STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "says how little is left" grep -q "Only 300 MB free on $ROOT now" <<<"$OUT"
check "lists the failed run, not this one" [ "$(listed)" = "20260101-000000 " ]
check "which is still there" [ -e "$ROOT/20260101-000000/MANIFEST.txt" ]

echo "backup.sh: a source fails with enough space -> nothing about the disk"
new_env
disk_with 50000
fake_run 20260101-000000 volumes "" qdrant
fake_run 20260103-000000 all "$CORE"
stamp
PATH="$DF:$PATH" STUB_FAIL_SOURCES=ai-storage_postgres-data STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "no word about space" bash -c '! grep -q "MB free\|older backup" <<<"$1"' _ "$OUT"

echo "backup.sh: the disk is full when the manifest is written -> says so once"
new_env
disk_with 0
stamp
PATH="$DF:$PATH" STUB_FULL_MANIFEST=ai-storage_qdrant-data STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "says that the disk is full, once" [ "$(grep -c "The backup disk is full ($ROOT): could not write MANIFEST.txt" <<<"$OUT")" -eq 1 ]
check "not one error for every line" bash -c '! grep -q "write error" <<<"$1"' _ "$OUT"
# still the link to /dev/full if the script did not remove it: reading that never ends
if [ -L "$RUN/MANIFEST.txt" ]; then rm -f "$RUN/MANIFEST.txt"; fi
check "the run is not taken for a good one" [ "$(manifest_failed)" = aborted ]

echo "backup.sh: the list of files for the manifest cannot be made -> not a good run"
new_env
NO_LS="$WORK/case$N/bin"; mkdir -p "$NO_LS"
printf '#!/bin/sh\n[ "$1" != -lh ] || exit 1\nexec %s "$@"\n' "$(command -v ls)" > "$NO_LS/ls"
chmod +x "$NO_LS/ls"
stamp
PATH="$NO_LS:$PATH" STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "fails" [ "$RC" -ne 0 ]
check "says why" grep -q "Could not list the files of this run" <<<"$OUT"
check "leaves no manifest that says otherwise" bash -c '! grep -q "^## Restore" "$1"/MANIFEST.txt 2>/dev/null' _ "$RUN"

echo "backup.sh: docker daemon down"
new_env
STUB_DOCKER_DOWN=1 run_backup volumes
check "exits 2" [ "$RC" -eq 2 ]
check "says the daemon is unreachable" grep -q "daemon is not reachable" <<<"$OUT"
check "shows docker's own error" grep -q "Cannot connect to the Docker daemon" <<<"$OUT"
check "creates no run directory" [ -z "$(ls -A "$ROOT")" ]

echo "backup.sh: all volumes succeed"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="postgres authentik-postgres" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "says Backup Complete" grep -q "Backup Complete" <<<"$OUT"
check "has a manifest without FAILED" bash -c '[ -f "$1" ] && ! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
check "archived all 9 sources (prometheus skipped by default)" [ "$(find "$RUN" -name '*.gz' | wc -l)" -eq 9 ]
check "manifest does not list itself" bash -c '! grep -q "  MANIFEST.txt" "$1"' _ "$RUN/MANIFEST.txt"

echo "backup.sh: Dify database gets a logical dump"
new_env
stamp
STUB_VOLUMES="$ALL_VOLUMES ai-dify_dify-db-data" STUB_PG_RUNNING="postgres authentik-postgres dify-db" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "dify-db-dump.sql.gz exists" [ -s "$RUN/dify-db-dump.sql.gz" ]
check "dump is a valid gzip of the container's dump" bash -c 'gzip -dc "$1" | grep -q "stub dump of dify-db"' _ "$RUN/dify-db-dump.sql.gz"
check "dump is mode 600" [ "$(stat -c %a "$RUN/dify-db-dump.sql.gz")" = "600" ]
echo "backup.sh: Dify database not running -> dump SKIPPED"
new_env
stamp
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="postgres" STUB_STOPPED="dify-db" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "manifest SKIPPED line for dify-db-dump" grep -q "^SKIPPED dify-db-dump: container dify-db not running" "$RUN/MANIFEST.txt"

for db in postgres authentik-postgres; do
    dump=$([ "$db" = postgres ] && echo postgres-dump || echo authentik-db-dump)
    echo "backup.sh: $db exists but is not running -> $dump FAILED, nothing pruned"
    new_env
    make_old "$ROOT/20200101-000000"
    stamp
    STUB_VOLUMES="$ALL_VOLUMES" STUB_CONTAINERS="postgres authentik-postgres" STUB_STOPPED="$db" run_backup volumes
    check "exits 1" [ "$RC" -eq 1 ]
    check "manifest FAILED lists only $dump" [ "$(manifest_failed)" = "$dump" ]
    check "says what to do" grep -q "container $db not running.*docker start $db" <<<"$OUT"
    check "the other database is dumped" [ "$(find "$RUN" -name '*-dump.sql.gz' | wc -l)" -eq 1 ]
    check "old run directory is kept" [ -d "$ROOT/20200101-000000" ]
done

echo "backup.sh: an interrupted recreate left postgres renamed -> postgres-dump FAILED, nothing pruned"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_VOLUMES="$ALL_VOLUMES" STUB_CONTAINERS="0a1b2c3d4e5f_postgres" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists only postgres-dump" [ "$(manifest_failed)" = "postgres-dump" ]
check "says where to look" grep -q "docker ps -a.*<hash>_postgres" <<<"$OUT"
check "does not suggest starting it" bash -c '! grep -q "docker start" <<<"$1"' _ "$OUT"
check "old run directory is kept" [ -d "$ROOT/20200101-000000" ]

echo "backup.sh: other containers whose names end in _postgres are not a renamed postgres"
new_env
stamp
STUB_VOLUMES="$ALL_VOLUMES" STUB_CONTAINERS="other_postgres db_postgres 0a1b2c3d4e5f6_postgres" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "postgres-dump is SKIPPED" grep -qx "SKIPPED postgres-dump: no container named postgres" "$RUN/MANIFEST.txt"

echo "backup.sh: no database container -> dumps SKIPPED with that reason"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "all three are SKIPPED, without a guess about why" \
    [ "$(grep -c '^SKIPPED .*-dump: no container named [a-z-]*$' "$RUN/MANIFEST.txt")" = 3 ]
check "retention still runs" [ ! -e "$ROOT/20200101-000000" ]

echo "backup.sh: container-written archives belong to the invoking user"
new_env
stamp
STUB_DOCKER_LOG="$WORK/docker-run$N.log" STUB_CHOWN_LOG="$WORK/chown$N.log" \
STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "passes the invoker's uid and gid" \
    grep -q -- "-e HOST_UID=$(id -u) -e HOST_GID=$(id -g)" "$WORK/docker-run$N.log"
check "still reads sources as root (no --user)" \
    bash -c '! grep -qE -- "(--user|-u )" "$1"' _ "$WORK/docker-run$N.log"
check "chowns every container archive to uid:gid" \
    bash -c '[ "$(grep -c "^$1:$2 /" "$3")" -eq 7 ]' _ "$(id -u)" "$(id -g)" "$WORK/chown$N.log"
check "chown targets the run directory" grep -q " $RUN/qdrant.tar.gz.partial\$" "$WORK/chown$N.log"
check "archives are mode 600 despite the container umask" \
    bash -c '[ -z "$(find "$1" -name "*.tar.gz" ! -perm 600)" ]' _ "$RUN"
check "archives are valid gzip tar" bash -c 'tar tzf "$1" >/dev/null' _ "$RUN/n8n.tar.gz"

echo "backup.sh: one volume fails in the middle"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="postgres authentik-postgres" \
STUB_FAIL_SOURCES="ai-storage_postgres-data" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "says Backup FAILED" grep -q "Backup FAILED" <<<"$OUT"
check "writes a manifest" [ -f "$RUN/MANIFEST.txt" ]
check "manifest FAILED lists only postgres" [ "$(manifest_failed)" = "postgres" ]
check "removes the partial archive" [ ! -e "$RUN/postgres.tar.gz" ]
check "keeps going: volumes after it are archived" [ -f "$RUN/qdrant.tar.gz" ]
check "keeps going: dumps after it are archived" [ -f "$RUN/authentik-db-dump.sql.gz" ]
check "surfaces the tar error in the log" grep -q "Input/output error" <<<"$OUT"
check "skips retention" grep -q "Skipping cleanup" <<<"$OUT"
check "old run directory is kept" [ -d "$ROOT/20200101-000000" ]

echo "backup.sh: retention after a successful run"
new_env
make_old "$ROOT/20200101-000000"          # old run dir: removed
make_old "$ROOT/20200102-000000"          # old run dir: removed
make_old "$ROOT/keep-me"                  # old, not a run dir
make_old "$ROOT/20200103-000000.bak"      # old, run-like but not the pattern
make_old "$ROOT/2020-01-04"               # old, other date format
mkdir -p "$ROOT/20991231-000000"          # recent run dir (mtime now)
touch -d '2020-01-01' "$ROOT/old-file-20200101-000000"
stamp
STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "removes old run directories" [ ! -e "$ROOT/20200101-000000" ]
check "removes every old run directory" [ ! -e "$ROOT/20200102-000000" ]
check "keeps old non-run directory" [ -d "$ROOT/keep-me" ]
check "keeps old run-like .bak directory" [ -d "$ROOT/20200103-000000.bak" ]
check "keeps old directory in another date format" [ -d "$ROOT/2020-01-04" ]
check "keeps old plain file" [ -f "$ROOT/old-file-20200101-000000" ]
check "keeps recent run directory" [ -d "$ROOT/20991231-000000" ]
check "keeps BACKUP_ROOT" [ -d "$ROOT" ]
check "keeps this run" [ -f "$RUN/MANIFEST.txt" ]
check "reports 2 removed" grep -q "Removed 2 of 2 old backup" <<<"$OUT"

echo "backup.sh: retention skipped when nothing was backed up"
new_env
rm -rf "$DATA/n8n" "$DATA/authentik"
make_old "$ROOT/20200101-000000"
stamp
STUB_VOLUMES="" run_backup models
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED says nothing-backed-up" [ "$(manifest_failed)" = "nothing-backed-up" ]
check "old run directory is kept" [ -d "$ROOT/20200101-000000" ]

echo "backup.sh: core volumes entirely absent but deployed -> FAILED, exit 1 (optional ones stay SKIPPED)"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_CONTAINERS="$CORE_CONTAINERS" STUB_VOLUMES="" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "says Backup FAILED" grep -q "Backup FAILED" <<<"$OUT"
check "names the missing core volume" grep -q "Core volume not found: qdrant-data" <<<"$OUT"
check "manifest FAILED lists exactly the four core sources" \
    [ "$(manifest_failed | sort | tr '\n' ' ')" = "label-studio open-webui postgres qdrant " ]
check "no nothing-backed-up marker (the real cause is listed)" bash -c '! grep -qx "nothing-backed-up" "$1"' _ "$RUN/MANIFEST.txt"
check "optional volumes are SKIPPED, not FAILED" \
    bash -c 'grep -q "^SKIPPED grafana: volume not found" "$1" && grep -q "^SKIPPED prometheus: not archived by default" "$1" && grep -q "^SKIPPED dify-db: volume not found" "$1" && grep -q "^SKIPPED dify-storage: volume not found" "$1"' _ "$RUN/MANIFEST.txt"
check "retention is skipped for a failed run" [ -e "$ROOT/20200101-000000" ]

echo "backup.sh: one core volume absent, the rest present -> only that one FAILED"
new_env
stamp
STUB_CONTAINERS="$CORE_CONTAINERS" STUB_VOLUMES="ai-webui_open-webui-data ai-training_label-studio-data ai-storage_postgres-data" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists qdrant only" [ "$(manifest_failed)" = "qdrant" ]
check "the others are listed as present, not skipped" bash -c '! grep -qE "^SKIPPED (open-webui|label-studio|postgres):" "$1"' _ "$RUN/MANIFEST.txt"
check "the present core volumes are still archived" \
    bash -c '[ -f "$1/open-webui.tar.gz" ] && [ -f "$1/label-studio.tar.gz" ] && [ -f "$1/postgres.tar.gz" ]' _ "$RUN"
check "no qdrant archive" [ ! -e "$RUN/qdrant.tar.gz" ]

echo "backup.sh: core volumes absent and the services never created -> SKIPPED, exit 0"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_CONTAINERS="" STUB_VOLUMES="" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
for n in open-webui label-studio postgres qdrant; do
    check "$n is SKIPPED and the reason says it was never created" \
        grep -q "^SKIPPED $n: volume not found and container $n never created (service not deployed)" "$RUN/MANIFEST.txt"
done
check "warns instead of an error" bash -c 'grep -q "never deployed on this host" <<<"$1" && ! grep -q "Core volume not found" <<<"$1"' _ "$OUT"
check "retention still runs" [ ! -e "$ROOT/20200101-000000" ]

echo "backup.sh: only qdrant is deployed and its volume is gone -> only qdrant FAILED"
new_env
stamp
STUB_CONTAINERS="qdrant" STUB_VOLUMES="" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists qdrant only" [ "$(manifest_failed)" = "qdrant" ]
check "the others are SKIPPED as never deployed" \
    bash -c '[ "$(grep -c "^SKIPPED \(open-webui\|label-studio\|postgres\): volume not found and container .* never created" "$1")" = 3 ]' _ "$RUN/MANIFEST.txt"
check "the error says the service is deployed" grep -q "Core volume not found: qdrant-data, but its service is deployed (container qdrant exists)" <<<"$OUT"

echo "backup.sh: only Authentik's postgres exists -> the storage postgres volume is SKIPPED (exact container name)"
new_env
stamp
STUB_CONTAINERS="authentik-postgres $CORE_CONTAINERS" STUB_VOLUMES="$CORE_VOLUMES" run_backup volumes
check "exits 0 (all four volumes present)" [ "$RC" -eq 0 ]
new_env
stamp
STUB_CONTAINERS="authentik-postgres open-webui label-studio qdrant" STUB_VOLUMES="ai-webui_open-webui-data ai-training_label-studio-data ai-storage_qdrant-data" run_backup volumes
check "exits 0: authentik-postgres is not the storage postgres" [ "$RC" -eq 0 ]
check "postgres is SKIPPED" grep -q "^SKIPPED postgres: volume not found and container postgres never created" "$RUN/MANIFEST.txt"
new_env
stamp
STUB_CONTAINERS="postgres open-webui label-studio qdrant" STUB_VOLUMES="ai-webui_open-webui-data ai-training_label-studio-data ai-storage_qdrant-data" run_backup volumes
check "storage postgres container exists but its volume is gone: FAILED (strict)" [ "$RC" -eq 1 ] && [ "$(manifest_failed)" = "postgres" ]

echo "backup.sh: docker cannot list containers and a core volume is gone -> FAILED"
new_env
stamp
STUB_PS_FAIL=1 STUB_CONTAINERS="" STUB_VOLUMES="ai-webui_open-webui-data ai-training_label-studio-data ai-storage_postgres-data" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists qdrant and invokeai-db, the core dumps, and the MinIO copy (they may be deployed)" \
    [ "$(manifest_failed)" = $'invokeai-db\npostgres-dump\nauthentik-db-dump\nqdrant\nminio-sync' ]
check "says so for a dump" grep -q "docker could not say whether container postgres is running" <<<"$OUT"
check "Dify's dump is only SKIPPED" grep -q "^SKIPPED dify-db-dump: docker could not say" "$RUN/MANIFEST.txt"
check "the error says docker could not say" grep -q "docker could not say whether 'qdrant' is deployed" <<<"$OUT"

echo "backup.sh: optional volumes absent, core present -> exit 0"
new_env
stamp
STUB_VOLUMES="$CORE_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
check "grafana and dify are SKIPPED" \
    bash -c '[ "$(grep -c "^SKIPPED \(grafana\|dify-db\|dify-storage\): volume not found" "$1")" = 3 ]' _ "$RUN/MANIFEST.txt"
check "prometheus is SKIPPED because it is off by default" grep -q "^SKIPPED prometheus: not archived by default" "$RUN/MANIFEST.txt"

echo "backup.sh: Prometheus TSDB is skipped by default, included with BACKUP_PROMETHEUS=1"
new_env
stamp
STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "no prometheus archive although the volume exists" [ ! -e "$RUN/prometheus.tar.gz" ]
check "manifest records the skip with the reason" grep -q "^SKIPPED prometheus: not archived by default (set BACKUP_PROMETHEUS=1)" "$RUN/MANIFEST.txt"
check "log says so and why" bash -c 'grep -q "Skipping the Prometheus TSDB" <<<"$1" && grep -q "crash-consistent" <<<"$1" && grep -q "BACKUP_PROMETHEUS=1" <<<"$1"' _ "$OUT"
check "grafana is still archived" [ -f "$RUN/grafana.tar.gz" ]
new_env
stamp
BACKUP_PROMETHEUS=1 STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "prometheus archive is written" [ -f "$RUN/prometheus.tar.gz" ]
check "manifest no longer skips prometheus" bash -c '! grep -q "^SKIPPED prometheus:" "$1"' _ "$RUN/MANIFEST.txt"

echo "backup.sh: unexpected abort mid-run (set -e)"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_VOLUMES="$ALL_VOLUMES" STUB_DU_FAIL=1 run_backup volumes
check "exits non-zero" [ "$RC" -ne 0 ]
check "says it aborted" grep -q "aborted" <<<"$OUT"
check "still writes a manifest" [ -f "$RUN/MANIFEST.txt" ]
check "manifest FAILED says aborted" grep -qx "aborted" <(manifest_failed)
check "and what was not reached" grep -q "^## Not reached (the run stopped before these, so they are NOT in it)" "$RUN/MANIFEST.txt"
check "old run directory is kept" [ -d "$ROOT/20200101-000000" ]

# stop_during <signal> <source> <mode> [NAME=value...]: send <signal> to the script (and to
# nothing else) while the container for <source> writes its archive. Sets RC, OUT, RUN,
# TOOK (seconds until the script had ended) and LOG. With DEAD_READER=1 the output goes to
# a pipe whose reader is gone by then, as with Ctrl-C on `backup.sh | tee`; OUT is empty.
DEAD_READER=""
stop_during() {
    local sink="$WORK/case$N/out" reader=""
    local signal=$1 source=$2 mode=$3 pidfile="$WORK/case$N/hang.pid" script_pid began
    shift 3
    LOG="$WORK/case$N/docker.log"
    stamp
    : > "$sink"
    if [ -n "$DEAD_READER" ]; then
        sink="$WORK/case$N/pipe"; mkfifo "$sink"
        cat "$sink" > /dev/null & reader=$!
    fi
    # python3: a background job of this shell ignores INT, and Ctrl-C has to be tried too. Python
    # itself ignores PIPE; the script must get that one as a terminal would give it
    env DISABLED_SERVICES= BACKUP_INCLUDE_DATASETS= PATH="$STUB:$PATH" DATA_ROOT="$DATA" \
        BACKUP_ROOT="$ROOT" BACKUP_MIN_FREE_GB=0 STUB_VOLUMES="$ALL_VOLUMES" STUB_DOCKER_LOG="$LOG" \
        STUB_HANG_SOURCE="$source" STUB_HANG_PIDFILE="$pidfile" "$@" \
        python3 -c 'import os,signal,sys; [signal.signal(s, signal.SIG_DFL) for s in (signal.SIGINT, signal.SIGPIPE)]; os.execvp("bash", ["bash"] + sys.argv[1:])' \
        "$SCRIPT" "$mode" > "$sink" 2>&1 &
    script_pid=$!
    while [ ! -s "$pidfile" ] && kill -0 "$script_pid" 2>/dev/null; do sleep 0.1; done
    RUN=$(find "$ROOT" -mindepth 1 -maxdepth 1 -type d -newer "$WORK/stamp$N" | head -1)
    if [ -n "$reader" ]; then kill "$reader"; wait "$reader" 2>/dev/null; fi
    began=$SECONDS
    kill "-$signal" "$script_pid" 2>/dev/null
    wait "$script_pid" 2>/dev/null
    RC=$?
    TOOK=$((SECONDS - began))
    OUT=$(cat "$WORK/case$N/out")
    # still there only when the script failed to end it, or could not (KILL)
    CONTAINER_LEFT=0
    if kill "$(cat "$pidfile")" 2>/dev/null; then CONTAINER_LEFT=1; fi
}
manifest_section() { awk -v h="$1" 'index($0, h) == 1 {f=1; next} /^##/{f=0} f && NF' "$RUN/MANIFEST.txt"; }

for signal in INT TERM; do
    echo "backup.sh: SIG$signal while a volume is archived -> stops at once, says what is missing"
    new_env
    make_old "$ROOT/20200101-000000"
    stop_during "$signal" ai-storage_postgres-data volumes
    check "exits with the signal's code" [ "$RC" -eq "$([ "$signal" = INT ] && echo 130 || echo 143)" ]
    check "without waiting for the archive" [ "$TOOK" -lt 20 ]
    check "ends the container, by the name it gave it" \
        bash -c 'name=$(sed -n "s/^docker run --rm --name \([^ ]*-postgres-[^ ]*\) .*/\1/p" "$1"); [ -n "$name" ] && grep -qxF "ended $name" "$1"' _ "$LOG"
    check "and leaves none" [ "$CONTAINER_LEFT" -eq 0 ]
    check "says that it is stopping, and at what" grep -q "is stopping: .*(postgres)" <<<"$OUT"
    check "leaves no half archive, under either name" bash -c '[ -z "$(find "$1" -name "postgres*")" ]' _ "$RUN"
    check "keeps the archives that were done" [ -s "$RUN/open-webui.tar.gz" ]
    check "manifest FAILED says aborted and names the source" [ "$(manifest_failed | tr '\n' ' ')" = "aborted postgres " ]
    check "and lists what was not reached, in order" \
        [ "$(manifest_section "## Not reached" | tr '\n' ' ')" = "dify-db dify-storage dify-plugin-storage postgres-dump dify-db-dump authentik-db-dump grafana alertmanager comfyui-custom-nodes qdrant " ]
    check "keeps the old run" [ -d "$ROOT/20200101-000000" ]
done

for signal in INT HUP; do
    echo "backup.sh: SIG$signal while nobody reads the output any more -> cleans up all the same"
    new_env
    DEAD_READER=1 stop_during "$signal" ai-storage_postgres-data volumes
    check "exits with the signal's code" [ "$RC" -eq "$([ "$signal" = INT ] && echo 130 || echo 129)" ]
    check "leaves no container" [ "$CONTAINER_LEFT" -eq 0 ]
    check "and no half archive" bash -c '[ -z "$(find "$1" -name "postgres*")" ]' _ "$RUN"
    check "manifest FAILED says aborted and names the source" [ "$(manifest_failed | tr '\n' ' ')" = "aborted postgres " ]
done
echo "backup.sh: the same during the datasets of mode 'all'"
new_env
mkdir -p "$DATA/datasets"
DEAD_READER=1 stop_during INT "$DATA/datasets" all BACKUP_INCLUDE_DATASETS=true
check "exits 130" [ "$RC" -eq 130 ]
check "leaves no container" [ "$CONTAINER_LEFT" -eq 0 ]
check "and no half archive" bash -c '[ -z "$(find "$1" -name "datasets*")" ]' _ "$RUN"
check "manifest FAILED lists datasets" [ "$(manifest_failed)" = datasets ]

echo "backup.sh: a second signal during the cleanup does not stop it"
new_env
stop_during TERM ai-storage_postgres-data volumes STUB_RM_SIGNAL=1
check "exits 143" [ "$RC" -eq 143 ]
check "manifest FAILED says aborted and names the source" [ "$(manifest_failed | tr '\n' ' ')" = "aborted postgres " ]

echo "backup.sh: stopped while it looks for the first volume -> that one is listed as missing"
new_env
stop_during TERM none volumes STUB_HANG_LS=1
check "exits 143" [ "$RC" -eq 143 ]
check "manifest FAILED names it" [ "$(manifest_failed | tr '\n' ' ')" = "aborted open-webui " ]
check "the next one was not reached" [ "$(manifest_section "## Not reached" | head -1)" = label-studio ]

echo "backup.sh: SIGTERM while a service directory is archived"
new_env
mkdir -p "$DATA/n8n"
stop_during TERM "$DATA/n8n" volumes
check "manifest FAILED names it" [ "$(manifest_failed | tr '\n' ' ')" = "aborted n8n " ]
check "the next one was not reached" [ "$(manifest_section "## Not reached" | head -1)" = authentik ]

echo "backup.sh: an archive that cannot be read back -> FAILED, not kept"
new_env
stamp
STUB_CORRUPT_SOURCE=ai-storage_postgres-data STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists only postgres" [ "$(manifest_failed)" = postgres ]
check "no file of it is left" bash -c '[ -z "$(find "$1" -name "postgres.*")" ]' _ "$RUN"

echo "backup.sh: an archive that cannot get its final name -> FAILED, the rest goes on"
new_env
NO_MV="$WORK/case$N/bin"; mkdir -p "$NO_MV"
printf '#!/bin/sh\ncase "$*" in *postgres.tar.gz.partial*) echo "mv: Input/output error" >&2; exit 1 ;; esac\nexec %s "$@"\n' "$(command -v mv)" > "$NO_MV/mv"
chmod +x "$NO_MV/mv"
stamp
PATH="$NO_MV:$PATH" STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists only postgres" [ "$(manifest_failed)" = postgres ]
check "no file of it is left" bash -c '[ -z "$(find "$1" -name "postgres.*")" ]' _ "$RUN"
check "the volumes after it are archived" [ -s "$RUN/qdrant.tar.gz" ]

echo "backup.sh: SIGKILL while a volume is archived -> no file that looks like the archive"
new_env
stop_during KILL ai-storage_postgres-data volumes
check "the half archive is under another name" \
    bash -c '[ ! -e "$1/postgres.tar.gz" ] && [ -e "$1/postgres.tar.gz.partial" ]' _ "$RUN"
check "there is no manifest" [ ! -e "$RUN/MANIFEST.txt" ]

echo "backup.sh: the container cannot be ended -> says so, with its name"
new_env
NO_RM="$WORK/case$N/bin"; mkdir -p "$NO_RM"
printf '#!/bin/sh\n[ "$1" != rm ] || exit 1\nexec "%s" "$@"\n' "$STUB/docker" > "$NO_RM/docker"
chmod +x "$NO_RM/docker"
stop_during TERM ai-storage_postgres-data volumes PATH="$NO_RM:$STUB:$PATH"
check "exits 143" [ "$RC" -eq 143 ]
check "names it" grep -Eq "Could not end the container ai-backup-postgres-[0-9-]+; .*docker rm -f ai-backup-postgres-" <<<"$OUT"

echo "backup.sh: the list behind \"Not reached\" is what a complete run goes through"
new_env
mkdir -p "$DATA/checkpoints" "$DATA/datasets"
stop_during TERM ai-webui_open-webui-data all BACKUP_PROMETHEUS=1
check "the first source is the one that was stopped" [ "$(manifest_failed | tail -1)" = open-webui ]
{ echo open-webui; manifest_section "## Not reached" | sed 's/ (if .*//'; } | sort > "$WORK/case$N/listed"
stamp
BACKUP_PROMETHEUS=1 STUB_CONTAINERS="$CORE_CONTAINERS" STUB_VOLUMES="$ALL_VOLUMES" run_backup all
# what it made, and what it skipped but would archive on another host
{ find "$RUN" -type f ! -name MANIFEST.txt -printf '%f\n' | sed 's/\.\(tar\|sql\)\.gz$//'
  manifest_section "## Skipped" | grep -v "is not part of\|^SKIPPED minio-sync" | sed 's/^SKIPPED \([^:]*\):.*/\1/'; } | sort > "$WORK/case$N/seen"
check "no name is missing and none is too many" diff "$WORK/case$N/listed" "$WORK/case$N/seen"

echo "backup.sh: MinIO sync through the container's mc"
new_env
stamp
STORE="$WORK/minio$N"
STUB_MINIO_STORE="$STORE" STUB_MINIO_LOG="$WORK/minio$N.log" STUB_MC_ALIAS=1 \
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio postgres" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "says it synced" grep -q "Synced to MinIO: local/backups/" <<<"$OUT"
check "never calls a host mc" [ ! -e "$WORK/host-mc-called" ]
check "uploads the manifest" [ -f "$STORE/local/backups/$(basename "$RUN")/MANIFEST.txt" ]
check "uploads each archive byte for byte" \
    bash -c 'cmp "$1/qdrant.tar.gz" "$2/local/backups/$(basename "$1")/qdrant.tar.gz"' _ "$RUN" "$STORE"
check "uploads every file in the run" \
    bash -c '[ "$(ls "$1" | wc -l)" -eq "$(ls "$2/local/backups/$(basename "$1")" | wc -l)" ]' _ "$RUN" "$STORE"
check "uses no -it (not a tty) and no secrets on the command line" \
    bash -c '! grep -qE -- "( -it|password|alias set)" "$1"' _ "$WORK/minio$N.log"

echo "backup.sh: MinIO upload fails"
new_env
make_old "$ROOT/20200101-000000"
mkdir -p "$WORK/minio$N/local/backups/20200101-000000"
stamp
STUB_MINIO_STORE="$WORK/minio$N" STUB_MC_ALIAS=1 STUB_MC_PIPE_FAIL=qdrant.tar.gz \
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "says the sync failed" grep -q "MinIO sync failed for 1 file" <<<"$OUT"
check "manifest FAILED lists minio-sync" [ "$(manifest_failed)" = "minio-sync" ]
check "still uploads the other files" [ -f "$WORK/minio$N/local/backups/$(basename "$RUN")/open-webui.tar.gz" ]
check "the MinIO manifest reports the failure" \
    cmp -s "$RUN/MANIFEST.txt" "$WORK/minio$N/local/backups/$(basename "$RUN")/MANIFEST.txt"
check "still prunes old local runs: the local backup is complete" [ ! -e "$ROOT/20200101-000000" ]
check "keeps the old MinIO run" [ -d "$WORK/minio$N/local/backups/20200101-000000" ]
check "says why" grep -q "Old MinIO backups are kept: this run has no complete copy there" <<<"$OUT"

echo "backup.sh: the MinIO copy and a local source both fail -> nothing is pruned"
new_env
make_old "$ROOT/20200101-000000"
mkdir -p "$WORK/minio$N/local/backups/20200101-000000"
stamp
STUB_MINIO_STORE="$WORK/minio$N" STUB_MC_ALIAS=1 STUB_MC_PIPE_FAIL=qdrant.tar.gz \
STUB_FAIL_SOURCES="ai-storage_postgres-data" STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" \
run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists both" [ "$(manifest_failed | tr '\n' ' ')" = "postgres minio-sync " ]
check "old local run is kept" [ -d "$ROOT/20200101-000000" ]
check "old MinIO run is kept" [ -d "$WORK/minio$N/local/backups/20200101-000000" ]
check "says so" grep -q "Skipping cleanup" <<<"$OUT"

echo "backup.sh: MinIO has no backups bucket -> says so, with the script that makes it"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_MINIO_STORE="$WORK/minio$N" STUB_MINIO_LOG="$WORK/minio$N.log" STUB_MC_ALIAS=1 STUB_MC_NO_BUCKET=1 \
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists minio-sync" [ "$(manifest_failed)" = "minio-sync" ]
check "names the bucket and the script" \
    grep -q "bucket 'backups' is missing or cannot be listed.*Create it with: bash scripts/setup-minio-buckets.sh" <<<"$OUT"
check "does not try the uploads one by one" bash -c '! grep -q " mc pipe " "$1"' _ "$WORK/minio$N.log"
check "prunes old local runs" [ ! -e "$ROOT/20200101-000000" ]

echo "backup.sh: mc gives up before it reads anything -> the run goes on, FAILED"
new_env
stamp
STUB_MINIO_STORE="$WORK/minio$N" STUB_MC_ALIAS=1 STUB_MC_PIPE_EARLY=qdrant.tar.gz \
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists minio-sync" [ "$(manifest_failed)" = "minio-sync" ]
check "no qdrant object in MinIO" [ ! -e "$WORK/minio$N/local/backups/$(basename "$RUN")/qdrant.tar.gz" ]

echo "backup.sh: the manifest upload to MinIO fails"
new_env
make_old "$ROOT/20200101-000000"
mkdir -p "$WORK/minio$N/local/backups/20200101-000000"
stamp
STUB_MINIO_STORE="$WORK/minio$N" STUB_MC_ALIAS=1 STUB_MC_PIPE_FAIL=MANIFEST.txt \
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists minio-sync" [ "$(manifest_failed)" = "minio-sync" ]
check "does not say it synced" bash -c '! grep -q "Synced to MinIO" <<<"$1"' _ "$OUT"
check "prunes old local runs" [ ! -e "$ROOT/20200101-000000" ]
check "keeps the old MinIO run" [ -d "$WORK/minio$N/local/backups/20200101-000000" ]

# ── the mc alias: recreating the MinIO container drops it ─────────────────────
echo "backup.sh: the mc alias is gone -> saved again from the container's own keys, then synced"
new_env
stamp
STORE="$WORK/minio$N"
LOG="$WORK/minio$N.log"
STUB_MINIO_STORE="$STORE" STUB_MINIO_LOG="$LOG" STUB_MC_ALIAS_FILE="$WORK/alias$N" \
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "says it saves the alias again" grep -q "alias 'local' does not work in 'minio'.*saving it again" <<<"$OUT"
check "saves the alias, with the keys on stdin" \
    grep -qx "docker exec minio mc alias set local http://localhost:9000" "$LOG"
check "syncs" cmp -s "$RUN/qdrant.tar.gz" "$STORE/local/backups/$(basename "$RUN")/qdrant.tar.gz"
check "and the manifest says nothing failed" \
    bash -c '! grep -q "## FAILED" "$1" && grep -q "^## Restore Instructions$" "$1"' _ "$RUN/MANIFEST.txt"
check "prints no key, in the output, the mc calls or the manifest" \
    bash -c '! grep -q "fake-root" <<<"$1" && ! grep -q "fake-root" "$2" "$3"' _ "$OUT" "$LOG" "$RUN/MANIFEST.txt"

echo "backup.sh: the mc alias cannot be saved -> no MinIO copy, FAILED, exit 1"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_MINIO_STORE="$WORK/minio$N" STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists minio-sync" [ "$(manifest_failed)" = "minio-sync" ]
check "the manifest is finished, so it reads as fail" grep -q "^## Restore Instructions$" "$RUN/MANIFEST.txt"
check "says there is no MinIO copy and where to look" \
    grep -q "could not be saved in 'minio': this run has NO MinIO copy.*setup-minio-buckets.sh --check" <<<"$OUT"
check "prints no key" bash -c '! grep -q "fake-root" <<<"$1" && ! grep -q "fake-root" "$2"' _ "$OUT" "$RUN/MANIFEST.txt"
check "uploads nothing" [ ! -e "$WORK/minio$N" ]
check "keeps the local archives" [ -f "$RUN/qdrant.tar.gz" ]
check "prunes old local runs" [ ! -e "$ROOT/20200101-000000" ]
check "never calls a host mc" [ ! -e "$WORK/host-mc-called" ]

echo "backup.sh: MinIO never created on this host -> SKIPPED, run succeeds"
new_env
stamp
STUB_MINIO_STORE="$WORK/minio$N" STUB_MC_ALIAS=1 STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0 (skip is not a failure)" [ "$RC" -eq 0 ]
check "says the container is not running" grep -q "container 'minio' is not running" <<<"$OUT"
check "manifest lists the skipped copy" \
    grep -q "^SKIPPED minio-sync: MinIO container 'minio' is not running: it was never created" "$RUN/MANIFEST.txt"
check "uploads nothing" [ ! -e "$WORK/minio$N" ]
check "never calls a host mc" [ ! -e "$WORK/host-mc-called" ]

for mode in volumes configs; do
    echo "backup.sh: the MinIO container exists but is stopped (mode $mode) -> FAILED, exit 1"
    new_env
    make_repo
    make_old "$ROOT/20200101-000000"
    stamp
    STUB_MINIO_STORE="$WORK/minio$N" STUB_MC_ALIAS=1 STUB_CONTAINERS="minio" \
    STUB_VOLUMES="$ALL_VOLUMES" BACKUP_SH="$REPO/scripts/backup.sh" run_backup "$mode"
    check "exits 1" [ "$RC" -eq 1 ]
    check "prunes old local runs" [ ! -e "$ROOT/20200101-000000" ]
    check "manifest FAILED lists minio-sync" [ "$(manifest_failed)" = "minio-sync" ]
    check "says there is no MinIO copy" grep -q "this run has NO MinIO copy" <<<"$OUT"
    check "the manifest is finished" grep -q "^## Restore Instructions$" "$RUN/MANIFEST.txt"
    check "uploads nothing" [ ! -e "$WORK/minio$N" ]
done

echo "backup.sh: configs mode works without docker"
new_env
mkdir -p "$DATA/configs"
echo "lr: 1e-4" > "$DATA/configs/train.yaml"
stamp
STUB_DOCKER_DOWN=1 STUB_PS_FAIL=1 run_backup configs
check "exits 0" [ "$RC" -eq 0 ]
check "says MinIO was not looked for" grep -q "docker cannot be reached, so MinIO was not looked for" <<<"$OUT"
check "no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
check "no longer reads /data/configs (nothing writes there)" \
    bash -c '[ ! -e "$1/training-configs.tar.gz" ] && ! grep -q "training-configs" "$1/MANIFEST.txt"' _ "$RUN"
check "excludes .env from project configs" \
    bash -c '! tar tzf "$1" | grep -q "/\.env$"' _ "$RUN/project-configs.tar.gz"

echo "backup.sh: several stale volumes, none in use, regenerable data -> SKIPPED, run succeeds"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_VOLUMES="docker_grafana-data ai-monitoring_grafana-data ai-webui_open-webui-data ai-training_label-studio-data ai-storage_qdrant-data ai-storage_postgres-data" \
STUB_VOLUMES_IN_USE="ai-webui_open-webui-data ai-training_label-studio-data ai-storage_qdrant-data ai-storage_postgres-data" \
run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "says Backup Complete" grep -q "Backup Complete" <<<"$OUT"
check "warns about the stale volumes" grep -q "Several stale volumes match grafana-data" <<<"$OUT"
check "manifest has a SKIPPED line for grafana" \
    grep -q "^SKIPPED grafana: several stale volumes" "$RUN/MANIFEST.txt"
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
check "no grafana archive" [ ! -e "$RUN/grafana.tar.gz" ]
check "other volumes are still archived" [ -f "$RUN/qdrant.tar.gz" ]
check "retention still runs" [ ! -e "$ROOT/20200101-000000" ]

echo "backup.sh: several stale volumes, none in use, CORE data -> FAILED, exit 1"
new_env
make_old "$ROOT/20200101-000000"
stamp
# After `docker compose down` nothing mounts any volume; qdrant has a leftover duplicate
STUB_VOLUMES="docker_qdrant-data ai-storage_qdrant-data ai-storage_postgres-data ai-webui_open-webui-data ai-training_label-studio-data" \
STUB_VOLUMES_IN_USE="ai-storage_postgres-data ai-webui_open-webui-data ai-training_label-studio-data" \
run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "says Backup FAILED" grep -q "Backup FAILED" <<<"$OUT"
check "error names the volume" grep -q "Several volumes match qdrant-data" <<<"$OUT"
check "manifest FAILED lists qdrant" [ "$(manifest_failed)" = "qdrant" ]
check "no qdrant archive" [ ! -e "$RUN/qdrant.tar.gz" ]
check "other volumes are still archived" [ -f "$RUN/postgres.tar.gz" ]
check "retention is skipped for a failed run" [ -e "$ROOT/20200101-000000" ]

echo "backup.sh: several volumes, one in use -> that one is backed up"
new_env
stamp
STUB_VOLUMES="docker_label-studio-data ai-training_label-studio-data ai-webui_open-webui-data ai-storage_postgres-data ai-storage_qdrant-data" \
STUB_VOLUMES_IN_USE="ai-training_label-studio-data" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "archives label-studio" [ -f "$RUN/label-studio.tar.gz" ]

echo "backup.sh: several volumes, several in use -> still ambiguous (FAILED)"
new_env
stamp
STUB_VOLUMES="docker_label-studio-data ai-training_label-studio-data ai-webui_open-webui-data ai-storage_postgres-data ai-storage_qdrant-data" \
STUB_VOLUMES_IN_USE="docker_label-studio-data ai-training_label-studio-data" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists label-studio" [ "$(manifest_failed)" = "label-studio" ]

echo "backup.sh: several stale label-studio volumes, service never deployed -> every copy archived, run succeeds (#381)"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_CONTAINERS="open-webui postgres qdrant" \
STUB_VOLUMES="docker_label-studio-data ai-training_label-studio-data ai-webui_open-webui-data ai-storage_postgres-data ai-storage_qdrant-data" \
STUB_VOLUMES_IN_USE="ai-webui_open-webui-data ai-storage_postgres-data ai-storage_qdrant-data" \
STUB_DOCKER_LOG="$WORK/docker-run$N.log" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
for v in docker_label-studio-data ai-training_label-studio-data; do
    check "archives $v" [ -f "$RUN/label-studio.$v.tar.gz" ]
    check "its archive is made from $v" grep -q -- "-v $v:/source:ro .* label-studio\.$v\.tar\.gz" "$WORK/docker-run$N.log"
    check "manifest records which volume $v's archive holds" \
        grep -qx "label-studio.$v.tar.gz <- volume $v (not mounted)" "$RUN/MANIFEST.txt"
done
check "does not pick one as label-studio.tar.gz" [ ! -e "$RUN/label-studio.tar.gz" ]
check "retention still runs" [ ! -e "$ROOT/20200101-000000" ]

echo "backup.sh: stale label-studio volumes while a label-studio container mounts none of them -> copies kept, still FAILED"
new_env
make_old "$ROOT/20200101-000000"
stamp
STUB_CONTAINERS="$CORE_CONTAINERS" \
STUB_VOLUMES="docker_label-studio-data ai-training_label-studio-data ai-webui_open-webui-data ai-storage_postgres-data ai-storage_qdrant-data" \
STUB_VOLUMES_IN_USE="ai-webui_open-webui-data ai-storage_postgres-data ai-storage_qdrant-data" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists label-studio" [ "$(manifest_failed)" = "label-studio" ]
check "both copies are archived anyway" \
    bash -c '[ -f "$1/label-studio.docker_label-studio-data.tar.gz" ] && [ -f "$1/label-studio.ai-training_label-studio-data.tar.gz" ]' _ "$RUN"
check "retention is skipped" [ -e "$ROOT/20200101-000000" ]

echo "backup.sh: one stale label-studio copy fails to archive -> that copy FAILED, the other kept"
new_env
stamp
STUB_VOLUMES="docker_label-studio-data ai-training_label-studio-data ai-webui_open-webui-data ai-storage_postgres-data ai-storage_qdrant-data" \
STUB_FAIL_SOURCES="docker_label-studio-data" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED names the copy" [ "$(manifest_failed)" = "label-studio.docker_label-studio-data" ]
check "the other copy is archived" [ -f "$RUN/label-studio.ai-training_label-studio-data.tar.gz" ]
check "no manifest mapping for the failed copy" \
    bash -c '! grep -q "^label-studio.docker_label-studio-data.tar.gz <- " "$1"' _ "$RUN/MANIFEST.txt"

# ── DISABLED_SERVICES (#24): an opted-out service's volume never fails the run ──
LS_COPIES="docker_label-studio-data ai-training_label-studio-data"
OTHER_CORE="ai-webui_open-webui-data ai-storage_postgres-data ai-storage_qdrant-data"

echo "backup.sh: label-studio disabled, stale copies, its container exists -> copies archived, run succeeds"
new_env
make_old "$ROOT/20200101-000000"
stamp
DISABLED_SERVICES="label-studio" STUB_CONTAINERS="$CORE_CONTAINERS" \
STUB_VOLUMES="$LS_COPIES $OTHER_CORE" STUB_VOLUMES_IN_USE="$OTHER_CORE" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
for v in $LS_COPIES; do
    check "archives $v" [ -f "$RUN/label-studio.$v.tar.gz" ]
    check "manifest records which volume $v's archive holds" \
        grep -qx "label-studio.$v.tar.gz <- volume $v (not mounted)" "$RUN/MANIFEST.txt"
done
check "says why it cannot fail" grep -q "label-studio is in DISABLED_SERVICES" <<<"$OUT"
check "retention still runs" [ ! -e "$ROOT/20200101-000000" ]

echo "backup.sh: label-studio disabled, its container exists but no volume -> SKIPPED, run succeeds"
new_env
stamp
DISABLED_SERVICES="langfuse, label-studio" STUB_CONTAINERS="$CORE_CONTAINERS" \
STUB_VOLUMES="$OTHER_CORE" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
check "manifest says it is skipped because it is disabled" \
    grep -qx "SKIPPED label-studio: label-studio is disabled (DISABLED_SERVICES) and has no volume" "$RUN/MANIFEST.txt"

echo "backup.sh: label-studio disabled, one volume -> archived as label-studio.tar.gz"
new_env
stamp
DISABLED_SERVICES="label-studio" STUB_VOLUMES="ai-training_label-studio-data $OTHER_CORE" \
STUB_DOCKER_LOG="$WORK/docker-run$N.log" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "archives label-studio" [ -f "$RUN/label-studio.tar.gz" ]
check "from its volume" grep -q -- "-v ai-training_label-studio-data:/source:ro .* label-studio\.tar\.gz" "$WORK/docker-run$N.log"

echo "backup.sh: label-studio disabled, one copy cannot be archived -> SKIPPED with the reason, run succeeds"
new_env
stamp
DISABLED_SERVICES="label-studio" STUB_CONTAINERS="$CORE_CONTAINERS" \
STUB_VOLUMES="$LS_COPIES $OTHER_CORE" STUB_FAIL_SOURCES="docker_label-studio-data" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
check "manifest names the copy under Skipped" \
    grep -q "^SKIPPED label-studio.docker_label-studio-data: could not be archived" "$RUN/MANIFEST.txt"
check "no partial archive is left" [ ! -e "$RUN/label-studio.docker_label-studio-data.tar.gz" ]
check "the other copy is archived" [ -f "$RUN/label-studio.ai-training_label-studio-data.tar.gz" ]

echo "backup.sh: other failures still fail the run while label-studio is disabled"
new_env
stamp
DISABLED_SERVICES="label-studio" STUB_CONTAINERS="$CORE_CONTAINERS" \
STUB_VOLUMES="$LS_COPIES $OTHER_CORE" STUB_FAIL_SOURCES="ai-storage_qdrant-data docker_label-studio-data" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists only qdrant" [ "$(manifest_failed)" = "qdrant" ]

echo "backup.sh: DISABLED_SERVICES does not turn off a core service that is not optional"
new_env
stamp
DISABLED_SERVICES="open-webui" STUB_CONTAINERS="$CORE_CONTAINERS" \
STUB_VOLUMES="ai-training_label-studio-data ai-storage_postgres-data ai-storage_qdrant-data" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists open-webui" [ "$(manifest_failed)" = "open-webui" ]

echo "backup.sh: label-studio not disabled -> its stale copies still fail the run while its container exists"
new_env
stamp
DISABLED_SERVICES="langfuse" STUB_CONTAINERS="$CORE_CONTAINERS" \
STUB_VOLUMES="$LS_COPIES $OTHER_CORE" STUB_VOLUMES_IN_USE="$OTHER_CORE" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists label-studio" [ "$(manifest_failed)" = "label-studio" ]

echo "backup.sh: DISABLED_SERVICES is read from docker/.env"
new_env
make_repo
printf 'DISABLED_SERVICES=openhands,label-studio  # not on this host\n' >> "$REPO/docker/.env"
stamp
DISABLED_FROM_FILE=1 BACKUP_SH="$REPO/scripts/backup.sh" STUB_CONTAINERS="$CORE_CONTAINERS" \
STUB_VOLUMES="$LS_COPIES $OTHER_CORE" STUB_VOLUMES_IN_USE="$OTHER_CORE" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "both copies archived" \
    bash -c '[ -f "$1/label-studio.docker_label-studio-data.tar.gz" ] && [ -f "$1/label-studio.ai-training_label-studio-data.tar.gz" ]' _ "$RUN"

echo "backup.sh: invokeai-db, comfyui-custom-nodes and alertmanager-data are archived (#382)"
new_env
stamp
STUB_VOLUMES="$ALL_VOLUMES ai-studio_invokeai-db ai-studio_comfyui-custom-nodes ai-monitoring_alertmanager-data" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
for n in invokeai-db comfyui-custom-nodes alertmanager; do
    check "archives $n" [ -f "$RUN/$n.tar.gz" ]
done

echo "backup.sh: invokeai-db, comfyui-custom-nodes and alertmanager-data absent, InvokeAI never deployed -> SKIPPED"
new_env
stamp
STUB_CONTAINERS="$CORE_CONTAINERS" STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "invokeai-db is SKIPPED as not deployed" \
    grep -q "^SKIPPED invokeai-db: volume not found and container invokeai never created" "$RUN/MANIFEST.txt"
for n in comfyui-custom-nodes alertmanager; do
    check "manifest SKIPPED line for $n" grep -qx "SKIPPED $n: volume not found" "$RUN/MANIFEST.txt"
done

echo "backup.sh: InvokeAI is deployed but its database volume is gone -> FAILED"
new_env
stamp
STUB_CONTAINERS="$CORE_CONTAINERS invokeai" STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists invokeai-db" [ "$(manifest_failed)" = "invokeai-db" ]

echo "backup.sh: several invokeai-db copies are all archived, mounted or not"
for in_use in "" "ai-studio_invokeai-db"; do
    new_env
    stamp
    STUB_CONTAINERS="invokeai" \
    STUB_VOLUMES="$ALL_VOLUMES docker_invokeai-db ai-studio_invokeai-db invokeai-db" \
    STUB_VOLUMES_IN_USE="$ALL_VOLUMES $in_use" run_backup volumes
    check "exits 0 (mounted: ${in_use:-none})" [ "$RC" -eq 0 ]
    for v in docker_invokeai-db ai-studio_invokeai-db invokeai-db; do
        check "archives $v (mounted: ${in_use:-none})" [ -f "$RUN/invokeai-db.$v.tar.gz" ]
    done
done
check "manifest says which copy is mounted" \
    grep -qx "invokeai-db.ai-studio_invokeai-db.tar.gz <- volume ai-studio_invokeai-db (mounted by a container)" "$RUN/MANIFEST.txt"

echo "backup.sh: new sources are backed up when present, SKIPPED when absent"
new_env
for d in minio/data loadout-manager openhands/state n8n-files caddy; do mkdir -p "$DATA/$d"; done
mkdir -p "$DATA/minio/backups/20200101-000000"
stamp
STUB_DOCKER_LOG="$WORK/docker-run$N.log" \
STUB_VOLUMES="$ALL_VOLUMES ai-dify_dify-db-data" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
for n in minio loadout-manager openhands-state n8n-files caddy dify-db; do
    check "archives $n" [ -f "$RUN/$n.tar.gz" ]
done
check "the restore text names the folder openhands-state came from (#591)" \
    grep -q "openhands-state .*<dir> is openhands/state" "$RUN/MANIFEST.txt"
check "...and does not list it with the archives named like their folder" \
    bash -c '! grep "To restore a bind-mounted dir" -A1 "$1" | grep -q openhands-state' _ "$RUN/MANIFEST.txt"
check "minio archive excludes the backups bucket (anchored)" \
    bash -c 'grep -q -- "--exclude=./backups" "$1"' _ "$WORK/docker-run$N.log"
check "minio archive excludes the models bucket (anchored)" \
    bash -c 'grep -q -- "--exclude=./models" "$1"' _ "$WORK/docker-run$N.log"
check "no unanchored exclude (would drop nested dirs of that name)" \
    bash -c '! grep -qE -- "--exclude=(backups|models)( |\$)" "$1"' _ "$WORK/docker-run$N.log"
check "dify-storage (absent) is SKIPPED, not FAILED" \
    grep -q "^SKIPPED dify-storage: volume not found" "$RUN/MANIFEST.txt"
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"

echo "backup.sh: folders that no mode archives are listed when they hold files"
new_env
mkdir -p "$DATA/documents/inbox" "$DATA/outputs/comfyui" "$DATA/audio" "$DATA/unsloth/workspace" \
    "$DATA/openhands/workspace" "$DATA/openhands/overseer"
echo x > "$DATA/documents/inbox/a.txt"
echo x > "$DATA/outputs/comfyui/a.png"
echo x > "$DATA/openhands/overseer/overseer.db"
stamp
STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "says it in the output" grep -q "$DATA/documents is not part of the backup" <<<"$OUT"
for n in documents outputs openhands-overseer; do
    check "manifest SKIPPED line for $n" grep -q "^SKIPPED $n: $DATA/.* is not part of the backup; copy it yourself" "$RUN/MANIFEST.txt"
done
for n in audio unsloth openhands-workspace; do
    check "$n (only empty folders) is not mentioned" bash -c '! grep -q "^SKIPPED $1:" "$2"' _ "$n" "$RUN/MANIFEST.txt"
done
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"

echo "backup.sh: models that are not archived are listed, the LoRAs are not"
new_env
make_repo
mkdir -p "$DATA/models/comfyui/loras" "$DATA/models/comfyui/checkpoints" "$DATA/models/vllm" "$DATA/models/invokeai"
echo x > "$DATA/models/comfyui/loras/mine.safetensors"
stamp
BACKUP_SH="$REPO/scripts/backup.sh" STUB_VOLUMES="$ALL_VOLUMES" run_backup all
check "archives the LoRAs" [ -f "$RUN/lora-adapters.tar.gz" ]
check "no line when there are only LoRAs" bash -c '! grep -qE "^SKIPPED (comfyui|invokeai|vllm)-models:" "$1"' _ "$RUN/MANIFEST.txt"
echo x > "$DATA/models/comfyui/checkpoints/merged.safetensors"
echo x > "$DATA/models/invokeai/mine.safetensors"
ln -s mine "$DATA/models/vllm/current"
sleep 1; stamp
BACKUP_SH="$REPO/scripts/backup.sh" STUB_VOLUMES="$ALL_VOLUMES" run_backup all
check "manifest line for ComfyUI names the exception" \
    grep -q "^SKIPPED comfyui-models: $DATA/models/comfyui is not part of the backup, except its loras folder (in modes 'all' and 'configs')" "$RUN/MANIFEST.txt"
check "manifest line for InvokeAI" grep -q "^SKIPPED invokeai-models: $DATA/models/invokeai is not part" "$RUN/MANIFEST.txt"
check "manifest line for vLLM names the mode" grep -q "^SKIPPED vllm-models: .*backup.sh models" "$RUN/MANIFEST.txt"
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
sleep 1; stamp
BACKUP_SH="$REPO/scripts/backup.sh" STUB_VOLUMES="" run_backup models
check "mode models: exits 0" [ "$RC" -eq 0 ]
check "mode models archives vLLM" [ -f "$RUN/vllm-models.tar.gz" ]
check "mode models still lists ComfyUI, and not vLLM" \
    bash -c 'grep -q "^SKIPPED comfyui-models:" "$1" && ! grep -q "^SKIPPED vllm-models:" "$1"' _ "$RUN/MANIFEST.txt"
new_env
DATA="$DATA/a[1]"
mkdir -p "$DATA/models/comfyui/loras" "$DATA/models/vllm" "$DATA/models/invokeai"
echo x > "$DATA/models/comfyui/loras/mine.safetensors"
echo x > "$DATA/models/vllm/mine.safetensors"
echo x > "$DATA/models/invokeai/mine.safetensors"
stamp
STUB_VOLUMES="" run_backup models
check "a data path with [ ]: InvokeAI is listed" grep -q "^SKIPPED invokeai-models:" "$RUN/MANIFEST.txt"
check "a data path with [ ]: only LoRAs, no line" bash -c '! grep -q "^SKIPPED comfyui-models:" "$1"' _ "$RUN/MANIFEST.txt"

if [ "$(id -u)" -ne 0 ]; then
    echo "backup.sh: a folder that cannot be read is listed too, not a failure"
    new_env
    mkdir -p "$DATA/documents/private"
    chmod 000 "$DATA/documents/private"
    stamp
    STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
    chmod 700 "$DATA/documents/private"
    check "exits 0" [ "$RC" -eq 0 ]
    check "manifest SKIPPED line for documents" grep -q "^SKIPPED documents:" "$RUN/MANIFEST.txt"
fi

echo "backup.sh: a source that is a symlink is archived, not just the link"
new_env
mkdir -p "$DATA/models/comfyui" "$DATA/big/loras/style" "$DATA/big/runs/run1"
echo lora > "$DATA/big/loras/style/mine.safetensors"
ln -s ./style/mine.safetensors "$DATA/big/loras/best.safetensors"
echo step > "$DATA/big/runs/run1/step.pt"
ln -s "$DATA/big/loras" "$DATA/models/comfyui/loras"
ln -s "$DATA/big/runs" "$DATA/checkpoints"
make_repo
stamp
BACKUP_SH="$REPO/scripts/backup.sh" STUB_VOLUMES="$ALL_VOLUMES" run_backup all
mkdir -p "$DATA/out"
mv "$DATA/big/loras" "$DATA/big/loras.away"     # so that a restored link shows nothing
tar xzf "$RUN/lora-adapters.tar.gz" -C "$DATA/out"
check "the LoRAs restore as a folder with the same name" [ ! -L "$DATA/out/loras" ]
check "with their files" [ "$(cat "$DATA/out/loras/style/mine.safetensors" 2>/dev/null)" = lora ]
check "a link inside keeps its target" [ "$(readlink "$DATA/out/loras/best.safetensors")" = ./style/mine.safetensors ]
check "nothing is beside it" [ "$(ls -A "$DATA/out")" = loras ]
check "recent checkpoints behind a link are archived" \
    bash -c 'tar tzf "$1" | grep -q "checkpoints/run1/step.pt$"' _ "$RUN/recent-checkpoints.tar.gz"
check "and not called unmodified" bash -c '! grep -q "^SKIPPED recent-checkpoints" "$1"' _ "$RUN/MANIFEST.txt"
echo damaged > "$DATA/big/runs/run1/step.pt"
STEP=$(grep '^tar .*recent-checkpoints.tar.gz -C /$' "$RUN/MANIFEST.txt")
(cd "$RUN" && eval "$STEP")
check "the manifest's step restores them through the link" [ "$(cat "$DATA/big/runs/run1/step.pt")" = step ]
check "and keeps the link" [ -L "$DATA/checkpoints" ]

echo "backup.sh: a source that is a link to nowhere is a failure"
rm -r "$DATA/big"
sleep 1; stamp
BACKUP_SH="$REPO/scripts/backup.sh" STUB_VOLUMES="$ALL_VOLUMES" run_backup all
check "exits 1" [ "$RC" -eq 1 ]
check "says where it leads" grep -q "checkpoints is a symlink to $DATA/big/runs, which is not there or not readable" <<<"$OUT"
check "manifest FAILED lists both" [ "$(manifest_failed | grep -cxE 'lora-adapters|recent-checkpoints')" -eq 2 ]

echo "backup.sh: a service folder behind a link to nowhere is a failure, and no old run is removed"
new_env
OLD="$ROOT/20200101-000000"
make_old "$OLD"
mkdir -p "$DATA/openhands-disk/state" "$DATA/minio-disk"
ln -s "$DATA/minio-disk" "$DATA/minio"
ln -s "$DATA/openhands-disk" "$DATA/openhands"      # the folder above the source
ln -s "$DATA/gone" "$DATA/documents"                # no mode archives this one
stamp
STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "links that work: exits 0" [ "$RC" -eq 0 ]
check "links that work: both are archived" [ -f "$RUN/minio.tar.gz" -a -f "$RUN/openhands-state.tar.gz" ]
check "links that work: the old run is removed" [ ! -e "$OLD" ]
check "a broken link that no mode archives is listed" \
    grep -q "^SKIPPED documents: .*$DATA/documents is a symlink to $DATA/gone, which is not there" "$RUN/MANIFEST.txt"
make_old "$OLD"
rm -r "$DATA/openhands-disk" "$DATA/minio-disk"
sleep 1; stamp
STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists both" [ "$(manifest_failed | grep -cxE 'minio|openhands-state')" -eq 2 ]
check "neither is called absent" bash -c '! grep -qE "^SKIPPED (minio|openhands-state):" "$1"' _ "$RUN/MANIFEST.txt"
check "names the link above the source" \
    grep -q "openhands-state: $DATA/openhands is a symlink to $DATA/openhands-disk, which" <<<"$OUT"
check "the old run is kept" [ -d "$OLD" ]
sleep 1; stamp
DATA="$DATA/" STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "DATA_ROOT with a / at the end: also both" [ "$(manifest_failed | grep -cxE 'minio|openhands-state')" -eq 2 ]
rm "$DATA/minio" "$DATA/openhands"
ln -s "$DATA/nowhere" "$DATA/datasets"
sleep 1; stamp
STUB_VOLUMES="$ALL_VOLUMES" BACKUP_INCLUDE_DATASETS=true run_backup all
check "datasets behind a broken link: a failure" [ "$(manifest_failed | grep -cx datasets)" -eq 1 ]
check "and the old run is kept" [ -d "$OLD" ]
rm "$DATA/datasets"
make_repo
mv "$REPO/docker/.env" "$DATA/env-elsewhere"
ln -s "$DATA/env-elsewhere" "$REPO/docker/.env"
sleep 1; stamp
BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "docker/.env behind a link that works is copied" grep -q s3cret "$RUN/docker-env"
make_old "$OLD"
rm "$DATA/env-elsewhere"
sleep 1; stamp
BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "docker/.env behind a broken link: a failure" [ "$(manifest_failed)" = docker-env ]
check "the manifest says why there is no copy" grep -q "docker-env FAILED, it is behind a link" "$RUN/MANIFEST.txt"
check "and the old run is kept" [ -d "$OLD" ]

echo "backup.sh: absent optional sources are SKIPPED"
new_env
stamp
STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
for n in dify-db dify-storage minio loadout-manager openhands-state n8n-files caddy; do
    check "manifest SKIPPED line for $n" grep -q "^SKIPPED $n:" "$RUN/MANIFEST.txt"
done
check "absent folders that no mode archives are not mentioned" \
    bash -c '! grep -q "is not part of the backup" "$1"' _ "$RUN/MANIFEST.txt"
check "manifest has no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"

echo "backup.sh: docker/.env is included, mode 600, in a private run directory"
new_env
make_repo
chmod 755 "$ROOT"
stamp
BACKUP_SH="$REPO/scripts/backup.sh" STUB_MC_ALIAS=1 STUB_MINIO_STORE="$WORK/minio$N" \
STUB_PG_RUNNING="minio" run_backup configs
unset BACKUP_SH
check "exits 0" [ "$RC" -eq 0 ]
check "docker-env is in the run" [ -f "$RUN/docker-env" ]
check "docker-env has the secrets" grep -q "AUTHENTIK_SECRET_KEY=s3cret" "$RUN/docker-env"
check "docker-env is mode 600" [ "$(stat -c %a "$RUN/docker-env")" = "600" ]
check "run directory is mode 700" [ "$(stat -c %a "$RUN")" = "700" ]
check "project-configs still excludes .env" \
    bash -c '! tar tzf "$1" | grep -q "\.env$"' _ "$RUN/project-configs.tar.gz"
check "manifest documents the secrets file" grep -q "docker-env is a copy of docker/.env" "$RUN/MANIFEST.txt"
check "manifest says how to restore it" grep -q "Restore docker-env to <repo>/docker/.env" "$RUN/MANIFEST.txt"
check "manifest does not say the copy is missing" bash -c '! grep -q "has no copy of docker/.env" "$0"' "$RUN/MANIFEST.txt"
check "docker-env is not uploaded to MinIO" \
    bash -c '[ ! -e "$1/local/backups/$(basename "$2")/docker-env" ] && [ -f "$1/local/backups/$(basename "$2")/project-configs.tar.gz" ]' _ "$WORK/minio$N" "$RUN"

echo "backup.sh: docker-env stays owner-only with umask 000 and a world-writable BACKUP_ROOT"
new_env
make_repo
chmod 777 "$ROOT"
stamp
( umask 000; BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
  check "exits 0" [ "$RC" -eq 0 ]
  check "docker-env is mode 600" [ "$(stat -c %a "$RUN/docker-env")" = "600" ]
  check "run directory is mode 700" [ "$(stat -c %a "$RUN")" = "700" ]
  check "no file in the run is group/other accessible" bash -c '[ -z "$(find "$1" -type f -perm /077)" ]' _ "$RUN"
  echo "$PASSES $FAILS" > "$WORK/counts$N" )
read -r PASSES FAILS < "$WORK/counts$N"
unset BACKUP_SH

echo "backup.sh: BACKUP_ONLY_VOLUMES test hook needs its marker"
new_env
stamp
BACKUP_ONLY_VOLUMES="some-vol" STUB_VOLUMES="some-vol" run_backup volumes
check "refuses without BACKUP_TEST_HOOK (exit 2)" [ "$RC" -eq 2 ]
check "says why" grep -q "test-only hook" <<<"$OUT"
check "creates no run directory" [ -z "$(ls -A "$ROOT")" ]
stamp
BACKUP_TEST_HOOK=brc-test BACKUP_ONLY_VOLUMES="some-vol" STUB_VOLUMES="some-vol" run_backup volumes
check "with the marker, exits 0" [ "$RC" -eq 0 ]
check "archives only the named volume" [ "$(find "$RUN" -name '*.gz' | wc -l)" -eq 1 ] 
check "archive is named after the volume" [ -f "$RUN/some-vol.tar.gz" ]
stamp
BACKUP_TEST_HOOK=brc-test BACKUP_ONLY_VOLUMES="some-vol" STUB_VOLUMES="some-vol" run_backup all
check "hook outside mode 'volumes' exits 2" [ "$RC" -eq 2 ]

echo "backup.sh: missing docker/.env is SKIPPED"
new_env
make_repo
rm "$REPO/docker/.env"
stamp
BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
unset BACKUP_SH
check "exits 0" [ "$RC" -eq 0 ]
check "manifest SKIPPED line for docker-env" grep -q "^SKIPPED docker-env:" "$RUN/MANIFEST.txt"
check "manifest says there is no copy, and why" \
    grep -qx "# This backup has no copy of docker/.env: docker/.env was not present." "$RUN/MANIFEST.txt"
check "manifest does not describe a docker-env file" \
    bash -c '! grep -qE "docker-env is a copy|Restore docker-env" "$0"' "$RUN/MANIFEST.txt"

echo "backup.sh: unfinished write of docker/.env -> docker-env FAILED, the rest backed up (exit 1)"
new_env
make_repo
printf 'AUTHENTIK_SECRET_KEY=fake-key\nDB_PASSWORD=fake-pw\n' > "$REPO/docker/.env.bak-write-abc123"
head -c 30 "$REPO/docker/.env.bak-write-abc123" > "$REPO/docker/.env"
mkdir -p "$ROOT/20200101-000000"; touch -d '60 days ago' "$ROOT/20200101-000000"
stamp
BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "exits 1" [ "$RC" -eq 1 ]
check "no docker-env, no temporary file" bash -c '! compgen -G "$0/docker-env*"' "$RUN"
check "manifest lists docker-env as FAILED, only it" \
    [ "$(sed -n '/^## FAILED$/,/^$/p' "$RUN/MANIFEST.txt" | sed '1d;/^$/d')" = docker-env ]
check "the rest is backed up" [ -f "$RUN/project-configs.tar.gz" ]
check "manifest says there is no copy, and why" \
    grep -qx "# This backup has no copy of docker/.env: docker-env FAILED, a write of docker/.env did not finish." "$RUN/MANIFEST.txt"
check "manifest does not describe a docker-env file" \
    bash -c '! grep -qE "docker-env is a copy|Restore docker-env" "$0"' "$RUN/MANIFEST.txt"
check "names the leftover file" grep -q "$REPO/docker/.env.bak-write-abc123" <<<"$OUT"
check "prints no value" bash -c '! grep -qE "fake-key|fake-pw" <<<"$1" && ! grep -qE "fake-key|fake-pw" "$2"' _ "$OUT" "$RUN/MANIFEST.txt"
check "does not say Backup Complete" bash -c '! grep -q "Backup Complete" <<<"$1"' _ "$OUT"
check "old runs are not pruned" [ -d "$ROOT/20200101-000000" ]
check "env file and copy untouched" [ "$(wc -c < "$REPO/docker/.env") $(ls "$REPO/docker/.env.bak-write-abc123")" = "30 $REPO/docker/.env.bak-write-abc123" ]

echo "backup.sh: unfinished write and no docker/.env at all -> FAILED, not SKIPPED"
new_env
make_repo
mv "$REPO/docker/.env" "$REPO/docker/.env.bak-write-abc123"
stamp
BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "exits 1" [ "$RC" -eq 1 ]
check "manifest lists docker-env as FAILED" grep -qx "docker-env" "$RUN/MANIFEST.txt"
check "not listed as skipped" bash -c '! grep -q "^SKIPPED docker-env" "$0"' "$RUN/MANIFEST.txt"

echo "backup.sh: a leftover copy equal to docker/.env is not a pending write"
new_env
make_repo
cp "$REPO/docker/.env" "$REPO/docker/.env.bak-write-abc123"
stamp
BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "exits 0" [ "$RC" -eq 0 ]
check "docker-env is the file" cmp -s "$REPO/docker/.env" "$RUN/docker-env"
check "the copy is left alone" [ -f "$REPO/docker/.env.bak-write-abc123" ]

# cat stub for the rewrite cases: while docker/.env is being read, rewrite it in place
# (as set_env_values does, with no .bak-write-* copy). STUB_REWRITE=once|always.
REWRITE="$WORK/rewrite-bin"
mkdir -p "$REWRITE"
cat > "$REWRITE/cat" <<EOF
#!/usr/bin/env bash
if [[ "\${1:-}" == */docker/.env ]] && { [ "\$STUB_REWRITE" = always ] || [ ! -e "$WORK/rewritten" ]; }; then
    touch "$WORK/rewritten"
    "$(command -v cat)" "\$1"             # the reader gets the content from before the write
    echo "ADDED=fake-added" >> "\$1"
    exit 0
fi
exec "$(command -v cat)" "\$@"
EOF
chmod +x "$REWRITE/cat"

echo "backup.sh: docker/.env rewritten while it is read -> read again"
new_env
make_repo
stamp
PATH="$REWRITE:$PATH" STUB_REWRITE=once BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "the stub rewrote it" [ -e "$WORK/rewritten" ]
check "exits 0" [ "$RC" -eq 0 ]
check "docker-env is the file after the write" cmp -s "$REPO/docker/.env" "$RUN/docker-env"
check "docker-env is mode 600" [ "$(stat -c %a "$RUN/docker-env")" = "600" ]

echo "backup.sh: docker/.env never stops changing -> docker-env FAILED"
new_env
make_repo
stamp
PATH="$REWRITE:$PATH" STUB_REWRITE=always BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "exits 1" [ "$RC" -eq 1 ]
check "no docker-env, no temporary file" bash -c '! compgen -G "$0/docker-env*"' "$RUN"
check "manifest lists docker-env as FAILED" grep -qx "docker-env" "$RUN/MANIFEST.txt"
check "says why" grep -q "kept changing" <<<"$OUT"
check "manifest says why there is no copy" \
    grep -qx "# This backup has no copy of docker/.env: docker-env FAILED, docker/.env kept changing while it was read." "$RUN/MANIFEST.txt"

echo "backup.sh: mode 'volumes' -> the manifest says it has no copy of docker/.env"
new_env
make_repo
stamp
STUB_VOLUMES="$ALL_VOLUMES" BACKUP_SH="$REPO/scripts/backup.sh" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "no docker-env" [ ! -e "$RUN/docker-env" ]
check "manifest says there is no copy, and why" \
    grep -qx "# This backup has no copy of docker/.env: mode 'volumes' does not copy it." "$RUN/MANIFEST.txt"
check "manifest does not describe a docker-env file" \
    bash -c '! grep -qE "docker-env is a copy|Restore docker-env" "$0"' "$RUN/MANIFEST.txt"
check "manifest still says to treat the run as secret" grep -q "run as secret" "$RUN/MANIFEST.txt"

echo "backup.sh: a write that finishes while the backup waits -> backed up"
new_env
make_repo
printf 'A=fake-new\n' > "$REPO/docker/.env.bak-write-abc123"
mkdir -p "$WORK/case$N/bin"
cat > "$WORK/case$N/bin/sleep" <<EOF
#!/usr/bin/env bash
if [ -f "$REPO/docker/.env.bak-write-abc123" ]; then
    cat "$REPO/docker/.env.bak-write-abc123" > "$REPO/docker/.env"
    rm "$REPO/docker/.env.bak-write-abc123"
fi
EOF
chmod +x "$WORK/case$N/bin/sleep"
stamp
PATH="$WORK/case$N/bin:$PATH" BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "exits 0" [ "$RC" -eq 0 ]
check "docker-env has the finished content" grep -qx "A=fake-new" "$RUN/docker-env"
unset BACKUP_SH

echo "backup.sh: MinIO copies are pruned like local runs"
new_env
STORE="$WORK/minio$N"
mkdir -p "$STORE/local/backups/20200101-000000" "$STORE/local/backups/20991231-000000" "$STORE/local/backups/keep-me"
stamp
STUB_MINIO_STORE="$STORE" STUB_MINIO_LOG="$WORK/minio$N.log" STUB_MC_ALIAS=1 \
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "prunes the old MinIO run" [ ! -e "$STORE/local/backups/20200101-000000" ]
check "mc rm was called for it" grep -q "removed local/backups/20200101-000000/" "$WORK/minio$N.log"
check "keeps a recent MinIO run" [ -d "$STORE/local/backups/20991231-000000" ]
check "keeps a non-run entry" [ -d "$STORE/local/backups/keep-me" ]
check "keeps this run's copy" [ -f "$STORE/local/backups/$(basename "$RUN")/MANIFEST.txt" ]
check "reports the prune" grep -q "Removed 1 old MinIO backup" <<<"$OUT"

echo "backup.sh: MinIO is not pruned when the run failed"
new_env
STORE="$WORK/minio$N"
mkdir -p "$STORE/local/backups/20200101-000000"
stamp
STUB_MINIO_STORE="$STORE" STUB_MC_ALIAS=1 STUB_VOLUMES="$ALL_VOLUMES" \
STUB_FAIL_SOURCES="ai-storage_postgres-data" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "old MinIO run is kept" [ -d "$STORE/local/backups/20200101-000000" ]

# ── the newest full backups stay, whatever their age ──────────────────────────
# old_run <dir> <mode> [failed name]...: a finished run from 2020 with its manifest
old_run() {
    local dir=$1 mode=$2; shift 2
    mkdir -p "$dir"
    { printf '# Backup Manifest\nDate: x\nMode: %s\n\n## Files\n1K  n8n.tar.gz\n' "$mode"
      if [ $# -gt 0 ]; then printf '\n## FAILED\n'; printf '%s\n' "$@"; fi
      printf '\n## Secrets\n# text\n\n## Restore Instructions\n# text\n'; } > "$dir/MANIFEST.txt"
    touch -d '2020-01-01 00:00:00' "$dir"
}
# old_set <root>: 11 to 18 January 2020 are full backups, the newer ones are not
# (partial, failed, a half-written manifest, none)
old_set() {
    local d
    for d in 11 12 13 14 15 16 17 18; do old_run "$1/202001$d-000000" all; done
    old_run "$1/20200119-000000" configs
    old_run "$1/20200120-000000" all postgres
    old_run "$1/20200121-000000" all
    sed -i '/^## Restore Instructions$/,$d' "$1/20200121-000000/MANIFEST.txt"
    make_old "$1/20200122-000000"
    touch -d '2020-01-01 00:00:00' "$1/20200121-000000"
}
runs_left() { find "$1" -mindepth 1 -maxdepth 1 -name '2020*' -printf '%f\n' | cut -c7-8 | sort | xargs; }
run_full() { STUB_VOLUMES="$ALL_VOLUMES" run_backup "${1:-all}"; }

echo "backup.sh: the first good run after a long pause keeps the newest 7 full backups"
new_env
old_set "$ROOT"
stamp
run_full
check "exits 0" [ "$RC" -eq 0 ]
check "this run and the 6 newest full ones are kept, the others removed" [ "$(runs_left "$ROOT")" = "13 14 15 16 17 18" ]
check "says how many were kept" grep -q "Kept 6 older backup(s): among the newest 7 full ones" <<<"$OUT"
check "reports the removed ones" grep -q "Removed 6 of 6 old backup(s)" <<<"$OUT"

echo "backup.sh: a partial run is not one of the 7"
new_env
old_set "$ROOT"
stamp
run_full configs
check "exits 0" [ "$RC" -eq 0 ]
check "7 full backups are kept" [ "$(runs_left "$ROOT")" = "12 13 14 15 16 17 18" ]

echo "backup.sh: 7 newer full backups -> the old ones go"
new_env
old_set "$ROOT"
recent=()
for d in 1 2 3 4 5 6; do
    r=$(date -d "$d days ago" +%Y%m%d)-000000
    old_run "$ROOT/$r" all; touch "$ROOT/$r"; recent+=("$r")
done
stamp
run_full
check "exits 0" [ "$RC" -eq 0 ]
check "no old run is left" [ "$(runs_left "$ROOT")" = "" ]
check "the recent ones are" [ -d "$ROOT/${recent[5]}" ]
check "says nothing about kept ones" bash -c '! grep -q "Kept" <<<"$1"' _ "$OUT"

echo "backup.sh: only the datasets or the MinIO copy failed -> still a full backup on disk"
new_env
old_run "$ROOT/20200111-000000" all datasets
old_run "$ROOT/20200112-000000" all minio-sync datasets-minio-sync
old_run "$ROOT/20200113-000000" all minio-sync postgres
stamp
run_full
check "both are kept, the one with another failure is not" [ "$(runs_left "$ROOT")" = "11 12" ]

echo "backup.sh: runs dated in the future do not take the places of real ones"
new_env
old_set "$ROOT"
for d in 1 2 3 4 5 6 7; do old_run "$ROOT/2099120$d-000000" all; touch "$ROOT/2099120$d-000000"; done
old_run "$ROOT/20991208-000000" all     # the clock was put right while it ran: an old folder
stamp
run_full
check "the 6 newest real ones are kept" [ "$(runs_left "$ROOT")" = "13 14 15 16 17 18" ]
check "the future ones too" [ -d "$ROOT/20991201-000000" ]
check "also one whose folder is old" [ -d "$ROOT/20991208-000000" ]

echo "backup.sh: a run cut off while only the datasets or the MinIO copy were owed is a full backup"
new_env
old_run "$ROOT/20200111-000000" all
sed -i 's/^## Restore Instructions$/## Restore steps (run NOT finished: the datasets are still owed)/' "$ROOT/20200111-000000/MANIFEST.txt"
old_run "$ROOT/20200112-000000" all
sed -i 's/^## Restore Instructions$/## Restore steps (run NOT finished: the MinIO copy is still owed)/' "$ROOT/20200112-000000/MANIFEST.txt"
touch -d '2020-01-01 00:00:00' "$ROOT/20200111-000000" "$ROOT/20200112-000000"
stamp
run_full
check "both are kept" [ "$(runs_left "$ROOT")" = "11 12" ]

echo "backup.sh: a run on disk that cannot be read -> nothing is pruned"
new_env
old_set "$ROOT"
rm "$ROOT/20200116-000000/MANIFEST.txt"
mkdir "$ROOT/20200116-000000/MANIFEST.txt"     # reading it fails, also for root
touch -d '2020-01-01 00:00:00' "$ROOT/20200116-000000"
stamp
run_full
check "exits 0" [ "$RC" -eq 0 ]
check "all old runs are kept" [ "$(runs_left "$ROOT")" = "11 12 13 14 15 16 17 18 19 20 21 22" ]
check "says so" grep -q "Old backups are kept: could not read $ROOT/20200116-000000" <<<"$OUT"

echo "backup.sh: the backup folder cannot be listed -> nothing is pruned"
new_env
old_set "$ROOT"
mkdir -p "$WORK/case$N/bin"
cat > "$WORK/case$N/bin/find" <<EOF
#!/usr/bin/env bash
"$(command -v find)" "\$@"; rc=\$?
[ "\$1" != "$ROOT/" ] || exit 1      # part of the list, then an error
exit "\$rc"
EOF
chmod +x "$WORK/case$N/bin/find"
stamp
PATH="$WORK/case$N/bin:$PATH" run_full
check "exits 0" [ "$RC" -eq 0 ]
check "all old runs are kept" [ "$(runs_left "$ROOT")" = "11 12 13 14 15 16 17 18 19 20 21 22" ]
check "says so" grep -q "Old backups are kept: could not list $ROOT" <<<"$OUT"

echo "backup.sh: the newest 7 full backups stay in MinIO too"
minio_full() { # minio_full [VAR=value]...
    STORE="$WORK/minio$N"
    old_set "$STORE/local/backups"
    old_run "$STORE/local/backups/20200118-000000" all datasets
    old_run "$STORE/local/backups/20200117-000000" all minio-sync
    # its datasets step was stopped: only the manifest on disk was written again
    sed -i 's/^## Restore Instructions$/## Restore steps (run NOT finished: the datasets are still owed)/' "$STORE/local/backups/20200116-000000/MANIFEST.txt"
    old_run "$STORE/local/backups/20991201-000000" all
    stamp
    # shellcheck disable=SC2163  # NAME=value words
    ( for v in "$@"; do export "$v"; done
      export STUB_MINIO_STORE="$STORE" STUB_MC_ALIAS=1 STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING=minio
      run_backup all; printf '%s\n' "$RC" "$OUT" ) > "$WORK/minio-out$N"
    RC=$(head -1 "$WORK/minio-out$N"); OUT=$(tail -n +2 "$WORK/minio-out$N")
}
new_env
minio_full
check "exits 0" [ "$RC" -eq 0 ]
check "the 6 newest full copies are kept, an incomplete copy is not" [ "$(runs_left "$STORE/local/backups")" = "12 13 14 15 16 18" ]
check "says how many were kept" grep -q "Kept 6 older MinIO backup(s)" <<<"$OUT"
check "reports the removed ones" grep -q "Removed 6 old MinIO backup(s)" <<<"$OUT"
for how in STUB_MC_LS_FAIL STUB_MC_CAT_FAIL; do
    new_env
    minio_full "$how=20200116-000000"
    check "$how: a copy that cannot be read -> nothing is pruned there" \
        [ "$(runs_left "$STORE/local/backups")" = "11 12 13 14 15 16 17 18 19 20 21 22" ]
    check "$how: says so" grep -q "Old MinIO backups are kept: could not read local/backups/20200116-000000" <<<"$OUT"
    check "$how: not a failure" [ "$RC" -eq 0 ]
done

# ── caddy-config volume, /data/notebooks; /data/datasets left out ─────────────
echo "backup.sh: caddy-config volume and /data/notebooks are archived"
new_env
mkdir -p "$DATA/notebooks" "$DATA/datasets"
echo "{}" > "$DATA/notebooks/a.ipynb"
echo "x" > "$DATA/datasets/big.bin"
stamp
STUB_DOCKER_LOG="$WORK/docker-run$N.log" STUB_VOLUMES="$ALL_VOLUMES ai-caddy_caddy-config" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "archives caddy-config" [ -s "$RUN/caddy-config.tar.gz" ]
check "from the compose-prefixed volume" \
    grep -q -- "-v ai-caddy_caddy-config:/source:ro .* caddy-config\.tar\.gz" "$WORK/docker-run$N.log"
check "archives notebooks" [ -s "$RUN/notebooks.tar.gz" ]
check "from /data/notebooks" grep -q -- "-v $DATA/notebooks:/source:ro .* notebooks\.tar\.gz" "$WORK/docker-run$N.log"
check "manifest lists both" bash -c 'grep -q "  caddy-config.tar.gz$" "$1" && grep -q "  notebooks.tar.gz$" "$1"' _ "$RUN/MANIFEST.txt"
check "restore steps name notebooks and caddy-config" \
    bash -c 'grep -q "n8n-files, caddy, notebooks;" "$1" && grep -q "ai-caddy_caddy-config" "$1"' _ "$RUN/MANIFEST.txt"
check "does not archive /data/datasets" \
    bash -c '! grep -q -- "$1/datasets" "$2" && [ -z "$(find "$3" -name "*datasets*")" ]' _ "$DATA" "$WORK/docker-run$N.log" "$RUN"

echo "backup.sh: no caddy-config volume, no /data/notebooks -> both SKIPPED, run succeeds"
new_env
stamp
STUB_CONTAINERS="$CORE_CONTAINERS caddy jupyterlab" STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "no FAILED section" bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
check "manifest SKIPPED caddy-config" grep -qx "SKIPPED caddy-config: volume not found" "$RUN/MANIFEST.txt"
check "manifest SKIPPED notebooks" grep -qx "SKIPPED notebooks: $DATA/notebooks not present" "$RUN/MANIFEST.txt"

echo "backup.sh: stale caddy-config copies, none mounted -> SKIPPED (regenerable), run succeeds"
new_env
stamp
STUB_VOLUMES="$ALL_VOLUMES docker_caddy-config ai-caddy_caddy-config" \
STUB_VOLUMES_IN_USE="$CORE_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "manifest SKIPPED caddy-config" \
    grep -qx "SKIPPED caddy-config: several stale volumes match, none in use" "$RUN/MANIFEST.txt"

echo "backup.sh: /data/notebooks exists but cannot be archived -> notebooks FAILED (user work)"
new_env
mkdir -p "$DATA/notebooks"
stamp
STUB_VOLUMES="$ALL_VOLUMES" STUB_FAIL_SOURCES="$DATA/notebooks" run_backup volumes
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists notebooks" [ "$(manifest_failed)" = "notebooks" ]
check "leaves no partial archive" [ ! -e "$RUN/notebooks.tar.gz" ]

# ── /data/datasets: BACKUP_INCLUDE_DATASETS and mode 'datasets' ──────────────
# new_datasets_env: new_env with a dataset on disk
new_datasets_env() {
    new_env
    mkdir -p "$DATA/datasets"
    echo "x" > "$DATA/datasets/big.bin"
    stamp
}
off_line="^SKIPPED datasets: not included in this backup (set BACKUP_INCLUDE_DATASETS=true in docker/.env"

for value in "" false 0; do
    echo "backup.sh: BACKUP_INCLUDE_DATASETS='$value' -> not archived, and the report says so"
    new_datasets_env
    BACKUP_INCLUDE_DATASETS="$value" STUB_VOLUMES="$ALL_VOLUMES" run_backup all
    check "exits 0" [ "$RC" -eq 0 ]
    check "no datasets archive" [ ! -e "$RUN/datasets.tar.gz" ]
    check "manifest says not included and how to turn it on" grep -q "$off_line" "$RUN/MANIFEST.txt"
    check "summary says the same" grep -q "^Datasets:   NOT included (set BACKUP_INCLUDE_DATASETS=true" <<<"$OUT"
    check "no datasets restore step" bash -c '! grep -q "datasets.tar.gz" "$1"' _ "$RUN/MANIFEST.txt"
done

for value in true TRUE 1; do
    echo "backup.sh: BACKUP_INCLUDE_DATASETS=$value -> archived, with restore steps"
    new_datasets_env
    BACKUP_INCLUDE_DATASETS="$value" STUB_DOCKER_LOG="$WORK/docker-run$N.log" \
    STUB_VOLUMES="$ALL_VOLUMES" run_backup all
    check "exits 0" [ "$RC" -eq 0 ]
    check "datasets archive exists" [ -s "$RUN/datasets.tar.gz" ]
    check "read from /data/datasets" grep -q -- "-v $DATA/datasets:/source:ro .* datasets\.tar\.gz" "$WORK/docker-run$N.log"
    check "manifest lists it" grep -q "  datasets.tar.gz$" "$RUN/MANIFEST.txt"
    check "manifest has its restore command" \
        grep -qF "docker run --rm -v \"$DATA/datasets\":/target -v \"\$(pwd)\":/source alpine tar xzf /source/datasets.tar.gz -C /target" "$RUN/MANIFEST.txt"
    check "not listed as skipped" bash -c '! grep -q "^SKIPPED datasets" "$1"' _ "$RUN/MANIFEST.txt"
    check "summary says included" grep -q "^Datasets:   included" <<<"$OUT"
done

echo "backup.sh: invalid BACKUP_INCLUDE_DATASETS -> datasets FAILED, the rest is backed up"
new_datasets_env
make_old "$ROOT/20200101-000000"
BACKUP_INCLUDE_DATASETS=yess STUB_VOLUMES="$ALL_VOLUMES" run_backup all
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists datasets only" [ "$(manifest_failed)" = "datasets" ]
check "says what is allowed" grep -q "BACKUP_INCLUDE_DATASETS must be true or false" <<<"$OUT"
check "no datasets archive" [ ! -e "$RUN/datasets.tar.gz" ]
check "the other sources are archived" [ -f "$RUN/qdrant.tar.gz" ]
check "retention still runs: the core backup is complete" [ ! -e "$ROOT/20200101-000000" ]

echo "backup.sh: invalid BACKUP_INCLUDE_DATASETS and a core failure -> retention skipped"
new_datasets_env
make_old "$ROOT/20200101-000000"
BACKUP_INCLUDE_DATASETS=yess STUB_VOLUMES="$ALL_VOLUMES" \
STUB_FAIL_SOURCES="ai-storage_postgres-data" run_backup all
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists both" [ "$(manifest_failed | tr '\n' ' ')" = "postgres datasets " ]
check "old run directory is kept" [ -d "$ROOT/20200101-000000" ]

for value in true false; do
    echo "backup.sh: BACKUP_INCLUDE_DATASETS=$value is read from docker/.env"
    new_datasets_env
    make_repo
    printf 'BACKUP_INCLUDE_DATASETS="%s"   # comment\n' "$value" >> "$REPO/docker/.env"
    DATASETS_FROM_FILE=1 BACKUP_SH="$REPO/scripts/backup.sh" STUB_VOLUMES="$ALL_VOLUMES" run_backup all
    check "exits 0" [ "$RC" -eq 0 ]
    if [ "$value" = true ]; then
        check "datasets archive exists" [ -s "$RUN/datasets.tar.gz" ]
    else
        check "no datasets archive" [ ! -e "$RUN/datasets.tar.gz" ]
    fi
done

echo "backup.sh: an exported BACKUP_INCLUDE_DATASETS wins over docker/.env"
new_datasets_env
make_repo
echo "BACKUP_INCLUDE_DATASETS=true" >> "$REPO/docker/.env"
BACKUP_INCLUDE_DATASETS=false BACKUP_SH="$REPO/scripts/backup.sh" STUB_VOLUMES="$ALL_VOLUMES" run_backup all
check "no datasets archive" [ ! -e "$RUN/datasets.tar.gz" ]

echo "backup.sh: included but /data/datasets absent -> SKIPPED, run succeeds"
new_env
stamp
BACKUP_INCLUDE_DATASETS=true STUB_VOLUMES="$ALL_VOLUMES" run_backup all
check "exits 0" [ "$RC" -eq 0 ]
check "manifest SKIPPED datasets" grep -qx "SKIPPED datasets: $DATA/datasets not present" "$RUN/MANIFEST.txt"

echo "backup.sh: datasets cannot be archived -> FAILED, no partial file"
new_datasets_env
BACKUP_INCLUDE_DATASETS=true STUB_FAIL_SOURCES="$DATA/datasets" STUB_VOLUMES="$ALL_VOLUMES" run_backup all
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists datasets" [ "$(manifest_failed)" = "datasets" ]
check "no partial archive" [ ! -e "$RUN/datasets.tar.gz" ]

echo "backup.sh: mode 'datasets' archives only the datasets, whatever the setting"
new_datasets_env
BACKUP_INCLUDE_DATASETS=false run_backup datasets
check "exits 0" [ "$RC" -eq 0 ]
check "datasets is the only archive" [ "$(find "$RUN" -name '*.gz' -printf '%f')" = "datasets.tar.gz" ]

echo "backup.sh: mode 'volumes' does not include datasets, even when on"
new_datasets_env
BACKUP_INCLUDE_DATASETS=true STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "no datasets archive" [ ! -e "$RUN/datasets.tar.gz" ]

# ── datasets go last: the core backup is finished and safe before them ─────────
# new_order_env: a dataset, an old local run and an old MinIO run; sets STORE, SNAP, LOG
new_order_env() {
    new_datasets_env
    STORE="$WORK/case$N/minio"
    SNAP="$WORK/case$N/snap"
    LOG="$WORK/case$N/events.log"
    make_old "$ROOT/20200101-000000"
    mkdir -p "$STORE/local/backups/20200101-000000"
}
# run_order [NAME=value...]: mode 'all' (or $run_order_mode) with datasets on and
# MinIO available
run_order() {
    local setting
    for setting in "$@"; do export "${setting?}"; done
    BACKUP_INCLUDE_DATASETS=true STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio postgres" \
    STUB_MC_ALIAS=1 STUB_MINIO_STORE="$STORE" STUB_MINIO_LOG="$LOG" STUB_DOCKER_LOG="$LOG" \
    run_backup "${run_order_mode:-all}"
    for setting in "$@"; do unset "${setting%%=*}"; done
    MINIO_RUN="$STORE/local/backups/$(basename "$RUN")"
}
no_leftovers() { [ -z "$(find "$RUN" \( -name '*.partial' -o -name '.MANIFEST*' \))" ]; }
# the heading loadout-manager/api/backup.py needs before it calls a run a success
finished() { grep -q "^## Restore Instructions$" "$1"; }
not_finished() { [ -f "$1" ] && ! grep -q "## Restore Instructions" "$1"; }

echo "backup.sh: core archives, manifest, MinIO sync and pruning come before the datasets"
new_order_env
run_order STUB_SNAPSHOT_SOURCE="$DATA/datasets" STUB_SNAPSHOT_DIR="$SNAP"
check "exits 0" [ "$RC" -eq 0 ]
check "the manifest has the restore steps when the datasets start" \
    grep -q "docker volume create <volume-name> &&.* echo restored$" "$SNAP/run/MANIFEST.txt"
check "which never create a volume without removing the old one first" \
    bash -c '! grep "docker volume create" "$1" | grep -v "docker volume rm.*docker volume create"' _ "$SNAP/run/MANIFEST.txt"
# The command that deletes, run as printed with a docker that only logs: $1 = volume or
# none (is there one), $2 = 0 or 1 (does the archive read), $3 = copy, old (a copy from days
# ago), other (one of volume vol-other) or none
delete_step() {
    local dir="$WORK/delete-step"
    rm -rf "$dir"; mkdir -p "$dir/run"
    case "$3" in
        copy) : > "$dir/before-restore-vol-20260101-000000.tar.gz" ;;
        old) touch -d '2 days ago' "$dir/before-restore-vol-20260101-000000.tar.gz" ;;
        other) : > "$dir/before-restore-vol-other-20260101-000000.tar.gz" ;;
    esac
    sed -n 's/<volume-name>/vol/g; s/<file>/qdrant/g; /echo restored$/p' "$SNAP/run/MANIFEST.txt" > "$dir/step.sh"
    (
        cd "$dir/run" || exit 1
        docker() {
            echo "docker $*" >> "$dir/log"
            case "$*" in
                "volume inspect "*) [ "$HAS" = volume ] ;;
                *" tar tzf "*) return "$READS" ;;
            esac
        }
        HAS=$1 READS=$2
        . "$dir/step.sh"
    ) > "$dir/out" 2>&1
    DELETE_LOG=$(cat "$dir/log" "$dir/out")
}
delete_step volume 0 copy
check "the deleting command replaces the volume" \
    bash -c 'grep -q "^docker volume rm vol" <<<"$1" && grep -q "^restored$" <<<"$1"' _ "$DELETE_LOG"
delete_step volume 1 copy
check "but not when the archive does not read (wrong directory or name)" \
    bash -c 'grep -q " tar tzf /source/qdrant.tar.gz" <<<"$1" && ! grep -Eq "volume (rm|create)|^docker ps|restored" <<<"$1"' _ "$DELETE_LOG"
for copy in none old other; do
    delete_step volume 0 "$copy"
    check "nor when there is no fresh copy of the volume (copy: $copy)" \
        bash -c 'grep -q "^STOP: no copy of vol " <<<"$1" && ! grep -Eq "volume (rm|create)|^docker ps|restored" <<<"$1"' _ "$DELETE_LOG"
done
delete_step none 0 none
check "a volume that does not exist needs no copy" \
    bash -c '! grep -q "volume rm" <<<"$1" && grep -q "^restored$" <<<"$1"' _ "$DELETE_LOG"
# The commands that load a dump: the manifest's, and the ones of the two restore pages, each
# taken as it stands there, and the check before a load in the rollback of the deploy page.
# $1 = manifest, guide, runbook or rollback; $3 = cut: the dump is cut off; $2 = the databases,
# each as name=number of tables (no number: it cannot be read), or "down": it cannot be asked.
# Sets LOADS (was the dump sent to psql: yes or no) and LOAD_OUT.
NEW_MACHINE="$HERE/../../docs/runbooks/restore-new-machine.md"
TROUBLE="$HERE/../../docs/troubleshooting-runbook.md"
DEPLOY="$HERE/../../docs/runbooks/adapress-next-deploy.md"
load_step() {
    local dir="$WORK/load-step"
    rm -rf "$dir"; mkdir -p "$dir/test-run"
    {
        echo '-- stub dump'
        [ "${3:-}" = cut ] || echo '-- PostgreSQL database cluster dump complete'
    } | gzip > "$dir/test-run/postgres-dump.sql.gz"
    case "$1" in
        manifest)
            sed -n 's/<file>/postgres-dump/g; s/<container>/postgres/g; s/<user>/admin/g; /pg_tables/p' \
                "$SNAP/run/MANIFEST.txt" > "$dir/step.sh" ;;
        guide)
            { awk '/^load_dump\(\) \{/{f=1} f{print} f&&/^}/{exit}' "$NEW_MACHINE"
              grep '^load_dump postgres-dump ' "$NEW_MACHINE"; } |
                sed "s,/root/restore-,$dir/restore-,g" > "$dir/step.sh" ;;
        runbook)    # the variables of step 1 for the shared postgres, then step 6
            { echo "RUN=test-run"
              grep '^V=ai-storage_postgres-data;' "$TROUBLE"
              awk '/^\*\*6\. Load the dump\./{s=1} s && /^```bash/{b=1; next} b && /^```/{exit} b' "$TROUBLE"
            } | sed "s,/data/backups/,$dir/,g" > "$dir/step.sh" ;;
        rollback)    # the block after "Before any load", without the indentation of its list
            awk '/Before any load into a database,/{s=1} s && /^ *```bash/{b=1; next} b && /^ *```/{exit} b' \
                "$DEPLOY" | sed 's/^  //' > "$dir/step.sh" ;;
    esac
    (
        cd "$dir/test-run" || exit 1
        docker() {
            local d
            case "$*" in
                "exec postgres psql -U admin -d postgres -Atc select datname from pg_database where datallowconn order by datname")
                    [ "$SERVER" != down ] || return 2
                    for d in $SERVER; do echo "${d%=*}"; done ;;
                "exec -e PGDATABASE="*" postgres psql -U admin -Atc select count(*) from pg_tables where schemaname not in ('pg_catalog','information_schema')")
                    for d in $SERVER; do
                        if [ "PGDATABASE=${d%=*}" = "$3" ]; then
                            if [ -n "${d#*=}" ]; then echo "${d#*=}"; else return 2; fi
                        fi
                    done ;;
                "exec -i postgres psql -U admin -d postgres") cat > "$dir/loaded" ;;
                *) echo "unexpected: $*" ;;
            esac
        }
        # shellcheck disable=SC2329  # used by the sourced step
        sudo() { "$@"; }
        SERVER=$2 HOME=$dir SRC="$dir/test-run"
        # shellcheck disable=SC1091
        . "$dir/step.sh"
    ) > "$dir/out" 2>&1
    LOAD_OUT=$(cat "$dir/out")
    LOADS=no
    if grep -qx -- '-- stub dump' "$dir/loaded" 2>/dev/null; then LOADS=yes; fi
}
# loads <which> <server> <description>
loads() {
    load_step "$1" "$2"
    check "$1: loads $3" [ "$LOADS" = yes ]
    check "$1: and prints nothing unexpected" bash -c '! grep -qE "STOP|unexpected|rror:" <<<"$1"' _ "$LOAD_OUT"
}
# stops <which> <server> <what is named> <description>
stops() {
    load_step "$1" "$2"
    check "$1: loads nothing $4" [ "$LOADS" = no ]
    check "$1: and says so" [ "$LOAD_OUT" = "STOP: nothing was loaded. postgres cannot be asked, or has databases with tables, or that cannot be read$3" ]
}
for which in manifest guide runbook; do
    loads "$which" "langfuse=0 n8n=0 postgres=0 template1=0" "when no database has tables"
    loads "$which" "postgres=0 template1=0" "when the database of the service is not there yet"
    stops "$which" "langfuse=1 postgres=0" ": langfuse" "over the service's database with tables"
    stops "$which" "n8n=60 postgres=0" ": n8n" "over another database with tables, the service's absent"
    stops "$which" "langfuse=0 n8n=3 postgres=2" ": n8n postgres" "while other databases have tables, naming them"
    stops "$which" "langfuse= postgres=0" ": langfuse" "while a database cannot be read"
    stops "$which" down "" "when the server cannot be asked"
    stops "$which" "" "" "when the server names no database"
done
# a cut-off dump is not loaded, also into a server without any table
load_step guide "langfuse=0 postgres=0" cut
check "guide: loads nothing from a cut-off dump" [ "$LOADS" = no ]
check "guide: and says so" [ "$LOAD_OUT" = "STOP: postgres-dump.sql.gz is cut off. Do not load it" ]
load_step runbook "langfuse=0 postgres=0" cut
check "runbook: loads nothing from a cut-off dump" [ "$LOADS" = no ]
check "runbook: and says so" [ "$LOAD_OUT" = "STOP: no complete dump for this RUN. Nothing was loaded" ]
# rollback_shows <server> <output> <description>
rollback_shows() {
    load_step rollback "$1"
    check "rollback check: $3" [ "$LOAD_OUT" = "$2" ]
}
rollback_shows "admin=0 langfuse=0 postgres=0" $'admin: 0\nlangfuse: 0\npostgres: 0' "a 0 for each empty database"
rollback_shows "langfuse=0 n8n=3" $'langfuse: 0\nn8n: 3' "the tables of a second database"
rollback_shows "langfuse= postgres=0" $'langfuse: cannot be read\npostgres: 0' \
    "a database that cannot be read, and the next one"
rollback_shows down "" "nothing when the server cannot be asked"
check "every call of load_dump names a dump, a container and a user, no more" \
    [ "$(grep -E '^load_dump [a-z]' "$NEW_MACHINE" | awk '{print NF}' | tr '\n' ' ')" = "4 4 4 " ]
check "there is no other command that loads a dump" \
    [ "$(grep -v '^#' "$SNAP/run/MANIFEST.txt" | grep -c 'docker exec -i')" -eq 1 ]
check "and name no path that is only in the repo" \
    bash -c '! grep -E "(-f|--env-file) docker/" "$1"' _ "$SNAP/run/MANIFEST.txt"
check "with the order first: docker-env, stop, volumes, directories, databases, services" \
    bash -c '[ "$(sed -n "/^## Restore/,/^docker /s/^#   \([1-6]\)\. \([^ .,]* [^ .,]*\).*/\1 \2/p" "$1" | tr "\n" ";")" = \
        "1 docker-env (see;2 Stop all;3 The volumes;4 The directories;5 Start only;6 Start the;" ]' _ "$SNAP/run/MANIFEST.txt"
check "but not the heading the API reads as success" not_finished "$SNAP/run/MANIFEST.txt"
check "and lists the core archives" grep -q "  qdrant.tar.gz$" "$SNAP/run/MANIFEST.txt"
check "and says the datasets are not finished" \
    grep -q "^SKIPPED datasets: archived after the rest of the backup and not finished" "$SNAP/run/MANIFEST.txt"
check "MinIO already has a core archive and the manifest" \
    bash -c '[ -f "$1/qdrant.tar.gz" ] && [ -f "$1/MANIFEST.txt" ]' _ "$SNAP/minio/local/backups/$(basename "$RUN")"
check "old local run is already pruned" bash -c '! grep -qx 20200101-000000 "$1"' _ "$SNAP/root-list"
check "old MinIO run is already pruned" [ ! -e "$SNAP/minio/local/backups/20200101-000000" ]
check "no core upload after the datasets start" \
    awk '/^docker run .*datasets\.tar\.gz/{d=1} d && /mc pipe/ && !/(datasets\.tar\.gz|MANIFEST\.txt)$/{bad=1} END{exit (bad || !d)}' "$LOG"
check "the manifest then lists the datasets" grep -q "  datasets.tar.gz$" "$RUN/MANIFEST.txt"
check "and no longer calls them unfinished" bash -c '! grep -q "^SKIPPED datasets" "$1"' _ "$RUN/MANIFEST.txt"
check "and reads as finished" finished "$RUN/MANIFEST.txt"
check "MinIO gets the datasets archive" cmp -s "$RUN/datasets.tar.gz" "$MINIO_RUN/datasets.tar.gz"
check "and the updated manifest" cmp -s "$RUN/MANIFEST.txt" "$MINIO_RUN/MANIFEST.txt"
check "datasets archive is mode 600" [ "$(stat -c %a "$RUN/datasets.tar.gz")" = "600" ]
check "no temporary file left" no_leftovers

echo "backup.sh: datasets archive fails -> pruned anyway, core intact, exit 1"
new_order_env
run_order STUB_FAIL_SOURCES="$DATA/datasets"
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists datasets only" [ "$(manifest_failed)" = "datasets" ]
check "manifest does not call them unfinished" bash -c '! grep -q "^SKIPPED datasets" "$1"' _ "$RUN/MANIFEST.txt"
check "and has the usual heading, so it reads as fail" finished "$RUN/MANIFEST.txt"
check "no partial archive, under either name" bash -c '[ -z "$(find "$1" -name "datasets*")" ]' _ "$RUN"
check "core archives are there" [ -f "$RUN/qdrant.tar.gz" ]
check "old local run is pruned" [ ! -e "$ROOT/20200101-000000" ]
check "old MinIO run is pruned" [ ! -e "$STORE/local/backups/20200101-000000" ]
check "the MinIO manifest reports the failure" cmp -s "$RUN/MANIFEST.txt" "$MINIO_RUN/MANIFEST.txt"
check "no datasets object in MinIO" [ ! -e "$MINIO_RUN/datasets.tar.gz" ]
check "summary says Backup FAILED, datasets not included" \
    bash -c 'grep -q "Backup FAILED" <<<"$1" && grep -q "^Datasets:   NOT included" <<<"$1"' _ "$OUT"

echo "backup.sh: datasets on, a core failure -> still no pruning"
new_order_env
run_order STUB_FAIL_SOURCES="ai-storage_postgres-data"
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists postgres only" [ "$(manifest_failed)" = "postgres" ]
check "old local run is kept" [ -d "$ROOT/20200101-000000" ]
check "old MinIO run is kept" [ -d "$STORE/local/backups/20200101-000000" ]
check "datasets are still archived" [ -s "$RUN/datasets.tar.gz" ]

echo "backup.sh: datasets upload to MinIO fails -> pruned anyway, local archive kept, exit 1"
new_order_env
run_order STUB_MC_PIPE_FAIL=datasets.tar.gz
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists datasets-minio-sync only" [ "$(manifest_failed)" = "datasets-minio-sync" ]
check "local datasets archive is kept" [ -s "$RUN/datasets.tar.gz" ]
check "old local run is pruned" [ ! -e "$ROOT/20200101-000000" ]
check "the MinIO manifest reports the failure" cmp -s "$RUN/MANIFEST.txt" "$MINIO_RUN/MANIFEST.txt"

echo "backup.sh: SIGTERM (the unit's timeout) while the datasets are archived"
new_order_env
PIDFILE="$WORK/case$N/hang.pid"
env BACKUP_INCLUDE_DATASETS=true DISABLED_SERVICES= PATH="$STUB:$PATH" DATA_ROOT="$DATA" \
    BACKUP_ROOT="$ROOT" BACKUP_MIN_FREE_GB=0 STUB_VOLUMES="$ALL_VOLUMES" STUB_DOCKER_LOG="$LOG" \
    STUB_HANG_SOURCE="$DATA/datasets" STUB_HANG_PIDFILE="$PIDFILE" \
    bash "$SCRIPT" all > "$WORK/case$N/out" 2>&1 &
script_pid=$!
while [ ! -s "$PIDFILE" ] && kill -0 "$script_pid" 2>/dev/null; do sleep 0.1; done
kill -TERM "$script_pid" 2>/dev/null
wait "$script_pid"
RC=$?
RUN=$(find "$ROOT" -mindepth 1 -maxdepth 1 -type d -newer "$WORK/stamp$N" | head -1)
check "exits 143" [ "$RC" -eq 143 ]
check "kills the datasets container, by the name it gave it, while it still runs" \
    bash -c 'name=$(sed -n "s/^docker run --rm --name \([^ ]*-datasets-[^ ]*\) .*/\1/p" "$1"); [ -n "$name" ] && grep -qxF "ended $name" "$1"' _ "$LOG"
check "removes the partial archive" bash -c '[ -z "$(find "$1" -name "datasets*")" ]' _ "$RUN"
check "manifest FAILED lists datasets only" [ "$(manifest_failed)" = "datasets" ]
check "manifest is complete, with the core archives" \
    bash -c 'grep -q "## Restore Instructions" "$1" && grep -q "  qdrant.tar.gz$" "$1"' _ "$RUN/MANIFEST.txt"
check "old run was pruned before" [ ! -e "$ROOT/20200101-000000" ]
check "no temporary file left" no_leftovers
# only when the script failed to
if [ -s "$PIDFILE" ]; then kill "$(cat "$PIDFILE")" 2>/dev/null; fi

echo "backup.sh: SIGTERM before the datasets step (during the core MinIO sync)"
new_order_env
run_order STUB_MC_PIPE_TERM=qdrant.tar.gz
check "exits 143" [ "$RC" -eq 143 ]
check "manifest FAILED lists the MinIO copy and datasets" \
    [ "$(manifest_failed | tr '\n' ' ')" = "minio-sync datasets " ]
check "manifest no longer calls them unfinished" bash -c '! grep -q "^SKIPPED datasets" "$1"' _ "$RUN/MANIFEST.txt"
check "and is finished, so it reads as fail" finished "$RUN/MANIFEST.txt"
check "starts no datasets container" bash -c '! grep -q "^docker run .*datasets" "$1"' _ "$LOG"
check "core archives are there" [ -f "$RUN/qdrant.tar.gz" ]

# A kill of the script alone: the upload that is running goes on to its end
echo "backup.sh: SIGTERM to the script during the datasets upload -> the finished object stays"
new_order_env
run_order STUB_MC_PIPE_TERM=datasets.tar.gz
check "exits 143" [ "$RC" -eq 143 ]
check "manifest FAILED lists datasets-minio-sync" [ "$(manifest_failed)" = "datasets-minio-sync" ]
check "and is finished, so it reads as fail" finished "$RUN/MANIFEST.txt"
check "the complete object is still in MinIO" cmp -s "$RUN/datasets.tar.gz" "$MINIO_RUN/datasets.tar.gz"
check "nothing asks MinIO to remove it" bash -c '! grep -q "mc rm .*datasets" "$1"' _ "$LOG"

echo "backup.sh: the docker CLI dies during the datasets upload -> no cut-off object"
new_order_env
run_order STUB_CUT=datasets.tar.gz
check "exits 143" [ "$RC" -eq 143 ]
check "manifest FAILED lists datasets-minio-sync" [ "$(manifest_failed)" = "datasets-minio-sync" ]
check "says the upload stopped short" grep -q "upload stopped after 5 of .* bytes; no object was stored" <<<"$OUT"
check "no datasets object in MinIO" [ ! -e "$MINIO_RUN/datasets.tar.gz" ]
check "keeps the local archive" [ -s "$RUN/datasets.tar.gz" ]
check "keeps the core copy in MinIO" [ -f "$MINIO_RUN/qdrant.tar.gz" ]

echo "backup.sh: the dead CLI's pipes are gone too -> still no object, and no temporary directory left"
new_order_env
run_order STUB_CUT=datasets.tar.gz STUB_CUT_DEAF=1
check "exits 143" [ "$RC" -eq 143 ]
check "no datasets object in MinIO" [ ! -e "$MINIO_RUN/datasets.tar.gz" ]
check "no temporary directory left in the container" [ -z "$(ls -A "$STUB_CONTAINER_TMP")" ]

echo "backup.sh: a failed core upload, datasets on -> local pruned, MinIO kept, datasets still copied"
new_order_env
run_order STUB_MC_PIPE_FAIL=qdrant.tar.gz
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED lists minio-sync" [ "$(manifest_failed)" = "minio-sync" ]
check "old local run is pruned" [ ! -e "$ROOT/20200101-000000" ]
check "old MinIO run is kept" [ -d "$STORE/local/backups/20200101-000000" ]
check "datasets are copied" cmp -s "$RUN/datasets.tar.gz" "$MINIO_RUN/datasets.tar.gz"

echo "backup.sh: the docker CLI dies during a core upload -> no cut-off object, minio-sync FAILED"
new_env
stamp
STUB_MINIO_STORE="$WORK/minio$N" STUB_MC_ALIAS=1 STUB_CUT=qdrant.tar.gz \
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 143" [ "$RC" -eq 143 ]
check "manifest FAILED lists minio-sync" [ "$(manifest_failed)" = "minio-sync" ]
check "and is finished, so it reads as fail" grep -q "^## Restore Instructions$" "$RUN/MANIFEST.txt"
check "no qdrant object in MinIO" [ ! -e "$WORK/minio$N/local/backups/$(basename "$RUN")/qdrant.tar.gz" ]

for when in "qdrant.tar.gz volumes" "datasets.tar.gz all"; do
    read -r name mode <<<"$when"
    echo "backup.sh: SIGKILL while $name is uploaded -> never a success"
    new_order_env
    run_order_mode=$mode run_order STUB_MC_PIPE_KILL="$name"
    check "was killed" [ "$RC" -eq 137 ]
    check "the manifest does not read as a success" not_finished "$RUN/MANIFEST.txt"
    check "no FAILED section either (nothing ran to write one)" \
        bash -c '! grep -q "## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
    check "no object under that name" [ ! -e "$MINIO_RUN/$name" ]
done

echo "backup.sh: SIGTERM during the last manifest upload -> the uploaded archive stays"
new_order_env
run_order STUB_MC_REPORT_TERM=1
check "exits 143" [ "$RC" -eq 143 ]
check "manifest FAILED lists datasets-minio-sync" [ "$(manifest_failed)" = "datasets-minio-sync" ]
check "keeps the datasets object in MinIO" cmp -s "$RUN/datasets.tar.gz" "$MINIO_RUN/datasets.tar.gz"

echo "backup.sh: SIGKILL (power loss, OOM) while the datasets are archived -> never a success"
new_order_env
PIDFILE="$WORK/case$N/hang.pid"
env BACKUP_INCLUDE_DATASETS=true DISABLED_SERVICES= PATH="$STUB:$PATH" DATA_ROOT="$DATA" \
    BACKUP_ROOT="$ROOT" BACKUP_MIN_FREE_GB=0 STUB_VOLUMES="$ALL_VOLUMES" STUB_DOCKER_LOG="$LOG" \
    STUB_HANG_SOURCE="$DATA/datasets" STUB_HANG_PIDFILE="$PIDFILE" \
    bash "$SCRIPT" all > "$WORK/case$N/out" 2>&1 &
script_pid=$!
while [ ! -s "$PIDFILE" ] && kill -0 "$script_pid" 2>/dev/null; do sleep 0.1; done
kill -KILL "$script_pid" 2>/dev/null
wait "$script_pid" 2>/dev/null
RC=$?
kill "$(cat "$PIDFILE")" 2>/dev/null    # the stub container outlives the script
RUN=$(find "$ROOT" -mindepth 1 -maxdepth 1 -type d -newer "$WORK/stamp$N" | head -1)
check "was killed" [ "$RC" -eq 137 ]
check "the manifest does not read as a success" not_finished "$RUN/MANIFEST.txt"
check "it says the datasets are not finished" \
    grep -q "^SKIPPED datasets: archived after the rest of the backup and not finished" "$RUN/MANIFEST.txt"
check "it still has the core archives and the restore steps" \
    bash -c 'grep -q "  qdrant.tar.gz$" "$1" && grep -q "docker volume create <volume-name> &&.* echo restored$" "$1"' _ "$RUN/MANIFEST.txt"
check "no file under the archive's name" [ ! -e "$RUN/datasets.tar.gz" ]

echo "backup.sh: the manifest cannot be replaced after the datasets -> the run stays unfinished"
new_order_env
run_order STUB_BLOCK_UPDATE="$DATA/datasets"
check "exits 1" [ "$RC" -eq 1 ]
check "says so" grep -q "Could not update" <<<"$OUT"
check "the manifest does not read as a success" not_finished "$RUN/MANIFEST.txt"
check "it still has the core archives" grep -q "  qdrant.tar.gz$" "$RUN/MANIFEST.txt"

echo "backup.sh: datasets off -> one manifest upload, no datasets step"
new_order_env
LOG_OFF="$LOG"
BACKUP_INCLUDE_DATASETS=false STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" STUB_MC_ALIAS=1 \
STUB_MINIO_STORE="$STORE" STUB_MINIO_LOG="$LOG_OFF" STUB_DOCKER_LOG="$LOG_OFF" run_backup all
check "exits 0" [ "$RC" -eq 0 ]
check "uploads the manifest once" [ "$(grep -c 'mc pipe .*/MANIFEST.txt$' "$LOG_OFF")" -eq 1 ]
check "starts no datasets container" bash -c '! grep -q -e "datasets" -e "docker kill" "$1"' _ "$LOG_OFF"
check "prunes as before" [ ! -e "$ROOT/20200101-000000" ]
RUN_OFF=$(find "$ROOT" -mindepth 1 -maxdepth 1 -type d -newer "$WORK/stamp$N" | head -1)
check "the manifest has the usual heading" finished "$RUN_OFF/MANIFEST.txt"

echo "backup.sh: mode 'datasets' fails -> nothing was backed up, so nothing is pruned"
new_datasets_env
make_old "$ROOT/20200101-000000"
STUB_FAIL_SOURCES="$DATA/datasets" run_backup datasets
check "exits 1" [ "$RC" -eq 1 ]
check "old run directory is kept" [ -d "$ROOT/20200101-000000" ]

echo "backup.sh: no core source at all, only datasets -> not a core backup, nothing pruned"
new_datasets_env
rm -rf "$DATA/n8n" "$DATA/authentik"
make_repo
rm -rf "$REPO/configs" "$REPO/docker/.env"
make_old "$ROOT/20200101-000000"
BACKUP_INCLUDE_DATASETS=true BACKUP_SH="$REPO/scripts/backup.sh" STUB_VOLUMES="" run_backup all
check "exits 1" [ "$RC" -eq 1 ]
check "manifest FAILED says nothing-backed-up" [ "$(manifest_failed)" = "nothing-backed-up" ]
check "old run directory is kept" [ -d "$ROOT/20200101-000000" ]
check "datasets are still archived" [ -s "$RUN/datasets.tar.gz" ]

echo "backup.sh: the run directory is locked until the script ends (the API's delete goes by it)"
new_env
stamp
STUB_LOCK_LOG="$WORK/lock$N.log" STUB_MINIO_STORE="$WORK/minio$N" STUB_MC_ALIAS=1 \
STUB_VOLUMES="$ALL_VOLUMES" STUB_PG_RUNNING="minio" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "locked while archives are written" grep -qx "run held" "$WORK/lock$N.log"
check "locked during the MinIO upload, after the manifest" grep -qx "pipe held" "$WORK/lock$N.log"
check "never seen unlocked while the script ran" bash -c '! grep -q " free$" "$1"' _ "$WORK/lock$N.log"
check "unlocked once it has ended" flock -n -x "$RUN" true

echo "backup.sh: waits for its lock while the API is checking the run (a short shared lock)"
new_env
mkdir -p "$WORK/case$N/bin"
# The first call finds the directory share-locked for another second, then is the real flock.
cat > "$WORK/case$N/bin/flock" <<STUB
#!/bin/sh
if [ ! -e "$WORK/case$N/asked" ]; then
  : > "$WORK/case$N/asked"
  exec 8< "\$(readlink /proc/\$\$/fd/9)"
  "$(command -v flock)" -s 8
  sleep 1 9<&- > /dev/null 2>&1 &
  exec 8<&-
fi
exec "$(command -v flock)" "\$@"
STUB
chmod +x "$WORK/case$N/bin/flock"
stamp
PATH="$WORK/case$N/bin:$PATH" STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "was made to wait" [ -e "$WORK/case$N/asked" ]
check "gets the lock" bash -c '! grep -q "Could not lock" <<<"$1"' _ "$OUT"

echo "backup.sh: a run directory that cannot be locked is backed up all the same"
new_env
mkdir -p "$WORK/case$N/bin"
printf '#!/bin/sh\nexit 1\n' > "$WORK/case$N/bin/flock"
chmod +x "$WORK/case$N/bin/flock"
stamp
PATH="$WORK/case$N/bin:$PATH" STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "exits 0" [ "$RC" -eq 0 ]
check "says so" grep -q "Could not lock $RUN" <<<"$OUT"
check "writes the manifest" grep -q "## Restore Instructions" "$RUN/MANIFEST.txt"

# Checkpoints a training job writes or rotates away while they are archived.
# make_ckpt_tar: a host tar and find for the recent-checkpoints archive only
# (tar called with --null -T, find with -print0). STUB_CKPT_TAR picks what tar does:
#   changed  archive for real, then report "file changed as we read it", exit 1
#   fatal    archive for real, then report a read error, exit 2
#   silent2  archive for real, print nothing, exit 2 (messages lost: full TMPDIR)
#   vanish   remove $STUB_CKPT_VANISH (one or more paths) first, then the real tar
#            (Cannot stat, exit 2)
#   vanish-tree  the same for the folder $STUB_CKPT_VANISH with what is in it
#   after    the real tar, then remove $STUB_CKPT_VANISH (archived, then rotated)
# STUB_CKPT_FIND picks what find does:
#   silent1  list for real, print nothing, exit 1
#   gone1    list for real, report a directory that vanished, exit 1
# STUB_MKTEMP_FAIL=1 makes the first `mktemp -d` fail.
REAL_TAR="$(command -v tar)"
REAL_FIND="$(command -v find)"
REAL_MKTEMP="$(command -v mktemp)"
make_ckpt_tar() {
    mkdir -p "$WORK/case$N/bin"
    cat > "$WORK/case$N/bin/tar" <<EOF
#!/usr/bin/env bash
case " \$* " in *" --null "*) ;; *) exec "$REAL_TAR" "\$@" ;; esac
case "\${STUB_CKPT_TAR:-}" in
  changed) "$REAL_TAR" "\$@" || exit \$?
           echo "tar: \$STUB_CKPT_FILE: file changed as we read it" >&2; exit 1 ;;
  fatal)   "$REAL_TAR" "\$@" || exit \$?
           echo "tar: \$STUB_CKPT_FILE: Read error at byte 0: Input/output error" >&2
           echo "tar: Exiting with failure status due to previous errors" >&2; exit 2 ;;
  silent2) "$REAL_TAR" "\$@" 2>/dev/null; exit 2 ;;
  vanish)  for f in \$STUB_CKPT_VANISH; do rm -f "\$f"; done ;;
  vanish-tree) rm -r -- "\$STUB_CKPT_VANISH" ;;
  after)   "$REAL_TAR" "\$@" || exit \$?
           for f in \$STUB_CKPT_VANISH; do rm -f "\$f"; done; exit 0 ;;
esac
exec "$REAL_TAR" "\$@"
EOF
    cat > "$WORK/case$N/bin/find" <<EOF
#!/usr/bin/env bash
case " \$* " in *" -print0 "*) ;; *) exec "$REAL_FIND" "\$@" ;; esac
case "\${STUB_CKPT_FIND:-}" in
  silent1) "$REAL_FIND" "\$@" 2>/dev/null; exit 1 ;;
  gone1)   "$REAL_FIND" "\$@" || exit \$?
           echo "find: '\$1/run0': No such file or directory" >&2; exit 1 ;;
esac
exec "$REAL_FIND" "\$@"
EOF
    cat > "$WORK/case$N/bin/mktemp" <<EOF
#!/usr/bin/env bash
if [ -n "\${STUB_MKTEMP_FAIL:-}" ] && [ "\$1" = -d ] && [ ! -e "$WORK/case$N/mktemp-failed" ]; then
  touch "$WORK/case$N/mktemp-failed"
  echo "mktemp: failed to create directory via template: No space left on device" >&2; exit 1
fi
exec "$REAL_MKTEMP" "\$@"
EOF
    chmod +x "$WORK/case$N/bin/tar" "$WORK/case$N/bin/find" "$WORK/case$N/bin/mktemp"
    mkdir -p "$DATA/checkpoints/run1"
    echo "step 100" > "$DATA/checkpoints/run1/step-100.pt"
    echo "step 200" > "$DATA/checkpoints/run1/step-200.pt"
    CKPT_100="$DATA/checkpoints/run1/step-100.pt"
    CKPT_200="$DATA/checkpoints/run1/step-200.pt"
}
manifest_warnings() { # lines under "## Warnings" in the manifest
    awk '/^## Warnings/{f=1; next} /^##/{f=0} f && NF' "$RUN/MANIFEST.txt"
}
# ckpt_run <VAR=value...>: a configs run with the case's stubs first on PATH and
# these variables set (a PATH among them replaces the default)
ckpt_run() {
    stamp
    (
        export PATH="$WORK/case$N/bin:$PATH" BACKUP_SH="$REPO/scripts/backup.sh"
        local a
        for a in "$@"; do export "${a?}"; done
        run_backup configs
        declare -p RC RUN OUT | sed "s/^declare /declare -g /" > "$WORK/case$N/res"
    )
    # shellcheck disable=SC1090,SC1091
    source "$WORK/case$N/res"
}
# expect_ckpt_failed: the source is FAILED, the run exits 1 and keeps old runs
expect_ckpt_failed() {
    check "exits 1" [ "$RC" -eq 1 ]
    check "manifest FAILED lists recent-checkpoints" [ "$(manifest_failed)" = "recent-checkpoints" ]
    check "manifest has no Warnings section" bash -c '! grep -q "^## Warnings" "$1"' _ "$RUN/MANIFEST.txt"
    check "removes the archive" [ ! -e "$RUN/recent-checkpoints.tar.gz" ]
    check "old run directory is kept" [ -d "$ROOT/20200101-000000" ]
}

echo "backup.sh: recent checkpoints archived cleanly -> no Warnings section"
new_env
make_repo
make_ckpt_tar
ckpt_run
check "exits 0" [ "$RC" -eq 0 ]
check "archives both checkpoints" bash -c '[ "$(tar tzf "$1" | grep -c "step-.*\.pt$")" -eq 2 ]' _ "$RUN/recent-checkpoints.tar.gz"
check "manifest has no Warnings section" bash -c '! grep -q "^## Warnings" "$1"' _ "$RUN/MANIFEST.txt"
check "manifest has no FAILED section" bash -c '! grep -q "^## FAILED" "$1"' _ "$RUN/MANIFEST.txt"

echo "backup.sh: a checkpoint changes while it is read (tar exit 1) -> warning, not a failure"
new_env
make_repo
make_ckpt_tar
make_old "$ROOT/20200101-000000"
ckpt_run STUB_CKPT_TAR=changed STUB_CKPT_FILE="${CKPT_200#/}"
check "exits 0" [ "$RC" -eq 0 ]
check "says Backup Complete" grep -q "Backup Complete" <<<"$OUT"
check "keeps the archive" gzip -t "$RUN/recent-checkpoints.tar.gz"
check "manifest has no FAILED section" bash -c '! grep -q "^## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
check "manifest warns about the changed file" \
    [ "$(manifest_warnings)" = "WARNING recent-checkpoints: 1 file(s) changed while being read, their archived copy may be inconsistent" ]
check "manifest still reads as a success" grep -q "^## Restore Instructions" "$RUN/MANIFEST.txt"
check "shows tar's message in the log" grep -q "file changed as we read it" <<<"$OUT"
check "retention still runs" [ ! -e "$ROOT/20200101-000000" ]

echo "backup.sh: a checkpoint is rotated away between find and tar -> warning, not a failure"
new_env
make_repo
make_ckpt_tar
ckpt_run STUB_CKPT_TAR=vanish STUB_CKPT_VANISH="$CKPT_100"
check "exits 0" [ "$RC" -eq 0 ]
check "manifest has no FAILED section" bash -c '! grep -q "^## FAILED" "$1"' _ "$RUN/MANIFEST.txt"
check "manifest warns about the removed file" \
    [ "$(manifest_warnings)" = "WARNING recent-checkpoints: 1 file(s) removed or renamed after they were listed, not in the archive" ]
check "archives the remaining checkpoint" bash -c 'tar tzf "$1" | grep -q "step-200\.pt$"' _ "$RUN/recent-checkpoints.tar.gz"
check "the removed one is not in the archive" bash -c '! tar tzf "$1" | grep -q "step-100\.pt$"' _ "$RUN/recent-checkpoints.tar.gz"
check "shows tar's message in the log" grep -q "Cannot stat: No such file or directory" <<<"$OUT"

echo "backup.sh: a checkpoint archived, then rotated away before the check -> no warning"
new_env
make_repo
make_ckpt_tar
ckpt_run STUB_CKPT_TAR=after STUB_CKPT_VANISH="$CKPT_100"
check "exits 0" [ "$RC" -eq 0 ]
check "manifest has no Warnings section" bash -c '! grep -q "^## Warnings" "$1"' _ "$RUN/MANIFEST.txt"
check "both checkpoints are in the archive" bash -c '[ "$(tar tzf "$1" | grep -c "step-.*\.pt$")" -eq 2 ]' _ "$RUN/recent-checkpoints.tar.gz"

echo "backup.sh: a directory rotated away while find lists it (find exit 1) -> warning"
new_env
make_repo
make_ckpt_tar
ckpt_run STUB_CKPT_FIND=gone1
check "exits 0" [ "$RC" -eq 0 ]
check "manifest warns about the directory" \
    [ "$(manifest_warnings)" = "WARNING recent-checkpoints: a directory was removed or renamed while being listed, its files are not in the archive" ]
check "archives both checkpoints" bash -c '[ "$(tar tzf "$1" | grep -c "step-.*\.pt$")" -eq 2 ]' _ "$RUN/recent-checkpoints.tar.gz"

echo "backup.sh: a fatal tar error on the checkpoints (exit 2) still fails"
new_env
make_repo
make_ckpt_tar
make_old "$ROOT/20200101-000000"
ckpt_run STUB_CKPT_TAR=fatal STUB_CKPT_FILE="${CKPT_200#/}"
expect_ckpt_failed
check "says Backup FAILED" grep -q "Backup FAILED" <<<"$OUT"
check "shows tar's error in the log" grep -q "Input/output error" <<<"$OUT"

echo "backup.sh: tar exit 2 with no message (lost on a full TMPDIR) -> FAILED"
new_env
make_repo
make_ckpt_tar
make_old "$ROOT/20200101-000000"
ckpt_run STUB_CKPT_TAR=silent2
expect_ckpt_failed

echo "backup.sh: find exit 1 with no message (lost on a full TMPDIR) -> FAILED"
new_env
make_repo
make_ckpt_tar
make_old "$ROOT/20200101-000000"
ckpt_run STUB_CKPT_FIND=silent1
expect_ckpt_failed

echo "backup.sh: every listed checkpoint gone before tar (folder moved) -> FAILED"
new_env
make_repo
make_ckpt_tar
make_old "$ROOT/20200101-000000"
ckpt_run STUB_CKPT_TAR=vanish STUB_CKPT_VANISH="$CKPT_100 $CKPT_200"
expect_ckpt_failed
check "says none was archived" grep -q "no recent file is in the archive" <<<"$OUT"

echo "backup.sh: every recent checkpoint gone, a link and an empty folder left -> FAILED"
new_env
make_repo
make_ckpt_tar
make_old "$ROOT/20200101-000000"
mkdir -p "$DATA/checkpoints/empty"
ln -s run1 "$DATA/checkpoints/latest"
ckpt_run STUB_CKPT_TAR=vanish STUB_CKPT_VANISH="$CKPT_100 $CKPT_200"
expect_ckpt_failed
check "says none was archived" grep -q "no recent file is in the archive" <<<"$OUT"

echo "backup.sh: a checkpoint folder is rotated away with its file -> warning, not a failure"
new_env
make_repo
make_ckpt_tar
mkdir -p "$DATA/checkpoints/run2"
echo "step 300" > "$DATA/checkpoints/run2/step-300.pt"
rm "$CKPT_200"
# the folder goes too: as many entries are missing as there are files left to list
ckpt_run STUB_CKPT_TAR=vanish-tree STUB_CKPT_VANISH="$DATA/checkpoints/run1"
check "exits 0" [ "$RC" -eq 0 ]
check "warns about the folder and the file" \
    [ "$(manifest_warnings)" = "WARNING recent-checkpoints: 2 file(s) removed or renamed after they were listed, not in the archive" ]
check "archives the other checkpoint" bash -c 'tar tzf "$1" | grep -q "run2/step-300\.pt$"' _ "$RUN/recent-checkpoints.tar.gz"

echo "backup.sh: the checkpoint archive keeps folders, links and their modes"
new_env
make_repo
CK="$DATA/checkpoints"
mkdir -p "$CK/run 1/checkpoint-10" "$CK/run 1/empty dir" "$CK/old only/step-1" "$CK/old linked" "$DATA/other"
NL="$CK/run 1/new"$'\n'"line"
mkdir "$NL"
echo weights > "$CK/run 1/checkpoint-10/adapter.bin"
echo x > "$NL/a ] \$(false) .bin"
echo x > "$CK/-first.bin"
for f in "$CK/old only/step-1/stale.bin" "$CK/old linked/stale.bin" "$DATA/other/data.bin"; do
    echo old > "$f"
    touch -d '2020-01-01 00:00:00' "$f"
done
ln -s checkpoint-10 "$CK/run 1/latest"
ln -s "../../old only/step-1/stale.bin" "$CK/run 1/checkpoint-10/best"
ln -s "$DATA/other" "$CK/run 1/shared"
ln -s stale.bin "$CK/old linked/link"
ln -s nowhere "$CK/dangling"
chmod 700 "$CK/run 1"
chmod 750 "$CK/run 1/empty dir"
tree() { (cd "$CK" && find . -mindepth 1 -printf '%P|%y|%m|%l\0' | LC_ALL=C sort -z | tr '\0' '\036'); }
# what a restore into an empty folder has to give: everything but the old files and the
# folders that hold nothing else
WANT=$( (cd "$CK" && find . -mindepth 1 ! -name stale.bin ! -path './old only*' -printf '%P|%y|%m|%l\0' |
         LC_ALL=C sort -z | tr '\0' '\036') )
stamp
BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "exits 0" [ "$RC" -eq 0 ]
check "without warnings" bash -c '! grep -q "^## Warnings" "$1"' _ "$RUN/MANIFEST.txt"
ARCHIVE="$RUN/recent-checkpoints.tar.gz"
check "no old file is in it, and a link brings nothing it leads to" \
    bash -c '! tar tzf "$1" | grep -Eq "stale|data\.bin|old only|shared/"' _ "$ARCHIVE"
# the step unpacks at /, so only run it when every member is below the test folder
if grep -qv "^${CK#/}/." < <(tar tzf "$ARCHIVE"); then
    fail "nothing above the checkpoints folder is in it, nor the folder itself (not extracted)"
else
    pass "nothing above the checkpoints folder is in it, nor the folder itself"
    STEP=$(grep '^tar .*recent-checkpoints.tar.gz -C /$' "$RUN/MANIFEST.txt")
    mv "$CK" "$CK.was"
    mkdir "$CK"
    (cd "$RUN" && umask 077 && eval "$STEP")
    check "the manifest's step brings back folders, links and modes" [ "$(tree)" = "$WANT" ]
    # over a run folder that is a symlink by now
    mv "$CK/run 1" "$DATA/moved"
    ln -s "$DATA/moved" "$CK/run 1"
    echo damaged > "$DATA/moved/checkpoint-10/adapter.bin"
    (cd "$RUN" && eval "$STEP")
    check "a folder that is a link now stays one" [ -L "$CK/run 1" ]
    check "and is restored through" [ "$(cat "$DATA/moved/checkpoint-10/adapter.bin")" = weights ]
fi

echo "backup.sh: only old checkpoints, with links and empty folders -> skipped"
new_env
make_repo
mkdir -p "$DATA/checkpoints/run/empty"
echo old > "$DATA/checkpoints/run/stale.bin"
touch -d '2020-01-01 00:00:00' "$DATA/checkpoints/run/stale.bin"
ln -s stale.bin "$DATA/checkpoints/run/latest"
stamp
BACKUP_SH="$REPO/scripts/backup.sh" run_backup configs
check "says none was modified" grep -qx "SKIPPED recent-checkpoints: none modified in the last 7 days" "$RUN/MANIFEST.txt"
check "and writes no archive" [ ! -e "$RUN/recent-checkpoints.tar.gz" ]

echo "backup.sh: no temporary directory for the checkpoints -> only that source FAILED"
new_env
make_repo
make_ckpt_tar
make_old "$ROOT/20200101-000000"
ckpt_run STUB_MKTEMP_FAIL=1
expect_ckpt_failed
check "the run still ends with a manifest" grep -q "^## Secrets" "$RUN/MANIFEST.txt"
check "says why" grep -q "could not create a temporary directory" <<<"$OUT"

echo "backup.sh: a rotated checkpoint next to a fatal error still fails"
new_env
make_repo
make_ckpt_tar
make_old "$ROOT/20200101-000000"
mkdir -p "$WORK/case$N/bin2"
cat > "$WORK/case$N/bin2/tar" <<EOF
#!/usr/bin/env bash
case " \$* " in *" --null "*) ;; *) exec "$REAL_TAR" "\$@" ;; esac
"$WORK/case$N/bin/tar" "\$@"
echo "tar: \$STUB_CKPT_FILE: Read error at byte 0: Input/output error" >&2
exit 2
EOF
chmod +x "$WORK/case$N/bin2/tar"
ckpt_run PATH="$WORK/case$N/bin2:$WORK/case$N/bin:$PATH" STUB_CKPT_TAR=vanish STUB_CKPT_VANISH="$CKPT_100" \
    STUB_CKPT_FILE="${CKPT_200#/}"
expect_ckpt_failed
check "leaves no temporary file in the run directory" bash -c '[ -z "$(find "$1" -name list -o -name "*.err")" ]' _ "$RUN"

echo "backup.sh: no upload left anything in the minio container's /tmp"
check "it is empty after all the runs above" [ -z "$(ls -A "$STUB_CONTAINER_TMP")" ]

echo "backup.sh: footer names the timer, not a fixed time for it"
new_env
stamp
STUB_VOLUMES="$ALL_VOLUMES" run_backup volumes
check "names the timer and how to see its time" grep -q "^Nightly runs: .*list-timers ai-workstation-backup.timer" <<<"$OUT"
check "no longer says 2 AM or 0 2 * * *" bash -c '! grep -qE "2 AM|0 2 \* \* \*" <<<"$1"' _ "$OUT"

# the manifest's lines on the code that made the run
code_lines() { grep -E '^(Commit|Tracked files changed|Last applied commit):' "$RUN/MANIFEST.txt"; }
# commit_run [VAR=value...]: a configs run of the case's repo, by a git that sees it as
# another user's (as root's timer does) and has no config that would allow that
commit_run() {
    stamp
    (
        export GIT_TEST_ASSUME_DIFFERENT_OWNER=1 GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL="$WORK/case$N/gitconfig"
        : > "$GIT_CONFIG_GLOBAL"
        BACKUP_SH="${BACKUP_SH:-$REPO/scripts/backup.sh}"
        local a
        for a in "$@"; do export "${a?}"; done
        run_backup configs
        declare -p RC RUN OUT | sed "s/^declare /declare -g /" > "$WORK/case$N/res"
    )
    # shellcheck disable=SC1090,SC1091
    source "$WORK/case$N/res"
}
git_repo() { # make_repo as a checkout with one commit; sets HEAD_SHA
    make_repo
    printf 'docker/.env\nscripts/.last-applied-commit\n' > "$REPO/.gitignore"
    git -C "$REPO" init -q
    git -C "$REPO" add -A
    git -C "$REPO" -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false commit -q -m one
    HEAD_SHA=$(git -C "$REPO" rev-parse HEAD)
}

echo "backup.sh: the manifest records the commit of a checkout that belongs to another user"
new_env
git_repo
check "(git alone refuses that checkout)" \
    bash -c '! GIT_TEST_ASSUME_DIFFERENT_OWNER=1 GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -C "$1" rev-parse HEAD >/dev/null 2>&1' _ "$REPO"
touch -d '2020-01-01 00:00:00' "$REPO/configs/a.yml"    # makes 'status' want to refresh the index
index=$(stat -c '%i %y' "$REPO/.git/index")
commit_run
check "exits 0" [ "$RC" -eq 0 ]
check "records it, unchanged" [ "$(code_lines)" = "Commit: $HEAD_SHA"$'\n'"Tracked files changed: no" ]
check "does not rewrite the index" [ "$(stat -c '%i %y' "$REPO/.git/index")" = "$index" ]
check "changes no git config" [ ! -s "$WORK/case$N/gitconfig" ]

echo "backup.sh: a changed tracked file -> yes, without its name; an untracked one -> no"
echo untracked > "$REPO/notes-untracked"
commit_run
check "an untracked file is no change" grep -qx "Tracked files changed: no" "$RUN/MANIFEST.txt"
echo "x: 2" > "$REPO/configs/a.yml"
sleep 1; commit_run
check "a changed one is" grep -qx "Tracked files changed: yes" "$RUN/MANIFEST.txt"
check "and no file is named" bash -c '! grep -qE "a\.yml|notes-untracked" "$1"' _ "$RUN/MANIFEST.txt"

echo "backup.sh: a checkout reached through a link"
new_env
git_repo
ln -s "$REPO" "$WORK/case$N/link"
commit_run BACKUP_SH="$WORK/case$N/link/scripts/backup.sh"
check "records the commit" grep -qx "Commit: $HEAD_SHA" "$RUN/MANIFEST.txt"

echo "backup.sh: what update.sh last applied is recorded when it differs"
new_env
git_repo
applied=0123456789abcdef0123456789abcdef01234567
echo "$HEAD_SHA" > "$REPO/scripts/.last-applied-commit"
commit_run
check "not when it is the checkout's commit" bash -c '! grep -q "^Last applied" "$1"' _ "$RUN/MANIFEST.txt"
echo "$applied" > "$REPO/scripts/.last-applied-commit"
sleep 1; commit_run
check "when it is another" grep -qx "Last applied commit: $applied" "$RUN/MANIFEST.txt"
echo "not a commit" > "$REPO/scripts/.last-applied-commit"
sleep 1; commit_run
check "not when the file holds something else" bash -c '! grep -q "^Last applied" "$1"' _ "$RUN/MANIFEST.txt"

echo "backup.sh: git fails or is missing -> unknown, and the backup goes on"
new_env
git_repo
echo "$applied" > "$REPO/scripts/.last-applied-commit"
mkdir -p "$WORK/case$N/nogit"
printf '#!/bin/sh\nexit 127\n' > "$WORK/case$N/nogit/git"
chmod +x "$WORK/case$N/nogit/git"
# shellcheck disable=SC2031  # PATH as this shell has it
commit_run PATH="$WORK/case$N/nogit:$PATH"
check "exits 0" [ "$RC" -eq 0 ]
check "says unknown, and still gives the record" \
    [ "$(code_lines)" = "Commit: unknown"$'\n'"Tracked files changed: unknown"$'\n'"Last applied commit: $applied" ]

echo "backup.sh: not a checkout, inside another repository -> unknown"
new_env
make_repo
git -C "$WORK/case$N" init -q
git -C "$WORK/case$N" -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false commit -q --allow-empty -m outer
commit_run GIT_TEST_ASSUME_DIFFERENT_OWNER=0
check "exits 0" [ "$RC" -eq 0 ]
check "does not take that one's commit" [ "$(code_lines)" = "Commit: unknown"$'\n'"Tracked files changed: unknown" ]

echo "restore guide: fix_links gives the links of an archive, and nothing else, their owner"
GUIDE="$HERE/../../docs/runbooks/restore-new-machine.md"
new_env
L="$WORK/case$N"
mkdir -p "$L/src/sub" "$L/run"
echo x > "$L/src/t"
echo x > "$L/src/run"
ln -s t "$L/src/plain"
ln -s ../t "$L/src/sub/with space"
ln -s ../t "$L/src/sub/at 10:30 run"    # looks like the time in a tar listing
ln -s "x 11:22 y" "$L/src/to-a-time"
ln -s t "$L/src/replaced"
tar czf "$L/run/n.tar.gz" -C "$L/src" .
rm "$L/src/replaced"
echo x > "$L/src/replaced"              # no longer a link: must not be chowned
awk '/^fix_links\(\) \{/{f=1} f{print} f&&/^}/{exit}' "$GUIDE" > "$L/fix_links.sh"
# shellcheck disable=SC2034,SC2329  # SRC and chown are used by the sourced function
LINKS_OUT=$(
    chown() { echo "$*" >> "$L/chown.log"; }
    SRC="$L/run"
    # shellcheck disable=SC1091
    . "$L/fix_links.sh"
    fix_links n "$L/src"
)
owner="$(id -u):$(id -g)"
check "each link, under its own name" [ "$(LC_ALL=C sort "$L/chown.log" 2>/dev/null)" = \
    "$(printf -- "-h $owner $L/src/%s\n" plain "sub/at 10:30 run" "sub/with space" to-a-time | LC_ALL=C sort)" ]
check "and says which name is no link any more" grep -qx "not a link, left alone: $L/src/replaced" <<<"$LINKS_OUT"

echo "== the .env copy the restore steps save is ignored by git"
# The repo is public: a saved copy of docker/.env must never be committable.
saved_name=$(grep -o 'docker/\.env\.[A-Za-z-]*' "$SCRIPT" | grep -v '^docker/\.env\.$' | head -n 1)
check "the restore steps save .env to a named copy ($saved_name)" [ -n "$saved_name" ]
check "the restore steps say to move configs/ outside the repo" grep -q "Move <repo>/configs aside to a place OUTSIDE the repo" "$SCRIPT"
if git -C "$HERE/../.." rev-parse --git-dir >/dev/null 2>&1; then
    check "git ignores ${saved_name}20261226-090000" git -C "$HERE/../.." check-ignore -q --no-index "${saved_name}20261226-090000"
else
    echo "  skip not a git checkout"
fi

echo "== the data-disk marker (mark-data-disk.sh; lib/data-disk.sh has its own test)"
# marked_env: a copy of the repo that has recorded a marker for DATA, the backups
# under DATA as by default, and an old run there that a good run would remove
marked_env() {
    new_env
    make_repo
    BACKUP_SH="$REPO/scripts/backup.sh"
    ROOT="$DATA/backups"
    mkdir -p "$ROOT"
    make_old "$ROOT/20200101-000000"
    printf 'disk-id-1 %s\n' "$DATA" > "$REPO/scripts/.data-disk"
    printf 'disk-id-1\n' > "$DATA/ai-workstation-data-disk"
}
tree() { find "$DATA" -printf '%P %y %s %T@\n' | LC_ALL=C sort; }
# refused <what> <sentence>: the run ends before anything is written or removed
refused() {
    local before
    before=$(tree)
    stamp; run_backup configs
    check "$1: exits 2" [ "$RC" -eq 2 ]
    check "$1: says why" grep -qF "$2" <<<"$OUT"
    check "$1: says that nothing was done" grep -q "No backup was made, and no old run was removed" <<<"$OUT"
    check "$1: nothing under the storage root changed, the old run is there" [ "$(tree)" = "$before" ]
}
# findmnt: the storage root has a disk of its own; STUB_SYSDISK=1: it is a folder on
# the system disk
cat > "$STUB/findmnt" <<'EOF'
#!/usr/bin/env bash
case "$*" in
    *--fstab*) exit 1 ;;
    *OPTIONS*) echo rw,relatime ;;
    *) if [ -n "${STUB_SYSDISK:-}" ]; then echo /; else echo "${!#}"; fi ;;
esac
EOF
chmod +x "$STUB/findmnt"
marked_env
stamp; run_backup configs
check "set and present: exits 0" [ "$RC" -eq 0 ]
# shellcheck disable=SC2016  # expanded when the check runs
check "set and present: not a word about the disk" eval '! grep -qi "data.disk\|marker" <<<"$OUT"'
check "set and present: the old run is removed, as before" [ ! -e "$ROOT/20200101-000000" ]
# shellcheck disable=SC2016  # expanded when the check runs
check "set and present: the marker is in no archive" \
    eval '! for f in "$RUN"/*.tar.gz; do tar tzf "$f"; done | grep -q ai-workstation-data-disk'
marked_env
rm "$DATA/ai-workstation-data-disk"
refused "set and absent" "does not hold this machine's data-disk marker"
marked_env
echo disk-id-2 > "$DATA/ai-workstation-data-disk"
refused "another disk's marker" "holds the marker of another disk"
marked_env
rm -rf "$DATA"
stamp; run_backup configs
check "no storage root at all: exits 2" [ "$RC" -eq 2 ]
check "no storage root at all: it is not created" [ ! -e "$DATA" ]
marked_env
rm "$DATA/ai-workstation-data-disk"
stamp; run_backup volumes
check "set and absent, mode volumes: exits 2" [ "$RC" -eq 2 ]
check "...no run directory" [ -z "$RUN" ]
if [ "$(id -u)" -ne 0 ]; then
    marked_env
    chmod 000 "$DATA/ai-workstation-data-disk"
    stamp; run_backup configs
    # shellcheck disable=SC2016  # expanded when the check runs
    check "unreadable marker: a warning, the run goes on" eval '[ "$RC" -eq 0 ] && grep -q "Data disk not checked" <<<"$OUT"'
fi
marked_env
printf 'disk-id-1 /somewhere/else\n' > "$REPO/scripts/.data-disk"
rm "$DATA/ai-workstation-data-disk"
stamp; run_backup configs
check "never set for this root: exits 0, as before" [ "$RC" -eq 0 ]
check "never set: one line says how to set it" [ "$(grep -c "Data disk: no marker is set for $DATA" <<<"$OUT")" -eq 1 ]
check "never set: a run is made and the old one removed" [ -f "$RUN/MANIFEST.txt" -a ! -e "$ROOT/20200101-000000" ]
STUB_SYSDISK=1; export STUB_SYSDISK
stamp; run_backup configs
# shellcheck disable=SC2016  # expanded when the check runs
check "never set, a folder on the system disk: not a word" eval '[ "$RC" -eq 0 ] && ! grep -qi "data.disk\|marker" <<<"$OUT"'
unset STUB_SYSDISK
rm "$STUB/findmnt"
BACKUP_SH=""

echo ""
echo "backup.sh tests: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
