// The pages the smoke tests cover and what each must show in each situation.
// See pages.smoke.test.jsx for how the fields are used.
export const PAGES = [
  {
    id: 'Dashboard', route: '/dashboard', title: 'Dashboard',
    normal: [/GPU 0/, /GPU 3/, /ACTIVITY/i, /inference-4gpu/],
    unavailable: [/Telemetry unavailable/, /No active loadout/],
    failed: [/⚠ (API unreachable|API error: |You may be signed out|The API refused the request as not signed in)/, /Unavailable: services/, /Telemetry unavailable/, /Unavailable: active loadout/],
  },
  {
    id: 'Loadout', route: '/loadout', title: 'Loadout',
    normal: [/Loadout assistant/, /inference-4gpu/, /inference-pair-a/, /my-coder-pair/, /custom/],
    unavailable: [/No loadouts found/],
    failed: [/Failed to load loadouts/],
  },
  {
    id: 'Tools', route: '/tools', title: 'Tools',
    normal: [/Service Catalog/, /Text Inference/, /vllm-4gpu/, /mcp-filesystem/],
    unavailable: [/Unavailable: services.*Docker cannot be queried/, /Services could not be loaded/],
    failed: [/Unavailable: services/, /Services could not be loaded/],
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
  },
  {
    id: 'Resources (storage)', route: '/resources?tab=storage', title: 'Resources',
    normal: [/Backup History/, /completed with 2 skipped/, /nvme0n1p2/, /MinIO/, /\*-\*-\* 06:00:00/, /systemd ai-workstation-backup\.timer/],
    unavailable: [/No MinIO collections found|No backups/, /Schedule:Unknown/],
    failed: [/Unavailable: storage summary/, /Unavailable: backup history/, /Schedule:Unavailable: /],
  },
  {
    id: 'Resources (datasets)', route: '/resources?tab=datasets', title: 'Resources',
    // The backend has no route that lists datasets (UI-1: only GET /api/storage/buckets,
    // the MinIO bucket list), so the tab says so in every situation and asks for nothing.
    normal: [/Datasets/, /Unavailable: dataset listing/, /Listing datasets is not available yet/],
    unavailable: [/Listing datasets is not available yet/],
    failed: [/Listing datasets is not available yet/],
  },
  {
    id: 'Resources (checkpoints)', route: '/resources?tab=checkpoints', title: 'Resources',
    // Same as the datasets tab: no backend route lists checkpoints yet (UI-1).
    normal: [/Checkpoints/, /Unavailable: checkpoint listing/, /Listing checkpoints is not available yet/],
    unavailable: [/Listing checkpoints is not available yet/],
    failed: [/Listing checkpoints is not available yet/],
  },
  {
    id: 'Resources (vectors)', route: '/resources?tab=vectors', title: 'Resources',
    normal: [/docs/, /18,234/, /768/, /code/],
    unavailable: [/No vector collections/],
    failed: [/Unavailable: vector collections/],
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
    unavailable: [/Voice Chat/, /Speech-to-text is not ready \(ConnectError\)/],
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
    failed: [/Unavailable: active alerts/, /Unavailable: alert channels/, /Unavailable: alert history/],
  },
  {
    id: 'Monitor (logs)', route: '/monitor/logs', title: 'Monitor',
    normal: [/Log viewer/, /processed batch/, /Showing \d+ of \d+ lines/],
    unavailable: [/Log viewer/, /No log lines yet/],
    failed: [/Unavailable: loadout-manager logs/],
  },
  {
    id: 'Monitor (traces)', route: '/monitor/traces', title: 'Monitor',
    normal: [/LLM traces/i, /1\.20s/],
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
    normal: [/Secrets/, /LANGFUSE_DB_PASSWORD/, /Network/, /Stack Management/, /Backups/, /Platform Setup/, /Completed/, /HF_TOKEN/, /managed in Admin › Users/],
    unavailable: [/No secrets found/, /No images/, /Last backup:Never/, /Pending|Completed/],
    failed: [/Unavailable: network configuration/, /Unavailable: backup config/,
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
  {
    id: 'Page not found', route: '/no-such-page', title: 'Page not found',
    normal: [/There is no page at this address/, /\/no-such-page/],
    unavailable: [/There is no page at this address/],
    failed: [/There is no page at this address/],
  },
];
