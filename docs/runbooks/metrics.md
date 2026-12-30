# What Prometheus collects

The scrape jobs are in `configs/prometheus/prometheus.yml`; live state is at
`http://localhost:9091/targets` (loopback only). Targets are container names and
container ports on the `ai-workstation` network.

| Job | Target | What it gives |
| --- | --- | --- |
| `gpu-dcgm` | `dcgm-exporter:9400` | GPU load, memory, temperature, power, errors |
| `node-metrics` | `host.docker.internal:9100` | host CPU, memory, disks, network |
| `docker-containers` | `cadvisor:8080` | per-container resource use and liveness |
| `loadout-manager` | `loadout-manager:8800` | loadout state, expected services, scheduled switches, backups, container restart counts and OOM events |
| `vllm-*` | `vllm-*:8000` | inference; only while the loadout that owns them runs |
| `qdrant` | `qdrant:6333` | collections, REST and gRPC requests, memory |
| `caddy` | `caddy:2021` | requests, latency and status codes; not whether an app is up (below) |
| `minio` | `minio:9000` | capacity, objects, S3 requests; only with a token (below) |
| `prometheus` | `localhost:9090` | Prometheus itself |
| `alertmanager` | `alertmanager:9093` | notifications sent and failed, config reloads |

Not collected:

* **PostgreSQL** (`postgres`, `dify-db`, `authentik-postgres`): it serves no
  Prometheus endpoint. `postgres_exporter` would be a new service.
* **Redis**, **ComfyUI**, **Open WebUI** and the other apps: no job. cadvisor
  still shows whether their containers run.

Caddy runs **no health checks** on the apps behind it, so
`caddy_reverse_proxy_upstreams_healthy` stays `1` for an app that is stopped and answers
`502` to every request. Do not alert on it. Whether a container runs is in the
`docker-containers` job. Caddy's request metrics count those `502`s by status code, but do
not say which app they were for.

## vLLM dashboard

Grafana's **vLLM** dashboard (Kovati folder,
`configs/grafana/provisioning/dashboards/json/vllm.json`) shows the request queue
(running and waiting), prompt and generation tokens per second, time to first
token, end-to-end latency and queue time (p50, p95, p99) and KV cache usage,
filtered by instance and model. A server has data only while the loadout that owns it runs.

## MinIO

MinIO's metrics are on the S3 port, `:9000`, which is published to the LAN, so
they stay behind a token (`MINIO_PROMETHEUS_AUTH_TYPE=public` would show them to
anyone on the LAN). Until the token is set there is no `minio` job.

Once MinIO runs:

```bash
bash scripts/setup-minio-buckets.sh            # also creates the mc alias `local`
docker exec minio mc admin prometheus generate local
```

Copy the value after `bearer_token:` (only that; ignore the rest of the printed
scrape config) into `docker/.env` as `MINIO_PROMETHEUS_TOKEN=<value>`, then:

```bash
docker compose --env-file docker/.env -f docker/compose.monitoring.yml up -d prometheus
```

The token is signed with `MINIO_ROOT_PASSWORD`: after changing the password,
create a new one. A stale token makes the target answer 403 and `ServiceDown`
fire for job `minio`.

## Caddy

Caddy serves its metrics on `:2021`, a site that answers only `/metrics` and is
not published on the host. The admin API stays on the container's loopback.
The Caddyfile in use is the copy in `/data/caddy`, so an existing host gets the
listener by re-running `sudo bash scripts/deploy-phase13.sh`; until then job
`caddy` is DOWN.

The job finds Caddy by DNS. Where Caddy does not run there is no target and no
alert. A stopped Caddy has no `up` series either, so `ServiceDown` covers only a
running Caddy that does not answer.

## Qdrant

`/metrics` is on the REST port. The stack sets no Qdrant API key. If you add one,
Qdrant asks for it on `/metrics` too, and the job needs it from a file, as the
MinIO token is passed, not written into `prometheus.yml`.
