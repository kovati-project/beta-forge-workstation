import { Panel } from '../../Panel';

export function HelpResources() {
  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Resources</h2>
        <p className="help-section-subtitle">
          The Resources page covers the data on the workstation: models, datasets, fine-tuning checkpoints, vector collections and storage use. It has five tabs; Datasets and Checkpoints cannot list their files yet.
        </p>
      </div>

      <Panel title="Models Tab">
        <div className="help-body">
          <p><strong>Installed</strong> shows the vLLM side of the workstation:</p>
          <ul>
            <li><strong>Active slots</strong> — the model each vLLM server is set to, with a <strong>Restart Service</strong> button</li>
            <li><strong>Ready for vLLM</strong> — the Hugging Face format models in <span className="help-code">/data/models/vllm/</span>; load one into a slot from here. Loading only sets the slot: a vLLM server that is already running keeps its model until it restarts. That happens when you press <strong>Restart Service</strong> or stop the loadout and activate it again, and also after a crash or a restart of the workstation. The model name clients ask for does not change: each server keeps the one set in <span className="help-code">docker/compose.inference.yml</span>, so a newly loaded model answers under it. At <span className="help-code">https://ai.local/v1</span>, <span className="help-code">kovati-chat</span> also reaches the active loadout&apos;s chat model</li>
            <li><strong>Local models</strong> — models and checkpoints found under <span className="help-code">/data/models/</span> and <span className="help-code">/data/checkpoints/</span>; a Hugging Face format folder can be registered for vLLM, which links it without copying. vLLM cannot load a model linked from outside <span className="help-code">/data/models/vllm/</span>; the page marks such a model and says what to do</li>
          </ul>
          <p><strong>Browse Hugging Face</strong> searches and downloads models. A finished model cannot be exported or deleted from this page.</p>
          <p>A download that was cancelled, failed partway or was cut off (a restart of the Loadout Manager, say) is unfinished: it is listed under <strong>Incomplete downloads</strong> on the Models tab, with its size, and cannot be loaded into a slot. <strong>Resume</strong>, or a new download of the same Hugging Face repo under the same name, carries on from what is there: finished files are checked and not fetched again. It takes disk space until you press <strong>Delete</strong>, which removes the folder with everything in it (not while a slot points at it). The name is not free for another repo until then. Downloading under the name of a finished model asks before replacing it.</p>
          <p><strong>Cancel</strong> asks first, then stops the download and keeps what is downloaded. Only a cancel before anything was downloaded into a new folder keeps none, unless something else was put into the folder: the folder is then kept, and <strong>Delete</strong> under Incomplete downloads removes that too. If the folder was there before (an update of a model), files already finished have replaced any old files of the same name, so the model may not load until the download is completed, and <strong>Delete</strong> removes the old files too.</p>
          <p>A resumed download takes the repo as it is now. Files that changed on Hugging Face in between are fetched again, and files an earlier try downloaded that the repo no longer has are removed when the download completes. Other weight or index files in the folder that the repo does not list are left, and named when the download completes. A resume stops with an error and changes nothing when weights in the folder are gone from the repo and it has no weight files, or its weight index names files it does not have (an upload under way).</p>
          <p>A repo that has its model only as GGUF files is not downloaded. A folder in <span className="help-code">/data/models/vllm/</span> without model weights is listed under <strong>Not ready for vLLM</strong>. A registered (linked) model is not listed there, and an unfinished download is listed under <strong>Incomplete downloads</strong> instead.</p>
          <div className="help-tip">
            <strong>Tip:</strong> To use your own model with vLLM, copy its folder (Hugging Face format) onto the workstation under <span className="help-code">/data/models/vllm/</span>. When the copy has finished, press <strong>Rescan</strong> on the Models tab.
          </div>
        </div>
      </Panel>

      <Panel title="Datasets Tab">
        <div className="help-body">
          <div className="help-warn">
            <strong>Not available yet:</strong> this tab cannot list datasets, and the web UI cannot upload them. Copy datasets onto the workstation: the text LoRA file to <span className="help-code">/data/datasets/text/formatted/train.jsonl</span>, image LoRA images to a folder such as <span className="help-code">/data/datasets/images/tagged/10_myconcept/</span> (see Help → Training).
          </div>
          <h3 style={{marginTop: 10}}>Dataset format for text LoRA</h3>
          <p>Axolotl expects JSONL with one JSON object per line. Recommended format (instruction tuning):</p>
          <pre className="help-code" style={{display: 'block', padding: '8px 10px', marginTop: 6, lineHeight: 1.6, fontSize: 'var(--fs-sm)'}}>
{`{"instruction": "Summarize this:", "input": "...", "output": "..."}`}
          </pre>
        </div>
      </Panel>

      <Panel title="Checkpoints Tab">
        <div className="help-body">
          <p>Listing checkpoints is not available yet. On the workstation, text runs write to <span className="help-code">/data/checkpoints/axolotl/</span> (Unsloth: <span className="help-code">/data/checkpoints/unsloth/</span>), and these also appear under Models → Local models. Image LoRA files go to <span className="help-code">/data/models/comfyui/loras/</span>.</p>
        </div>
      </Panel>

      <Panel title="Vectors Tab">
        <div className="help-body">
          <p>Lists the collections in the Qdrant vector database, with the number of points and the vector dimension of each. <strong>Delete</strong> drops a collection and all its points after you type its name; it needs the admin role when API enforcement is on.</p>
          <p>When it is not known whether the delete happened (no answer, or an error from Qdrant after the request was sent), the page says it is not confirmed and reads the list again; it never sends the delete a second time by itself. To try again, type the name once more. A collection that was deleted meanwhile is reported as already gone.</p>
          <p>Collections are typically created by external applications (n8n, Dify, custom code) that use Qdrant for RAG (retrieval-augmented generation). This tab does not create collections or browse their vectors.</p>
        </div>
      </Panel>

      <Panel title="Storage Tab">
        <div className="help-body">
          <p>A view of where the space goes: the disks and partitions, then the MinIO buckets, Qdrant collections, PostgreSQL databases and data directories. Open a row to see its contents. The tab has no file upload, download or delete; use the MinIO web console (port 9001, or <span className="help-code">https://ai.local/minio/</span>) or the host for that.</p>
          <p>It also shows the backup schedule and history, with <strong>Run Backup Now</strong>.</p>
        </div>
      </Panel>
    </div>
  );
}
