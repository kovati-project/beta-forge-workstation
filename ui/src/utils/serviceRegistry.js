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
    services: ['n8n', 'dify', 'openhands', 'mcp-filesystem', 'mcp-browser', 'mcp-code-exec', 'mcp-fetch'],
  },
  {
    name: 'Voice I/O',
    services: ['whisper-stt', 'piper-tts'],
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
    services: ['prometheus', 'grafana', 'dcgm-exporter', 'node-exporter', 'cadvisor'],
  },
  {
    name: 'Auth & Security',
    services: ['authentik'],
  },
];

export const SERVICE_URLS = {
  'vllm-pair-a': 'http://{host}:8000',
  'vllm-pair-b': 'http://{host}:8001',
  'vllm-4gpu': 'http://{host}:8002',
  'vllm-embed': 'http://{host}:8003',
  'vllm-huihui': 'http://{host}:8014',
  'vllm-huihui-coder': 'http://{host}:8015',
  'vllm-huihui-fp8': 'http://{host}:8004',
  'vllm-huihui-coder-fp8': 'http://{host}:8005',
  'comfyui': 'http://{host}:8188',
  'invokeai': 'http://{host}:9090',
  'rembg': 'http://{host}:5000',
  'kohya': 'http://{host}:7860',
  'axolotl': 'http://{host}:6006',
  'unsloth': 'http://{host}:8889',
  'label-studio': 'https://ai.local/label-studio/',   // HOST has a prefix; the direct port's pages link to it
  'jupyterlab': 'http://{host}:8888/jupyter/',   // base_url=/jupyter (served under it, / is a 404)
  'n8n': 'http://{host}:5678',
  'dify': 'http://{host}:80',
  'openhands': 'https://openhands.ai.local/',         // cannot run under a prefix; own Caddy host
  'whisper-stt': 'http://{host}:9099',
  'piper-tts': 'http://{host}:5000',
  'open-webui': 'http://{host}:3000',
  'searxng': 'http://{host}:8888',
  'minio': 'http://{host}:9000',
  'minio-console': 'http://{host}:9001',
  'qdrant': 'http://{host}:6333',
  'postgres': 'http://{host}:5432',
  'langfuse': 'https://langfuse.ai.local/',           // NEXTAUTH_URL is that host; own Caddy host
  'prometheus': 'http://{host}:9091/query',     // external-url has a prefix; the bare / redirects to it
  'grafana': 'http://{host}:3001',
  'authentik': 'http://{host}:9080',
};

export function getServiceUrl(serviceName) {
  const baseUrl = SERVICE_URLS[serviceName];
  if (!baseUrl) return null;
  return baseUrl.replace('{host}', window.location.hostname);
}
