#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 09 validation: Verify storage stack deployment
# Checks: MinIO, Qdrant, PostgreSQL, Langfuse, buckets, collections

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase09.sh [-h|--help]

Checks Phase 09: MinIO, Qdrant, PostgreSQL, Langfuse, the compose file and the
directories. Changes nothing. Run it from the repository root.
Exit status: 1 if a check failed.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

echo "=== Phase 09 Validation ==="
echo ""

FAILED=0
PASSED=0

# Helper functions
check_pass() {
    echo "✓ $1"
    PASSED=$(( PASSED + 1 ))
}

check_fail() {
    echo "✗ $1"
    FAILED=$(( FAILED + 1 ))
}

check_warn() {
    echo "⊘ $1"
}

# ========== AUTOMATED CHECKS ==========
echo "Automated checks:"
echo ""

# 1. MinIO API responding
if curl -sf --max-time 10 http://localhost:9000/minio/health/live > /dev/null 2>&1; then
    check_pass "MinIO API responding on :9000"
else
    check_fail "MinIO API not responding on :9000"
fi

# 2. MinIO console responding
if curl -sf --max-time 10 http://localhost:9001 > /dev/null 2>&1; then
    check_pass "MinIO Console responding on :9001"
else
    check_warn "MinIO Console not responding (takes time to initialize)"
fi

# 3. Qdrant REST API responding
if curl -sf --max-time 10 http://localhost:6333/collections > /dev/null 2>&1; then
    check_pass "Qdrant REST API responding on :6333"
else
    check_fail "Qdrant REST API not responding on :6333"
fi

# 4. Qdrant health check
if curl -sf --max-time 10 http://localhost:6333/healthz > /dev/null 2>&1; then
    check_pass "Qdrant health check passing"
else
    check_fail "Qdrant health check failing (:6333/healthz)"
fi

# 5. PostgreSQL responding: asked inside the container, as the host need not have
# the PostgreSQL client (as deploy-phase09.sh)
if docker exec postgres pg_isready -h 127.0.0.1 -U admin > /dev/null 2>&1; then
    check_pass "PostgreSQL accepting connections"
else
    check_fail "PostgreSQL not accepting connections (check: docker logs postgres)"
fi

# 6. Langfuse responding
if curl -sf --max-time 10 http://localhost:3002 > /dev/null 2>&1; then
    check_pass "Langfuse responding on :3002"
else
    check_warn "Langfuse not responding (might still be initializing)"
fi

# 7. Docker compose file valid
if docker compose -f docker/compose.storage.yml config > /dev/null 2>&1; then
    check_pass "docker/compose.storage.yml is valid"
else
    check_fail "docker/compose.storage.yml syntax error"
fi

# 8. All services defined in compose
for service in minio qdrant postgres langfuse; do
    if docker compose -f docker/compose.storage.yml config --services 2>/dev/null | grep -qx "$service"; then
        check_pass "Service defined: $service"
    else
        check_fail "Service not defined: $service"
    fi
done

# 9. Storage directories exist
for dir in /data/minio /data/documents/{research,code,security}; do
    if [ -d "$dir" ]; then
        check_pass "Directory exists: $dir"
    else
        check_fail "Directory missing: $dir"
    fi
done

# 10. Config files exist
for file in configs/postgres/init.sql scripts/sync-checkpoints.sh scripts/setup-qdrant.py scripts/ingest-documents.py; do
    if [ -f "$file" ]; then
        check_pass "File exists: $file"
    else
        check_fail "File missing: $file"
    fi
done

echo ""
echo "Automated checks: $PASSED passed, $FAILED failed"
echo ""

# ========== MANUAL CHECKS ==========
echo "Manual verification checklist:"
echo ""
echo "[ ] MinIO buckets created:"
echo "    - mc ls local/ (should show: models, loras, datasets, outputs, backups)"
echo ""
echo "[ ] PostgreSQL databases created:"
echo "    - docker exec postgres psql -U admin -d postgres -c '\\l' | grep -E 'langfuse|n8n|dify'"
echo ""
echo "[ ] Qdrant collections created:"
echo "    - curl http://localhost:6333/collections | jq"
echo "    - Should list: documents, code, research, security"
echo ""
echo "[ ] Langfuse accessible:"
echo "    - Open https://langfuse.ai.local in browser"
echo "    - Should show the sign-in page (sign-up is off by default, #474)"
echo ""
echo "[ ] Document ingestion working:"
echo "    - python3 scripts/setup-qdrant.py (initialize collections)"
echo "    - python3 -m venv ~/.local/share/beta-forge/ingest-venv"
echo "    - ~/.local/share/beta-forge/ingest-venv/bin/pip install requests qdrant-client pypdf cryptography"
echo "    - ~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py (ingest sample docs)"
echo "    - curl http://localhost:6333/collections/research | jq '.result.points_count' (or code, security)"
echo ""
echo "[ ] Checkpoint sync working:"
echo "    - bash scripts/sync-checkpoints.sh (should complete without errors)"
echo ""
echo "[ ] Open WebUI RAG integration:"
echo "    - Nothing to set: docker/compose.webui.yml gives it http://qdrant:6333 and the model"
echo "      nomic-embed-text (localhost would be the Open WebUI container itself)"
echo "    - docker exec open-webui printenv VECTOR_DB QDRANT_URI RAG_EMBEDDING_MODEL"
echo "    - With a loadout active that runs vllm-embed: Workspace → Knowledge, upload a"
echo "      test PDF, then ask about it with # in a chat"
echo ""

# ========== RESULT ==========
echo ""
if [ $FAILED -eq 0 ]; then
    echo "Phase 09 READY ✓"
    exit 0
else
    echo "Phase 09 has $FAILED issue(s) — see above"
    exit 1
fi
