import { useState, useEffect, useRef, useCallback, useId } from 'react';
import {
  getVllmLocalModels, activateVllmModel, downloadVllmModel, getVllmDownloadStatus,
  cancelVllmDownload, deleteIncompleteDownload,
  searchHuggingFace, getLocalModels, registerLocalModel,
} from '../utils/resourcesAPI';
import { Btn } from './Btn';
import { LiveStatus } from './LiveStatus';
import { useDialogs } from '../hooks/useDialogs';
import { useInFlight } from '../hooks/useInFlight';
import { useApp } from '../context/useApp';
import { withService } from '../utils/serviceActions';
import { usePoll } from '../hooks/usePoll';
import { apiError, asSentence, busyText } from '../utils/apiErrors';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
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

// /status env_write_pending as it is now; `lastPolled` when it cannot be read
// (the API still refuses the start then).
async function readEnvWritePending(lastPolled) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), 5000);
  try {
    const res = await fetch('/status', { signal: abort.signal });
    return res.ok ? (await res.json()).env_write_pending : lastPolled;
  } catch {
    return lastPolled;
  } finally {
    clearTimeout(timer);
  }
}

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

// Labels of the slots that point at the model directory `name`.
const slotsServing = (data, name) => Object.entries(data?.slots || {})
  .filter(([, model]) => model === name)
  .map(([slot]) => SLOT_LABELS[slot] || slot);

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

// One vLLM download at a time (the backend enforces it); shared by the
// by-repo form and the Hugging Face browser so both show the same progress.
function useVllmDownload(onDone) {
  const [dlStatus, setDlStatus] = useState({});
  const [dlError, setDlError]   = useState(null);
  const [stale, setStale]       = useState(false);  // the last status poll failed
  const [starting, setStarting] = useState(false);
  const startingRef = useRef(false);  // two clicks in one tick both see the old state
  const statusRef = useRef(null);     // the last status; null until the backend has answered
  const writesRef = useRef(0);        // our own changes: an answer asked for before one is stale
  const onDoneRef = useRef(onDone);
  // Updated after render, not during it (#288 lint: react-hooks/refs).
  useEffect(() => { onDoneRef.current = onDone; });
  const { confirm } = useDialogs();

  const show = (status) => {
    setStale(false);
    statusRef.current = status;
    setDlStatus(status);
  };

  // Asks until the first answer (a download may have been started before this
  // page was opened), then only while one is active.
  usePoll(async ({ active, signal }) => {
    const before = statusRef.current;
    if (before && !ACTIVE_DL.has(before.status)) return;
    const writes = writesRef.current;
    const s = await getVllmDownloadStatus({ signal });
    if (!active() || writes !== writesRef.current) return;
    // A failed poll (null) keeps the last status and says it is old: the next one tries again.
    if (!s) {
      setStale(true);
      return;
    }
    show(s);
    // done, error or cancelled: the model lists have changed
    if (before && !ACTIVE_DL.has(s.status)) onDoneRef.current?.();
  }, 2000);

  const start = async (repoId, localName) => {
    if (startingRef.current) return false;
    startingRef.current = true;
    setStarting(true);
    setDlError(null);
    try {
      // Ask before downloading into a finished model (#398). Without the list,
      // or for a registered (linked) model, the backend refuses with its reason.
      const local = await getVllmLocalModels().catch(() => null);
      const existing = local?.models?.find(m => m.name === localName);
      const overwrite = Boolean(existing && !existing.registered_from);
      if (overwrite) {
        const slots = slotsServing(local, localName);
        const served = slots.length ? `, and ${slots.join(' and ')} serves it` : '';
        if (!(await confirm({
          title: `Replace ${localName}?`,
          message: `${localName} is already in the vLLM model directory${served}. Downloading ${repoId} into it overwrites files of the same name. Until the download finishes, also after a cancel or failure partway, it cannot be loaded into a slot.`,
          confirmLabel: 'Replace',
          danger: true,
        }))) return false;
      }
      await downloadVllmModel(repoId, localName, { overwrite });
      writesRef.current += 1;
      show({ status: 'running', repo_id: repoId, local_name: localName });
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
      // Not when the poll has already seen the end of it (#398).
      if (statusRef.current?.status === 'running') {
        writesRef.current += 1;
        show({ ...statusRef.current, status: 'cancelling' });
      }
    } catch (e) {
      setDlError(e.message);
    }
  };

  const running = ACTIVE_DL.has(dlStatus?.status);
  // `busy`: no other download can be started.
  return { dlStatus, dlError, stale, start, cancel, running, starting, busy: running || starting };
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
  const { dlStatus, dlError, stale } = dl;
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
          <LiveStatus className="busy-message">
            {stale && 'The download status could not be read; this is the last progress received. Retrying.'}
          </LiveStatus>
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
  const [restartError, setRestartError] = useState(null);  // { text, busy }
  const restartingRef = useRef(false);  // two clicks in one tick both see the old state
  const deletion = useInFlight();
  const [deleteError, setDeleteError] = useState(null);
  const { confirm } = useDialogs();
  const repoId = useId();
  const nameId = useId();
  // A start/stop of a slot's service this tab has in flight, from any page.
  const { state, serviceActionStarted, serviceActionEnded, refreshServices } = useApp();
  // A ref: the answer to the confirm dialog comes after the render that asked.
  const envPendingRef = useRef(null);
  useEffect(() => { envPendingRef.current = state.envWritePending; }, [state.envWritePending]);
  const [dlRepo, setDlRepo]           = useState('');
  const [dlName, setDlName]           = useState('');

  const failed = useDeliveredFailure(); // the list, read again after an action
  const { deliver, forget } = failed;
  const latest = useRef(0);                                      // the newest read of the list

  // A promise chain, so the effect below sets no state synchronously (#288).
  // `asked`: the user's action reads it again, so a failure is an alert.
  // Only the newest read is shown: an older one answering late, failed or not,
  // is dropped, so a stale failure never alerts after a newer success.
  const loadVllm = useCallback((asked) => {
    latest.current += 1;
    const read = latest.current;
    return getVllmLocalModels().then((data) => {
      if (read !== latest.current) return;
      forget();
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
      if (read !== latest.current) return;
      // Keep what was last shown (if anything); say the refresh failed.
      setVllmError(e.message);
      // Only the first read is not asked for, and nothing has been delivered then.
      if (asked) deliver('vllm');
    });
  }, [deliver, forget]);

  // The first read is page content. A later refreshKey is a Register or a
  // finished download: the user's action, so a failure is an alert, again on
  // a repeat.
  const mountKey = useRef(refreshKey);
  useEffect(() => { loadVllm(refreshKey !== mountKey.current); }, [loadVllm, refreshKey]);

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
      await loadVllm(true);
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
    try {
      // One hold for both requests, so nothing else starts or stops it in between.
      await withService(svc, async (send) => {
        let stopped = false;
        // A refused stop/start (409 gate, 5xx) must not look like success: show
        // the backend's detail.
        const call = async (action) => {
          serviceActionStarted(svc, action === 'start' ? 'starting' : 'stopping');
          const res = await send(action);
          if (!res.ok) {
            const error = await apiError(res, `HTTP ${res.status}`);
            error.action = action;
            throw error;
          }
        };
        // The start would be refused (409) after the stop had been done: do neither.
        // Asked now, as the last poll may be from before a write failed.
        const pending = await readEnvWritePending(envPendingRef.current);
        if (pending) {
          setRestartError({ text: `Restart of ${svc} refused: ${pending.message}`, busy: false });
          return;
        }
        try {
          await call('stop');
          stopped = true;
          await new Promise(r => setTimeout(r, 1000));
          await call('start');
        } catch (e) {
          const busy = busyText(e, svc);
          const why = e.action ? `${e.action} failed: ${e.message}` : e.message;
          // Not "has not been started": whoever holds the service may be starting it.
          const left = stopped ? ` This restart stopped ${svc} but did not start it.` : '';
          setRestartError({ text: busy ? (left ? asSentence(busy) + left : busy) : `Restart of ${svc} failed: ${why}`, busy: Boolean(busy) });
        } finally {
          await refreshServices();
          serviceActionEnded(svc);
        }
      });
    } finally {
      restartingRef.current = false;
      setRestarting(null);
    }
  };

  const handleDelete = (d) => deletion.run(d.name, async () => {
    if (!(await confirm({
      title: `Delete ${d.name}?`,
      message: `The incomplete download${d.repo_id ? ` of ${d.repo_id}` : ''} (${d.size_gb} GB) is removed from the vLLM model directory. This cannot be undone.`,
      confirmLabel: 'Delete',
      danger: true,
    }))) return;
    setDeleteError(null);
    try {
      await deleteIncompleteDownload(d.name);
    } catch (e) {
      setDeleteError(`${d.name}: ${e.message}`);
    }
    await loadVllm(true);
  });

  // The download in progress has its own progress box, not a row here.
  const incomplete = (vllmData?.incomplete_downloads || [])
    .filter(d => !(dl.running && d.name === dl.dlStatus.local_name));

  const handleRepoChange = (val) => {
    setDlRepo(val);
    if (!dlName || dlName === deriveLocalName(dlRepo)) {
      setDlName(deriveLocalName(val));
    }
  };

  const listNotice = vllmError && (
    <Unavailable key={failed.key('vllm')} role={failed.role('vllm')} what="vLLM models" reason={vllmError} />
  );
  // Above a list already shown it is news: in the status region, or an alert of
  // its own after an action. Instead of the list it is the content.
  const inRegion = vllmData && !failed.role('vllm');

  return (
    <div className="vllm-section">
      <div className="vllm-section-header">vLLM Models</div>

      <LiveStatus>{inRegion && listNotice}</LiveStatus>
      {!inRegion && listNotice}
      {!vllmData ? (!vllmError && <div className="loading">Loading models…</div>) : (
      <>
      {/* Active Slots */}
      <div className="vllm-subsection-label">Active Slots</div>
      {restartError && !restartError.busy && <div className="error-message" role="alert">{restartError.text}</div>}
      <LiveStatus className="busy-message">{restartError?.busy ? restartError.text : null}</LiveStatus>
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
            const pending = state.pendingServices[SLOT_TO_SERVICE[slot]];
            return (
              <tr key={slot}>
                <td className="model-name">{label}</td>
                <td>{active || <span className="empty-slot">—</span>}</td>
                <td>
                  {active && (
                    <button
                      className="action-btn restart-btn"
                      onClick={() => handleRestart(slot)}
                      disabled={restarting !== null || Boolean(pending)}
                      title={`Restart ${SLOT_TO_SERVICE[slot]}`}
                    >
                      {restarting === slot ? 'Restarting…'
                        : pending === 'starting' ? 'Starting…'
                        : pending === 'stopping' ? 'Stopping…' : 'Restart Service'}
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

      {deleteError && <div className="error-message" role="alert">Delete failed: {deleteError}</div>}
      {incomplete.length > 0 && (
        <>
          <div className="vllm-subsection-label">Incomplete downloads</div>
          <table className="models-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Size</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {incomplete.map((d) => {
                const slots = slotsServing(vllmData, d.name);
                return (
                  <tr key={d.name}>
                    <td className="model-name">
                      {d.name}
                      <div className="model-path">
                        {d.repo_id ? `from ${d.repo_id}` : 'Repo unknown: delete it and download again'}
                      </div>
                      {slots.length > 0 && (
                        <div className="model-path">
                          {slots.join(' and ')} points at it: load another model there before deleting.
                        </div>
                      )}
                    </td>
                    <td>{d.size_gb} GB</td>
                    <td>
                      <div className="load-row">
                        <Btn
                          size="sm"
                          disabled={!d.repo_id || dl.busy || deletion.isBusy(d.name)}
                          onClick={() => dl.start(d.repo_id, d.name)}
                          aria-label={`Resume ${d.name}`}
                        >
                          Resume
                        </Btn>
                        <Btn
                          size="sm"
                          variant="red"
                          disabled={slots.length > 0 || deletion.isBusy(d.name)}
                          onClick={() => handleDelete(d)}
                          aria-label={`Delete ${d.name}`}
                        >
                          {deletion.isBusy(d.name) ? 'Deleting…' : 'Delete'}
                        </Btn>
                      </div>
                    </td>
                  </tr>
                );
              })}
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
            type="text"
            placeholder="e.g. Qwen/Qwen2.5-32B-Instruct"
            value={dlRepo}
            onChange={e => handleRepoChange(e.target.value)}
            disabled={dl.busy}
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
            disabled={dl.busy}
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
  const [data, setData]         = useState(null);    // null until a scan is answered
  const [scanFailed, setScanFailed] = useState(false);  // the last scan: `data` may be an older one
  const [scannedFor, setScannedFor] = useState(null);  // refreshKey of the last finished scan
  const [rescanning, setRescanning] = useState(false);
  const [error, setError]       = useState(null);
  const [names, setNames]       = useState({});      // { path: name to register as }
  const [busy, setBusy]         = useState(null);    // path being registered
  // An error that follows the user's action (Rescan, Register, a finished
  // download) is an alert, read again when it repeats; the first scan's is page
  // content.
  const failed = useDeliveredFailure();
  const { deliver, forget } = failed;

  // The effect's scan sets no state synchronously (#288): "Scanning…" is derived
  // from whether the scan for the current refreshKey has finished.
  const scan = useCallback((key, asked) => getLocalModels().then(
    (d) => { setData(d); setScanFailed(false); setError(null); forget(); },
    (e) => {
      setScanFailed(true);
      setError(e.message);
      if (asked) deliver('error');
      else forget();
    },
  ).finally(() => setScannedFor(key)), [deliver, forget]);

  const mountKey = useRef(refreshKey);
  useEffect(() => { scan(refreshKey, refreshKey !== mountKey.current); }, [scan, refreshKey]);

  const rescan = async () => {
    setRescanning(true);
    setError(null);
    try {
      await scan(refreshKey, true);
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
      deliver('error');
    } finally {
      setBusy(null);
    }
  };

  const roots = data?.roots?.length ? data.roots : ['/data/models', '/data/checkpoints'];
  let emptyText = `No models found under ${roots.join(' or ')}`;
  if (scanning) emptyText = 'Scanning…';
  else if (scanFailed) emptyText = 'Local models could not be read';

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

      {error && (
        <div key={failed.key('error')} className="error-message" role={failed.role('error')}>{error}</div>
      )}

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
          {!data?.models.length ? (
            <tr>
              <td colSpan="4" className="empty">
                {emptyText}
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
  const failed = useDeliveredFailure(); // a failed Search is an alert, again on a repeat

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
      failed.deliver('search');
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
  // A Register changes only the vLLM list: the local list has been scanned again
  // by the Register itself, and a second scan would repeat its error.
  const [registered, setRegistered] = useState(0);
  const onRegistered = useCallback(() => setRegistered(k => k + 1), []);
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
          <VllmModelsSection refreshKey={`${refreshKey}.${registered}`} dl={dl} />
          <LocalModelsSection refreshKey={refreshKey} onRegistered={onRegistered} />
        </>
      ) : (
        <HfBrowseSection dl={dl} />
      )}
    </div>
  );
}
