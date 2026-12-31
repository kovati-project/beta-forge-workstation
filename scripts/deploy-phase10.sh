#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 10 deployment: Monitoring & Observability
# Deploys Prometheus, Grafana, DCGM exporter, node exporter, cAdvisor

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase10.sh [-h|--help]

Deploys Phase 10, monitoring: Prometheus, Alertmanager, Grafana, DCGM exporter,
node exporter and cAdvisor (docker/compose.monitoring.yml). Adds
ALERTMANAGER_WEBHOOK_TOKEN to docker/.env when it is missing.

Environment:
  PHASE10_TIMEOUT        seconds to wait for Prometheus, Alertmanager, cAdvisor
                         and Grafana, this long for each (default 120)
  REMOVE_ORPHAN_FORCE=1  remove a running container of these names that belongs
                         to another compose project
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
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"   # container_running
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"    # wait_for_url (#291)
# shellcheck source=lib/phase-warnings.sh
source "$REPO_ROOT/scripts/lib/phase-warnings.sh"    # phase_warning
# The relative paths below (docker/, configs/) are the repo's, wherever this is run from.
cd "$REPO_ROOT"
MONITORING_TIMEOUT="${PHASE10_TIMEOUT:-120}"
# set -u takes a word in an arithmetic context for a variable name and ends the script
# ([0-9] would match more than ASCII digits in some locales)
if [[ "$MONITORING_TIMEOUT" =~ ^[[:space:]]*([0123456789]{1,6})[[:space:]]*$ ]]; then
    MONITORING_TIMEOUT=$((10#${BASH_REMATCH[1]}))
else
    echo "WARNING: PHASE10_TIMEOUT is not a whole number of seconds; using 120"
    MONITORING_TIMEOUT=120
fi

echo "=== Phase 10: Monitoring & Observability ==="
echo ""

# Verify Phase 06 (Loadout Manager) is running
echo "Checking Phase 06 (Loadout Manager)..."
if ! curl -sf --max-time 10 http://localhost:8800/health > /dev/null 2>&1; then
    phase_warning "WARNING: Loadout Manager not answering on :8800"
    echo "Monitoring will work but GPU orchestrator metrics unavailable"
fi
echo ""

# Verify docker compose file exists
if [ ! -f "docker/compose.monitoring.yml" ]; then
    echo "ERROR: docker/compose.monitoring.yml not found"
    exit 1
fi

# Verify prometheus config exists
if [ ! -f "configs/prometheus/prometheus.yml" ]; then
    echo "ERROR: configs/prometheus/prometheus.yml not found"
    exit 1
fi

# Verify alert rules exist
if [ ! -f "configs/prometheus/alerts.yml" ]; then
    echo "ERROR: configs/prometheus/alerts.yml not found"
    exit 1
fi

# Create monitoring directories
echo "Creating monitoring directories..."
mkdir -p configs/prometheus
mkdir -p configs/grafana/provisioning/datasources
mkdir -p configs/grafana/provisioning/dashboards
echo "✓ Directories created"
echo ""

# Alertmanager authenticates to loadout-manager's webhook with this secret (#161).
# Adds it to docker/.env on a host that predates it; a no-op otherwise.
bash "$REPO_ROOT/scripts/init-secrets.sh" --ensure-webhook-token \
    || phase_warning "WARNING: ALERTMANAGER_WEBHOOK_TOKEN not set; the alert webhook stays unauthenticated"
# a write of docker/.env that did not finish: apply nothing from a cut-short file
env_file_complete "$REPO_ROOT/docker/.env" || exit 1

# Start services
echo "Starting monitoring stack..."
for _c in prometheus alertmanager grafana dcgm-exporter node-exporter cadvisor; do
    remove_orphan "$_c" ai-monitoring
done
ensure_workstation_network
docker compose -f docker/compose.monitoring.yml up -d prometheus alertmanager grafana dcgm-exporter node-exporter cadvisor
echo "✓ Containers started"
echo ""

# Wait for services to be ready
echo "Waiting for services to initialize..."
wait_for_url http://localhost:9091/-/healthy "$MONITORING_TIMEOUT" 2 \
    || echo "WARNING: Prometheus not healthy after ${MONITORING_TIMEOUT}s"

# Verify services are responding
echo ""
echo "Verifying services..."
DOWN=()     # containers whose check failed

if curl -sf --max-time 10 http://localhost:9091/-/healthy > /dev/null 2>&1; then
    echo "✓ Prometheus running on :9091"
else
    echo "✗ Prometheus not responding"
    DOWN+=(prometheus)
fi

# Alertmanager exits on a configuration it cannot load, and Docker restarts it over
# and over: no alert is delivered
if wait_for_url http://localhost:9093/-/healthy "$MONITORING_TIMEOUT" 2; then
    echo "✓ Alertmanager running on :9093"
else
    echo "✗ Alertmanager not healthy after ${MONITORING_TIMEOUT}s"
    DOWN+=(alertmanager)
fi

if curl -sf --max-time 10 http://localhost:3001/api/health > /dev/null 2>&1; then
    echo "✓ Grafana running on :3001"
else
    echo "⊘ Grafana initializing (might take a moment)"
fi

if curl -sf --max-time 10 http://localhost:9400/metrics > /dev/null 2>&1; then
    echo "✓ DCGM Exporter running on :9400"
else
    phase_warning "⊘ DCGM Exporter not responding (check: docker logs dcgm-exporter)"
    echo "  Common fix: nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker"
fi

if curl -sf --max-time 10 http://localhost:9100/metrics > /dev/null 2>&1; then
    echo "✓ Node Exporter running on :9100"
else
    echo "✗ Node Exporter not responding"
    DOWN+=(node-exporter)
fi

# Slow to start, so waited for. Down after that, it is down: Prometheus has no
# container metrics, and validate-phase10.sh fails on the target
if wait_for_url http://localhost:8989/api/v1.3/machine "$MONITORING_TIMEOUT" 5; then
    echo "✓ cAdvisor running on :8989"
else
    echo "✗ cAdvisor not responding on :8989 after ${MONITORING_TIMEOUT}s"
    DOWN+=(cadvisor)
fi

# Grafana runs its database migrations on first start
if wait_for_url http://localhost:3001/api/health "$MONITORING_TIMEOUT" 3; then
    echo "✓ Grafana ready"
else
    echo "✗ Grafana not healthy after ${MONITORING_TIMEOUT}s"
    DOWN+=(grafana)
fi

if (( ${#DOWN[@]} )); then
    echo ""
    echo "Failed services:"
    for svc in "${DOWN[@]}"; do
        if container_running "$svc"; then
            state="running, but its check failed"
        else
            state="not running"
        fi
        echo "  $svc ($state) logs:"
        docker logs --tail 20 "$svc" 2>&1 | sed 's/^/    /'
    done
    exit 1
fi

echo ""
echo "=== Setup Complete ==="
echo ""
echo "Monitoring stack deployed:"
echo ""
echo "  Prometheus (metrics DB):   http://localhost:9091 (loopback only; https://ai.local/prometheus/ from a client)"
echo "  Grafana (dashboards):      https://ai.local/grafana/ (port 3001 is loopback only; admin / GF_ADMIN_PASSWORD in docker/.env)"
echo "  DCGM Exporter (GPU):       http://localhost:9400/metrics (loopback only)"
echo "  Node Exporter (system):    http://localhost:9100/metrics (host network; UFW: Docker subnets only)"
echo "  cAdvisor (containers):     http://localhost:8989 (loopback only)"
echo ""
echo "Next steps:"
echo ""
echo "1. Access Grafana:"
echo "   https://ai.local/grafana/"
echo "   Login: admin / the GF_ADMIN_PASSWORD value in docker/.env"
echo ""
echo "2. Open the dashboards (installed automatically):"
echo "   Dashboards → Kovati: the GPU and the Node Exporter Full dashboard"
echo "   Optional, for per-container panels: Dashboards → Import → ID 893 (Docker Container Stats)"
echo ""
echo "3. Verify metrics collection:"
echo "   Prometheus → Status → Targets"
echo "   Targets should show 'UP'; vllm-* jobs are DOWN unless the active loadout runs them"
echo ""
echo "4. View metrics queries:"
echo "   Prometheus → Graph or Alerts"
echo ""
echo "5. Test alerts (optional):"
echo "   Prometheus → Alerts"
echo ""
echo "6. CLI monitoring (on host):"
echo "   nvitop                    # Rich GPU monitor"
echo "   watch -n 1 nvidia-smi     # Simple GPU watch"
echo ""
echo "7. Run validation:"
echo "   bash scripts/validate-phase10.sh"
