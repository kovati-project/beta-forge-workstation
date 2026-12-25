import { Panel } from '../../Panel';

export function HelpTraining() {
  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Training</h2>
        <p className="help-section-subtitle">
          Text LoRA uses Axolotl to fine-tune LLMs; Image LoRA uses Kohya to fine-tune diffusion models. Jobs run inside the training containers: the Training page cannot start, stop or export one yet.
        </p>
      </div>

      <div className="help-warn">
        <strong>Not available yet:</strong> <strong>Start Training</strong> on the Training page is disabled, and the training API answers <span className="help-code">501</span> to start, stop and export. The wizard only shows the steps; what you choose in it is not passed to any job.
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
              </tbody>
            </table>
          </div>
          <div className="help-warn" style={{marginTop: 10}}>
            <strong>Before you start:</strong> activating a training loadout stops the services of the current one, so inference and image generation in it are interrupted.
          </div>
        </div>
      </Panel>

      <Panel title="Running a Text LoRA Job">
        <ol className="help-steps">
          <li className="help-step">
            <span className="help-step-number">1</span>
            <div className="help-step-body">
              <strong className="help-step-title">Dataset</strong>
              Copy a JSONL file (instruction-tuning format) to <span className="help-code">/data/datasets/text/formatted/</span> on the workstation.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">2</span>
            <div className="help-step-body">
              <strong className="help-step-title">Config</strong>
              Edit a config in <span className="help-code">configs/axolotl/</span>: base model, dataset, LoRA rank and alpha, learning rate, epochs and batch size. <span className="help-code">AXOLOTL_CONFIG</span> in <span className="help-code">docker/.env</span> names the file to use (default <span className="help-code">qlora_4gpu.yml</span>).
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">3</span>
            <div className="help-step-body">
              <strong className="help-step-title">Activate the loadout</strong>
              Activate <span className="help-code">training-lora-text</span> on the Loadout page. This starts the Axolotl run at once.
            </div>
          </li>
          <li className="help-step">
            <span className="help-step-number">4</span>
            <div className="help-step-body">
              <strong className="help-step-title">Follow the run</strong>
              Open Monitor → Log Viewer and select <span className="help-code">axolotl</span> to read loss, progress and errors. Stopping the loadout stops the run.
            </div>
          </li>
        </ol>
      </Panel>

      <Panel title="Running an Image LoRA Job">
        <div className="help-body">
          <p>Put the images and their caption files (<span className="help-code">.txt</span>) in <span className="help-code">/data/datasets/images/</span>, activate <span className="help-code">training-lora-image</span> (GPU 1+2), and open Kohya at <span className="help-code">https://kohya.ai.local</span>. Start the job there, or with <span className="help-code">configs/kohya/sdxl_lora.toml</span> (its first lines give the command).</p>
        </div>
      </Panel>

      <Panel title="Using the Result">
        <div className="help-body">
          <p>Runs write their output under <span className="help-code">/data/checkpoints/axolotl/</span> or <span className="help-code">/data/checkpoints/kohya/</span>; there is no export step. vLLM cannot load a text adapter at runtime: merge it into the base model, put the merged model in <span className="help-code">/data/models/vllm/</span> and load it into a slot under Resources → Models.</p>
        </div>
      </Panel>
    </div>
  );
}
