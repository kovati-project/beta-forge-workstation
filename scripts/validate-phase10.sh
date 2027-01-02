#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 10 validation: Verify monitoring stack deployment
# Checks: Prometheus, Alertmanager, Grafana, exporters, targets, alerts

set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase10.sh [-h|--help]

Checks Phase 10, monitoring: Prometheus, Alertmanager, Grafana and the exporters,
the monitoring compose file and configs, the Prometheus targets and alert rules.
Changes nothing.
Exit status: 1 if a check failed.

Environment:
  PHASE10_TIMEOUT      seconds to wait for cAdvisor (default 120), and for a DCGM
                       exporter with no metrics yet (at most 60)
  PHASE10_SCRAPE_WAIT  seconds to wait before a second look at a model that is
                       healthy but still down (default: the scrape interval)

Docker is asked first. When it cannot be asked (not allowed, not running, not
installed), that is a failed check with Docker's reason, what needs Docker is "not
checked", and the other checks still run. A Docker that does not answer within
DOCKER_CALL_TIMEOUT seconds (default 30) ends the run with exit status 1.
A tool that is not installed is a failed check too, and what needs it is "not
checked".
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"
REPO_ROOT="$(CDPATH="" cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"      # wait_for_url (#291)
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"     # container_running
source "$REPO_ROOT/scripts/lib/validate-docker.sh"  # time limit, Ctrl-C, docker_ask
# The compose and config files below are the repo's, wherever this is run from.
repo_cd "$REPO_ROOT"
MONITORING_TIMEOUT="${PHASE10_TIMEOUT:-120}"                      # as deploy-phase10.sh
# set -u takes a word in an arithmetic context for a variable name and ends the script
# ([0-9] would match more than ASCII digits in some locales)
if [[ "$MONITORING_TIMEOUT" =~ ^[[:space:]]*([0123456789]{1,6})[[:space:]]*$ ]]; then
    MONITORING_TIMEOUT=$((10#${BASH_REMATCH[1]}))
else
    echo "WARNING: PHASE10_TIMEOUT is not a whole number of seconds; using 120"
    MONITORING_TIMEOUT=120
fi

echo "=== Phase 10 Validation ==="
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

docker_ask || check_fail "$DOCKER_WHY"
compose_ask || check_fail "$COMPOSE_WHY"
need_tools curl jq || check_fail "$TOOLS_WHY"

# 1. Prometheus responding
if lacks_tool "Prometheus health on :9091" curl; then
    :
elif http_answer http://localhost:9091/-/healthy; then
    check_pass "Prometheus health check passing on :9091"
else
    check_fail "${ANSWER_WHY:-Prometheus not responding on :9091}"
fi

# 2. Prometheus metrics endpoint
if lacks_tool "Prometheus /metrics endpoint" curl; then
    :
elif http_answer http://localhost:9091/metrics '# TYPE [a-zA-Z_:]'; then
    check_pass "Prometheus /metrics endpoint available"
else
    check_fail "${ANSWER_WHY:-Prometheus /metrics endpoint not responding}"
fi

# 3. Alertmanager responding
if lacks_tool "Alertmanager on :9093" curl; then
    :
elif http_answer http://localhost:9093/-/healthy; then
    check_pass "Alertmanager health check passing on :9093"
else
    check_fail "${ANSWER_WHY:-Alertmanager not responding on :9093: no alert is delivered (check: docker logs alertmanager)}"
fi

# 4. Grafana responding
if lacks_tool "Grafana on :3001" curl; then
    :
elif http_answer http://localhost:3001/api/health '"database": ?"ok"'; then
    check_pass "Grafana API responding on :3001"
else
    check_fail "${ANSWER_WHY:-Grafana not responding on :3001}"
fi

# 5. DCGM exporter responding
# The exporter answers with nothing until it has collected for the first time.
dcgm_metrics() {
    local waited=0 limit=$(( MONITORING_TIMEOUT < 60 ? MONITORING_TIMEOUT : 60 )) started
    while :; do
        started=$SECONDS
        if http_answer http://localhost:9400/metrics '# TYPE [a-zA-Z_:]'; then return 0; fi
        waited=$(( waited + SECONDS - started ))
        (( ANSWER_EMPTY && waited < limit )) || return 1
        sleep 5
        waited=$(( waited + 5 ))
    done
}
if lacks_tool "DCGM Exporter on :9400" curl; then
    :
elif dcgm_metrics; then
    check_pass "DCGM Exporter metrics on :9400"
else
    check_fail "${ANSWER_WHY:-DCGM Exporter not responding on :9400}"
fi

# 6. Node exporter responding
if lacks_tool "Node Exporter on :9100" curl; then
    :
elif http_answer http://localhost:9100/metrics '# TYPE [a-zA-Z_:]'; then
    check_pass "Node Exporter metrics on :9100"
else
    check_fail "${ANSWER_WHY:-Node Exporter not responding on :9100}"
fi

# 7. cAdvisor responding (slow to start: waited for, like the deploy scripts do)
CADVISOR_UP=0
if lacks_tool "cAdvisor on :8989" curl; then
    :
elif wait_for_url http://localhost:8989/api/v1.3/machine "$MONITORING_TIMEOUT" 5; then
    CADVISOR_UP=1
    check_pass "cAdvisor API responding on :8989"
else
    check_warn "cAdvisor not responding on :8989 after ${MONITORING_TIMEOUT}s (check: docker logs cadvisor)"
fi

# 8. Docker compose file valid, 9. all services defined in it
if (( ! COMPOSE_ANSWERS )); then
    check_fail "docker/compose.monitoring.yml not checked: docker compose does not answer"
elif docker compose -f docker/compose.monitoring.yml config > /dev/null 2>&1; then
    check_pass "docker/compose.monitoring.yml is valid"
else
    check_fail "docker/compose.monitoring.yml syntax error"
fi

COMPOSE_SERVICES=(prometheus alertmanager grafana dcgm-exporter node-exporter cadvisor)
(( COMPOSE_ANSWERS )) || COMPOSE_SERVICES=()
for service in ${COMPOSE_SERVICES[@]+"${COMPOSE_SERVICES[@]}"}; do
    # not `| grep -q`: under pipefail that fails when grep stops reading early
    if output_has "^$service\$" docker compose -f docker/compose.monitoring.yml config --services 2>/dev/null; then
        check_pass "Service defined: $service"
    else
        check_fail "Service not defined: $service"
    fi
done

# 10. Config files exist
for file in configs/prometheus/prometheus.yml configs/prometheus/alerts.yml configs/grafana/provisioning/datasources/prometheus.yml; do
    if [ -f "$file" ]; then
        check_pass "File exists: $file"
    else
        check_fail "File missing: $file"
    fi
done

# 11. Prometheus config and alert rules valid: promtool of the running container,
# which mounts configs/prometheus (as update.sh)
PROMTOOL_RC=0
if (( ! DOCKER_ANSWERS )); then
    check_fail "Prometheus configuration not checked: cannot query docker"
elif ! container_running prometheus; then
    check_warn "Prometheus configuration not checked: the prometheus container is not running"
elif PROMTOOL_OUT=$(docker_within 2 docker exec prometheus promtool check config /etc/prometheus/prometheus.yml 2>&1) \
        || { PROMTOOL_RC=$?; false; }; then
    check_pass "Prometheus configuration valid (promtool check)"
elif (( PROMTOOL_RC == 124 )); then
    check_fail "Prometheus configuration not checked: docker exec gave no answer in $(( DOCKER_LIMIT * 2 )) s (check: docker logs --tail 50 prometheus)"
else
    check_fail "Prometheus configuration check failed (if the container keeps restarting, see: docker logs prometheus):"
    sed 's/^/    /' <<< "$PROMTOOL_OUT"
fi

echo ""
echo "Automated checks: $PASSED passed, $FAILED failed"
echo ""

# ========== PROMETHEUS TARGETS CHECK ==========
echo "Prometheus target status:"
echo ""

# Query Prometheus for all targets
read_targets() {
    TARGETS=$(curl -s --max-time 10 http://localhost:9091/api/v1/targets) || TARGETS=""
}
tool_missing curl || read_targets

# A target keeps its old health until the next scrape (15s), so a cAdvisor that
# has only just started still reads as down: give it two scrapes.
cadvisor_target_pending() {
    # an empty answer is checked here: jq 1.6 exits 0 for `-e` on no input
    [[ "$TARGETS" == *[![:space:]]* ]] &&
    jq -e '.data.activeTargets[]? | select(.labels.job == "docker-containers" and .health != "up")' \
        <<< "$TARGETS" > /dev/null 2>&1
}
if (( CADVISOR_UP )); then
    for _ in 1 2 3 4 5 6; do
        cadvisor_target_pending || break
        sleep 5
        read_targets
    done
fi

if lacks_tool "Prometheus targets" curl jq; then
    :
elif [[ "$TARGETS" == *[![:space:]]* ]] && jq -e '.data.activeTargets | arrays' <<< "$TARGETS" > /dev/null; then
    echo "Active targets: $(jq '.data.activeTargets | length' <<< "$TARGETS")"
    echo "Dropped targets: $(jq '.data.droppedTargets | length' <<< "$TARGETS")"

    # Show target details
    echo ""
    echo "Target health:"
    jq -r '.data.activeTargets[] | "  \(.labels.job): \(.health)"' <<< "$TARGETS"

    # The minio job exists only with MINIO_PROMETHEUS_TOKEN (compose.monitoring.yml).
    if ! jq -e '.data.activeTargets | any(.labels.job == "minio")' <<< "$TARGETS" > /dev/null 2>&1; then
        check_warn "MinIO is not scraped: MINIO_PROMETHEUS_TOKEN is not set (docs/runbooks/metrics.md)"
    fi

    # profile_gated targets (the vllm-* jobs) are down whenever their loadout is
    # not active, so they do not count here, as in the ServiceDown alert
    # (alerts.yml). The ones the active loadout expects are checked below.
    DOWN=$(jq -r '[.data.activeTargets[] | select(.health == "down" and .labels.profile_gated != "true") | .labels.job] | join(" ")' <<< "$TARGETS")
    # not scraped yet: normal for a few seconds after Prometheus starts
    UNSCRAPED=$(jq -r '[.data.activeTargets[] | select(.health == "unknown" and .labels.profile_gated != "true") | .labels.job] | join(" ")' <<< "$TARGETS")
    if [ "$(jq '.data.activeTargets | length' <<< "$TARGETS")" -eq 0 ]; then
        check_fail "Prometheus has no active targets"
    fi
    if [ -n "$DOWN" ]; then
        check_fail "Prometheus targets down: $DOWN"
    fi
    if [ -n "$UNSCRAPED" ]; then
        check_warn "Prometheus targets not scraped yet: $UNSCRAPED (run this again)"
    fi

    # Gated targets that are not up, as "job<TAB>service<TAB>health". Which of
    # them should be running is loadout-manager's loadout_service_expected, what
    # the ProfileServiceDown alert joins against.
    GATED=$(jq -r '.data.activeTargets[] | select(.health != "up" and .labels.profile_gated == "true") | [.labels.job, .labels.service // .labels.job, .health] | @tsv' <<< "$TARGETS")
    if [ -n "$GATED" ]; then
        METRICS_RC=0
        loadout_read_metrics || METRICS_RC=$?
        if (( METRICS_RC == 1 )); then
            check_warn "Gated targets not up: $(cut -f1 <<< "$GATED" | paste -sd' ') (loadout-manager did not answer on :8800, so whether the active loadout needs them is unknown)"
        elif (( METRICS_RC == 2 )); then
            check_warn "Gated targets not up: $(cut -f1 <<< "$GATED" | paste -sd' ') (a loadout switch is in progress; run this again)"
        else
            EXPECTED_DOWN=""; EXPECTED_LOADING=""; EXPECTED_UNSCRAPED=""; NOT_EXPECTED=""
            CRASH_LOOPS=""; HEALTHY_DOWN=""
            while IFS=$'\t' read -r job service health; do
                if ! loadout_expects "$service"; then
                    NOT_EXPECTED+=" $job"
                elif [ "$health" = down ]; then
                    # The switch is over once the containers are up; a model
                    # takes minutes more to load, with the healthcheck still
                    # "starting". The service label is the container name.
                    # A crash loop (restart: unless-stopped) is mostly seen
                    # "running starting" too: only RestartCount tells them
                    # apart, and a loadout switch recreates the container at 0.
                    inspected=$(docker inspect --type container --format '{{.RestartCount}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$service" 2>/dev/null) || inspected=""
                    read -r restarts status healthcheck <<< "$inspected" || true
                    case "$status $healthcheck" in
                        "running starting"|"restarting "*)
                            if [ "$restarts" != 0 ]; then
                                CRASH_LOOPS+="$service $restarts"$'\n'
                            elif [ "$status" = running ]; then
                                EXPECTED_LOADING+=" $job"
                            else
                                EXPECTED_DOWN+=" $job"
                            fi ;;
                        "running healthy") HEALTHY_DOWN+=" $job" ;;
                        *) EXPECTED_DOWN+=" $job" ;;
                    esac
                else
                    EXPECTED_UNSCRAPED+=" $job"
                fi
            done <<< "$GATED"
            # A model that has just become healthy reads as down until the next
            # scrape: wait one scrape interval and look once more.
            if [ -n "$HEALTHY_DOWN" ]; then
                interval=$(awk '$1 == "scrape_interval:" { sub(/s$/, "", $2); print $2; exit }' \
                    "$REPO_ROOT/configs/prometheus/prometheus.yml" 2>/dev/null) || interval=""
                [[ "$interval" =~ ^[0-9]+$ ]] || interval=15
                sleep "$(wait_seconds "${PHASE10_SCRAPE_WAIT:-$interval}" "$interval" PHASE10_SCRAPE_WAIT)"
                read_targets
                for job in $HEALTHY_DOWN; do
                    if [[ "$TARGETS" == *[![:space:]]* ]] && jq -e --arg job "$job" '.data.activeTargets[]? | select(.labels.job == $job and .health == "up")' \
                            <<< "$TARGETS" > /dev/null 2>&1; then
                        echo "  $job: up after the next scrape"
                    else
                        EXPECTED_DOWN+=" $job"
                    fi
                done
            fi
            while read -r service restarts; do
                [ -n "$service" ] || continue
                times="times"
                [ "$restarts" != 1 ] || times="time"
                check_fail "$service has restarted $restarts $times and is not healthy — check docker logs $service"
            done <<< "$CRASH_LOOPS"
            if [ -n "$EXPECTED_DOWN" ]; then
                check_fail "Gated targets down that the active loadout should be running:$EXPECTED_DOWN (check: docker logs <container>, then run this again)"
            fi
            if [ -n "$EXPECTED_LOADING" ]; then
                check_warn "Gated targets of the active loadout still loading:$EXPECTED_LOADING (run this again)"
            fi
            if [ -n "$EXPECTED_UNSCRAPED" ]; then
                check_warn "Gated targets of the active loadout not scraped yet:$EXPECTED_UNSCRAPED (run this again)"
            fi
            if [ -n "$NOT_EXPECTED" ]; then
                check_warn "Gated targets down, not in the active loadout (expected):$NOT_EXPECTED"
            fi
        fi
    fi
else
    check_fail "Prometheus targets could not be read"
fi

echo ""

# ========== ALERT RULES CHECK ==========
echo "Alert rules:"
echo ""

if tool_missing curl jq; then
    check_warn "Alert rules not checked: $NO_TOOL"
else
# || true: an unreachable Prometheus is a warning below, not the end of the script
ALERTS=$(curl -s --max-time 10 http://localhost:9091/api/v1/rules | jq '.data.groups[].rules | length' | awk '{sum+=$1} END {print sum}') || true
if [ -n "$ALERTS" ] && [ "$ALERTS" -gt 0 ]; then
    check_pass "Alert rules loaded: $ALERTS rules"
else
    check_warn "No alert rules loaded (check alerts.yml)"
fi
fi

echo ""

# ========== MANUAL CHECKS ==========
echo "Manual verification checklist:"
echo ""
echo "[ ] Prometheus targets 'UP' (vllm-* jobs are DOWN unless the active loadout runs them):"
echo "    http://localhost:9091/targets (loopback only; https://ai.local/prometheus/ from a client)"
echo ""
echo "[ ] GPU metrics present in Prometheus:"
echo "    http://localhost:9091/graph?query=DCGM_FI_DEV_GPU_UTIL (loopback only; https://ai.local/prometheus/ from a client)"
echo "    - Should show graphs for GPU0-3"
echo ""
echo "[ ] Grafana GPU dashboard (installed automatically):"
echo "    Dashboards → Kovati → the NVIDIA DCGM dashboard"
echo "    - Should display GPU metrics for 4 GPUs"
echo ""
echo "[ ] Grafana system dashboard (installed automatically):"
echo "    Dashboards → Kovati → Node Exporter Full"
echo "    - Should display CPU, RAM, disk, network metrics"
echo ""
echo "[ ] Grafana container dashboard (optional, import it yourself):"
echo "    Dashboards → Import → ID 893 (Docker Container Stats)"
echo "    - Should display per-container resource usage"
echo ""
echo "[ ] Verify alert rules:"
echo "    Prometheus → Alerts"
echo "    - Should list groups: gpu_alerts, system_alerts, service_alerts, etc."
echo ""
echo "[ ] Test GPU alert (optional):"
echo "    Run: stress-ng --gpu 0 --gpu-ops 1000000 &"
echo "    Wait for temperature > 83°C"
echo "    Should trigger GPUHighTemperature alert"
echo ""
echo "[ ] CLI GPU monitoring:"
echo "    pip install nvitop && nvitop"
echo "    - Should show real-time GPU metrics"
echo ""
echo "[ ] Verify metrics retention:"
echo "    Prometheus → Status → Runtime & Build"
echo "    - Should show --storage.tsdb.retention.time=90d"
echo ""

# ========== RESULT ==========
echo ""
if [ $FAILED -eq 0 ]; then
    echo "Phase 10 READY ✓"
    exit 0
else
    echo "Phase 10 has $FAILED issue(s) — see above"
    exit 1
fi
