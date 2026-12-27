# Phase 10 — Monitoring & Observability

**Services:** Prometheus (`:9091`), Alertmanager (`:9093`), Grafana (`:3001`), DCGM Exporter (`:9400`), Node Exporter (`:9100`), cAdvisor (`:8989`); all are loopback only except Node Exporter, which runs in the host network and listens on `127.0.0.1:9100` and on the Docker bridge gateway (`NODE_EXPORTER_DOCKER_GATEWAY`), where Prometheus reaches it as `host.docker.internal:9100`  
**Compose file:** `docker/compose.monitoring.yml`  
**Scripts:** `deploy-phase10.sh`, `validate-phase10.sh`

---

## Prerequisites

- [ ] Phase 03 deployed — vLLM running (Prometheus scrapes the vLLM servers)
- [ ] Phase 06 deployed — Loadout Manager running at `:8800` (GPU orchestrator metrics; optional but recommended)
- [ ] Config files exist on workstation: `configs/prometheus/prometheus.yml` and `configs/prometheus/alerts.yml` (the deploy script exits without them), `configs/grafana/provisioning/`, `configs/alertmanager/`

**Browser steps that use `https://*.ai.local` need phase 13 first.** Only `deploy-phase13.sh` deploys Caddy, which serves those names. Do those steps after phase 13, once the client resolves the names and trusts Caddy's root CA and the Authentik forward-auth provider is in domain-level mode (no script sets that): [caddy-subpaths.md, "One-time host steps"](../../docs/runbooks/caddy-subpaths.md#one-time-host-steps) and [authentik-https.md](../../docs/runbooks/authentik-https.md).

---

## Step 1 — Grafana Admin Password

Set by `GF_ADMIN_PASSWORD` in `docker/.env` (`scripts/init-secrets.sh`). Grafana refuses to create its admin account while it is empty.

---

## Step 2 — Deploy

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/deploy-phase10.sh"
```

The script:
1. Warns (and goes on) if the Loadout Manager does not answer on `:8800`
2. Exits if `docker/compose.monitoring.yml`, `configs/prometheus/prometheus.yml` or `configs/prometheus/alerts.yml` is missing
3. Creates `configs/prometheus/` and `configs/grafana/provisioning/{datasources,dashboards}` if missing
4. Adds `ALERTMANAGER_WEBHOOK_TOKEN` to `docker/.env` if missing
5. Starts the 6 monitoring containers (Prometheus, Alertmanager, Grafana, DCGM Exporter, Node Exporter, cAdvisor); compose runs the one-shot `alertmanager-init-permissions` before Alertmanager
6. Waits up to 120s for Prometheus and Grafana (`PHASE10_TIMEOUT`)
7. Reports the status of each service; it fails if Prometheus, Node Exporter or Grafana does not answer

Expected output includes `✓ Prometheus running on :9091` and `✓ Grafana ready`.

---

## Step 3 — Verify Endpoints

```bash
# Prometheus health
ssh kasemo@10.10.10.2 "curl -sf http://localhost:9091/-/healthy && echo OK"

# DCGM Exporter — should return hundreds of lines of GPU metrics
ssh kasemo@10.10.10.2 "curl -s http://localhost:9400/metrics | head -20"

# Node Exporter — system metrics
ssh kasemo@10.10.10.2 "curl -s http://localhost:9100/metrics | head -5"

# cAdvisor — container metrics
ssh kasemo@10.10.10.2 "curl -sf http://localhost:8989/api/v1.3/machine | python3 -m json.tool | head -10"
```

---

## Step 4 — Log Into Grafana

Open `https://ai.local/grafana/` in a browser (on the workstation itself, port 3001 redirects there).

Login: `admin` / `GF_ADMIN_PASSWORD`

Grafana is pre-provisioned with Prometheus as the default datasource. Verify: **Connections → Data sources → Prometheus → Test**.

---

## Step 5 — Open the Dashboards

Three dashboards are already there, in **Dashboards → Kovati**. Grafana loads them from `configs/grafana/provisioning/dashboards/json/`; change them there, not in the browser.

| Name | What it shows |
| ---- | ------------- |
| NVIDIA DCGM Exporter Dashboard | Per-GPU figures from the DCGM exporter |
| Node Exporter Full | CPU, RAM, disk I/O and network of the host |
| vLLM | Queue, tokens per second, latency and KV cache per vLLM server ([metrics.md](../../docs/runbooks/metrics.md#vllm-dashboard)) |

Optional, for CPU, memory and network per container: **Dashboards → Import**, ID 893 (Docker Container Stats), with the `Prometheus` data source.

---

## Step 6 — Verify Prometheus Scrape Targets

In Prometheus: **Status → Targets** (`https://ai.local/prometheus/targets`; port 9091 is loopback only)

The jobs are listed in `configs/prometheus/prometheus.yml`: Prometheus, DCGM, Node Exporter (`host.docker.internal:9100`), cAdvisor, Loadout Manager, Qdrant, Caddy, Alertmanager and one per vLLM server. A vLLM target is `DOWN` while the active loadout does not run that server. Caddy has no target until phase 13 has started it. MinIO is optional and needs a token: see `configs/prometheus/optional/minio.yml`. There is no Ollama target, and none for Open WebUI or ComfyUI (their images serve no Prometheus endpoint; cAdvisor covers their containers). Alertmanager is both where Prometheus sends alerts and a scrape target (job `alertmanager`, its own metrics).

If any show `DOWN`, check `docker logs <container>` for that service.

---

## Step 7 — Alerts

`configs/prometheus/alerts.yml` defines the rules (GPU temperature, errors and memory, host, services, vLLM, backups). Alertmanager is part of this phase. It reads its live config from `/data/loadout-manager/alertmanager/alertmanager.yml` on the host, not from the checkout: `alertmanager-init-permissions` (`configs/alertmanager/init.sh`) creates it from `configs/alertmanager/alertmanager.yml` (on the first run, from `configs/prometheus/alertmanager.yml` instead if that old file was changed on this host) and leaves an edited one alone (`configs/alertmanager/README.md`). To set where alerts go, see [alert-notifications.md](../../docs/runbooks/alert-notifications.md).

---

## Step 8 — Validate

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/validate-phase10.sh"
```

Expected: all automated checks pass. Manual checks include Grafana login and dashboard load.

---

## Quick Reference

```bash
# Prometheus — check all targets
ssh kasemo@10.10.10.2 "curl -s http://localhost:9091/api/v1/targets | python3 -m json.tool | grep -E '(job|health)'"

# DCGM — live GPU metrics snapshot
ssh kasemo@10.10.10.2 "curl -s http://localhost:9400/metrics | grep DCGM_FI_DEV_GPU_UTIL"

# Reload Prometheus config without restart (SIGHUP; the HTTP lifecycle API is off since #290)
ssh kasemo@10.10.10.2 "docker kill -s HUP prometheus"

# Restart just Grafana (e.g. after config change)
ssh kasemo@10.10.10.2 "docker compose -f ~/share/src/beta-workstation/docker/compose.monitoring.yml restart grafana"

# View DCGM logs (common issue: SYS_ADMIN capability missing)
ssh kasemo@10.10.10.2 "docker logs dcgm-exporter --tail 50"
```

---

## Troubleshooting

| Symptom | Check |
| ------- | ----- |
| DCGM Exporter exits immediately | Container needs `cap_add: [SYS_ADMIN]` — confirm it's in compose.monitoring.yml |
| Grafana blank after login | Provisioning path wrong — must be `../configs/grafana/provisioning` (not `./configs/`) |
| Prometheus target shows `DOWN` | Check if scraped container is running: `docker ps \| grep <name>` |
| DCGM shows `no metrics` for GPUs | nvidia-ctk runtime not configured: `nvidia-ctk runtime configure --runtime=docker` then `sudo systemctl restart docker` |
| Grafana shows no data | Prometheus datasource URL must be `http://prometheus:9090` (container name, not localhost) — auto-provisioned via `../configs/grafana/provisioning/datasources/` |
