import { useState, useEffect, useRef, useCallback } from 'react';
import { getVllmLocalModels, activateVllmModel } from '../../utils/resourcesAPI';
import { Btn } from '../Btn';
import { LiveStatus } from '../LiveStatus';
import { useDialogs } from '../../hooks/useDialogs';
import { useApp } from '../../context/useApp';
import { Unavailable } from '../Unavailable';
import { useDeliveredFailure } from '../../hooks/useDeliveredFailure';
import { SLOT_LABELS, SLOT_TO_SERVICE } from '../../utils/models';
import { VllmSlotsTable } from './VllmSlotsTable';
import { IncompleteDownloads } from './IncompleteDownloads';
import { DownloadByRepoForm } from './DownloadByRepoForm';
import { DownloadStatus } from './DownloadStatus';

export function VllmModelsSection({ refreshKey, dl }) {
  const [vllmData, setVllmData]       = useState(null);           // null until the first answer
  const [vllmError, setVllmError]     = useState(null);
  const [loadError, setLoadError]     = useState(null);
  const [loadTarget, setLoadTarget]   = useState({});     // { modelName: slotKey }
  const [activating, setActivating]   = useState(null);   // slotKey being set
  const [loadingModel, setLoadingModel] = useState(null); // model being loaded (#288)
  const [loaded, setLoaded]           = useState(null);   // the last successful Load
  const { state } = useApp();
  const { confirm, notifyIfGone } = useDialogs();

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
    // Ask before a slot's model is replaced (#288).
    if (current && current !== modelName
        && !(await confirm({
          title: `Replace ${current}?`,
          message: `${SLOT_LABELS[slot] || slot} is set to ${current}. Replace it with ${modelName}?`,
          confirmLabel: 'Replace',
        }))) {
      return;
    }
    setActivating(slot);
    setLoadingModel(modelName);
    setLoadError(null);
    setLoaded(null);
    try {
      await activateVllmModel(slot, modelName);
      setLoaded({ slot, model: modelName, lastSwitched: state.lastSwitched });
      await loadVllm(true);
    } catch (e) {
      const message = `${modelName} → ${SLOT_LABELS[slot] || slot}: ${e.message}`;
      setLoadError(message);
      notifyIfGone(`Load failed: ${message}`, { kind: 'error' });
    } finally {
      setActivating(null);
      setLoadingModel(null);
    }
  };

  // Load only repoints the slot link, which vLLM reads when it starts. A later
  // switch has recreated the containers, so there is nothing left to say.
  let loadedText = null;
  let serving = false;
  if (loaded && loaded.lastSwitched === state.lastSwitched) {
    const service = SLOT_TO_SERVICE[loaded.slot];
    serving = !state.switching && !state.statusError && state.runningServices.includes(service)
      && ['running', 'degraded'].includes(state.services[service]?.status);
    loadedText = `${SLOT_LABELS[loaded.slot]} is now set to ${loaded.model}. ` + (serving
      ? `${service} is running and keeps the model it started with until it restarts. `
        + 'To switch it now, press Restart Service under Active Slots.'
      : `It is used the next time a loadout with ${service} is activated.`);
  }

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
      <VllmSlotsTable vllmData={vllmData}
        onRestart={(slot) => setLoaded((l) => (l?.slot === slot ? null : l))} />

      {/* In /data/models/vllm: downloaded or registered */}
      <div className="vllm-subsection-label">Ready for vLLM</div>
      {loadError && <div className="error-message" role="alert">Load failed: {loadError}</div>}
      <LiveStatus className={serving ? 'warning-banner' : 'local-note'}>{loadedText}</LiveStatus>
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

      <IncompleteDownloads vllmData={vllmData} dl={dl} loadVllm={loadVllm} />
      </>
      )}

      <DownloadByRepoForm dl={dl} />

      <DownloadStatus dl={dl} />
    </div>
  );
}
