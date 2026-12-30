import { Panel } from '../../Panel';

export function HelpLoadout() {
  // The built-in loadouts of loadout-manager/profiles.yaml.
  const profiles = [
    { name: 'inference-4gpu', gpus: 'All 4 GPUs', vram: '96 GiB NVLink', useCase: 'Default: Qwen3.8-27B for chat and coding, with embeddings and Whisper' },
    { name: 'inference-4gpu-large', gpus: 'All 4 GPUs', vram: '96 GiB NVLink', useCase: 'The same server with its own parallelism settings, for 130B+ models, with Whisper; no embeddings' },
    { name: 'inference-pair-a', gpus: 'GPU 0 + 3', vram: '48 GiB NVLink', useCase: '32B–40B models (tensor parallelism), with embeddings on GPU 1' },
    { name: 'inference-pair-b', gpus: 'GPU 1 + 2', vram: '48 GiB NVLink', useCase: 'A 32B–40B model on the other NVLink pair' },
    { name: 'inference-huihui-4gpu', gpus: 'All 4 GPUs', vram: '96 GiB NVLink', useCase: 'Huihui Qwen3.8-27B abliterated (bf16), with embeddings and Whisper' },
    { name: 'inference-huihui-coder-4gpu', gpus: 'All 4 GPUs', vram: '96 GiB NVLink', useCase: 'Huihui Qwen3.8-27B Coder abliterated (bf16), with embeddings and Whisper' },
    { name: 'inference-huihui-fp8-dual', gpus: '0+3 / 1+2', vram: '48+48 GiB', useCase: 'Both Huihui models (FP8) at once, one per NVLink pair, with embeddings and Whisper' },
    { name: 'image-studio', gpus: 'GPU 0, GPU 1 + 2', vram: '24 + 48 GiB', useCase: 'ComfyUI on GPU 0, a text model (vllm-pair-b) on GPU 1+2, and rembg on the CPU' },
    { name: 'training-lora-image', gpus: 'GPU 1 + 2', vram: '48 GiB', useCase: 'Kohya image LoRA training' },
    { name: 'training-lora-text', gpus: 'All 4 GPUs', vram: '96 GiB', useCase: 'Axolotl FSDP fine-tuning at maximum capacity' },
    { name: 'training-unsloth', gpus: 'GPU 0 + 3', vram: '48 GiB', useCase: 'Unsloth Studio fine-tuning' },
    { name: 'idle', gpus: 'None', vram: '—', useCase: 'No GPU work: CPU-only services and maintenance. It can be activated from any loadout.' },
  ];

  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Loadout</h2>
        <p className="help-section-subtitle">
          A loadout is a named GPU allocation. Switching loadouts reallocates the 4× RTX A5500 GPUs (96 GiB total NVLink VRAM) between inference, training, and imaging workloads.
        </p>
      </div>

      <Panel title="What is a Loadout?">
        <div className="help-body">
          <p>Each loadout defines which GPUs are assigned to which stack (vLLM, Kohya, ComfyUI, etc.) and which Docker Compose services are started. Only one loadout is active at a time.</p>
          <p>Switching a loadout stops the services in the current loadout and starts the services defined in the new one. The switch takes longer when an image has to be downloaded first. It ends once the new containers have started, not once their models are loaded: vLLM and Whisper then load their models, which can take a few more minutes, and until then they do not answer requests. Until they are healthy the Dashboard says so under the loadout&apos;s name, and the Activity feed says how the start ended. A loadout that is incompatible with the active one is locked (🔒): stop the active loadout first, with <strong>Stop All</strong> on the Dashboard or by activating <span className="help-code">idle</span>.</p>
          <div className="help-warn">
            <strong>Warning:</strong> Switching a loadout while a model is actively serving requests or a training job is running will interrupt those jobs. Finish or stop any active work before switching.
          </div>
        </div>
      </Panel>

      <Panel title="Available Loadouts">
        <table className="help-table">
          <thead>
            <tr>
              <th>Loadout</th>
              <th>GPUs</th>
              <th>VRAM</th>
              <th>Best for</th>
            </tr>
          </thead>
          <tbody>
            {profiles.map((p) => (
              <tr key={p.name}>
                <td><span className="help-code">{p.name}</span></td>
                <td>{p.gpus}</td>
                <td>{p.vram}</td>
                <td>{p.useCase}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <Panel title="How to Switch Loadouts">
        <ol className="help-steps">
          <li className="help-step">
            <span className="help-step-number">1</span>
            <div className="help-step-body">
              <strong className="help-step-title">Go to /#/loadout</strong>
              Navigate to the Loadout page from the sidebar.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">2</span>
            <div className="help-step-body">
              <strong className="help-step-title">Click Activate</strong>
              Each card shows GPU assignment, VRAM budget, and services. Click <strong>Activate</strong> on the card for the loadout you want. If a loadout is active, you are asked first, because its services are stopped: click <strong>Switch</strong>.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">3</span>
            <div className="help-step-body">
              <strong className="help-step-title">Wait for the switching banner</strong>
              A <strong>SWITCHING TO</strong> banner with the target&apos;s name appears on the Loadout page, and on the Dashboard&apos;s loadout banner, while the switch is in progress (<strong>SWITCHING LOADOUT</strong>, without a name, for a switch started elsewhere). It clears when the new loadout&apos;s containers have started; the models can need a few more minutes to load before they answer.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">4</span>
            <div className="help-step-body">
              <strong className="help-step-title">Verify on Dashboard</strong>
              The active loadout banner updates to the new loadout name and the service health grid reflects the new running services. A model that is still loading does not answer yet: give it a few minutes before you send requests.
            </div>
          </li>
        </ol>
      </Panel>

      <Panel title="Custom Loadouts and the Assistant">
        <div className="help-body">
          <p><strong>+ New loadout</strong> creates a loadout of your own from the services of the GPU stacks (inference, training, studio), for example one that runs JupyterLab or InvokeAI, which no built-in loadout includes. A custom card has <strong>Edit</strong> and <strong>Delete</strong>, both disabled while it is active.</p>
          <p>The <strong>Loadout assistant</strong> above the cards answers questions about loadouts and can edit custom ones. A switch it proposes runs only when you click <strong>Confirm</strong>.</p>
        </div>
      </Panel>

      <Panel title="NVLink Topology">
        <div className="help-body">
          <p>The workstation has two NVLink bridges connecting GPUs in pairs:</p>
          <ul>
            <li><strong>Bridge A:</strong> GPU 0 ↔ GPU 3 (48 GiB unified memory)</li>
            <li><strong>Bridge B:</strong> GPU 1 ↔ GPU 2 (48 GiB unified memory)</li>
          </ul>
          <p>When using a paired or 4-GPU loadout, vLLM uses tensor parallelism across the bridged GPUs — this is faster than PCIe because NVLink has much higher bandwidth. The topology diagram on the Loadout page visualizes which GPUs are linked.</p>
          <div className="help-tip">
            <strong>Tip:</strong> For 34B–40B models, <span className="help-code">inference-pair-a</span> (GPU 0+3) is the optimal single-stack loadout because it uses the NVLink bridge for maximum bandwidth.
          </div>
        </div>
      </Panel>
    </div>
  );
}
