export const SERVICE_GROUPS = [
  {
    name: 'Text Inference',
    services: ['vllm-4gpu', 'vllm-embed', 'vllm-pair-a', 'vllm-pair-b', 'vllm-huihui', 'vllm-huihui-coder', 'vllm-huihui-fp8', 'vllm-huihui-coder-fp8'],
  },
  {
    name: 'Image Studio',
    services: ['comfyui', 'invokeai', 'rembg'],
  },
  {
    name: 'Training',
    services: ['kohya', 'axolotl', 'unsloth', 'label-studio', 'jupyterlab'],
  },
  {
    name: 'Agentic & Workflow',
    services: ['n8n', 'openhands', 'openhands-overseer', 'mcp-filesystem', 'mcp-browser', 'mcp-code-exec', 'mcp-fetch', 'mcp-relay', 'mcp-egress'],
  },
  {
    // One card per container, so that each one's log can be read. They are log-only.
    name: 'Dify',
    services: ['dify-web', 'dify-api', 'dify-worker', 'dify-beat', 'dify-plugin-daemon', 'dify-sandbox', 'dify-ssrf-proxy', 'dify-db', 'dify-redis'],
  },
  {
    name: 'Voice I/O',
    services: ['whisper-stt', 'piper-tts', 'piper-openai'],
  },
  {
    name: 'Chat UI',
    services: ['open-webui', 'searxng'],
  },
  {
    name: 'Storage & Vector',
    services: ['minio', 'qdrant', 'postgres', 'langfuse'],
  },
  {
    name: 'Observability',
    services: ['prometheus', 'grafana', 'alertmanager', 'dcgm-exporter', 'node-exporter', 'cadvisor'],
  },
  {
    name: 'Auth & Security',
    services: ['authentik', 'authentik-worker', 'authentik-postgres'],
  },
];

// The groups the Tools page shows for a GET /api/services answer: each group
// with only the services the backend reports, then "Other" for reported
// services no group names (redis, caddy, ...), so nothing reported is hidden.
// `count` is the number of services the groups hold, i.e. what is rendered (#287).
export function displayGroups(services) {
  const reported = services || {};
  const grouped = new Set(SERVICE_GROUPS.flatMap((g) => g.services));
  const other = Object.keys(reported).filter((n) => !grouped.has(n)).sort();
  const groups = other.length > 0 ? [...SERVICE_GROUPS, { name: 'Other', services: other }] : SERVICE_GROUPS;
  const count = groups.reduce((sum, g) => sum + g.services.filter((n) => reported[n]).length, 0);
  return { groups, count };
}

// Where the dashboard's "open" button goes. Apps behind Caddy use the Caddy URL: a path
// on https://ai.local (grafana, prometheus, n8n, jupyter, minio, label-studio) or the
// app's own hostname when it cannot run under a prefix (webui, dify, openhands, langfuse).
// Those are the only addresses that sit behind the single Authentik login, and several of
// the direct ports now redirect to them or have no usable page (see
// docs/runbooks/caddy-subpaths.md). They are fixed names, not {host}: the browser has to
// reach Caddy by a name the Caddy certificate covers. Everything Caddy does not serve keeps
// {host}:port (the registry holds one URL per service, so there is no fallback to a port
// for the apps below. If Caddy is down, most answer only on the workstation itself, at
// localhost:<port>).
// tests/serviceRegistry.test.mjs and loadout-manager/tests/test_caddyfile_routes.py keep
// this table and configs/caddy/Caddyfile.security in step.
// No entry = no Open button (ServiceCard): rembg, piper-tts, searxng, qdrant and postgres
// are bound to 127.0.0.1 since #257 and Caddy does not serve them, so a {host}:port link
// would be dead from a LAN browser (#304). The same holds for the vLLM servers and
// whisper-stt since #213 (APIs without a page; LAN clients use https://ai.local/v1).
export const SERVICE_URLS = {
  'comfyui': 'https://comfyui.ai.local/',          // own Caddy host; port 8188 is loopback only (#213)
  'invokeai': 'https://invokeai.ai.local/',          // own Caddy host; port 9090 is loopback only (#213)
  'kohya': 'https://kohya.ai.local/',                // own Caddy host; port 7860 is loopback only (#213)
  'axolotl': 'http://{host}:6006',
  'unsloth': 'https://unsloth.ai.local/',            // Unsloth Studio, own Caddy host; ports 8501/8889 are loopback only (#213)
  'label-studio': 'https://ai.local/label-studio/',   // HOST has a prefix; the direct port's pages link to it
  'jupyterlab': 'https://ai.local/jupyter/',          // base_url=/jupyter (direct: :8888/jupyter/)
  'n8n': 'https://ai.local/n8n/',                     // N8N_PATH=/n8n/ (direct: :5678)
  'dify-web': 'https://dify.ai.local/',               // cannot run under a prefix; own Caddy host
  'openhands': 'https://openhands.ai.local/',         // cannot run under a prefix; own Caddy host
  'open-webui': 'https://webui.ai.local/',            // cannot run under a prefix; own Caddy host
  'minio': 'https://ai.local/minio/',                 // the console; :9000 is the S3 API and Caddy does not proxy it
  'minio-console': 'https://ai.local/minio/',         // MINIO_BROWSER_REDIRECT_URL (direct: :9001)
  'langfuse': 'https://langfuse.ai.local/',           // NEXTAUTH_URL is that host; own Caddy host
  'prometheus': 'https://ai.local/prometheus/',       // external-url (direct: :9091/query)
  'grafana': 'https://ai.local/grafana/',             // root_url + serve_from_sub_path (direct: :3001 redirects here)
  'authentik': 'https://auth.ai.local/',              // login served over TLS (docs/runbooks/authentik-https.md)
};

// Opted out on this host (DISABLED_SERVICES in docker/.env: GET /api/services sets
// disabled_reason) and its container is not in use: off on purpose, not down. The
// Dashboard, the top bar and the Tools page show it as opted out, never as an error
// (#24: Label Studio). One still in use (running, restarting, paused, starting, ...)
// is shown as it is: update.sh still updates it, and it can be stopped.
const OFF_STATUSES = new Set(['stopped', 'exited', 'created', 'dead', 'error', 'not_deployed']);
export function isOptedOut(service) {
  return Boolean(service?.disabled_reason) && (!service.status || OFF_STATUSES.has(service.status));
}

export function getServiceUrl(serviceName) {
  const baseUrl = SERVICE_URLS[serviceName];
  if (!baseUrl) return null;
  return baseUrl.replace('{host}', window.location.hostname);
}

// Services the UI never offers a start/stop toggle for: the platform the rest
// depends on. (A service the backend refuses to start or stop says so itself with
// log_only_reason in GET /api/services; it needs no entry here.) Names are the backend's service keys (loadout-manager/config.py
// SERVICE_MAP); tests/test_ui_service_names.py checks they all exist there.
// Stopping authentik (or its postgres/redis, or caddy) locks the user out of
// every app behind Authentik, including the page that would start it again.
export const ALWAYS_ON_SERVICES = new Set([
  'authentik',
  'postgres',
  'redis',
  'caddy',
  'open-webui',
  'prometheus',
  'grafana',
]);

// Training containers without a toggle; a training loadout starts them. The
// Training page cannot (the API answers 501). Axolotl trains on container start
// and exits; Unsloth serves Studio, where the training is done.
export const BATCH_HINTS = {
  axolotl: 'No toggle: stop the active loadout, then activate training-lora-text. The run starts at once (AXOLOTL_CONFIG).',
  unsloth: 'No toggle: stop the active loadout, then activate training-unsloth and train in Unsloth Studio.',
};
// A literal: loadout-manager/tests/test_ui_service_names.py reads it.
export const BATCH_SERVICES = new Set(['axolotl', 'unsloth']);
