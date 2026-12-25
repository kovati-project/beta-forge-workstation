import { useState, useEffect, useRef, useCallback, useId } from 'react';
import {
  getVllmLocalModels, activateVllmModel, downloadVllmModel, getVllmDownloadStatus,
  cancelVllmDownload, deleteIncompleteDownload,
  searchHuggingFace, getLocalModels, registerLocalModel,
} from '../utils/resourcesAPI';
import { Btn } from './Btn';
import { useDialogs } from '../hooks/useDialogs';
import { useInFlight } from '../hooks/useInFlight';
import { startPoll } from '../utils/poll';
import { errorDetail } from '../utils/apiErrors';
import { Unavailable } from './Unavailable';
import './ModelsTab.css';

const SLOT_LABELS = {
  'pair-a': 'Pair A',
  'pair-b': 'Pair B',
  '4gpu':   '4-GPU',
};

const SLOT_TO_SERVICE = {
  'pair-a': 'vllm-pair-a',
  'pair-b': 'vllm-pair-b',
  '4gpu':   'vllm-4gpu',
};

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

const FORMAT_LABELS = {
  hf: 'HF',
  adapter: 'LoRA adapter',
  gguf: 'GGUF',
  safetensors: 'safetensors',
};

const deriveLocalName = (repoId) => (repoId.includes('/') ? repoId.split('/').pop() : repoId);

function formatDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toISOString().slice(0, 10);
}

// While these hold, the backend is still working on the download (polling
// continues and no second download can start).
const ACTIVE_DL = new Set(['running', 'cancelling']);

function formatBytes(n) {
  if (n == null) return '?';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return `${i === 0 ? v : v.toFixed(1)} ${units[i]}`;
}

// Partial downloads from GET /models/vllm/local: `incomplete_downloads` when
// the backend gives it, else the bare `incomplete` names (repo unknown).
function incompleteOf(local) {
  if (Array.isArray(local?.incomplete_downloads)) return local.incomplete_downloads;
  return (local?.incomplete || []).map(name => ({ name, repo_id: null, size_gb: null }));
}

const slotList = (slots) => slots.map(k => SLOT_LABELS[k] || k).join(' and ');

// What downloading `repoId` as `localName` would replace (#398): null when
// nothing, else the confirm dialog to show and whether the request needs
// `overwrite` (only a complete model does; a partial one is resumed into).
function downloadConflict(local, repoId, localName) {
  const serving = Object.entries(local?.slots || {})
    .filter(([, model]) => model === localName).map(([slot]) => slot);
  const served = serving.length
    ? ` ${slotList(serving)} ${serving.length > 1 ? 'are' : 'is'} serving it.` : '';
  if ((local?.models || []).some(m => m.name === localName)) {
    return {
      overwrite: true,
      title: `Replace ${localName}?`,
      message: `${localName} is already installed.${served} Downloading ${repoId} `
        + 'under this name replaces its files.',
      confirmLabel: 'Replace',
      danger: true,
    };
  }
  const partial = incompleteOf(local).find(m => m.name === localName);
  if (partial && partial.repo_id !== repoId) {
    return {
      overwrite: false,
      title: `Replace the incomplete ${localName}?`,
      message: `${localName} holds an incomplete download of `
        + `${partial.repo_id || 'an unknown repo'}.${served} Download ${repoId} into it instead?`,
      confirmLabel: 'Replace',
      danger: true,
    };
  }
  return null;
}

// One vLLM download at a time (the backend enforces it); shared by the
// by-repo form and the Hugging Face browser so both show the same progress.
function useVllmDownload(onDone) {
  const [dlStatus, setDlStatus] = useState({});
  const [dlError, setDlError]   = useState(null);
  const [starting, setStarting] = useState(false);
  // The ref is the double-submit guard (#398): two clicks in one tick both see
  // the old `starting` state.
  const startingRef = useRef(false);
  const onDoneRef = useRef(onDone);
  const { confirm } = useDialogs();
  // Updated after render, not during it (#288 lint: react-hooks/refs).
  useEffect(() => { onDoneRef.current = onDone; });

  useEffect(() => {
    // Pick up a download started before this page was opened. A failed request
    // (null) leaves the idle default in place.
    getVllmDownloadStatus().then(s => s && setDlStatus(s));
  }, []);

  const active = ACTIVE_DL.has(dlStatus?.status);
  useEffect(() => {
    if (!active) return undefined;
    // The shared poll (#287): one request at a time, paused while the tab is
    // hidden. It stops when the status leaves running/cancelling (this effect
    // re-runs with active false).
    const poller = startPoll(async ({ active: live }) => {
      const s = await getVllmDownloadStatus();
      // A failed poll (null) keeps the last status, so the download stays
      // active and the next tick tries again.
      if (!s || !live()) return;
      setDlStatus(s);
      // done, error or cancelled (a cancel may remove a directory it created)
      if (!ACTIVE_DL.has(s.status)) onDoneRef.current?.();
    }, 2000);
    return () => poller.stop();
  }, [active]);

  const start = async (repoId, localName) => {
    if (startingRef.current || active) return false;
    startingRef.current = true;
    setStarting(true);
    setDlError(null);
    try {
      // Fresh, so a model downloaded or registered since the page loaded counts.
      // If the list cannot be read, the backend still refuses to replace a model.
      let local = null;
      try { local = await getVllmLocalModels(); } catch { /* see above */ }
      const conflict = local && downloadConflict(local, repoId, localName);
      if (conflict && !(await confirm(conflict))) return false;
      let overwrite = Boolean(conflict?.overwrite);
      try {
        await downloadVllmModel(repoId, localName, { overwrite });
      } catch (e) {
        // Installed between the check and the request: ask now.
        if (overwrite || e.status !== 409 || e.detail?.code !== 'model_exists') throw e;
        if (!(await confirm({
          title: `Replace ${localName}?`, message: e.message, confirmLabel: 'Replace', danger: true,
        }))) return false;
        overwrite = true;
        await downloadVllmModel(repoId, localName, { overwrite });
      }
      setDlStatus({ status: 'running', repo_id: repoId, local_name: localName });
      return true;
    } catch (e) {
      setDlError(e.message);
      return false;
    } finally {
      startingRef.current = false;
      setStarting(false);
    }
  };

  const cancel = async () => {
    setDlError(null);
    try {
      await cancelVllmDownload();
      // The poll may already have seen 'cancelled' (or 'done'): keep that.
      setDlStatus(prev => (prev?.status === 'running' ? { ...prev, status: 'cancelling' } : prev));
    } catch (e) {
      setDlError(e.message);
    }
  };

  // `busy`: no Download button may start another one.
  return { dlStatus, dlError, start, cancel, running: active, starting, busy: active || starting };
}

function DownloadProgress({ s }) {
  const known = s.bytes_total != null;
  const files = s.files || [];
  const current = files.find(f => f.path === s.current_file);
  return (
    <>
      <div>
        {s.phase === 'listing' ? 'Listing files…' : (
          <>
            {formatBytes(s.bytes_done)}{known && ` of ${formatBytes(s.bytes_total)}`}
            {s.percent != null && ` (${s.percent}%)`}
            {s.files_total != null && ` · ${s.files_done ?? 0} of ${s.files_total} files`}
          </>
        )}
      </div>
      <progress
        max={100}
        value={s.percent ?? undefined}
        aria-label={`Download progress of ${s.repo_id}`}
      />
      {current && (
        <div className="model-path">
          {current.path}: {formatBytes(current.bytes_done)}
          {current.size != null && ` of ${formatBytes(current.size)}`}
        </div>
      )}
      {files.length > 0 && (
        <details>
          <summary>Files</summary>
          <ul>
            {files.map(f => (
              <li key={f.path} className="model-path">
                {f.path}: {f.done ? 'done' : `${formatBytes(f.bytes_done)} of ${formatBytes(f.size)}`}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

function DownloadStatus({ dl }) {
  const { dlStatus, dlError } = dl;
  const status = dlStatus?.status;
  return (
    <>
      {dlError && <div className="error-message" role="alert">{dlError}</div>}
      {ACTIVE_DL.has(status) && (
        <div className="dl-status" data-testid="download-progress">
          <div className="load-row">
            <span>
              {status === 'cancelling' ? 'Cancelling' : 'Downloading'}{' '}
              <strong>{dlStatus.repo_id}</strong> → {dlStatus.local_name}…
            </span>
            <Btn size="sm" onClick={dl.cancel} disabled={status === 'cancelling'}>
              {status === 'cancelling' ? 'Cancelling…' : 'Cancel'}
            </Btn>
          </div>
          <DownloadProgress s={dlStatus} />
        </div>
      )}
      {status === 'done' && (
        <div className="dl-status dl-done">
          Download complete: {dlStatus.local_name}
        </div>
      )}
      {status === 'cancelled' && (
        <div className="dl-status">
          Download of {dlStatus.repo_id} cancelled; its partial files were removed.
        </div>
      )}
      {status === 'error' && (
        <div className="error-message">Download failed: {dlStatus.error}</div>
      )}
    </>
  );
}

function VllmModelsSection({ refreshKey, dl }) {
  const [vllmData, setVllmData]       = useState(null);           // null until the first answer
  const [vllmError, setVllmError]     = useState(null);
  const [loadError, setLoadError]     = useState(null);
  const [loadTarget, setLoadTarget]   = useState({});     // { modelName: slotKey }
  const [activating, setActivating]   = useState(null);   // slotKey being set
  const [restarting, setRestarting]   = useState(null);   // slotKey being restarted
  const [loadingModel, setLoadingModel] = useState(null); // model being loaded (#288)
  const [restartError, setRestartError] = useState(null);
  const restartingRef = useRef(false);  // two clicks in one tick both see the old state
  const { confirm } = useDialogs();
  const repoId = useId();
  const nameId = useId();
  const [dlRepo, setDlRepo]           = useState('');
  const [dlName, setDlName]           = useState('');
  const [partialError, setPartialError] = useState(null);
  const deleting = useInFlight();
  const repoInputRef = useRef(null);

  // A promise chain, so the effect below sets no state synchronously (#288).
  const loadVllm = useCallback(() => getVllmLocalModels().then((data) => {
    setVllmError(null);
    setVllmData(data);
    // initialise load-target dropdowns to first slot
    setLoadTarget(prev => {
      const next = { ...prev };
      for (const m of data.models || []) {
        if (!next[m.name]) next[m.name] = 'pair-a';
      }
      return next;
    });
  }, (e) => {
    // Keep what was last shown (if anything); say the refresh failed.
    setVllmError(e.message);
  }), []);

  useEffect(() => { loadVllm(); }, [loadVllm, refreshKey]);

  const handleLoad = async (modelName) => {
    const slot = loadTarget[modelName] || 'pair-a';
    const current = vllmData?.slots?.[slot];
    // Replacing what a slot serves cuts off whoever is using it (#288).
    if (current && current !== modelName
        && !(await confirm({
          title: `Replace ${current}?`,
          message: `${SLOT_LABELS[slot] || slot} is serving ${current}. Replace it with ${modelName}?`,
          confirmLabel: 'Replace',
        }))) {
      return;
    }
    setActivating(slot);
    setLoadingModel(modelName);
    setLoadError(null);
    try {
      await activateVllmModel(slot, modelName);
      await loadVllm();
    } catch (e) {
      setLoadError(`${modelName} → ${SLOT_LABELS[slot] || slot}: ${e.message}`);
    } finally {
      setActivating(null);
      setLoadingModel(null);
    }
  };

  const handleRestart = async (slot) => {
    const svc = SLOT_TO_SERVICE[slot];
    if (restartingRef.current) return;
    if (!(await confirm({
      title: `Restart ${svc}?`,
      message: 'The model it serves is unavailable until it has loaded again.',
      confirmLabel: 'Restart',
    }))) return;
    if (restartingRef.current) return;
    restartingRef.current = true;
    setRestarting(slot);
    setRestartError(null);
    // A refused stop/start (409 gate, 5xx) must not look like success: show the
    // backend's detail.
    const call = async (action) => {
      const res = await fetch(`/api/services/${svc}/${action}`, { method: 'POST' });
      if (!res.ok) {
        throw new Error(`${action} failed: ${await errorDetail(res, `HTTP ${res.status}`)}`);
      }
    };
    try {
      await call('stop');
      await new Promise(r => setTimeout(r, 1000));
      await call('start');
    } catch (e) {
      setRestartError(`Restart of ${svc} failed: ${e.message}`);
    } finally {
      restartingRef.current = false;
      setRestarting(null);
    }
  };

  const handleResume = (m) => {
    if (m.repo_id) {
      dl.start(m.repo_id, m.name);
      return;
    }
    // The marker does not say which repo it was: let the user enter it.
    setDlName(m.name);
    repoInputRef.current?.focus();
  };

  const handleDeletePartial = (m) => deleting.run(m.name, async () => {
    if (!(await confirm({
      title: `Delete ${m.name}?`,
      message: `This deletes the incomplete download ${m.name}`
        + `${m.size_gb != null ? ` (${m.size_gb} GB)` : ''} and its files. It cannot be undone.`,
      confirmLabel: 'Delete',
      danger: true,
    }))) return;
    setPartialError(null);
    try {
      await deleteIncompleteDownload(m.name);
    } catch (e) {
      setPartialError(`${m.name}: ${e.message}`);
    }
    await loadVllm();
  });

  const partials = incompleteOf(vllmData);
  const downloadingName = dl.running ? dl.dlStatus?.local_name : null;

  const handleRepoChange = (val) => {
    setDlRepo(val);
    if (!dlName || dlName === deriveLocalName(dlRepo)) {
      setDlName(deriveLocalName(val));
    }
  };

  return (
    <div className="vllm-section">
      <div className="vllm-section-header">vLLM Models</div>

      {vllmError && <Unavailable what="vLLM models" reason={vllmError} />}
      {!vllmData ? (!vllmError && <div className="loading">Loading models…</div>) : (
      <>
      {/* Active Slots */}
      <div className="vllm-subsection-label">Active Slots</div>
      {restartError && <div className="error-message" role="alert">{restartError}</div>}
      <table className="models-table">
        <thead>
          <tr>
            <th>Slot</th>
            <th>Active Model</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(SLOT_LABELS).map(([slot, label]) => {
            const active = vllmData.slots?.[slot];
            return (
              <tr key={slot}>
                <td className="model-name">{label}</td>
                <td>{active || <span className="empty-slot">—</span>}</td>
                <td>
                  {active && (
                    <button
                      className="action-btn restart-btn"
                      onClick={() => handleRestart(slot)}
                      disabled={restarting !== null}
                      title={`Restart ${SLOT_TO_SERVICE[slot]}`}
                    >
                      {restarting === slot ? 'Restarting…' : 'Restart Service'}
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>

      {/* In /data/models/vllm: downloaded or registered */}
      <div className="vllm-subsection-label">Ready for vLLM</div>
      {loadError && <div className="error-message" role="alert">Load failed: {loadError}</div>}
      <table className="models-table">
        <thead>
          <tr>
            <th>Name</th>
            <th>Size</th>
            <th>Load to Slot</th>
          </tr>
        </thead>
        <tbody>
          {(vllmData.models || []).length === 0 ? (
            <tr>
              <td colSpan="3" className="empty">
                No models yet. Download one, or register one from Local Models below.
              </td>
            </tr>
          ) : (
            vllmData.models.map((m) => (
              <tr key={m.name}>
                <td className="model-name">
                  {m.name}
                  {m.registered_from && (
                    <div className="model-path" title="Registered from disk, not copied">
                      → {m.registered_from}
                    </div>
                  )}
                </td>
                <td>{m.size_gb} GB</td>
                <td>
                  <div className="load-row">
                    <select
                      className="slot-select"
                      aria-label={`Slot to load ${m.name} into`}
                      value={loadTarget[m.name] || 'pair-a'}
                      onChange={e => setLoadTarget(prev => ({ ...prev, [m.name]: e.target.value }))}
                    >
                      {Object.entries(SLOT_LABELS).map(([k, v]) => (
                        <option key={k} value={k}>{v}</option>
                      ))}
                    </select>
                    <Btn size="sm" disabled={activating !== null} onClick={() => handleLoad(m.name)} aria-label={`Load ${m.name}`}>
                      {loadingModel === m.name ? 'Loading…' : 'Load'}
                    </Btn>
                  </div>
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>

      {/* Partial downloads (#398): a failed, cancelled or cut-off download into
          a directory keeps its .downloading marker and is not loadable. */}
      {partials.length > 0 && (
        <>
          <div className="vllm-subsection-label">Incomplete downloads</div>
          {partialError && <div className="error-message" role="alert">Delete failed: {partialError}</div>}
          <table className="models-table" aria-label="Incomplete downloads">
            <thead>
              <tr>
                <th>Name</th>
                <th>Size</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {partials.map((m) => (
                <tr key={m.name}>
                  <td className="model-name">
                    {m.name}
                    <div className="model-path">
                      {m.repo_id ? `from ${m.repo_id}` : 'repo unknown'}
                    </div>
                  </td>
                  <td>{m.size_gb != null ? `${m.size_gb} GB` : '?'}</td>
                  <td>
                    {downloadingName === m.name ? (
                      <span className="empty-slot">Downloading…</span>
                    ) : (
                      <div className="load-row">
                        <Btn
                          size="sm"
                          disabled={dl.busy}
                          onClick={() => handleResume(m)}
                          aria-label={`Resume ${m.name}`}
                          title={m.repo_id
                            ? `Download ${m.repo_id} into ${m.name} again; finished files are kept`
                            : 'The repo is unknown: enter it under Download by repo id'}
                        >
                          Resume
                        </Btn>
                        <Btn
                          size="sm"
                          variant="red"
                          disabled={deleting.isBusy(m.name)}
                          onClick={() => handleDeletePartial(m)}
                          aria-label={`Delete ${m.name}`}
                        >
                          {deleting.isBusy(m.name) ? 'Deleting…' : 'Delete'}
                        </Btn>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      </>
      )}

      {/* Download by exact repo id */}
      <div className="vllm-subsection-label">Download by repo id</div>
      <div className="dl-form">
        <div className="dl-field">
          <label htmlFor={repoId}>Repo ID</label>
          <input
            id={repoId}
            ref={repoInputRef}
            type="text"
            placeholder="e.g. Qwen/Qwen2.5-32B-Instruct"
            value={dlRepo}
            onChange={e => handleRepoChange(e.target.value)}
            disabled={dl.running}
          />
        </div>
        <div className="dl-field">
          <label htmlFor={nameId}>Save as</label>
          <input
            id={nameId}
            type="text"
            placeholder="e.g. qwen2.5-32b"
            value={dlName}
            onChange={e => setDlName(e.target.value)}
            disabled={dl.running}
          />
        </div>
        <Btn
          size="sm"
          disabled={!dlRepo.trim() || !dlName.trim() || dl.busy}
          onClick={() => dl.start(dlRepo.trim(), dlName.trim())}
        >
          {dl.running ? 'Downloading…' : dl.starting ? 'Starting…' : 'Download'}
        </Btn>
      </div>

      <DownloadStatus dl={dl} />
    </div>
  );
}

function LocalModelsSection({ refreshKey, onRegistered }) {
  const [data, setData]         = useState({ roots: [], models: [] });
  const [scannedFor, setScannedFor] = useState(null);  // refreshKey of the last finished scan
  const [rescanning, setRescanning] = useState(false);
  const [error, setError]       = useState(null);
  const [names, setNames]       = useState({});      // { path: name to register as }
  const [busy, setBusy]         = useState(null);    // path being registered

  // The effect's scan sets no state synchronously (#288): "Scanning…" is derived
  // from whether the scan for the current refreshKey has finished.
  const scan = useCallback((key) => getLocalModels().then(
    (d) => { setData(d); setError(null); },
    (e) => setError(e.message),
  ).finally(() => setScannedFor(key)), []);

  useEffect(() => { scan(refreshKey); }, [scan, refreshKey]);

  const rescan = async () => {
    setRescanning(true);
    setError(null);
    try {
      await scan(refreshKey);
    } finally {
      setRescanning(false);
    }
  };
  const scanning = rescanning || scannedFor !== refreshKey;

  const handleRegister = async (m) => {
    const name = (names[m.path] ?? m.name).trim();
    setBusy(m.path);
    setError(null);
    try {
      await registerLocalModel(m.path, name);
      await rescan();
      onRegistered?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(null);
    }
  };

  const roots = data.roots?.length ? data.roots : ['/data/models', '/data/checkpoints'];

  return (
    <div className="vllm-section">
      <div className="local-header">
        <div className="vllm-section-header">Local Models</div>
        <Btn size="sm" onClick={rescan} disabled={scanning}>
          {scanning ? 'Scanning…' : 'Rescan'}
        </Btn>
      </div>

      <div className="local-note">
        Models already on the workstation, including fine-tuned checkpoints. To add your
        own, copy the model folder onto the host (scp, rsync or a USB drive) under{' '}
        <code>{roots[0]}/&lt;name&gt;/</code> or <code>{roots[1]}/&lt;run&gt;/</code>,
        then press Rescan. A folder counts as a model when it holds{' '}
        <code>config.json</code> (Hugging Face format), <code>*.safetensors</code> or{' '}
        <code>*.gguf</code> files. Hugging Face format models can be registered for
        vLLM: the entry links to the folder, so nothing is copied or downloaded.
      </div>

      {error && <div className="error-message">{error}</div>}

      <table className="models-table">
        <thead>
          <tr>
            <th>Name</th>
            <th>Format</th>
            <th>Size</th>
            <th>Use with vLLM</th>
          </tr>
        </thead>
        <tbody>
          {data.models.length === 0 ? (
            <tr>
              <td colSpan="4" className="empty">
                {scanning ? 'Scanning…' : `No models found under ${roots.join(' or ')}`}
              </td>
            </tr>
          ) : (
            data.models.map((m) => (
              <tr key={m.path}>
                <td className="model-name">
                  {m.name}
                  <div className="model-path">{m.path}</div>
                </td>
                <td>{FORMAT_LABELS[m.format] || m.format}</td>
                <td>{m.size_gb} GB</td>
                <td>
                  {m.registered_as ? (
                    <span className="registered">Registered as {m.registered_as}</span>
                  ) : m.registerable ? (
                    <div className="load-row">
                      <input
                        className="register-name"
                        type="text"
                        value={names[m.path] ?? m.name}
                        onChange={e => setNames(prev => ({ ...prev, [m.path]: e.target.value }))}
                        disabled={busy !== null}
                        aria-label={`Name to register ${m.name} as`}
                      />
                      <Btn
                        size="sm"
                        disabled={busy !== null || !(names[m.path] ?? m.name).trim()}
                        onClick={() => handleRegister(m)}
                      >
                        {busy === m.path ? 'Registering…' : 'Register'}
                      </Btn>
                    </div>
                  ) : (
                    <span
                      className="empty-slot"
                      title="vLLM loads Hugging Face format (config.json) directories"
                    >
                      —
                    </span>
                  )}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

function HfBrowseSection({ dl }) {
  const [query, setQuery]         = useState('');
  const [task, setTask]           = useState('text-generation');
  const [results, setResults]     = useState(null);
  const [searching, setSearching] = useState(false);
  const [error, setError]         = useState(null);
  const [note, setNote]           = useState(null);

  const canSearch = Boolean(query.trim() || task) && !searching;

  const handleSearch = async () => {
    if (!canSearch) return;
    setSearching(true);
    setError(null);
    setNote(null);
    try {
      const data = await searchHuggingFace(query.trim(), task);
      setResults(data.results || []);
    } catch (err) {
      setError(err.message);
      setResults(null);
    } finally {
      setSearching(false);
    }
  };

  const handleDownload = async (r) => {
    setNote(null);
    if (await dl.start(r.id, r.suggested_name || deriveLocalName(r.id).toLowerCase())) {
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
          disabled={searching}
        />
        <select
          className="slot-select"
          value={task}
          onChange={e => setTask(e.target.value)}
          aria-label="Task"
        >
          {HF_TASKS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <Btn size="sm" disabled={!canSearch} onClick={handleSearch}>
          {searching ? 'Searching…' : 'Search'}
        </Btn>
      </div>

      {error && <div className="error-message">{error}</div>}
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

// Ollama was removed: every model is a vLLM checkpoint under /data/models/vllm,
// downloaded from Hugging Face and assigned to a slot below.
export function ModelsTab() {
  const [mode, setMode] = useState('installed');   // 'installed' | 'hf'
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey(k => k + 1), []);
  const dl = useVllmDownload(refresh);

  return (
    <div className="models-tab">
      <div className="models-mode" role="tablist">
        <button
          role="tab"
          aria-selected={mode === 'installed'}
          className={`models-mode-btn ${mode === 'installed' ? 'active' : ''}`}
          onClick={() => setMode('installed')}
        >
          Installed
        </button>
        <button
          role="tab"
          aria-selected={mode === 'hf'}
          className={`models-mode-btn ${mode === 'hf' ? 'active' : ''}`}
          onClick={() => setMode('hf')}
        >
          Browse Hugging Face
        </button>
      </div>

      {mode === 'installed' ? (
        <>
          <VllmModelsSection refreshKey={refreshKey} dl={dl} />
          <LocalModelsSection refreshKey={refreshKey} onRegistered={refresh} />
        </>
      ) : (
        <HfBrowseSection dl={dl} />
      )}
    </div>
  );
}
