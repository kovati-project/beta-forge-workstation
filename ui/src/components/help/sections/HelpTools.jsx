import { Panel } from '../../Panel';
import { PRODUCT_NAME } from '../../../utils/productName';

export function HelpTools() {
  const groups = [
    {
      name: 'Text Inference',
      services: ['vLLM (pair-a, port 8000)', 'vLLM (pair-b, port 8001)', 'vLLM (4-GPU, port 8002)', 'vLLM embeddings (port 8003)'],
      desc: 'OpenAI-compatible LLM inference servers. The default 4-GPU server runs Qwen3.8-27B for chat, coding agents and autocomplete; the embeddings server feeds RAG and codebase search.',
    },
    {
      name: 'Image Studio',
      services: ['ComfyUI', 'InvokeAI', 'Rembg (background removal)'],
      desc: 'Diffusion model image generation. Requires the image-studio loadout to dedicate a GPU.',
    },
    {
      name: 'Training',
      services: ['Axolotl', 'Kohya SS', 'Unsloth', 'JupyterLab', 'Label Studio'],
      desc: 'Model fine-tuning and dataset tooling. Axolotl handles text LoRA; Kohya handles image LoRA. JupyterLab provides interactive notebook access. Axolotl and Unsloth have no toggle: they start when you activate their training loadout (Help → Training).',
    },
    {
      name: 'Agentic',
      services: ['n8n (workflow automation)', 'OpenHands (AI coding agent)', 'MCP servers (filesystem, browser, code-exec, fetch)'],
      desc: 'Orchestration and agent tooling. n8n allows building LLM-powered workflows without code.',
    },
    {
      name: 'Dify',
      services: ['Web', 'API', 'worker', 'beat', 'plugin daemon', 'sandbox', 'SSRF proxy', 'database', 'Redis'],
      desc: 'Low-code LLM apps. One card per container, so each log can be read; the cards are log-only. The Open button is on dify-web.',
    },
    {
      name: 'Voice I/O',
      services: ['Whisper STT (port 9099)', 'Piper TTS (port 5000, piper-openai)'],
      desc: 'Speech-to-text and text-to-speech. Both expose OpenAI-compatible /v1/audio endpoints.',
    },
    {
      name: 'Chat UI',
      services: ['Open WebUI', 'SearXNG (private search)'],
      desc: 'Open WebUI provides a ChatGPT-like frontend connecting to your local vLLM servers. SearXNG enables web search without telemetry.',
    },
    {
      name: 'Storage & Vector',
      services: ['MinIO (S3-compatible)', 'Qdrant (vector DB)', 'PostgreSQL', 'Langfuse (LLM tracing)'],
      desc: 'Data infrastructure. MinIO stores models, datasets, and checkpoints. Qdrant stores embeddings for RAG. Langfuse tracks inference telemetry.',
    },
    {
      name: 'Observability',
      services: ['Prometheus', 'Grafana', 'Alertmanager', 'DCGM (GPU metrics)', 'node-exporter (host metrics)', 'cAdvisor (container metrics)'],
      desc: 'Monitoring stack. Prometheus scrapes all services; Grafana provides dashboards. DCGM exports detailed GPU telemetry.',
    },
    {
      name: 'Auth & Security',
      services: ['Authentik (server, worker, database)'],
      desc: 'Identity provider. All external-facing services route auth through Authentik. Users and OAuth2 apps are managed in the Admin panel.',
    },
  ];

  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Tools</h2>
        <p className="help-section-subtitle">
          The Tools page is a service catalog for all 50+ Docker containers managed by {PRODUCT_NAME}. You can start, stop, and monitor individual services from here.
        </p>
      </div>

      <Panel title="Starting and Stopping Services">
        <ol className="help-steps">
          <li className="help-step">
            <span className="help-step-number">1</span>
            <div className="help-step-body">
              <strong className="help-step-title">Find the service</strong>
              Services are grouped by function. Scroll down or look for the group name (e.g., Text Inference, Agentic).
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">2</span>
            <div className="help-step-body">
              <strong className="help-step-title">Click Start or Stop</strong>
              Each service card has a toggle button. The UI optimistically updates the status immediately while the backend confirms the change.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">3</span>
            <div className="help-step-body">
              <strong className="help-step-title">Wait for status confirmation</strong>
              The status dot changes: amber = starting/stopping, green = running, gray = stopped. If it stays amber for more than 30 seconds, check Operations → Diagnostics.
            </div>
          </li>
        </ol>
        <div className="help-warn" style={{marginTop: 10}}>
          <strong>Warning:</strong> Some cards have no toggle. <strong>SYSTEM</strong> services (for example Authentik and PostgreSQL) are required for core functionality. <strong>LOGS ONLY</strong> services (the Dify containers, the metrics exporters, Alertmanager, Authentik&apos;s worker and database, and the Loadout Manager) show their status and log but are not started or stopped here; open the card to see why. A service that uses a GPU (for example ComfyUI or JupyterLab) starts and stops only while the active loadout includes it. A card for a service the active loadout includes says <em>Part of loadout</em> and its name; that line changes nothing about what the card can do. <strong>OPTED OUT</strong> services are listed in <span className="help-code">DISABLED_SERVICES</span> in docker/.env: they can be stopped here but not started, and a loadout is started without them.
        </div>
        <p style={{marginTop: 10}}>
          <strong>Restart</strong> recreates a running service&apos;s container, so a changed image or docker/.env value is picked up (a database is restarted as it is instead). It asks first, shows what it waits for on the card and says how it went at the top of the page. It is offered only where the toggle is, and not for a GPU service (activate its loadout again), an opted-out service, or while a loadout switch runs. System services are restarted from Operations → Services.
        </p>
      </Panel>

      <Panel title="Service Groups">
        <table className="help-table">
          <thead>
            <tr>
              <th>Group</th>
              <th>Key Services</th>
              <th>Description</th>
            </tr>
          </thead>
          <tbody>
            {groups.map((g) => (
              <tr key={g.name}>
                <td><strong>{g.name}</strong></td>
                <td>{g.services.map((s, i) => <span key={i}>{s}{i < g.services.length - 1 ? ', ' : ''}</span>)}</td>
                <td>{g.desc}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <Panel title="Service Card Details">
        <div className="help-body">
          <p>Each service card shows:</p>
          <ul>
            <li><strong>Status dot</strong> — green (running), amber (transitioning), gray (stopped)</li>
            <li><strong>Port</strong> — the local port this service listens on</li>
            <li><strong>Uptime</strong> — how long the container has been running</li>
            <li><strong>Resource usage</strong> — CPU and memory consumption (when running)</li>
          </ul>
          <div className="help-tip">
            <strong>Tip:</strong> If a service fails to start, go to Monitor → Log Viewer, select the failing service, and look for error messages near the bottom of the log.
          </div>
        </div>
      </Panel>
    </div>
  );
}
