// The pages the smoke tests cover and what each must show in each situation.
// See pages.smoke.test.jsx for how the fields are used.
export const PAGES = [
  {
    id: 'Dashboard', route: '/dashboard', title: 'Dashboard',
    normal: [/GPU 0/, /GPU 3/, /ACTIVITY/i, /inference-4gpu/],
    unavailable: [/Telemetry unavailable/, /No active profile/],
    failed: [/API unreachable/, /Services unavailable/],
    gaps: {
      failed: 'the service grid stays on "Loading services…" when /api/services fails: the context keeps no error for it',
    },
  },
  {
    id: 'Loadout', route: '/loadout', title: 'Loadout',
    normal: [/Loadout assistant/, /inference-4gpu/, /inference-pair-a/, /my-coder-pair/, /custom/],
    unavailable: [/No profiles found/],
    failed: [/Failed to load profiles/],
  },
  {
    id: 'Tools', route: '/tools', title: 'Tools',
    normal: [/Service Catalog/, /Text Inference/, /vllm-4gpu/, /mcp-filesystem/],
    unavailable: [/No services in this group/],
    failed: [/Unavailable: /],
    gaps: {
      failed: 'every group says "No services in this group" when /api/services fails; nothing says the list could not be read',
    },
  },
  {
    id: 'Training', route: '/training', title: 'Training',
    normal: [/Choose a Training Workflow/],
    unavailable: [/Choose a Training Workflow/],
    failed: [/Choose a Training Workflow/],
  },
  {
    id: 'Resources (models)', route: '/resources', title: 'Resources',
    normal: [/Resources/, /Models/, /Datasets/, /Checkpoints/, /qwen3\.8-27b/, /huihui-qwen3-coder/],
    unavailable: [/No models yet/],
    failed: [/Unavailable: /],
    gaps: {
      failed: 'the vLLM models table says "No models yet" when /api/models/vllm/local fails (the helper returns an empty list)',
    },
  },
  {
    id: 'Resources (storage)', route: '/resources?tab=storage', title: 'Resources',
    normal: [/Backup History/, /completed with 2 skipped/, /nvme0n1p2/, /MinIO/],
    unavailable: [/No MinIO collections found|No backups/],
    failed: [/Unavailable: /],
    gaps: {
      failed: 'the Storage tab renders nothing for a failed /api/storage/summary: no message, no partitions',
    },
  },
  {
    id: 'Resources (datasets)', route: '/resources?tab=datasets', title: 'Resources',
    normal: [/Datasets/],
    unavailable: [/Datasets/],
    failed: [/Unavailable: /],
    // The tab asks for GET /api/storage/buckets/training; the backend only has
    // GET /api/storage/buckets (a list of MinIO buckets).
    unmocked: ['GET /api/storage/buckets/training'],
    gaps: { failed: 'it asks for an endpoint the backend does not have and shows an empty tab instead of an error' },
  },
  {
    id: 'Resources (checkpoints)', route: '/resources?tab=checkpoints', title: 'Resources',
    normal: [/Checkpoints/],
    unavailable: [/No checkpoints available/],
    failed: [/Unavailable: /],
    unmocked: ['GET /api/storage/buckets/checkpoints'],
    gaps: { failed: 'it asks for an endpoint the backend does not have; "No checkpoints available" is always what it says' },
  },
  {
    id: 'Resources (vectors)', route: '/resources?tab=vectors', title: 'Resources',
    normal: [/docs/, /code/],
    unavailable: [/No vector collections/],
    failed: [/Unavailable: /],
    gaps: {
      normal: 'getVectorCollections returns Qdrant\'s {result: {collections}}; the tab reads data.collections, so a working Qdrant looks empty',
      failed: 'a failed /api/vectors/collections is shown as "No vector collections"',
    },
  },
  {
    id: 'Expose', route: '/expose', title: 'Expose',
    normal: [/OpenAI-Compatible Endpoints/, /MCP Servers/, /API Keys/, /External Access/, /laptop-kasem/, /ai\.local/],
    unavailable: [/No API keys created/, /Unavailable: Caddy routes/],
    failed: [/Unavailable: API keys/, /Unavailable: endpoint status/, /Unavailable: MCP server status/],
  },
  {
    id: 'Voice', route: '/voice', title: 'Voice',
    normal: [/Voice Chat/, /STT: Ready/, /TTS: Ready/],
    unavailable: [/Voice Chat/, /Voice init failed: Status: 503/],
    failed: [/Voice init failed/],
  },
  {
    id: 'Monitor (overview)', route: '/monitor', title: 'Monitor',
    normal: [/Hotspots/, /Resource history/, /Monitors/, /Time range/, /GPU utilization/, /CPU load/],
    unavailable: [/Unavailable: GPU telemetry/, /Unavailable: gpu history/, /Unavailable: host history/, /Unavailable: container metrics/],
    failed: [/Unavailable: GPU telemetry/, /Unavailable: gpu history/, /Unavailable: container metrics/, /could not read \/api\/alerts/i],
  },
  {
    id: 'Monitor (alerts)', route: '/monitor/alerts', title: 'Monitor',
    normal: [/Active alerts/, /GPUHighTemperature/, /FilesystemCritical/, /Alert history/, /Alert channels/, /Webhook/, /Send test/],
    unavailable: [/Alert channels/, /Nothing to test: no channel is configured/],
    failed: [/could not read \/api\/alerts/i, /Unavailable: alert channels/, /Unavailable: alert history/],
  },
  {
    id: 'Monitor (logs)', route: '/monitor/logs', title: 'Monitor',
    normal: [/Log viewer/, /processed batch/, /Showing \d+ of \d+ lines/],
    unavailable: [/Log viewer/, /No log lines yet/],
    failed: [/Unavailable: axolotl logs/],
  },
  {
    id: 'Monitor (traces)', route: '/monitor/traces', title: 'Monitor',
    normal: [/LLM traces/i, /qwen3-32b/],
    unavailable: [/Traces unavailable: Langfuse API keys are not configured/],
    failed: [/Traces unavailable/],
  },
  {
    id: 'Operations', route: '/operations', title: 'Operations',
    normal: [/Operations & Maintenance/, /System Health/, /Healthy/],
    unavailable: [/Degraded/, /Docker daemon unavailable/],
    failed: [/Unavailable: system health/],
  },
  {
    id: 'Admin', route: '/admin', title: 'Admin',
    normal: [/Admin & Security/, /System Overview/, /Authentication Service/, /Ready/],
    unavailable: [/Token not configured/, /Unavailable: AUTHENTIK_TOKEN is not configured/],
    failed: [/● Unavailable/, /Unavailable: /],
  },
  {
    id: 'Settings', route: '/settings', title: 'Settings',
    normal: [/Secrets/, /POSTGRES_PASSWORD/, /Network/, /Stack Management/, /Backups/, /Platform Setup/, /Completed/, /HF_TOKEN/],
    unavailable: [/Unavailable: users/, /No secrets found/, /No images/, /Last backup:Never/, /Pending|Completed/],
    failed: [/Unavailable: network configuration/, /Unavailable: users/, /Unavailable: backup config/,
      /Unavailable: platform setup/, /Unavailable: Authentik status/, /Unavailable: configuration/, /Unavailable: image list/],
  },
  {
    id: 'Setup wizard', route: '/setup', title: null, shell: false,
    normal: [/Step 1: Hardware Detection/, /NVIDIA GeForce RTX 3090/, /Threadripper/],
    // setup/status says the wizard has not been run
    overrides: { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) },
    // (the mock's default status: the wizard has been run)
    unavailable: [/Setup already complete/],
    failed: [/Could not read the setup status/],
  },
  {
    id: 'Help', route: '/help', title: 'Help',
    normal: [/Common Tasks/, /Documentation/],
    unavailable: [/Common Tasks/],
    failed: [/Common Tasks/],
  },
];
