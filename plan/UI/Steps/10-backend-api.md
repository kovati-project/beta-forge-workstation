# KOVATI OS — Component Spec 10
## Backend API
*FastAPI extension · all routes · SSE streaming · Docker integration · auth middleware*

## Status as of 2026-12-25 (main 9d704f42)

Compared with the loadout-manager routes in `loadout-manager/main.py` and `loadout-manager/api/`, and with the calls the UI makes (`ui/src/utils/*API.js`). Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written. Route by route differences are also in "Routes as built" below (#641); this block counts the spec's own sections.

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 2. Architecture | 0 | 1 | 0 | 0 |
| 3. Module structure | 1 | 0 | 0 | 0 |
| 4. Existing endpoints | 2 | 0 | 0 | 0 |
| 5. Service management | 4 | 2 | 0 | 0 |
| 6. Metrics | 1 | 2 | 0 | 0 |
| 7. Training | 0 | 1 | 4 | 0 |
| 8. Storage | 1 | 2 | 1 | 0 |
| 9. Secrets | 1 | 0 | 0 | 0 |
| 10. Stack management | 0 | 2 | 0 | 0 |
| 11. Network and Caddy | 0 | 1 | 1 | 0 |
| 12. Activity log | 1 | 1 | 0 | 0 |
| 13. Auth middleware | 0 | 2 | 0 | 0 |
| 14. CORS and static files | 1 | 1 | 0 | 0 |
| 15. Error handling | 0 | 1 | 0 | 0 |
| 16. Dependencies | 0 | 1 | 0 | 0 |
| **Total** | 12 | 17 | 6 | 0 |

Not built:

- Training job start, stop and export, and the Axolotl config template: the routes answer 501 (#267 made the UI say so). No open issue to build them.
- `POST /api/storage/upload`: no route, and the Datasets tab no longer shows an upload control (removed in #709).
- `PATCH /api/network/routes/{service}`: Caddy routes are read-only (#171). No issue.

---

## Routes as built

> **Design spec, not the current API.** Compared with `main` on 2026-12-25. For the
> current routes read `/openapi.json` on a running loadout manager; for who may call
> them, [docs/security-api-access.md](../../../docs/security-api-access.md). The text
> below is left as written.

Where the UI specs (this one and its neighbours) differ from what was built:

| In the specs | As built |
|---|---|
| `GET /api/metrics/gpu` with 30 minutes of history | live reading only; history is `GET /api/metrics/gpu/history` (and `/api/metrics/system/history`) |
| `GET /api/models` (Ollama + vLLM) | Ollama is gone: `GET /api/models/vllm/local`, `/api/models/vllm/models` and `/api/models/local` |
| `POST /api/models/pull` | `POST /api/models/vllm/download` (Hugging Face) |
| `DELETE /api/models/{name}` | not built; only `DELETE /api/models/vllm/incomplete/{name}` |
| `POST /api/models/load-lora` | answers 501 |
| `GET /api/storage/buckets/{bucket}` | not built: `GET /api/storage/buckets` lists buckets, `GET /api/storage/list?path=` lists a data directory |
| `POST /api/storage/upload` | not built |
| `GET /api/storage/postgres-sizes` | not built; database sizes are in `GET /api/storage/summary` |
| `POST /api/vectors/collections`, `POST /api/vectors/re-embed` | not built |
| `POST /api/training/start`, `/stop`, `/export` | answer 501; jobs run inside the training containers |
| `GET /api/traces?date_from=&latency_min=` | the parameters are `start_date` and `min_latency` |
| `PATCH /api/network {jumpbox_ip}` | the setting was removed; the route changes nothing |
| `PATCH /api/network/routes/{service}` | not built; `GET /api/network` reports Caddy's routes, read-only |
| `POST /api/network {mode}` | `PATCH /api/config/KOVATI_OS_MODE` |
| `GET /api/auth/users` | removed; `GET /api/admin/users` |
| `PATCH /api/backup/config` | answers 501; the schedule is the host's systemd timer |
| `GET /api/license`, `GET /api/branding` | not built |

Routes added since (loadouts editing, the loadout assistant, `/schedule`, admin,
operations, voice, configuration, version, alert channels, `/ws` and others) are not
listed in these specs.

---

## 1. Purpose

The backend is a FastAPI application extending the existing Loadout Manager (`loadout-manager/main.py`). The existing GPU profile logic, pynvml integration, and Docker Compose orchestration are preserved unchanged. This spec covers all **new** endpoints added to support the full UI.

The backend is the only component that touches Docker, pynvml, Prometheus, Langfuse, MinIO, and Qdrant directly. The frontend never calls third-party services; all data flows through this API layer.

---

## 2. Architecture

```
Frontend (React)
    │ HTTP / SSE
    ▼
FastAPI (:8800)
    ├── /status, /loadouts, /activate, /stop, /health  (existing)
    ├── /api/services        → Docker Engine API (unix:///var/run/docker.sock)
    ├── /api/metrics         → Prometheus HTTP API (:9091)
    ├── /api/traces          → Langfuse REST API (:3002)
    ├── /api/models          → Ollama API (:11434) + vLLM (:8000, :8001, :8002)
    ├── /api/storage         → MinIO S3 API (:9000) + disk stats
    ├── /api/vectors         → Qdrant REST API (:6333)
    ├── /api/training        → Axolotl/Kohya container + log streaming
    ├── /api/mcp             → MCP server test connections
    ├── /api/keys            → In-memory/SQLite token store
    ├── /api/network         → WireGuard + Caddy management
    ├── /api/auth            → Authentik API (:9080)
    ├── /api/secrets         → docker/.env read/write
    ├── /api/stack           → Docker pull + restart + rollback
    ├── /api/backup          → backup.sh wrapper
    └── /                    → Static files (React build)
```

**[Changed]** No Ollama (vLLM only); `/api/metrics/system` reads the host with psutil, not Prometheus; `/api/network` reports WireGuard and Caddy but changes nothing. Many routers were added: admin, alerts, assistant, config, operations, setup, voice and others (`loadout-manager/api/__init__.py`).

---

## 3. Module Structure

Split `main.py` into a package:

```
loadout-manager/
├── main.py              # App factory, mount routers, serve static
├── config.py            # Environment, paths, service catalog, port map
├── profiles.yaml        # GPU profile definitions
├── api/
│   ├── __init__.py
│   ├── gpu.py           # pynvml wrapper
│   ├── services.py      # Docker container management
│   ├── metrics.py       # Prometheus + system stats
│   ├── traces.py        # Langfuse integration
│   ├── models.py        # Ollama + vLLM model management
│   ├── storage.py       # MinIO + disk + PostgreSQL sizes
│   ├── vectors.py       # Qdrant operations
│   ├── training.py      # Training job launch + log streaming
│   ├── mcp.py           # MCP server test
│   ├── keys.py          # API key management
│   ├── network.py       # WireGuard + Caddy + network config
│   ├── auth.py          # Authentik user management
│   ├── secrets.py       # .env read/write/rotate
│   ├── stack.py         # Docker image updates + rollback
│   ├── backup.py        # Backup job management
│   └── activity.py      # Event log
└── static/              # Built React frontend (gitignored, built by CI)
```

**[Built]** `loadout-manager/api/` has every module listed, and more (about 50); `main.py` still holds the loadout routes.

---

## 4. Existing Endpoints (Unchanged)

```
GET  /status           → GPU status, active profile, switching state
GET  /loadouts         → All profiles from profiles.yaml
POST /activate/{name}  → Switch loadout (async background task)
POST /stop             → Stop all managed services
GET  /health           → Basic health check
```

**[Built]** `loadout-manager/main.py`; `/loadouts` also takes POST, PUT and DELETE for custom loadouts, and `/schedule` and `/ws` were added.

These are not modified. The v1.1 addition to `/status` is a new optional field `nvlink_bridge` (A or B) on each GPU object — backward compatible. **[Built]** `nvlink_bridge` is set per GPU in `loadout-manager/main.py`.

---

## 5. Service Management (`/api/services`)

```python
# api/services.py
import docker
client = docker.from_env()  # via unix socket

# Service catalog: maps UI name → Docker compose service name
SERVICE_MAP = {
    'vllm-pair-a': 'vllm-pair-a',
    'ollama': 'ollama',
    # ...
}

COMPOSE_FILES = {
    'vllm-pair-a': 'compose.inference.yml',
    'ollama': 'compose.inference.yml',
    # ...
}
```

### `GET /api/services` **[Changed]** `loadout-manager/api/services.py`: no `cpu_pct` or `mem_gb`; adds `status_detail`, `container`, `gpu` and `database`; `managed_by_loadout` is the active loadout's name or null (#705).

Returns all services with status from Docker API.

```python
@router.get("/api/services")
async def list_services():
    containers = client.containers.list(all=True)
    result = {}
    for svc_name, docker_name in SERVICE_MAP.items():
        container = next((c for c in containers if docker_name in c.name), None)
        result[svc_name] = {
            "status": container.status if container else "stopped",
            "port": PORT_MAP[svc_name],
            "gpus": GPU_ASSIGNMENT.get(svc_name, []),
            "image": container.image.tags[0] if container else None,
            "uptime_seconds": int((datetime.now() - container.attrs['State']['StartedAt']).total_seconds()) if container and container.status == 'running' else 0,
            "cpu_pct": 0,  # from cAdvisor, populated separately
            "mem_gb": 0,
            "managed_by_loadout": _get_managing_loadout(svc_name),
            "compose_file": COMPOSE_FILES[svc_name]
        }
    return result
```

### `GET /api/services/{name}` **[Built]**

Returns detailed info for one service (includes image digest, full uptime, resource stats).

### `POST /api/services/{name}/start` **[Built]** `compose up -d`, refused for a GPU service outside the active loadout.

```python
@router.post("/api/services/{name}/start")
async def start_service(name: str, background_tasks: BackgroundTasks):
    compose_file = COMPOSE_FILES[name]
    background_tasks.add_task(
        run_compose, "up", "-d", "--no-deps", name,
        f=compose_file
    )
    return {"status": "starting", "service": name}
```

### `POST /api/services/{name}/stop` **[Changed]** stops the container through the Docker SDK, not `compose down`; refused for system services.

Similar pattern with `compose down --no-deps {name}`.

### `GET /api/services/{name}/logs` **[Built]**

```python
@router.get("/api/services/{name}/logs")
async def get_logs(name: str, n: int = 200):
    container = _get_container(name)
    logs = container.logs(tail=n, timestamps=True).decode('utf-8')
    return {"lines": logs.splitlines()}
```

### `GET /api/services/{name}/logs/stream` (SSE) **[Built]**

```python
@router.get("/api/services/{name}/logs/stream")
async def stream_logs(name: str, request: Request):
    async def event_generator():
        container = _get_container(name)
        for line in container.logs(stream=True, follow=True, timestamps=True):
            if await request.is_disconnected():
                break
            yield f"data: {line.decode('utf-8').strip()}\n\n"
    return StreamingResponse(event_generator(), media_type="text/event-stream")
```

---

## 6. Metrics (`/api/metrics`)

### `GET /api/metrics/gpu` **[Changed]** live reading only; history is `GET /api/metrics/gpu/history` (`loadout-manager/api/metrics_history.py`).

Returns 30 min of GPU VRAM history at 3s resolution.

```python
# In-memory circular buffer: 600 samples per GPU (30min × 3s)
gpu_history = {i: deque(maxlen=600) for i in range(4)}

# Background task appends every 3s from pynvml
async def poll_gpu_metrics():
    while True:
        for i in range(4):
            handle = pynvml.nvmlDeviceGetHandleByIndex(i)
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            gpu_history[i].append(mem.used / 1e9)
        await asyncio.sleep(3)

@router.get("/api/metrics/gpu")
async def gpu_history_endpoint():
    return {str(i): list(gpu_history[i]) for i in range(4)}
```

### `GET /api/metrics/system` **[Changed]** psutil and NVML, no Prometheus; no disk or network throughput. History: `GET /api/metrics/system/history`.

Proxies Prometheus queries:

```python
PROMETHEUS_BASE = "http://localhost:9091/api/v1"

@router.get("/api/metrics/system")
async def system_metrics():
    async with httpx.AsyncClient() as client:
        ram = await query_prometheus(client, 'node_memory_MemTotal_bytes - node_memory_MemAvailable_bytes')
        cpu = await query_prometheus(client, '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[1m])) * 100)')
        disk_read = await query_prometheus(client, 'rate(node_disk_read_bytes_total[1m])')
        net_rx = await query_prometheus(client, 'rate(node_network_receive_bytes_total{device="eth0"}[1m])')
    return {"ram_used_bytes": ram, "cpu_pct": cpu, "disk_read_bps": disk_read, "net_rx_bps": net_rx}
```

### `GET /api/metrics/containers` **[Built]** cAdvisor via Prometheus, plus restarts and OOM state from Docker (`loadout-manager/api/metrics.py`).

Queries cAdvisor-sourced metrics from Prometheus:

```python
queries = {
    "mem": 'container_memory_usage_bytes{name!=""}',
    "cpu": 'rate(container_cpu_usage_seconds_total{name!=""}[1m]) * 100',
    "restarts": 'container_restart_count',
}
```

---

## 7. Training (`/api/training`)

### `POST /api/training/start` **[Not built]** answers 501 (`loadout-manager/api/training.py`).

```python
@dataclass
class TrainingConfig:
    engine: str  # "axolotl" | "unsloth" | "kohya"
    model: str
    dataset_path: str
    lora_config: dict

@router.post("/api/training/start")
async def start_training(cfg: TrainingConfig, background_tasks: BackgroundTasks):
    # 1. Validate profile switch if needed
    # 2. Generate config file from template
    # 3. Start container with config volume-mounted
    config_path = _write_training_config(cfg)
    background_tasks.add_task(_launch_training_container, cfg.engine, config_path)
    return {"status": "starting", "run_id": run_id}
```

### Config Generation **[Not built]** no template; the training containers read their own configs.

For Axolotl, generate `axolotl-config.yml` from Jinja2 template:

```yaml
# Jinja2 template (planned; not a file in the repo)
base_model: {{ model }}
model_type: AutoModelForCausalLM
tokenizer_type: AutoTokenizer

datasets:
  - path: {{ dataset_path }}
    type: alpaca

lora_r: {{ lora_config.rank }}
lora_alpha: {{ lora_config.alpha }}
learning_rate: {{ lora_config.lr }}
num_epochs: {{ lora_config.epochs }}
micro_batch_size: {{ lora_config.micro_batch }}
gradient_accumulation_steps: {{ lora_config.grad_accum }}

output_dir: /data/checkpoints/text/{{ run_name }}/
```

### `GET /api/training/status` **[Changed]** reports the training containers' states, not a job.

Returns whether a training job is active, its run metadata, and parsed metrics (step, loss, ETA).

### `POST /api/training/stop` **[Not built]** answers 501.

Sends `SIGTERM` to the training container, waits for graceful shutdown.

### `POST /api/training/export` **[Not built]** answers 501.

Copies the latest checkpoint to the canonical MinIO path.

---

## 8. Storage (`/api/storage`)

### MinIO Integration **[Changed]** no `/api/storage/buckets/{bucket}`; `GET /api/storage/buckets` lists buckets and `GET /api/storage/list` lists a data directory.

```python
from minio import Minio
minio_client = Minio("localhost:9000",
    access_key=os.getenv("MINIO_ACCESS_KEY"),
    secret_key=os.getenv("MINIO_SECRET_KEY"),
    secure=False
)

@router.get("/api/storage/buckets/{bucket}")
async def list_bucket(bucket: str, prefix: str = ""):
    objects = minio_client.list_objects(bucket, prefix=prefix, recursive=False)
    return [{"name": o.object_name, "size": o.size, "modified": o.last_modified} for o in objects]
```

### `POST /api/storage/upload` **[Not built]** no upload control in the Datasets tab (removed in #709).

Multipart upload via `python-multipart`. Streams directly to MinIO using `put_object`.

### `GET /api/storage/preview` **[Changed]** reads a file in a data directory on disk, not from MinIO.

Fetches first N bytes of a file from MinIO, parses JSONL, returns first N records.

### `GET /api/storage/summary` **[Built]** `loadout-manager/api/storage.py`.

Aggregates MinIO bucket sizes, PostgreSQL database sizes (via `pg_database_size()`), and disk usage (`shutil.disk_usage('/data')`).

---

## 9. Secrets (`/api/secrets`) **[Built]** `loadout-manager/api/secrets.py`: names only, never values; rotation recreates the affected services, and `POST /api/secrets/rotate-all` was added.

```python
ENV_FILE = Path("/home/kasemo/ai-workstation/docker/.env")

@router.get("/api/secrets")
async def list_secrets():
    lines = ENV_FILE.read_text().splitlines()
    keys = [l.split('=')[0] for l in lines if '=' in l and not l.startswith('#')]
    return {"keys": keys}  # Never return values

@router.post("/api/secrets/{key}/rotate")
async def rotate_secret(key: str, background_tasks: BackgroundTasks):
    new_value = secrets.token_urlsafe(32)
    _update_env_file(key, new_value)
    affected = AFFECTS_MAP[key]  # static map of key → service names
    background_tasks.add_task(_restart_services, affected)
    return {"key": key, "affects": affected, "status": "rotating"}
```

`_update_env_file` uses a line-by-line replace preserving comments and ordering.

---

## 10. Stack Management (`/api/stack`)

### `POST /api/stack/update` **[Changed]** SSE stream, but it updates only running non-GPU services whose image changed (`loadout-manager/api/stack.py`).

**[Changed]** The update is a job of the server, as the backup is: it does not end with the request. `GET /api/stack/update/job` and `GET /api/stack/update/job/stream` show the last one. It is kept in memory only, so a restart of loadout-manager ends it and forgets it.

Returns an SSE stream:

```python
@router.post("/api/stack/update")
async def update_stack(request: Request):
    async def event_gen():
        for svc, compose_file in COMPOSE_FILES.items():
            yield f"data: Pulling {svc}...\n\n"
            proc = await asyncio.create_subprocess_exec(
                "docker", "compose", "-f", compose_file, "pull", svc,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
            )
            async for line in proc.stdout:
                yield f"data: {line.decode().strip()}\n\n"
            # Record new digest
            _store_image_digest(svc)
            # Restart
            yield f"data: Restarting {svc}...\n\n"
            await _restart_service(svc)
            yield f"data: ✓ {svc} updated\n\n"
    return StreamingResponse(event_gen(), media_type="text/event-stream")
```

### Image Digest Store **[Changed]** a JSON file (`STACK_PREVIOUS_IMAGES_PATH`), not SQLite; rollback is `POST /api/stack/rollback/{service}`.

SQLite table (simple, no ORM):

```sql
CREATE TABLE image_history (
    service TEXT,
    digest TEXT,
    pulled_at TIMESTAMP,
    is_current BOOLEAN
);
```

Rollback: queries previous digest → `docker pull {image}@{digest}` → restart.

---

## 11. Network & Caddy (`/api/network`)

### `GET /api/network` **[Changed]** no `jumpbox_ip` (#218); the mode is set through `PATCH /api/config/KOVATI_OS_MODE`.

```python
@router.get("/api/network")
async def get_network():
    wg_status = _get_wireguard_status()  # parse `wg show` output
    caddy_routes = _parse_caddyfile()
    return {
        "jumpbox_ip": os.getenv("JUMPBOX_IP"),
        "wireguard": wg_status,
        "caddy_running": _is_container_running("caddy"),
        "routes": caddy_routes,
        "interfaces": _get_network_interfaces(),  # ip addr show
        "mode": os.getenv("KOVATI_OS_MODE", "workstation")
    }
```

### `PATCH /api/network/routes/{service}` **[Not built]** no issue; routes are read-only (#171).

Rewrites the Caddyfile entry for a service and sends `docker exec caddy caddy reload`.

---

## 12. Activity Log (`/api/activity`)

In-memory deque (last 100 events). Persisted to SQLite on write. **[Changed]** persisted to a JSONL file (`ACTIVITY_LOG_PATH`), not SQLite (`loadout-manager/api/activity.py`).

```python
activity_log = deque(maxlen=100)

def log_event(event_type: str, detail: str):
    event = {"ts": time.time(), "type": event_type, "detail": detail}
    activity_log.appendleft(event)
    db_insert_event(event)

# Called from: activate(), stop(), training/start, training/stop, backup/run, stack/update
```

`GET /api/activity` returns the last 10 (configurable with `?n=` param). **[Built]**

---

## 13. Auth Middleware

### JWT / Session Validation **[Changed]** `loadout-manager/api/access.py`: API keys or Authentik headers from a trusted proxy only, when `LOADOUT_REQUIRE_AUTH=true` or in appliance mode; no JWT.

In workstation mode: No auth by default. Optional: enable API key check via `X-API-Key` header.

In appliance mode: Authentik forward-auth. The Caddy reverse proxy sends `X-Authentik-*` headers. The FastAPI middleware validates these:

```python
@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if APPLIANCE_MODE:
        user = request.headers.get("X-Authentik-Username")
        if not user and not request.url.path.startswith("/health"):
            return Response(status_code=401)
        request.state.user = user
        request.state.role = request.headers.get("X-Authentik-Groups", "user")
    return await call_next(request)
```

### Role Gating **[Changed]** admin is the `LOADOUT_ADMIN_GROUP` group or an admin-scoped key, checked whenever authentication is on, not only in appliance mode.

Settings panel destructive actions check role:

```python
def require_admin(request: Request):
    if APPLIANCE_MODE and request.state.role != "admin":
        raise HTTPException(status_code=403, detail="Admin role required")
```

Applied via FastAPI `Depends()` on sensitive routes.

---

## 14. CORS & Static Files

```python
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

app.add_middleware(CORSMiddleware,
    allow_origins=["*"],  # LAN tool — no cross-origin threat model
    allow_methods=["*"],
    allow_headers=["*"]
)

# Serve React build last (catch-all)
app.mount("/", StaticFiles(directory="static", html=True), name="static")
```

**[Changed]** CORS allows only the origins from `allowed_origins()` in `loadout-manager/api/access.py`, not `*`. **[Built]** the UI build is served by `loadout-manager/api/ui_files.py`.

React Router uses hash routing (`/#/...`) so all routes resolve to `index.html` without server-side config.

---

## 15. Error Handling

All API routes return consistent error envelopes:

```python
class APIError(BaseModel):
    error: str
    detail: str | None = None
    service: str | None = None

# FastAPI exception handler
@app.exception_handler(Exception)
async def generic_handler(request, exc):
    return JSONResponse(status_code=500,
        content={"error": type(exc).__name__, "detail": str(exc)})
```

**[Changed]** the envelope is `{"detail": {"message": ..., "errors": [...]}}` (`loadout-manager/api/errors.py`, #289, #361).

Docker-related errors (container not found, daemon unreachable) are caught and returned as `503 Service Unavailable` with a human-readable message — not raw Docker SDK stack traces.

---

## 16. Dependencies

```toml
# Additions to the Loadout Manager deps (now in loadout-manager/requirements.in)
[tool.poetry.dependencies]
fastapi = ">=0.111"
uvicorn = {extras = ["standard"]}
docker = ">=7.0"         # Docker SDK for Python
httpx = ">=0.27"         # Async HTTP for Prometheus/Langfuse/Ollama
minio = ">=7.2"          # MinIO S3 client
jinja2 = ">=3.1"         # Training config templating
pynvml = ">=11.5"        # Existing
python-multipart = ">=0.0.9"  # File uploads
```

**[Changed]** `loadout-manager/requirements.in` has these (with `nvidia-ml-py` for pynvml) plus psutil, huggingface_hub, boto3 and psycopg2.
