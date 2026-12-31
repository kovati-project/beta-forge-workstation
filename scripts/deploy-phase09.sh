#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 09 deployment: Storage stack (MinIO, Qdrant, PostgreSQL, Langfuse)
# Deploys S3-compatible artifact storage, vector database, and prompt tracking

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase09.sh [-h|--help]

Deploys Phase 09, storage: MinIO (image built here), Qdrant, PostgreSQL and
Langfuse, then the MinIO buckets and Qdrant collections. Phase 06 must be
running. Creates /data/minio and /data/documents with sudo; adds LANGFUSE_SALT
to docker/.env and renders configs/postgres/init.sql when missing. An existing
postgres or qdrant container is not recreated, unless another compose project
made it: a stopped container of these names from another project is removed.

Environment:
  PHASE09_TIMEOUT        seconds to wait for each service (default 120)
  PHASE09_PG_TIMEOUT     seconds for PostgreSQL on its first start (default 180,
                         at most 3600)
  DB_WAIT_TIMEOUT        seconds to wait for the databases to be healthy
                         (default: PHASE09_PG_TIMEOUT)
  DISABLED_SERVICES      langfuse in it: not started (default: docker/.env)
  REMOVE_ORPHAN_FORCE=1  also remove such a container while it is running
  REMOVE_ORPHAN_NEW_VOLUMES=1
                         remove such a container although the new one would not use
                         its volumes (they are kept)
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/langfuse-salt.sh
source "$REPO_ROOT/scripts/lib/langfuse-salt.sh"
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"    # wait_for_url (#291)
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"   # container_exists
# shellcheck source=lib/databases.sh
source "$REPO_ROOT/scripts/lib/databases.sh"       # up_keeping_databases (#233)
# shellcheck source=lib/phase-warnings.sh
source "$REPO_ROOT/scripts/lib/phase-warnings.sh"    # phase_warning
# The relative paths below (docker/, configs/) are the repo's, wherever this is run from.
cd "$REPO_ROOT"

# compose.storage.yml has no LANGFUSE_SALT default (#197): Langfuse refuses to start without
# one. Add it to docker/.env if it is missing (never rotated), before compose reads the file
# below. If that fails the deploy goes on; only Langfuse is affected.
if [ -f "$REPO_ROOT/docker/.env" ]; then
    ensure_langfuse_salt || phase_warning "WARNING: LANGFUSE_SALT is not set; Langfuse will not start until it is"
fi
# a write of docker/.env that did not finish: apply nothing from a cut-short file
env_file_complete "$REPO_ROOT/docker/.env" || exit 1

# For lib/databases.sh
log_step()  { echo "$1"; }
log_error() { echo "ERROR: $1" >&2; }
warn()      { echo "WARNING: $1"; }
MANUAL=()

# docker/.env is not sourced: it is not shell (an unquoted `DISABLED_SERVICES=a b` would run
# `b`), and it would override exported variables. compose reads it itself, and the helpers
# read the keys they need from it.
# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh"   # DISABLED_SERVICES (#385)

echo "=== Phase 09: Storage, Vector DB & RAG ==="
echo ""

# Verify Phase 06 (Loadout Manager) is running
echo "Checking Phase 06 (Loadout Manager)..."
if ! curl -sf --max-time 10 http://localhost:8800/health > /dev/null 2>&1; then
    echo "ERROR: Loadout Manager not answering on :8800"
    echo "Deploy Phase 06 first: bash scripts/deploy-phase06.sh"
    exit 1
fi
echo "✓ Loadout Manager running"
echo ""

# Verify docker compose file exists
if [ ! -f "docker/compose.storage.yml" ]; then
    echo "ERROR: docker/compose.storage.yml not found"
    exit 1
fi

# Verify postgres init script exists. configs/postgres/init.sql holds real role
# passwords, so it is gitignored and rendered from init.sql.template by
# scripts/init-secrets.sh (using the values in docker/.env).
if [ ! -f "configs/postgres/init.sql" ]; then
    if [ -f "configs/postgres/init.sql.template" ] && [ -f "docker/.env" ]; then
        echo "configs/postgres/init.sql not found — rendering from template..."
        render_rc=0
        bash "$REPO_ROOT/scripts/init-secrets.sh" --render-postgres-init || render_rc=$?
        if [ "$render_rc" != 0 ]; then
            echo "ERROR: could not render configs/postgres/init.sql"
            # 3, 4: a line of docker/.env is in the way; new secrets would not help
            if [ "$render_rc" = 3 ] || [ "$render_rc" = 4 ]; then
                echo "       Edit the line of docker/.env named above by hand, then run this again."
            else
                echo "       Fix the error above, then run this again. Do not run init-secrets.sh without an"
                echo "       argument unless the error says so: it replaces every secret in docker/.env."
            fi
            exit 1
        fi
    else
        echo "ERROR: configs/postgres/init.sql not found"
        echo "       It holds database passwords, is not stored in git, and must be"
        echo "       generated on this host. Run:"
        echo "         bash scripts/init-secrets.sh"
        echo "       (creates docker/.env and renders configs/postgres/init.sql from"
        echo "       configs/postgres/init.sql.template)"
        exit 1
    fi
fi

# Create storage directories
echo "Creating storage directories..."
# sudo adds the caller's umask to its own: keep new directories traversable
(umask 022 && sudo mkdir -p /data/minio /data/documents/{research,code,security,inbox,processed})
# Not recursive: a redeploy must not rewrite the modes of the documents (#407)
sudo chmod 755 /data/documents
echo "✓ Storage directories ready"
echo ""

# Start services
echo "Starting services..."
_orphans=()
for _c in minio qdrant postgres langfuse; do
    service_disabled "$_c" || _orphans+=("$_c")
done
remove_orphans ai-storage "${_orphans[@]}"

# init.sql is rendered mode 600 (it holds passwords) but the postgres image reads it
# as the in-container "postgres" user, which cannot open a 600 file owned by the
# host user ("Permission denied" -> roles/databases silently never created). It is
# only read while the data volume holds no cluster yet, so open it for that window and
# tighten it again once postgres is serving.
# The EXIT trap puts it back to 600 however this script ends (#291).
PG_INIT="configs/postgres/init.sql"
PG_VOLUME="ai-storage_postgres-data"
PG_FIRST_INIT=0
# How long to wait for PostgreSQL, the database wait below included (DB_WAIT_TIMEOUT),
# so in its range: a larger number is cut to the maximum. Leading zeros count as digits
# here as in db_wait_seconds: a zero-padded value of more than four is not a number,
# however large or small.
pg_timeout() {
    local LC_ALL=C
    if [[ "${PHASE09_PG_TIMEOUT:-}" =~ ^[[:space:]]*([0-9]{1,4}|[1-9][0-9]{4,})[[:space:]]*$ ]] \
        && { [ "${#BASH_REMATCH[1]}" -gt 4 ] || [ $((10#${BASH_REMATCH[1]})) -gt 3600 ]; }; then
        echo "PHASE09_PG_TIMEOUT is over 3600; using 3600." >&2
        echo 3600
    else
        db_wait_seconds PHASE09_PG_TIMEOUT 180 0 3600
    fi
}
PG_TIMEOUT=$(pg_timeout)
restore_pg_init_mode() {
    if [ "$PG_FIRST_INIT" -eq 1 ] && [ -f "$PG_INIT" ]; then
        chmod 600 "$PG_INIT" || phase_warning "WARNING: could not restore $PG_INIT to mode 600: chmod 600 $REPO_ROOT/$PG_INIT" >&2
    fi
}
# "The volume is there" is not "PostgreSQL is initialised": a first start can fail after the
# volume was made (busy port, Ctrl-C). So look into it, from a throw-away container of the
# postgres image (the volume's directory belongs to root). Prints
#   initialised  PG_VERSION has content: the image never runs init.sql again
#   new          nothing in it: a start that failed before initdb
#   unusable     files, but no PG_VERSION with content: initdb refuses a directory that is
#                not empty (lost+found counts), and it may be a database that lost the file
# Anything else, nothing included (no answer in 60 s), is "cannot tell". Only for a volume
# that exists: `run -v` makes one.
pg_volume_state() {
    local image
    image=$(configured_image docker/compose.storage.yml postgres) || return 1
    [ -n "$image" ] || return 1
    timeout --foreground -k 5 60 docker run --rm --network none -v "$PG_VOLUME:/pgdata:ro" \
        --entrypoint sh "$image" -c 'if [ -s /pgdata/PG_VERSION ]; then echo initialised; exit; fi
            found=$(ls -A /pgdata) || exit 1
            [ -n "$found" ] && echo unusable || echo new'
}
trap restore_pg_init_mode EXIT
PG_VOLUME_WAS_THERE=1
if ! docker volume inspect "$PG_VOLUME" > /dev/null 2>&1; then
    PG_VOLUME_WAS_THERE=0
    PG_FIRST_INIT=1
else
    case "$(pg_volume_state)" in
        new)
            PG_FIRST_INIT=1
            echo "The PostgreSQL volume is empty: it was never initialised (an earlier first start failed)." ;;
        initialised) ;;
        unusable)
            phase_warning "WARNING: the PostgreSQL volume holds files but no usable PG_VERSION, so PostgreSQL cannot start from it. Nothing is removed and $PG_INIT stays as it is. See docs/troubleshooting-runbook.md, \"has no role langfuse\"" ;;
        # not opened on a guess: it holds passwords. Missing roles are looked for below.
        *) phase_warning "WARNING: could not look into the PostgreSQL volume; taking it as initialised, so $PG_INIT stays as it is" ;;
    esac
fi
[ "$PG_FIRST_INIT" -eq 0 ] || chmod 644 "$PG_INIT"

# MinIO no longer publishes images, so build ours from source (docker/minio/,
# issue #92). The first build compiles minio + mc (a few minutes); later runs
# are served from the build cache.
echo "Building MinIO image from source..."
if ! docker compose -f docker/compose.storage.yml build minio; then
    echo "ERROR: MinIO image build failed (see output above)"
    exit 1
fi
echo "✓ MinIO image built"

# A postgres or qdrant that is already there is only started, never recreated (#233):
# a changed image or definition is reported with the command to apply it after a
# backup. A missing one is created. Langfuse waits for a healthy postgres, and is not
# started without one.
ensure_workstation_network
DB_WAIT_TIMEOUT="${DB_WAIT_TIMEOUT:-$PG_TIMEOUT}"
up_keeping_databases compose.storage.yml
report_kept_databases compose.storage.yml
if [ "${START_FAILED:-0}" -ne 1 ]; then
    echo "✓ Containers started"
fi
echo ""

if [ "$PG_FIRST_INIT" -eq 1 ]; then
    echo "First PostgreSQL initialisation — waiting for init.sql to be applied..."
    PG_READY=0
    for (( waited = 0; waited < PG_TIMEOUT; waited += 2 )); do
        # TCP check: the temporary server that runs init scripts does not listen on TCP.
        if docker exec postgres pg_isready -h 127.0.0.1 -U admin > /dev/null 2>&1; then
            PG_READY=1
            break
        fi
        sleep 2
    done
    restore_pg_init_mode
    if [ "$PG_READY" -eq 1 ]; then
        echo "✓ PostgreSQL initialised; $PG_INIT restored to mode 600"
    else
        echo "ERROR: PostgreSQL not ready after ${PG_TIMEOUT}s on its first start; $PG_INIT is back to mode 600."
        echo "       Check: docker logs postgres."
        # removing is advised only for a volume this run made: an older one may hold data
        if [ "$PG_VOLUME_WAS_THERE" -eq 0 ]; then
            echo "       If init.sql was not applied (roles missing), remove the new volume and re-run:"
            echo "       docker compose -f docker/compose.storage.yml rm -sf postgres;"
            echo "       docker volume rm ai-storage_postgres-data; bash scripts/deploy-phase09.sh"
        else
            echo "       The volume was there before this run and may hold data: do not remove it on a guess."
        fi
        echo "       See docs/troubleshooting-runbook.md, \"has no role langfuse\"."
        exit 1
    fi
    echo ""
fi

# As in deploy-phase13.sh: a database that did not get healthy fails the phase. Checked after
# the first-init wait above, which says how to recover a half-initialised PostgreSQL.
if [ "${START_FAILED:-0}" -eq 1 ]; then
    echo "ERROR: a storage database is not healthy (see above); fix it and re-run this script"
    if [[ " ${UNHEALTHY_DBS:-} " == *" postgres "* ]]; then
        echo "       If its first start was cut short: no script repairs or deletes the volume, see"
        echo "       docs/troubleshooting-runbook.md, \"has no role langfuse\"."
    fi
    exit 1
fi

# Wait for services to be ready
echo "Waiting for services to initialize..."
STORAGE_TIMEOUT="${PHASE09_TIMEOUT:-120}"
# set -u takes a word in an arithmetic context for a variable name and ends the script
# ([0-9] would match more than ASCII digits in some locales)
if [[ "$STORAGE_TIMEOUT" =~ ^[[:space:]]*([0123456789]{1,6})[[:space:]]*$ ]]; then
    STORAGE_TIMEOUT=$((10#${BASH_REMATCH[1]}))
else
    echo "WARNING: PHASE09_TIMEOUT is not a whole number of seconds; using 120"
    STORAGE_TIMEOUT=120
fi
wait_for_url http://localhost:9000/minio/health/live "$STORAGE_TIMEOUT" 2 \
    || echo "WARNING: MinIO not answering after ${STORAGE_TIMEOUT}s"
wait_for_url http://localhost:6333/collections "$STORAGE_TIMEOUT" 2 \
    || echo "WARNING: Qdrant not answering after ${STORAGE_TIMEOUT}s"

# Verify services are responding
echo ""
echo "Verifying services..."
FAILED=0

if curl -sf --max-time 10 http://localhost:9000/minio/health/live > /dev/null 2>&1; then
    echo "✓ MinIO running (S3 API on :9000)"
else
    echo "✗ MinIO not responding"
    FAILED=1
fi

if curl -sf --max-time 10 http://localhost:9001 > /dev/null 2>&1; then
    echo "✓ MinIO Console on :9001"
else
    echo "⊘ MinIO Console (might need time to start)"
fi

if curl -sf --max-time 10 http://localhost:6333/collections > /dev/null 2>&1; then
    echo "✓ Qdrant running (REST API on :6333, gRPC on :6334)"
else
    CODE=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://localhost:6333/collections || true)
    case "$CODE" in
        401|403)
            echo "✗ Qdrant on :6333 gives no access (HTTP $CODE)"
            echo "  It wants an API key. This stack sets none, and its scripts can't send one: look for"
            echo "  QDRANT__SERVICE__API_KEY, ...READ_ONLY_API_KEY or ...ALT_API_KEY in the container's"
            echo "  settings, or api_key in its config file. Or another server uses that port" ;;
        *) echo "✗ Qdrant not responding" ;;
    esac
    FAILED=1
fi

# pg_isready inside the container: the host need not have the PostgreSQL client.
PG_UP=0
for (( waited = 0; waited < STORAGE_TIMEOUT; waited += 2 )); do
    if docker exec postgres pg_isready -h 127.0.0.1 -U admin > /dev/null 2>&1; then
        PG_UP=1
        break
    fi
    sleep 2
done
if [ "$PG_UP" -eq 1 ]; then
    echo "✓ PostgreSQL running on :5432 (loopback only)"
else
    echo "✗ PostgreSQL not accepting connections after ${STORAGE_TIMEOUT}s"
    FAILED=1
fi

# A first start cut short after initdb leaves the data directory without (some of) what
# init.sql creates, and no later start runs it. Only said, not repaired. Not n8n or dify:
# no service uses those shared roles, and an owner may have dropped them.
PG_MISSING=""
if [ "$PG_UP" -eq 1 ]; then
    PG_MISSING=$(docker exec postgres psql -U admin -d postgres -tAc "SELECT string_agg(n, ' ')
        FROM unnest(ARRAY['langfuse']) AS n
        WHERE n NOT IN (SELECT rolname FROM pg_roles) OR n NOT IN (SELECT datname FROM pg_database)" \
        2>/dev/null) || PG_MISSING=""
fi
if [ -n "$PG_MISSING" ]; then
    phase_warning "WARNING: PostgreSQL lacks the role or database of: $PG_MISSING. See docs/troubleshooting-runbook.md, \"has no role langfuse\""
fi

if [ $FAILED -eq 1 ]; then
    echo ""
    echo "ERROR: Some services failed to start"
    docker compose -f docker/compose.storage.yml logs
    exit 1
fi

# Langfuse migrates its database on its first start, so wait for it. A warning, not a
# failure: nothing else in this phase needs it. (Held back for an unhealthy postgres, the
# phase has already failed above.)
if service_disabled langfuse; then
    echo "⊘ Langfuse is in DISABLED_SERVICES; not started"
elif wait_for_url http://localhost:3002 "$STORAGE_TIMEOUT" 2; then
    echo "✓ Langfuse running on :3002"
else
    phase_warning "WARNING: Langfuse not answering on :3002 after ${STORAGE_TIMEOUT}s; check: docker logs langfuse (P1000 there: docs/troubleshooting-runbook.md)"
fi

# Buckets and the outputs lifecycle rule (idempotent; safe on every deploy)
echo ""
if ! bash "$REPO_ROOT/scripts/setup-minio-buckets.sh"; then
    echo "ERROR: MinIO bucket setup failed (re-run: bash scripts/setup-minio-buckets.sh)"
    exit 1
fi

# Qdrant RAG collections (idempotent; standard-library Python, no pip install)
echo ""
if ! python3 "$REPO_ROOT/scripts/setup-qdrant.py"; then
    echo "ERROR: Qdrant collection setup failed; fix what is reported above, then run this phase again"
    exit 1
fi

echo ""
echo "=== Setup Complete ==="
echo ""
echo "Next steps:"
echo ""
echo "1. Optional, to use mc by hand: the mc that ships inside the minio image (no"
echo "   download) already has the 'local' alias, set up by the bucket step above."
echo "   scripts/backup.sh uses that same alias to copy each backup to local/backups."
echo "   docker exec minio mc ls local"
echo "   (the alias lives in the container; after recreating it, re-run"
echo "   bash scripts/setup-minio-buckets.sh to restore it)"
echo "   (buckets are already created; check with: bash scripts/setup-minio-buckets.sh --check)"
echo "   (Qdrant collections too: python3 scripts/setup-qdrant.py --check)"
echo ""
echo "2. Ingest documents, from a venv (the system Python lacks the packages and refuses pip):"
echo "   python3 -m venv ~/.local/share/beta-forge/ingest-venv"
echo "   ~/.local/share/beta-forge/ingest-venv/bin/pip install requests qdrant-client pypdf cryptography"
echo "   ~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py"
echo ""
echo "3. Open WebUI RAG needs no setup: docker/compose.webui.yml already points it at Qdrant"
echo "   (http://qdrant:6333, inside the Docker network) and nomic-embed-text (vllm-embed)."
echo "   It does not read the collections of step 2: add documents to a knowledge base in"
echo "   Workspace → Knowledge."
echo ""
echo "4. Access services:"
echo "   MinIO Console: https://ai.local/minio/ (port 9001 is loopback only; admin / see docker/.env MINIO_ROOT_PASSWORD)"
echo "   Qdrant API: http://localhost:6333/docs (loopback only; SSH tunnel from a client)"
echo "   Langfuse: https://langfuse.ai.local (port 3002 is loopback only; sign-up is off, see docs/runbooks/caddy-subpaths.md)"
echo ""
echo "5. Run validation:"
echo "   bash scripts/validate-phase09.sh"
echo ""
print_database_notes
[[ ${#MANUAL[@]} -eq 0 ]] \
    || phase_warning "WARNING: not recreated, update by hand (see the phase's output): ${MANUAL[*]%%:*}"
