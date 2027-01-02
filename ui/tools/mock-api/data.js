// Response bodies for the mock API, shaped like the real loadout-manager answers.
// Each builder cites the backend route it copies (loadout-manager/api/*.py, main.py);
// when a route changes there, change it here: the page tests render these bodies.
// Plain data, no DOM and no framework, so both Vitest and the screenshot script use it.

export const RANGES = { '1h': [3600, 30], '4h': [14400, 60], '8h': [28800, 120], '12h': [43200, 180], '24h': [86400, 300] };

// ── profiles / status (main.py: /loadouts, /status, /loadouts/catalog) ──────

export const PROFILES = {
  'inference-4gpu': {
    description: 'Qwen3.8-27B on all 4 GPUs: coding + chat (default)',
    services: ['vllm-4gpu', 'vllm-embed', 'whisper'],
    exclusive_gpus: ['0', '1', '2', '3'],
    vram_required_gb: 88,
    compatible_with: [],
    incompatible_with: ['inference-pair-a', 'inference-pair-b', 'image-studio'],
    accent: 'cyan',
    nvlink_pairs: [[0, 3], [1, 2]],
    active: true,
    custom: false,
    model_warnings: [],
  },
  'inference-pair-a': {
    description: 'NVLink pair A [GPU0,GPU3]: 32B-40B models, fast',
    services: ['vllm-pair-a', 'vllm-embed'],
    exclusive_gpus: ['0', '3'],
    vram_required_gb: 44,
    compatible_with: [],
    incompatible_with: ['inference-4gpu'],
    accent: 'cyan',
    nvlink_pairs: [[0, 3]],
    active: false,
    custom: false,
    model_warnings: [],
  },
  'image-studio': {
    description: 'ComfyUI + InvokeAI on GPU 1 and 2',
    services: ['comfyui', 'invokeai'],
    exclusive_gpus: ['1', '2'],
    vram_required_gb: 44,
    compatible_with: [],
    incompatible_with: ['inference-4gpu'],
    accent: 'purple',
    nvlink_pairs: [],
    active: false,
    custom: false,
    model_warnings: [],
  },
  'my-coder-pair': {
    description: 'Custom: Huihui coder on pair B',
    services: ['vllm-huihui-coder'],
    exclusive_gpus: ['1', '2'],
    vram_required_gb: 44,
    compatible_with: [],
    incompatible_with: [],
    accent: 'amber',
    nvlink_pairs: [[1, 2]],
    active: false,
    custom: true,
    model_warnings: [],
    version: '5f0c1a9e2b7d4c31',
  },
};

export function loadouts() {
  return JSON.parse(JSON.stringify(PROFILES));
}

// main.py GET /schedule: days are Mon=0 (null: every day), times of run are Unix
// seconds. One entry per state: a switch that worked, one refused, one failed
// that also missed runs, one never run, and one that is off.
export function schedule({ now = Date.now() } = {}) {
  const ago = (hours) => now / 1000 - hours * 3600;
  return {
    schedule: [
      { id: 'sch-1', profile: 'inference-4gpu', time: '07:00', days: [0, 1, 2, 3, 4], enabled: true,
        last_status: 'fired', last_error: null, last_run: ago(5), last_due: '2026-11-27 07:00' },
      { id: 'sch-2', profile: 'image-studio', time: '19:30', days: [5, 6], enabled: true,
        last_status: 'failed', last_error: 'refused: switch already in progress', last_run: ago(30),
        last_due: '2026-11-22 19:30' },
      { id: 'sch-3', profile: 'my-coder-pair', time: '23:00', days: null, enabled: true,
        last_status: 'failed', last_error: "Switch to 'my-coder-pair' failed: vllm-huihui-coder did not "
          + "become healthy. 'inference-4gpu' is running again; see the loadout-manager log",
        last_run: ago(60), last_due: '2026-11-25 23:00', last_missed: ago(36), missed_count: 2 },
      { id: 'sch-4', profile: 'inference-pair-a', time: '12:15', days: [2], enabled: true },
      { id: 'sch-5', profile: 'old-experiment', time: '03:00', days: null, enabled: false },
    ],
    timezone: 'Europe/Berlin (UTC+01:00)',
  };
}

export const SCHEDULE_UNREADABLE = 'The switch schedule file cannot be read, so it is left as it is '
  + 'and no scheduled switch runs; see the loadout-manager log';

const GPU_ROWS = [
  { temp_c: 62, utilization_pct: 48, vram_used_gb: 17.3, power_w: 141, active_service: 'vllm-4gpu', bridge: 'Bridge A' },
  { temp_c: 86, utilization_pct: 99, vram_used_gb: 23.4, power_w: 229, active_service: 'vllm-4gpu', bridge: 'Bridge B' },
  { temp_c: 71, utilization_pct: 77, vram_used_gb: 20.1, power_w: 189, active_service: 'vllm-4gpu', bridge: 'Bridge B' },
  { temp_c: 38, utilization_pct: 0, vram_used_gb: 0.4, power_w: 22, active_service: null, bridge: 'Bridge A' },
];

export function status({ now = Date.now() } = {}) {
  return {
    active_profile: 'inference-4gpu',
    switching: false,
    last_switched: now / 1000 - 4000,
    running_services: ['vllm-4gpu', 'vllm-embed'],
    skipped_services: [],
    last_error: null,
    last_error_at: null,
    health: null,
    switch_interrupted: null,
    env_write_pending: null,
    state_not_saved: null,
    state_not_read: null,
    system_mode: 'workstation',
    gpu_telemetry: { available: true, error: null, unreadable: [] },
    gpus: GPU_ROWS.map((g, i) => ({
      index: i,
      name: 'NVIDIA RTX A5500',
      temp_c: g.temp_c,
      utilization_pct: g.utilization_pct,
      vram_used_gb: g.vram_used_gb,
      vram_total_gb: 24,
      vram_free_gb: Math.round((24 - g.vram_used_gb) * 10) / 10,
      power_w: g.power_w,
      power_limit_w: 230,
      bus_id: `0000:${i + 1}1:00.0`,
      nvlink_bridge: g.bridge,
      claimed_by_profile: i < 3 ? 'inference-4gpu' : null,
      active_service: g.active_service,
      service_type: g.active_service ? 'inference' : null,
    })),
  };
}

export function statusNoTelemetry() {
  return {
    active_profile: null,
    switching: false,
    last_switched: null,
    running_services: [],
    skipped_services: [],
    last_error: null,
    last_error_at: null,
    system_mode: 'workstation',
    gpu_telemetry: { available: false, error: 'nvmlInit: the NVIDIA driver and library versions do not match (NVMLError_LibRmVersionMismatch, NVML code 18); see the loadout-manager log', unreadable: [] },
    gpus: [],
  };
}

export function catalog() {
  const svc = (gpus) => ({ compose_file: 'compose.inference.yml', gpus });
  return {
    services: {
      'vllm-4gpu': svc(['0', '1', '2', '3']),
      'vllm-pair-a': svc(['0', '3']),
      'vllm-pair-b': svc(['1', '2']),
      'vllm-embed': svc(['1']),
      comfyui: { compose_file: 'compose.studio.yml', gpus: ['0'] },
      axolotl: { compose_file: 'compose.training.yml', gpus: ['0', '1'] },
    },
    gpu_count: 4,
    card_vram_gb: 24,
    accents: ['amber', 'cyan', 'purple'],
    skipped: [],
    notes: [],
  };
}

// ── services (api/services.py list_services) ────────────────────────────────

const SERVICE_ROWS = {
  'vllm-4gpu': ['running', 8002, 'vllm/vllm-openai:v0.11.0', 7200, 'compose.inference.yml', ['0', '1', '2', '3']],
  'vllm-embed': ['running', 8003, 'vllm/vllm-openai:v0.11.0', 7200, 'compose.inference.yml', ['1']],
  'vllm-pair-a': ['stopped', 8000, null, 0, 'compose.inference.yml', ['0', '3']],
  'vllm-pair-b': ['stopped', 8001, null, 0, 'compose.inference.yml', ['1', '2']],
  'open-webui': ['running', 3000, 'ghcr.io/open-webui/open-webui:v0.6.5', 86400, 'compose.chat.yml', []],
  comfyui: ['stopped', 8188, null, 0, 'compose.studio.yml', ['0']],
  axolotl: ['stopped', null, null, 0, 'compose.training.yml', ['0', '1']],
  'whisper-stt': ['running', 9099, 'fedirz/faster-whisper-server:0.5.0-cuda', 3600, 'compose.inference.yml', ['2']],
  'piper-tts': ['running', 5000, 'kovati/piper-openai:1.0', 3600, 'compose.voice.yml', []],
  'mcp-filesystem': ['running', 3100, 'kovati/mcp-filesystem:1.0', 3600, 'compose.agentic.yml', []],
  'mcp-relay': ['running', null, 'kovati/mcp-relay:1', 3600, 'compose.agentic.yml', []],
  'mcp-egress': ['running', null, 'kovati/mcp-egress:3', 3600, 'compose.agentic.yml', []],
  qdrant: ['running', 6333, 'qdrant/qdrant:v1.13.4', 86400, 'compose.storage.yml', []],
  minio: ['running', 9000, 'minio/minio:RELEASE.2025-01-20', 86400, 'compose.storage.yml', []],
  postgres: ['running', 5432, 'postgres:16', 86400, 'compose.storage.yml', []],
  prometheus: ['running', 9091, 'prom/prometheus:v3.15.0', 86400, 'compose.monitoring.yml', []],
  grafana: ['running', 3001, 'grafana/grafana:11.5.2', 86400, 'compose.monitoring.yml', []],
  authentik: ['running', 9100, 'ghcr.io/goauthentik/server:2025.10.1', 86400, 'compose.auth.yml', []],
  'authentik-worker': ['running', null, 'ghcr.io/goauthentik/server:2025.10.1', 86400, 'compose.auth.yml', []],
  'authentik-postgres': ['running', null, 'postgres:15.20-alpine', 86400, 'compose.auth.yml', []],
  'dify-web': ['running', 3010, 'langgenius/dify-web:1.20.0', 86400, 'compose.agentic.yml', []],
  'dify-api': ['running', 5001, 'langgenius/dify-api:1.20.0', 86400, 'compose.agentic.yml', []],
  'dify-worker': ['running', null, 'langgenius/dify-api:1.20.0', 86400, 'compose.agentic.yml', []],
  'dify-beat': ['running', null, 'langgenius/dify-api:1.20.0', 86400, 'compose.agentic.yml', []],
  'dify-plugin-daemon': ['running', null, 'langgenius/dify-plugin-daemon:0.6.15-local', 86400, 'compose.agentic.yml', []],
  'dify-sandbox': ['running', null, 'langgenius/dify-sandbox:0.2.15', 86400, 'compose.agentic.yml', []],
  'dify-ssrf-proxy': ['running', null, 'ubuntu/squid:7.2-26.04', 86400, 'compose.agentic.yml', []],
  'dify-db': ['running', null, 'postgres:15.20-alpine', 86400, 'compose.agentic.yml', []],
  'dify-redis': ['running', null, 'redis:7.4.12-alpine', 86400, 'compose.agentic.yml', []],
  openhands: ['running', 3003, 'ghcr.io/all-hands-ai/openhands:0.59', 86400, 'compose.codegen.yml', []],
  'label-studio': ['running', 8081, 'heartexlabs/label-studio:1.23.2', 86400, 'compose.training.yml', []],
  jupyterlab: ['stopped', 8888, 'quay.io/jupyter/pytorch-notebook:cuda12-pytorch-2.4.0', 0, 'compose.training.yml', ['0']],
  unsloth: ['stopped', 8501, null, 0, 'compose.training.yml', ['0', '3']],
  searxng: ['running', 8080, 'searxng/searxng:2026.11.28', 86400, 'compose.webui.yml', []],
  'piper-openai': ['running', 5000, 'python:3.12.16-slim', 3600, 'compose.voice.yml', []],
  alertmanager: ['running', 9093, 'prom/alertmanager:v0.35.1', 86400, 'compose.monitoring.yml', []],
  'dcgm-exporter': ['running', 9400, 'nvcr.io/nvidia/k8s/dcgm-exporter:3.3.6', 86400, 'compose.monitoring.yml', []],
  'node-exporter': ['running', null, 'prom/node-exporter:v1.13.1', 86400, 'compose.monitoring.yml', []],
  cadvisor: ['running', 8989, 'gcr.io/cadvisor/cadvisor:v0.55.1', 86400, 'compose.monitoring.yml', []],
  'loadout-manager': ['running', 8800, 'loadout-manager:latest', 86400, 'compose.loadout.yml', []],
};

// config.LOG_ONLY_SERVICES: status and logs, no start/stop (log_only_reason).
const DIFY = 'one container of Dify; starting or stopping it alone leaves Dify half up';
const MCP_GATEWAY = 'mcp-browser and mcp-fetch cannot be reached or load pages without it';
const MONITORING = 'monitoring and alerting depend on it';
const SIGN_IN = 'part of the sign-in every app is behind';
const LOG_ONLY = {
  'dify-web': DIFY, 'dify-api': DIFY, 'dify-worker': DIFY, 'dify-beat': DIFY,
  'dify-plugin-daemon': DIFY, 'dify-sandbox': DIFY, 'dify-ssrf-proxy': DIFY,
  'dify-db': DIFY, 'dify-redis': DIFY,
  'mcp-relay': MCP_GATEWAY, 'mcp-egress': MCP_GATEWAY,
  alertmanager: MONITORING, 'dcgm-exporter': MONITORING, 'node-exporter': MONITORING, cadvisor: MONITORING,
  'authentik-worker': SIGN_IN, 'authentik-postgres': SIGN_IN,
  'loadout-manager': 'it is the Loadout Manager, which serves this page',
};

// config.SERVICE_MAP where the container is not called like the UI's name.
const CONTAINER_NAMES = { 'whisper-stt': 'whisper', 'piper-tts': 'piper', redis: 'authentik-redis' };

// db_gate.REPORT_ONLY: restarted as they are, never recreated.
const DATABASES = new Set(['postgres', 'authentik-postgres', 'dify-db', 'qdrant']);

// GET /api/services: managed_by_loadout names the active loadout (status()) on
// the services its profile includes, null elsewhere (#705). Profiles list
// compose names; here whisper-stt matches through its container, whisper.
const ACTIVE = 'inference-4gpu';

export function services() {
  const members = new Set(PROFILES[ACTIVE].services);
  return Object.fromEntries(Object.entries(SERVICE_ROWS).map(([name, [st, port, image, up, file, gpus]]) => [
    name,
    {
      status: st, status_detail: null, port, image, uptime_seconds: up, compose_file: file, gpus,
      log_only_reason: LOG_ONLY[name] ?? null,
      disabled_reason: null,
      container: CONTAINER_NAMES[name] ?? name,
      gpu: gpus.length > 0,
      database: DATABASES.has(name),
      managed_by_loadout: members.has(name) || members.has(CONTAINER_NAMES[name]) ? ACTIVE : null,
    },
  ]));
}

export const activity = ({ now = Date.now() } = {}) => ({
  events: [
    { ts: now / 1000 - 300, type: 'loadout', detail: "user confirmed assistant-proposed switch to 'inference-4gpu'" },
    { ts: now / 1000 - 900, type: 'alert', detail: 'GPUHighTemperature firing (warning)' },
    { ts: now / 1000 - 5400, type: 'loadout', detail: "assistant created custom loadout 'my-coder-pair'" },
  ],
});

// ── live metrics (api/metrics.py) ───────────────────────────────────────────

export function metricsGpu() {
  const out = { available: true };
  GPU_ROWS.forEach((g, i) => {
    out[`GPU${i}`] = {
      vram_used_gb: g.vram_used_gb, vram_total_gb: 24, utilization: g.utilization_pct,
      temp: g.temp_c, power_w: g.power_w, power_limit_w: 230, active: g.utilization_pct > 5 || g.vram_used_gb > 2,
    };
  });
  return out;
}

export function metricsGpuNvmlDown() {
  const out = { available: false, error: 'nvmlInit: the NVIDIA driver and library versions do not match (NVMLError_LibRmVersionMismatch, NVML code 18); see the loadout-manager log' };
  for (let i = 0; i < 4; i++) {
    out[`GPU${i}`] = { vram_used_gb: null, vram_total_gb: null, utilization: null, temp: null, power_w: null, power_limit_w: null, active: false };
  }
  return out;
}

export const metricsSystem = () => ({
  uptime_seconds: 381234,
  cpu_load_pct: 34.7,
  cpu_cores: Array.from({ length: 16 }, (_, i) => Math.round(Math.abs(Math.sin(i * 1.7)) * 1000) / 10),
  ram_used_gb: 158.3,
  ram_total_gb: 251.6,
  vram_used_gb: 61.2,
  storage_used_tb: 5.2,
  storage_used_pct: 71.4,
});

const CONTAINERS = ['vllm-4gpu', 'open-webui', 'langfuse-web', 'postgres', 'qdrant', 'prometheus', 'grafana', 'caddy', 'loadout-manager'];
export const metricsContainers = () => ({
  available: true,
  containers: CONTAINERS.map((name, i) => ({
    name,
    memory_mb: Math.round((i === 0 ? 48211.3 : 9000 / (i + 1) + 40) * 10) / 10,
    cpu_percent: Math.round((i === 0 ? 312.4 : 40 / (i + 1)) * 10) / 10,
    restarts: i === 2 ? 4 : 0,
    oom_killed: i === 3,
  })),
});

// ── Prometheus history (api/metrics_history.py) ─────────────────────────────

function wave(i, n, base, amp, phase = 0) {
  return base + amp * Math.sin((i / n) * Math.PI * 4 + phase);
}

function series(range, now, fn, keys) {
  const [span, step] = RANGES[range];
  const end = Math.floor(now / 1000);
  const start = end - span;
  const n = span / step;
  const out = {};
  keys.forEach((key, k) => {
    const pts = [];
    for (let i = 0; i <= n; i++) {
      const frac = i / n;
      if (frac > 0.40 && frac < 0.47) continue; // an exporter restart leaves a gap
      pts.push([start + i * step, Math.round(fn(k, i, n) * 100) / 100]);
    }
    out[key] = pts;
  });
  return { start, end, step, series: out };
}

export function gpuHistory(range = '1h', now = Date.now()) {
  const gpus = ['0', '1', '2', '3'];
  const mk = (fn) => series(range, now, fn, gpus);
  const base = mk(() => 0);
  const metric = (label, unit, agg, fn, thresholds = []) => ({ label, unit, agg, thresholds, series: mk(fn).series, not_shown: [], error: null });
  return {
    available: true, range, step: base.step, start: base.start, end: base.end,
    metrics: {
      utilization: metric('Utilization', '%', 'avg', (g, i, n) => Math.max(0, Math.min(100, wave(i, n, 55 + g * 8, 35, g)))),
      vram_used: metric('VRAM used', 'GiB', 'max', (g, i, n) => Math.max(0, Math.min(24, wave(i, n, 17 + g, 4, g * 2)))),
      temperature: metric('Temperature', '°C', 'max', (g, i, n) => wave(i, n, 70 + g * 5, 9, g), [
        { value: 83, label: 'GPUHighTemperature 83 °C', severity: 'warning' },
        { value: 90, label: 'GPUCriticalTemperature 90 °C', severity: 'critical' },
      ]),
      power: metric('Power draw', 'W', 'avg', (g, i, n) => Math.max(20, Math.min(232, wave(i, n, 170 + g * 12, 60, g))),
        [{ value: 230, label: 'Power limit 230 W', severity: 'info' }]),
    },
  };
}

export function systemHistory(range = '1h', now = Date.now()) {
  const mk = (keys, fn) => series(range, now, fn, keys);
  const base = mk(['host'], () => 0);
  return {
    available: true, range, step: base.step, start: base.start, end: base.end,
    metrics: {
      cpu: { label: 'CPU', unit: '%', agg: 'avg', thresholds: [], series: mk(['host'], (k, i, n) => Math.max(1, wave(i, n, 30, 22))).series, not_shown: [], error: null },
      ram: {
        label: 'RAM', unit: '%', agg: 'max',
        thresholds: [{ value: 90, label: 'SystemMemoryLow (under 10% available)', severity: 'warning' }],
        series: mk(['host'], (k, i, n) => wave(i, n, 62, 8, 1)).series, not_shown: [], error: null,
      },
      storage: {
        label: 'Storage', unit: '%', agg: 'max',
        thresholds: [{ value: 90, label: 'FilesystemCritical 90%', severity: 'critical' }],
        series: mk(['/', '/data', '/var/lib/docker'], (k, i, n) => [41.2, 71 + (i / n) * 3, 55.5][k]).series, not_shown: [], error: null,
      },
    },
  };
}

// ── alerts (api/alerts.py, api/notify.py) ───────────────────────────────────

export const alerts = () => [
  { name: 'GPUHighTemperature', severity: 'warning', summary: 'GPU 1 temperature above 83C', description: 'GPU 1 has been above 83 °C for 5 minutes (currently 86 °C).', instance: 'dcgm-exporter:9400', starts_at: '2026-11-29T09:14:05Z', source: 'alertmanager' },
  { name: 'FilesystemCritical', severity: 'critical', summary: 'Filesystem above 90%', description: '/data is 91% full', instance: 'node-exporter:9100', starts_at: '2026-11-29T07:02:41Z', source: 'alertmanager' },
  { name: 'ContainerRestarting', severity: 'info', summary: 'langfuse-worker restarted', description: 'langfuse-worker restarted 3 times in 15 minutes', instance: 'cadvisor:8080', starts_at: '2026-11-29T10:40:00Z', source: 'alertmanager' },
];

export const alertHistory = () => ({
  alerts: [
    { id: 'fp1:2026-11-28T21:10:00Z', fingerprint: 'fp1', name: 'GPUHighTemperature', severity: 'warning', component: 'gpu', instance: 'dcgm-exporter:9400', summary: 'GPU 1 hot', description: 'GPU 1 above 83 °C', status: 'resolved', fired_at: '2026-11-28T21:10:00Z', resolved_at: '2026-11-28T21:32:00Z', duration: 1320, receiver: 'loadout-manager', generator_url: '', last_seen: '2026-11-28T21:32:00Z' },
    { id: 'fp2:2026-11-29T07:02:41Z', fingerprint: 'fp2', name: 'FilesystemCritical', severity: 'critical', component: 'storage', instance: 'node-exporter:9100', summary: 'fs', description: '/data is 91% full', status: 'firing', fired_at: '2026-11-29T07:02:41Z', resolved_at: null, duration: null, receiver: 'loadout-manager', generator_url: '', last_seen: '2026-11-29T10:00:00Z' },
  ],
});

export const alertChannels = () => ({
  min_severity: 'warning',
  send_resolved: true,
  channels: {
    webhook: { enabled: true, error: null, last_result: { ok: true, at: '2026-11-29T08:00:00Z', error: null }, host: 'hooks.example.org', scheme: 'https', auth: 'bearer', format: 'json' },
    email: { enabled: false, error: null, last_result: null },
  },
});

export const alertChannelsNone = () => ({
  min_severity: 'warning',
  send_resolved: false,
  channels: { webhook: { enabled: false, error: null, last_result: null }, email: { enabled: false, error: null, last_result: null } },
});

export const alertChannelsTest = () => ({
  results: { webhook: { ok: true, at: '2026-11-29T11:00:00Z', error: null } },
});

// GET /api/traces pages its answer: `page` and `limit` (1-500, default 50; out of
// range is a 422 from refusals.js), `total` the count of every page.
// Each trace with the fields GET /api/public/traces of Langfuse 2.95.11 sends
// (its API definition and query), which GET /api/traces passes on: no model or
// status, `name` may be null, `scores` are score ids. Check them on a Langfuse
// upgrade (loadout-manager/tests/test_ui_api_shapes.py fails until then).
const TRACE_LIST = [
  { name: 'chat-completion', scores: ['sc-1'] },
  { name: 'chat-completion', scores: [] },
  { name: null, scores: [] },
  { name: 'rag-answer', scores: ['sc-2', 'sc-3', 'sc-4'] },
].map(({ name, scores }, i) => ({
  id: `tr-${1000 + i}`,
  externalId: null,
  timestamp: `2026-11-29T10:${10 + i}:00Z`,
  name,
  input: 'Summarise the attached changelog in three bullet points.',
  output: 'Here are the three main points: ...',
  metadata: { user: 'kasem', session: `s-${i}` },
  sessionId: `s-${i}`,
  userId: 'kasem',
  release: null,
  version: null,
  tags: [],
  public: false,
  bookmarked: false,
  projectId: 'workstation',
  createdAt: `2026-11-29T10:${10 + i}:00Z`,
  updatedAt: `2026-11-29T10:${10 + i}:00Z`,
  htmlPath: `/project/workstation/traces/tr-${1000 + i}`,
  latency: 1.2 + i * 0.7,
  totalCost: 0,
  observations: [`obs-${i}`],
  scores,
}));

export const traces = (query = new URLSearchParams()) => {
  const page = Number(query.get('page') || 1);
  const limit = Number(query.get('limit') || 50);
  const shown = TRACE_LIST.slice((page - 1) * limit, page * limit);
  return {
    available: true,
    traces: shown,
    count: shown.length,
    total: TRACE_LIST.length,
    total_is_lower_bound: false,
    searched_only_newest: null,
    page,
    filters: {},
  };
};

export const logLines = () => ({
  logs: Array.from({ length: 20 }, (_, i) =>
    `2026-11-29T10:${String(i).padStart(2, '0')}:00.000000000Z ${['INFO', 'INFO', 'WARNING', 'ERROR', 'DEBUG'][i % 5]} vllm.engine: step ${i} processed batch size=8`),
});

// ── API keys, MCP, network (api/keys.py, api/mcp.py, api/network.py) ────────

export const keys = () => ({
  keys: [
    { name: 'laptop-kasem', created: '2026-11-01T09:00:00Z', last_used: '2026-11-28T18:22:00Z', scope: 'admin', access: 'admin', prefix: 'kov_Ab12...' },
    { name: 'ci-readonly', created: '2026-11-10T12:00:00Z', last_used: null, scope: 'read-only', access: 'read-only', prefix: 'kov_Cd34...' },
    { name: 'legacy', created: '2026-10-01T12:00:00Z', last_used: null, scope: null, access: 'admin', prefix: 'kov_Ef56...' },
  ],
  count: 3,
});

export const generatedKey = (name, scope) => ({
  name, key: 'kov_MockGeneratedKey_0123456789abcdef', created: '2026-11-29T11:00:00Z', scope: scope || null,
  access: !scope || scope === 'admin' ? 'admin' : 'read-only',
});

export const mcpServers = () => ({
  servers: [
    { name: 'filesystem', port: 3100, url: 'http://mcp-filesystem:3100/mcp', status: 'up', capabilities: ['tools'], error: null, server_info: { name: 'filesystem', version: '1.0' }, description: 'Read-only access to /data' },
    { name: 'browser', port: 3101, url: 'http://mcp-browser:3101/mcp', status: 'down', capabilities: [], error: 'Connection refused: container not running', description: 'Playwright headless Chromium browser automation' },
    { name: 'code-exec', port: 3102, url: 'http://mcp-code-exec:3102/mcp', status: 'up', capabilities: ['tools'], error: null, description: 'Sandboxed Python execution' },
    { name: 'fetch', port: 3103, url: 'http://mcp-fetch:3103/mcp', status: 'error', capabilities: [], error: 'HTTP 401: the server rejected MCP_AUTH_TOKEN', description: 'HTTP fetch as markdown' },
  ],
  summary: { total: 4, up: 2, down: 2 },
});

export const mcpTest = (name) => ({
  name, port: 3100, url: `http://mcp-${name}:3100/mcp`, status: 'up', capabilities: ['tools'], error: null,
  tools: [{ name: 'read_file', description: 'Read a file' }],
});

export const network = () => ({
  wireguard_connected: null,
  wireguard_peers: null,
  wireguard_reason: 'wg is not available in this container',
  caddy_running: true,
  caddy_status: 'running',
  caddy_reason: null,
  routes: [
    { hosts: ['ai.local'], path: '/grafana/*', action: 'proxy', upstreams: ['grafana:3000'], auth: 'forward_auth' },
    { hosts: ['ai.local'], path: '/loadout/*', action: 'proxy', upstreams: ['loadout-manager:8800'], auth: null },
    { hosts: ['webui.ai.local'], path: '/*', action: 'proxy', upstreams: ['open-webui:8080'], auth: 'forward_auth' },
  ],
  routes_available: true,
  routes_reason: null,
  interfaces: {
    available: true, scope: 'container',
    items: [{ name: 'eth0', ip: '172.20.0.5', ips: ['172.20.0.5'], is_up: true, speed_mbps: 10000 }],
  },
  mode: 'workstation',
});

export const networkNoCaddy = () => ({
  ...network(),
  caddy_running: false, caddy_status: 'exited', routes: [], routes_available: false, routes_reason: 'caddy is not running',
});

// ── resources (api/models.py, api/storage.py, api/vectors.py) ───────────────

// api/models.py _not_mounted_message, for a model outside the vLLM model directory
export const NOT_MOUNTED = 'vLLM cannot load this model: the vLLM containers mount only /data/models/vllm. '
  + 'Remove the link to it first, if there is one (a registered model is a link), '
  + 'then move the model folder under /data/models/vllm and load it';

export const vllmLocal = () => ({
  models: [
    { name: 'qwen3.8-27b', size_gb: 54.2, registered_from: null, warning: null },
    { name: 'huihui-qwen3-coder', size_gb: 61.7, registered_from: null, warning: null },
    { name: 'run-6-final', size_gb: 3.1, registered_from: '/data/checkpoints/run-6/final', warning: NOT_MOUNTED },
  ],
  slots: { 'pair-a': 'qwen3.8-27b', 'pair-b': null, '4gpu': 'qwen3.8-27b' },
  incomplete: [],
  incomplete_downloads: [],
  not_ready: [],
  skipped: [],
});

export const localModels = () => ({
  roots: ['/data/models', '/data/checkpoints'],
  models: [
    { name: 'vllm-qwen3.8-27b', path: '/data/models/vllm/qwen3.8-27b', root: '/data/models', format: 'hf', size_gb: 54.2, registerable: true, registered_as: 'qwen3.8-27b', warning: null },
    { name: 'run-6-final', path: '/data/checkpoints/run-6/final', root: '/data/checkpoints', format: 'hf', size_gb: 3.1, registerable: true, registered_as: 'run-6-final', warning: NOT_MOUNTED },
    { name: 'run-7-final', path: '/data/checkpoints/run-7/final', root: '/data/checkpoints', format: 'hf', size_gb: 3.1, registerable: true, registered_as: null, warning: NOT_MOUNTED },
  ],
  skipped: [],
});

export const hfSearch = (q) => ({
  query: q, task: null, count: 1,
  results: [{ id: 'Qwen/Qwen3-8B', repo_id: 'Qwen/Qwen3-8B', downloads: 123456, likes: 900, pipeline_tag: 'text-generation', tags: ['safetensors'], lastModified: '2026-10-01T00:00:00Z', gated: false, gguf: false, suggested_name: 'qwen3-8b' }],
});

export const storageSummary = () => ({
  partitions: [
    { device: '/dev/nvme0n1p2', mountpoint: '/', fstype: 'ext4', total_human: '1.8 TiB', used_human: '740.0 GiB', free_human: '1.0 TiB', percent: 41.2 },
    { device: '/dev/sda1', mountpoint: '/data', fstype: 'ext4', total_human: '7.3 TiB', used_human: '5.2 TiB', free_human: '2.1 TiB', percent: 71.4 },
  ],
  collections: {
    minio: [{ name: 'datasets', object_count: 12, size_bytes: 4294967296, size_human: '4.0 GiB', created: '2026-09-01T00:00:00+00:00', mountpoint: '/data' }],
    qdrant: [{ name: 'docs', points_count: 18234, vectors_config: { size: 768, distance: 'Cosine' }, size_bytes: 0, size_human: '—', mountpoint: '/data' }],
    postgres: [{ name: 'postgres', size_bytes: 8388608, size_human: '8.0 MiB', mountpoint: '/data' }],
    filesystem: [{ name: 'models', path: '/data/models', size_bytes: 1.2e11, size_human: '111.8 GiB', mountpoint: '/data' }],
  },
});

export const storageDetail = (type, name) => ({
  type, name,
  hardware: { device: '/dev/sda1', mountpoint: '/data', fstype: 'ext4', total_human: '7.3 TiB', used_human: '5.2 TiB', free_human: '2.1 TiB', percent: 71.4 },
  items: [{ name: 'train.jsonl', size_human: '1.2 GiB', size_bytes: 1288490188, last_modified: '2026-11-20T10:00:00+00:00' }],
  meta: { object_count: 1, total_size_bytes: 1288490188, total_size_human: '1.2 GiB' },
});

// api/vectors.py normalises Qdrant's answer: count (points) and dimension (vector size)
// are null when the collection's info could not be read.
export const vectorCollections = () => ({
  collections: [
    { name: 'docs', count: 18234, dimension: 768 },
    { name: 'code', count: null, dimension: null },
  ],
});

// api/backup.py: MANIFEST-derived runs; the second one ran with skips.
export const backupHistory = () => ({
  backups: [
    { id: '20261129-060000', date: '2026-11-29 06:00', size: '12.3 GiB', size_bytes: 13207024435, files: 14, status: 'success', failed: [], skipped: ['langfuse-clickhouse (container not running)', 'dify volumes (not present)'], path: '/data/backups/20261129-060000', restorable: false },
    { id: '20261128-060000', date: '2026-11-28 06:00', size: '12.1 GiB', size_bytes: 12992276275, files: 16, status: 'success', failed: [], skipped: [], path: '/data/backups/20261128-060000', restorable: false },
    { id: '20261127-060000', date: '2026-11-27 06:00', size: '1.0 MiB', size_bytes: 1048576, files: 2, status: 'fail', failed: ['postgres dump'], skipped: [], path: '/data/backups/20261127-060000', restorable: false },
  ],
});

export const backupConfig = () => ({
  timer: 'active', timer_enabled: 'enabled', schedule: '*-*-* 06:00:00',
  schedule_source: 'systemd ai-workstation-backup.timer (scripts/install-backup-timer.sh), read with systemctl',
  schedule_editable: false, destination: '/data/backups',
  last_backup: { date: '2026-11-29 06:00', size: '12.3 GiB', status: 'success', failed: [], skipped: ['langfuse-clickhouse (container not running)', 'dify volumes (not present)'] },
  health: backupHealth(),
});

// api/backup.py health(): what is wrong with the backups, if anything.
export const backupHealth = (over = {}) => ({
  data_available: true, last_run_status: 'success', last_run_age_seconds: 7200,
  last_success_age_seconds: 7200, failed: false, overdue: false, overdue_after_seconds: 93600,
  unreadable_runs: 0,
  ...over,
});

export const backupConfigNoTimer = () => ({
  timer: 'unknown', schedule: null,
  schedule_source: 'unknown: the host\'s systemd is not visible from this container.',
  schedule_editable: false, destination: '/data/backups', last_backup: null,
  health: backupHealth({
    data_available: false, last_run_status: null, last_run_age_seconds: null, last_success_age_seconds: null,
  }),
});

// ── settings (api/secrets.py, api/config.py, api/stack.py, api/auth.py) ─────

export const secrets = () => ({
  secrets: [
    { key: 'LANGFUSE_DB_PASSWORD', last_rotated: '2026-07-14T09:30:00Z', rotation_record: 'recorded', all_services_recreated: true, affects: ['langfuse'], rotatable: true, note: null },
    { key: 'MCP_AUTH_TOKEN', last_rotated: '2026-07-10T16:05:00Z', rotation_record: 'recorded', all_services_recreated: false, affects: ['mcp-fetch', 'mcp-code-exec', 'mcp-filesystem', 'mcp-browser', 'open-webui'], rotatable: true, note: null },
    { key: 'GF_ADMIN_PASSWORD', last_rotated: null, rotation_record: 'not_recorded', all_services_recreated: null, affects: [], rotatable: false, note: 'Grafana applies this only on first start; change the password in Grafana (grafana cli admin reset-admin-password) instead.' },
  ],
});

export const config = () => ({
  config: [
    { key: 'HF_TOKEN', category: 'Models', description: 'Hugging Face access token', sensitive: true, value_set: true, current_value: '••••••', affects: ['vllm-4gpu'] },
    { key: 'WORKSTATION_HOST', category: 'Network', description: 'Browser-facing host name', sensitive: false, value_set: true, current_value: 'ai.local', affects: [] },
    { key: 'LANGFUSE_PUBLIC_KEY', category: 'Observability', description: 'Langfuse public key', sensitive: false, value_set: false, current_value: '', affects: ['loadout-manager'] },
  ],
});

export const stackImages = () => ({
  images: [
    { service: 'vllm-4gpu', image: 'vllm/vllm-openai:v0.11.0', digest: 'sha256:aaaaaaaaaaaa1111', previous_digest: null },
    { service: 'prometheus', image: 'prom/prometheus:v3.15.0', digest: 'sha256:bbbbbbbbbbbb2222', previous_digest: 'sha256:cccccccccccc3333' },
  ],
});

export const authStatus = () => ({ running: true, port: 9100 });

// ── admin (api/admin.py) ────────────────────────────────────────────────────

export const adminStatus = () => ({ authentik: 'ready', url: 'https://auth.ai.local', token_configured: true });
export const adminStatusNoToken = () => ({
  authentik: 'token_not_configured', message: 'AUTHENTIK_TOKEN is not set', url: 'https://auth.ai.local',
});
export const adminUsers = () => ({
  users: [
    { pk: 1, username: 'kasem', name: 'Kasem', email: 'kasem@example.org', type: 'internal', is_active: true, is_superuser: true, last_login: '2026-11-29T08:00:00Z', group_names: ['authentik Admins'] },
    { pk: 2, username: 'guest', name: 'Guest', email: 'guest@example.org', type: 'internal', is_active: true, is_superuser: false, last_login: null, group_names: [] },
  ],
  count: 2,
});
export const adminGroups = () => ({
  groups: [{ pk: 'g1', name: 'authentik Admins', is_superuser: true, parent_name: null }, { pk: 'g2', name: 'users', is_superuser: false, parent_name: null }],
  count: 2,
});
export const adminApps = () => ({
  available: true, count: 1,
  applications: [{ name: 'Grafana', slug: 'grafana', provider: 'Grafana OAuth', client_id: 'abc123', redirect_uris: ['https://ai.local/grafana/login/generic_oauth'] }],
});
export const adminPolicies = () => ({
  available: true,
  source: 'loadout-manager configuration (LOADOUT_REQUIRE_AUTH, KOVATI_OS_MODE, LOADOUT_TRUSTED_PROXIES)',
  policies: {
    require_auth: true, require_auth_source: 'env', trusted_proxies: ['172.20.0.0/16'], identity_header: 'X-Authentik-Username',
    open_without_credentials: ['/health', '/api/version'], writes_protected: ['DELETE', 'PATCH', 'POST', 'PUT'], admin_only_prefixes: ['/api/admin', '/api/keys'],
  },
  not_reported: 'Password rules, MFA and session lifetime are configured in Authentik.',
});
export const adminLogs = () => ({
  available: true, total: 2,
  logs: [
    { timestamp: '2026-11-29T08:00:00Z', user: 'kasem', event: 'login', ip: '10.8.0.2', application: null },
    { timestamp: '2026-11-29T07:59:00Z', user: 'guest', event: 'login_failed', ip: '10.8.0.9', application: null },
  ],
});
// The 503 message of the Authentik views without a token (api/admin.py _NO_TOKEN).
export const NO_TOKEN = 'AUTHENTIK_TOKEN is not configured (set it under Settings)';

// ── operations (api/operations.py) ──────────────────────────────────────────

export const opsHealth = () => ({
  status: 'healthy', reasons: [], timestamp: '2026-11-29T11:00:00Z', uptime_seconds: 381234,
  disk_path: '/data', disk_total_gb: 7300, disk_used_gb: 5200, disk_percent: 71.2,
});
export const opsHealthDegraded = () => ({
  status: 'degraded', reasons: ['Docker daemon unavailable: cannot connect to Docker: permission denied (see the loadout-manager log)'], timestamp: '2026-11-29T11:00:00Z',
  uptime_seconds: null, disk_path: null, disk_total_gb: null, disk_used_gb: null, disk_percent: null,
});
export const opsServices = () => ({
  available: true, total: 3, running: 2, timestamp: '2026-11-29T11:00:00Z',
  services: [
    { name: 'loadout-manager', container: 'loadout-manager', compose_file: 'compose.loadout.yml', port: 8800, ports: [8800], profiles: [], gpu: false, status: 'running' },
    { name: 'caddy', container: 'caddy', compose_file: 'compose.security.yml', port: 443, ports: [443], profiles: [], gpu: false, status: 'running', health: 'healthy' },
    { name: 'vllm-pair-a', container: 'vllm-pair-a', compose_file: 'compose.inference.yml', port: 8000, ports: [8000], profiles: ['pair-a'], gpu: true, status: 'not_deployed' },
  ],
});
// The 503 message when Docker cannot be queried (api/errors.py DOCKER_UNAVAILABLE).
export const DOCKER_UNAVAILABLE = 'Docker cannot be queried; see the loadout-manager log';
export const opsDiagnostics = () => ({
  overall: 'pass', timestamp: '2026-11-29T11:00:00Z',
  diagnostics: [
    { check: 'GPU Memory', status: 'pass', detail: '4 GPU(s) visible, 96.0 GB VRAM total, 61.2 GB in use' },
    { check: 'Docker Daemon', status: 'pass', detail: 'Version 27.3.1' },
    { check: 'Storage Capacity', status: 'unknown', detail: 'cannot read /data: PermissionError (see the loadout-manager log)' },
  ],
});
export const opsRunbook = () => ({
  runbook: [
    { section: 'Startup Sequence', steps: ['SSH into the workstation: ssh <user>@ai.local', 'Verify the Docker daemon: docker ps'] },
    { section: 'Troubleshooting', steps: ['Service will not start: docker logs <container> and df -h /data'] },
  ],
  generated_from: ['loadout-manager/profiles.yaml', 'docker/compose.*.yml'],
});
export const opsLogs = (service = 'loadout-manager') => ({
  service, container: service, available: true, total: 2,
  logs: [
    { timestamp: '2026-11-29T10:59:00.000Z', level: 'INFO', message: 'GET /status 200' },
    { timestamp: '2026-11-29T10:58:00.000Z', level: 'ERROR', message: 'Prometheus unreachable' },
  ],
});

// ── voice (api/voice.py) ────────────────────────────────────────────────────

export const voiceStatus = () => ({ whisper: 'ready', piper: 'ready' });
export const voiceNotReady = () => ({
  detail: { message: 'Voice services not ready', whisper: 'error: ConnectError', piper: 'ready' },
});
export const voiceVoices = () => ({
  'en_US-lessac-high': { languages: ['en_US'], description: 'Lessac (high)' },
  'en_GB-alan-medium': { languages: ['en_GB'], description: 'Alan' },
});
export const voiceModels = () => ({ default: 'whisper-1', loaded: ['Systran/faster-whisper-large-v3'] });

// ── loadout assistant (main.py /api/assistant/*) ────────────────────────────

// The saved configs and their routes are stateful: see assistant.js.
export const assistantDiscover = () => ({
  servers: [{ service: 'vllm-4gpu', base_url: 'http://vllm-4gpu:8000/v1', reachable: true, models: ['qwen3.8-27b'] }],
});
export const assistantChat = () => ({
  reply: 'I can switch to inference-pair-a. Please confirm.',
  actions: [],
  proposals: [{ id: 'prop-1', action: 'activate', name: 'inference-pair-a', summary: "Switch to loadout 'inference-pair-a' (stops inference-4gpu first)", expires_in_s: 300 }],
  model: 'qwen3.8-27b',
  self: { service: 'vllm-4gpu' },
});

// ── training (api/training.py) ──────────────────────────────────────────────

export const trainingStatus = () => ({
  available: false, status: 'unknown', active: null,
  reason: 'Training jobs are not tracked by this API; see containers for what Docker reports',
  containers: { axolotl: 'not_deployed', kohya: 'not_deployed', unsloth: 'not_deployed' },
});

// ── setup wizard (api/setup.py) ─────────────────────────────────────────────

export const setupProbe = () => ({
  cpu: { model: 'AMD Ryzen Threadripper 3970X', cores: 32, threads: 64, ram_gb: 251.6 },
  gpus: [0, 1, 2, 3].map((index) => ({ index, name: 'NVIDIA GeForce RTX 3090', vram_gb: 24 })),
  nvlink_pairs: [[0, 3], [1, 2]],
  total_vram_gb: 96,
  storage: { data_path: '/data', total_gb: 6800, free_gb: 1950 },
});
export const setupRecommend = () => ({ recommended: 'inference-4gpu', reason: '4 GPU(s), NVLink, 96GiB VRAM', missing_gpus: {}, short_memory: {} });
export const setupSecrets = () => ({
  keys: ['LANGFUSE_DB_PASSWORD'], secrets: { LANGFUSE_DB_PASSWORD: 'mock-generated-secret' }, kept: ['MINIO_ROOT_PASSWORD'], file: '/compose/.env',
});

export const version = () => ({ version: '0.2.0', build: 'mock', commit: 'abc1234' });
