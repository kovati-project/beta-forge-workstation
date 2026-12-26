import { Panel } from '../../Panel';
import { PRODUCT_NAME } from '../../../utils/productName';

export function HelpTools() {
  const groups = [
    {
      name: 'Text Inference',
      services: ['vLLM (4-GPU, port 8002)', 'vLLM embeddings (port 8003)', 'vLLM (pair-a, port 8000)', 'vLLM (pair-b, port 8001)', 'vLLM Huihui (ports 8014, 8015; FP8: 8004, 8005)'],
      desc: 'OpenAI-compatible LLM inference servers. The default 4-GPU server runs Qwen3.8-27B for chat, coding agents and autocomplete; the embeddings server feeds RAG and codebase search. They start and stop with their loadout.',
    },
    {
      name: 'Image Studio',
      services: ['ComfyUI', 'InvokeAI', 'Rembg (background removal)'],
      desc: 'Diffusion model image generation. ComfyUI and rembg start with the image-studio loadout; InvokeAI is in no built-in loadout, so it needs a custom one (Help → Loadout).',
    },
    {
      name: 'Training',
      services: ['Axolotl', 'Kohya SS', 'Unsloth', 'JupyterLab', 'Label Studio'],
      desc: 'Model fine-tuning and dataset tooling. Axolotl handles text LoRA; Kohya handles image LoRA. JupyterLab provides interactive notebook access; it uses a GPU and is in no built-in loadout, so it needs a custom one. Axolotl and Unsloth are marked BATCH and have no toggle: their training loadout starts them; Axolotl&apos;s run starts at once, Unsloth Studio is where you train (Help → Training).',
    },
    {
      name: 'Agentic & Workflow',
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
      desc: 'Data infrastructure. MinIO is S3 storage with buckets for models, LoRAs, datasets, outputs and backups; the trainers and vLLM read their files from /data, not from MinIO. Qdrant stores embeddings for RAG. Langfuse tracks inference telemetry.',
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
          The Tools page (Service Catalog) lists every Docker service {PRODUCT_NAME} reports, grouped by function, with a count of groups and services at the top. You can start, stop, restart and inspect individual services from here.
        </p>
      </div>

      <Panel title="Starting and Stopping Services">
        <ol className="help-steps">
          <li className="help-step">
            <span className="help-step-number">1</span>
            <div className="help-step-body">
              <strong className="help-step-title">Find the service</strong>
              Services are grouped by function. Scroll down or look for the group name (e.g., Text Inference, Agentic &amp; Workflow). Services no group names are listed under Other. Clicking a service on the Dashboard opens this page at its card.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">2</span>
            <div className="help-step-body">
              <strong className="help-step-title">Flip the switch</strong>
              Each service card has an on/off switch. Turning a service off asks first. The UI optimistically updates the status immediately while the backend confirms the change.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">3</span>
            <div className="help-step-body">
              <strong className="help-step-title">Wait for status confirmation</strong>
              The status dot changes: amber = starting/stopping, green = running, gray = stopped, red = error or crash loop. If it stays amber for more than 30 seconds, open the card&apos;s details (▸) and read its log.
            </div>
          </li>
        </ol>
        <div className="help-warn" style={{marginTop: 10}}>
          <strong>Warning:</strong> Some cards have no toggle. <strong>SYSTEM</strong> services (for example Authentik and PostgreSQL) are required for core functionality. <strong>LOGS ONLY</strong> services (the Dify containers, the metrics exporters, Alertmanager, Authentik&apos;s worker and database, and the Loadout Manager) show their status and log but are not started or stopped here; open the card to see why. A service that uses a GPU (for example ComfyUI or JupyterLab) starts and stops only while the active loadout includes it. A card for a service the active loadout includes says <em>Part of loadout</em> followed by the active loadout&apos;s name (for example <em>Part of loadout inference-4gpu</em>); that line changes nothing about what the card can do. <strong>OPTED OUT</strong> services are listed in <span className="help-code">DISABLED_SERVICES</span> in docker/.env: they can be stopped here but not started, and a loadout is started without them.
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
            <li><strong>Status dot and tag</strong> — green (running), amber (starting, stopping, restarting, degraded), red (error, or a crash loop: Docker keeps restarting the service, and the card says how often; its switch is on and stops it), gray (stopped, not deployed or opted out)</li>
            <li><strong>Port</strong> — the host port this service is published on</li>
            <li><strong>GPU tags</strong> — the GPUs a GPU service uses</li>
            <li><strong>Open ↗</strong> — opens the app&apos;s web page, where it has one</li>
            <li><strong>BATCH</strong> — Axolotl and Unsloth: no switch; their training loadout starts them. Axolotl&apos;s run starts at once; with Unsloth you train in Unsloth Studio.</li>
          </ul>
          <p>Starting a GPU service outside a loadout that includes it is refused, and the message names the loadouts that do, if any.</p>
          <p>The details button (▸) shows the image, the uptime, CPU and memory where they are known (a dash otherwise), and the recent log, live while the service runs. <strong>Export</strong> saves the last lines of the log as a file; choose how many beside it.</p>
          <div className="help-tip">
            <strong>Tip:</strong> If a service fails to start, go to Monitor → Logs, select the failing service, and look for error messages near the bottom of the log.
          </div>
        </div>
      </Panel>
    </div>
  );
}
