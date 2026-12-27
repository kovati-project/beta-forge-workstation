import { Panel } from '../../Panel';

export function HelpTraining() {
  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Training</h2>
        <p className="help-section-subtitle">
          Text LoRA uses Axolotl (or Unsloth) to fine-tune LLMs; Image LoRA uses Kohya to fine-tune diffusion models. Jobs run inside the training containers: the Training page cannot start, stop or export one yet.
        </p>
      </div>

      <div className="help-warn">
        <strong>Not available yet:</strong> <strong>Start Training</strong> on the Training page is disabled, and the training API answers <span className="help-code">501</span> to start, stop and export. What you choose in the wizard is passed to no job and no file is written: its last step shows the lines to set in the trainer's config file yourself, and the choices are gone when you leave the page. A number field that is empty or out of range says so and holds you on that step.
      </div>

      <Panel title="Choosing a Training Mode">
        <div className="help-body">
          <div className="help-table-scroll" role="region" aria-label="Training modes table" tabIndex={0}>
            <table className="help-table">
              <thead>
                <tr>
                  <th>Mode</th>
                  <th>Required Loadout</th>
                  <th>Engine</th>
                  <th>Input</th>
                  <th>Output</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td><strong>Text LoRA</strong></td>
                  <td><span className="help-code">training-lora-text</span></td>
                  <td>Axolotl (FSDP)</td>
                  <td>JSONL instruction dataset</td>
                  <td>LoRA adapter weights</td>
                </tr>
                <tr>
                  <td><strong>Image LoRA</strong></td>
                  <td><span className="help-code">training-lora-image</span></td>
                  <td>Kohya SS</td>
                  <td>Image folder + captions</td>
                  <td>LoRA adapter weights</td>
                </tr>
                <tr>
                  <td><strong>Unsloth</strong></td>
                  <td><span className="help-code">training-unsloth</span></td>
                  <td>Unsloth Studio (GPU 0+3)</td>
                  <td>Text dataset</td>
                  <td>What you save in the Studio</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div className="help-warn" style={{marginTop: 10}}>
            <strong>Before you start:</strong> training takes inference offline. The manager refuses to activate a training loadout while most other loadouts (the inference ones among them) are active, so stop the active one first: <strong>Stop All</strong> on the Dashboard, or activate <span className="help-code">idle</span>. A training loadout stays active after its job ends; stop it before you activate inference again.
          </div>
        </div>
      </Panel>

      <Panel title="Running a Text LoRA Job">
        <div className="help-body">
          <p>The Text wizard lists the files in <span className="help-code">/data/datasets/text/formatted/</span>, shows the GPU memory and the running loadout as this host reports them (its VRAM figure per model is a rough estimate), and ends with the lines to set in <span className="help-code">configs/axolotl/qlora_4gpu.yml</span>.</p>
        </div>
        <ol className="help-steps">
          <li className="help-step">
            <span className="help-step-number">1</span>
            <div className="help-step-body">
              <strong className="help-step-title">Dataset</strong>
              Put your instruction-tuning JSONL in <span className="help-code">/data/datasets/text/formatted/</span> on the workstation. The default config reads <span className="help-code">train.jsonl</span> there; for another file name, change <span className="help-code">path</span> under <span className="help-code">datasets</span>, which names the file itself (the wizard shows the line).
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">2</span>
            <div className="help-step-body">
              <strong className="help-step-title">Base model</strong>
              The default config trains <span className="help-code">/data/models/vllm/qwen2.5-14b</span> (Hugging Face format), which must already be there. If it is not, download it under Resources → Models with the local name <span className="help-code">qwen2.5-14b</span>.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">3</span>
            <div className="help-step-body">
              <strong className="help-step-title">Config</strong>
              Change base model, dataset, LoRA rank and alpha, learning rate, epochs or batch size in <span className="help-code">configs/axolotl/qlora_4gpu.yml</span>. To use another file in that folder, name it in <span className="help-code">AXOLOTL_CONFIG</span> in <span className="help-code">docker/.env</span>. Paths in the config are the container's: <span className="help-code">/data/models/vllm/</span> is <span className="help-code">/workspace/models/</span>.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">4</span>
            <div className="help-step-body">
              <strong className="help-step-title">Stop, then activate</strong>
              Stop the active loadout, then activate <span className="help-code">training-lora-text</span> on the Loadout page. It takes all four GPUs, so inference stops, and the Axolotl run starts at once.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">5</span>
            <div className="help-step-body">
              <strong className="help-step-title">Follow the run</strong>
              Open Monitor → Logs and select <span className="help-code">axolotl</span> to read loss, progress and errors. Stopping the loadout stops the run.
            </div>
          </li>
        </ol>
      </Panel>

      <Panel title="Running an Image LoRA Job">
        <div className="help-body">
          <p>The Image wizard uploads and lists no images. It ends with the lines to set in <span className="help-code">configs/kohya/sdxl_lora.toml</span> and the command that runs it. That file is for SDXL; for SD 3.5 the wizard gives no config.</p>
        </div>
        <ol className="help-steps">
          <li className="help-step">
            <span className="help-step-number">1</span>
            <div className="help-step-body">
              <strong className="help-step-title">Dataset</strong>
              Put the images and their caption files (<span className="help-code">.txt</span>) in a folder named <span className="help-code">&lt;repeats&gt;_&lt;name&gt;</span>, for example <span className="help-code">/data/datasets/images/tagged/10_myconcept/</span> (each image used 10 times per epoch). Kohya trains only from such subfolders of <span className="help-code">tagged/</span>; images placed anywhere else are ignored.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">2</span>
            <div className="help-step-body">
              <strong className="help-step-title">Base model</strong>
              The SDXL base checkpoint must be at <span className="help-code">/data/models/comfyui/checkpoints/sdxl-base/sd_xl_base_1.0.safetensors</span>.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">3</span>
            <div className="help-step-body">
              <strong className="help-step-title">Stop, then activate</strong>
              Stop the active loadout, then activate <span className="help-code">training-lora-image</span> (GPU 1+2) on the Loadout page.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">4</span>
            <div className="help-step-body">
              <strong className="help-step-title">Start the job</strong>
              Either run it with <span className="help-code">configs/kohya/sdxl_lora.toml</span> (its first lines give the command), or set it up in Kohya at <span className="help-code">https://kohya.ai.local</span>. Kohya runs in a container, so there the images are <span className="help-code">/dataset/tagged</span> (the parent folder), the base model is <span className="help-code">/models/checkpoints/sdxl-base/sd_xl_base_1.0.safetensors</span> and the output folder to enter is <span className="help-code">/output/loras</span>.
            </div>
          </li>
        </ol>
      </Panel>

      <Panel title="Using Unsloth">
        <div className="help-body">
          <p>Stop the active loadout, activate <span className="help-code">training-unsloth</span> and open Unsloth Studio at <span className="help-code">https://unsloth.ai.local</span> (password: <span className="help-code">UNSLOTH_STUDIO_PASSWORD</span> in <span className="help-code">docker/.env</span>). Inside the container, <span className="help-code">/data/datasets/text/</span> is <span className="help-code">/workspace/host/datasets</span> and <span className="help-code">/data/models/vllm/</span> is <span className="help-code">/workspace/host/models</span>. Save results to <span className="help-code">/workspace/host/outputs</span>, which is <span className="help-code">/data/checkpoints/unsloth/</span> on the workstation.</p>
        </div>
      </Panel>

      <Panel title="Using the Result">
        <div className="help-body">
          <p>There is no export step; each mode writes to its own place on the workstation:</p>
          <ul>
            <li><strong>Text LoRA</strong>: <span className="help-code">/data/checkpoints/axolotl/qlora-run-001/</span> (the config's <span className="help-code">output_dir</span>). vLLM cannot load an adapter at runtime: merge it into the base model, put the merged model in <span className="help-code">/data/models/vllm/</span> and load it into a slot under Resources → Models.</li>
            <li><strong>Image LoRA</strong>: <span className="help-code">/data/models/comfyui/loras/</span>, the LoRA folder ComfyUI reads. Training logs go to <span className="help-code">/data/checkpoints/kohya/logs/</span>.</li>
            <li><strong>Unsloth</strong>: <span className="help-code">/data/checkpoints/unsloth/</span>, if you saved to <span className="help-code">/workspace/host/outputs</span>.</li>
          </ul>
        </div>
      </Panel>
    </div>
  );
}
