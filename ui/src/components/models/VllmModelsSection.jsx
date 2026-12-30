import { useState, useEffect, useRef, useCallback, useId } from 'react';
import { getVllmLocalModels, activateVllmModel } from '../../utils/resourcesAPI';
import { errorNotice, noAnswer, noticeKind } from '../../utils/apiErrors';
import { Btn } from '../Btn';
import { LiveStatus } from '../LiveStatus';
import { useDialogs } from '../../hooks/useDialogs';
import { Unavailable } from '../Unavailable';
import { useDeliveredFailure } from '../../hooks/useDeliveredFailure';
import { SLOT_LABELS, distinctWarnings, preselectedSlot } from '../../utils/models';
import { useApp } from '../../context/useApp';
import { SkippedEntries, WarningLine, WarningNotes } from './ModelWarnings';
import { VllmSlotsTable } from './VllmSlotsTable';
import { IncompleteDownloads } from './IncompleteDownloads';
import { DownloadByRepoForm } from './DownloadByRepoForm';
import { DownloadStatus } from './DownloadStatus';

export function VllmModelsSection({ refreshKey, dl }) {
  const noteId = useId();
  const [vllmData, setVllmData]       = useState(null);           // null until the first answer
  const [vllmError, setVllmError]     = useState(null);
  const [loadError, setLoadError]     = useState(null);
  const [chosen, setChosen]           = useState({});     // { modelName: slotKey } of dropdowns the user has changed
  const [asked, setAsked]             = useState(null);   // { name, slot } from a press of Load until it has ended
  const [activating, setActivating]   = useState(null);   // slotKey being set
  const [loadingModel, setLoadingModel] = useState(null); // model being loaded (#288)
  const [loaded, setLoaded]           = useState({});     // { slotKey: model } of successful Loads
  const loads = useRef({});                               // { slotKey: how many succeeded }
  const { confirm, notifyIfGone } = useDialogs();

  // The dropdowns follow the active loadout until the user changes one. A Load
  // that was pressed keeps the slot it was pressed with, whatever becomes active.
  // Both what a dropdown shows and what Load sends come from slotFor().
  const { state } = useApp();
  // '' while the slot in use is not known (no /status answer outside a switch):
  // the default loadout's must not be shown as if it were.
  const preselected = state.settledServices ? preselectedSlot(state.settledServices) : '';
  const slotFor = (name) => chosen[name] || (asked?.name === name ? asked.slot : preselected);
  const choose = (name, slot) => setChosen((prev) => ({ ...prev, [name]: slot }));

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
    }, (e) => {
      if (read !== latest.current) return;
      // Keep what was last shown (if anything); say the refresh failed.
      setVllmError(e.message);
      // Only the first read is not asked for, and nothing has been delivered then.
      if (asked) deliver('vllm');
    });
  }, [deliver, forget]);

  // The first read is page content. A later refreshKey is a Register, a Rescan
  // or a finished download: the user's action, so a failure is an alert, again
  // on a repeat.
  const mountKey = useRef(refreshKey);
  useEffect(() => { loadVllm(refreshKey !== mountKey.current); }, [loadVllm, refreshKey]);

  const handleLoad = async (modelName) => {
    const slot = slotFor(modelName);
    setAsked({ name: modelName, slot });
    const current = vllmData?.slots?.[slot];
    // Ask before a slot's model is replaced (#288).
    if (current && current !== modelName
        && !(await confirm({
          title: `Replace ${current}?`,
          message: `${SLOT_LABELS[slot] || slot} is set to ${current}. Replace it with ${modelName}?`,
          confirmLabel: 'Replace',
        }))) {
      setAsked(null);
      return;
    }
    setActivating(slot);
    setLoadingModel(modelName);
    setLoadError(null);
    try {
      await activateVllmModel(slot, modelName);
      loads.current[slot] = (loads.current[slot] || 0) + 1;
      setLoaded((l) => ({ ...l, [slot]: modelName }));
      await loadVllm(true);
    } catch (e) {
      const target = `${modelName} → ${SLOT_LABELS[slot] || slot}`;
      // No answer (none in 60 s, resourcesAPI): the slot may have been set; the
      // slots read below say.
      const said = errorNotice(`loading ${target}`, e, `Load failed: ${target}`);
      setLoadError(said);
      notifyIfGone(said, { kind: noticeKind(e) });
      if (noAnswer(e)) await loadVllm(true);
    } finally {
      setActivating(null);
      setLoadingModel(null);
      setAsked(null);
    }
  };

  // Called when a restart begins; what it returns, when the restart has succeeded.
  // A Load made in between keeps its line.
  const onRestart = useCallback((slot) => {
    const before = loads.current[slot];
    return () => {
      if (loads.current[slot] !== before) return;
      setLoaded((l) => Object.fromEntries(Object.entries(l).filter(([k]) => k !== slot)));
    };
  }, []);
  const loadedSlots = Object.keys(SLOT_LABELS).filter((slot) => loaded[slot]);

  const warnings = distinctWarnings(vllmData?.models);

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
      <VllmSlotsTable vllmData={vllmData} onRestart={onRestart} />

      {/* In /data/models/vllm: downloaded or registered */}
      <div className="vllm-subsection-label">Ready for vLLM</div>
      {loadError && <div className="error-message" role="alert">{loadError}</div>}
      {/* Load only repoints the slot link, which vLLM reads when it starts. */}
      <LiveStatus className="local-note">
        {loadedSlots.length > 0 && (
          <>
            {loadedSlots.map((slot) => (
              <div key={slot}>{SLOT_LABELS[slot]} was set to {loaded[slot]}.</div>
            ))}
            <div>
              A vLLM server that is already running keeps its model until it restarts; one that
              is not running reads the slot when it starts. To restart a running one, use Restart
              Service under Active Slots, or stop its loadout and activate it again. The model name
              clients ask for does not change: each server keeps the one set in{' '}
              <code>docker/compose.inference.yml</code>. At <code>https://ai.local/v1</code>,{' '}
              <code>kovati-chat</code> also reaches the active loadout&apos;s chat model.
            </div>
          </>
        )}
      </LiveStatus>
      <WarningNotes warnings={warnings} idBase={noteId} />
      <SkippedEntries skipped={vllmData.skipped} />
      {!preselected && vllmData.models?.length > 0 && (
        <div id={`${noteId}-slot`} className="local-note">
          The slot in use is not known yet. Choose a slot before you press Load.
        </div>
      )}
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
                No models yet. Download one, or copy your own: see Local Models below.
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
                      value={slotFor(m.name)}
                      onChange={e => choose(m.name, e.target.value)}
                    >
                      {!slotFor(m.name) && <option value="" disabled>Choose a slot</option>}
                      {Object.entries(SLOT_LABELS).map(([k, v]) => (
                        <option key={k} value={k}>{v}</option>
                      ))}
                    </select>
                    <Btn size="sm" busy={loadingModel === m.name} disabled={activating !== null || Boolean(m.warning) || !slotFor(m.name)} onClick={() => handleLoad(m.name)} aria-label={`Load ${m.name}`}
                      aria-describedby={m.warning ? `${noteId}-${warnings.indexOf(m.warning)}`
                        : slotFor(m.name) ? undefined : `${noteId}-slot`}>
                      {loadingModel === m.name ? 'Loading…' : 'Load'}
                    </Btn>
                  </div>
                  {m.warning && <WarningLine warnings={warnings} warning={m.warning} />}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>

      {vllmData.not_ready?.length > 0 && (
        <>
          <div className="vllm-subsection-label">Not ready for vLLM</div>
          <table className="models-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Size</th>
              </tr>
            </thead>
            <tbody>
              {vllmData.not_ready.map((m) => (
                <tr key={m.name}>
                  <td className="model-name">
                    {m.name}
                    <div className="model-path">{m.reason}</div>
                  </td>
                  <td>{m.size_gb} GB</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      <IncompleteDownloads vllmData={vllmData} dl={dl} loadVllm={loadVllm} />
      </>
      )}

      <DownloadByRepoForm dl={dl} local={vllmData} />

      <DownloadStatus dl={dl} />
    </div>
  );
}
