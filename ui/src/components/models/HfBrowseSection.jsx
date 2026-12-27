import { useRef, useState } from 'react';
import { searchHuggingFace } from '../../utils/resourcesAPI';
import { Btn } from '../Btn';
import { useDeliveredFailure } from '../../hooks/useDeliveredFailure';
import { deriveLocalName } from '../../utils/models';
import { DownloadStatus } from './DownloadStatus';

// Hugging Face pipeline tags offered as a task filter ('' = any task).
const HF_TASKS = [
  ['', 'Any task'],
  ['text-generation', 'Text generation'],
  ['image-text-to-text', 'Vision-language'],
  ['feature-extraction', 'Embeddings'],
  ['sentence-similarity', 'Sentence similarity'],
  ['text-classification', 'Text classification'],
  ['automatic-speech-recognition', 'Speech to text'],
  ['text-to-speech', 'Text to speech'],
  ['text-to-image', 'Text to image'],
  ['image-to-image', 'Image to image'],
];

function formatDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toISOString().slice(0, 10);
}

export function HfBrowseSection({ dl }) {
  const [query, setQuery]         = useState('');
  const [task, setTask]           = useState('text-generation');
  const [results, setResults]     = useState(null);
  const [searching, setSearching] = useState(false);
  const searchingRef = useRef(false); // two Enters in one tick both see searching=false
  const [error, setError]         = useState(null);
  const [note, setNote]           = useState(null);
  const [pressed, setPressed]     = useState(null);   // repo whose Download was pressed
  const failed = useDeliveredFailure(); // a failed Search is an alert, again on a repeat

  const canSearch = Boolean(query.trim() || task) && !searching;

  const handleSearch = async () => {
    if (!canSearch || searchingRef.current) return;
    searchingRef.current = true;
    setSearching(true);
    setError(null);
    setNote(null);
    try {
      const data = await searchHuggingFace(query.trim(), task);
      setResults(data.results || []);
    } catch (err) {
      setError(err.message);
      failed.deliver('search');
      setResults(null);
    } finally {
      searchingRef.current = false;
      setSearching(false);
    }
  };

  const handleDownload = async (r) => {
    setPressed(r.id);
    setNote(null);
    const name = r.suggested_name || deriveLocalName(r.id).toLowerCase();
    if (await dl.start(r.id, name, { suggested: true })) {
      setNote(`Downloading ${r.id} for vLLM. It appears under Installed → Ready for vLLM when done.`);
    }
  };

  return (
    <div className="models-section">
      <div className="vllm-section-header">Browse Hugging Face</div>
      <div className="hf-search">
        <input
          type="text"
          aria-label="Search Hugging Face"
          placeholder="Search by name, e.g. qwen coder, llama 70b, whisper"
          value={query}
          onChange={e => setQuery(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') handleSearch(); }}
          readOnly={searching}
        />
        <select
          className="slot-select"
          value={task}
          onChange={e => setTask(e.target.value)}
          aria-label="Task"
        >
          {HF_TASKS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <Btn size="sm" busy={searching} disabled={!canSearch} onClick={handleSearch}>
          {searching ? 'Searching…' : 'Search'}
        </Btn>
      </div>

      {error && (
        <div key={failed.key('search')} className="error-message" role={failed.role('search')}>{error}</div>
      )}
      {note && <div className="dl-status">{note}</div>}
      <DownloadStatus dl={dl} />

      {results && results.length === 0 && (
        <div className="hf-empty">No models matched that search.</div>
      )}

      {results && results.length > 0 && (
        <div className="hf-results">
          {results.map(r => (
            <div key={r.id} className="hf-result">
              <div className="hf-result-main">
                <a
                  className="hf-result-id"
                  href={`https://huggingface.co/${r.id}`}
                  target="_blank"
                  rel="noreferrer"
                >
                  {r.id}
                </a>
                <span className="hf-result-meta">
                  {r.pipeline_tag && <span className="hf-tag">{r.pipeline_tag}</span>}
                  {r.gguf && <span className="hf-tag">gguf</span>}
                  {r.gated && (
                    <span
                      className="hf-gated"
                      title="Accept the licence on huggingface.co and set HUGGINGFACE_TOKEN in Settings"
                    >
                      gated
                    </span>
                  )}
                  <span>{(r.downloads || 0).toLocaleString()} downloads</span>
                  <span>{(r.likes || 0).toLocaleString()} likes</span>
                  {formatDate(r.lastModified) && <span>updated {formatDate(r.lastModified)}</span>}
                </span>
              </div>
              <div className="hf-result-actions">
                {r.gguf ? (
                  <span
                    className="hf-result-meta"
                    title="This repo ships GGUF files, which this vLLM setup does not serve. Pick the safetensors repo of the same model."
                  >
                    GGUF only
                  </span>
                ) : (
                  <Btn
                    size="sm"
                    busy={dl.busy && pressed === r.id && (!dl.running || dl.dlStatus.repo_id === r.id)}
                    disabled={dl.busy}
                    onClick={() => handleDownload(r)}
                    title={`Download into /data/models/vllm/${r.suggested_name}`}
                  >
                    Download for vLLM
                  </Btn>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
