import { useState, useEffect, useRef } from 'react';
import { BusyButton } from '../BusyButton';
import { LiveStatus } from '../LiveStatus';
import { useDialogs } from '../../hooks/useDialogs';
import { useApp } from '../../context/useApp';
import { withService } from '../../utils/serviceActions';
import { apiError, asSentence, busyText, errorNotice, noAnswer } from '../../utils/apiErrors';
import { SLOT_LABELS, SLOT_TO_SERVICE } from '../../utils/models';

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

export function VllmSlotsTable({ vllmData, onRestart }) {
  const [restarting, setRestarting]   = useState(null);   // slotKey being restarted
  const [restartError, setRestartError] = useState(null);  // { text, busy }
  const restartingRef = useRef(false);  // two clicks in one tick both see the old state
  const { confirm, notifyIfGone } = useDialogs();
  // A start/stop of a slot's service this tab has in flight, from any page.
  const { state, serviceActionStarted, serviceActionEnded, refreshServices } = useApp();
  // A ref: the answer to the confirm dialog comes after the render that asked.
  const envPendingRef = useRef(null);
  useEffect(() => { envPendingRef.current = state.envWritePending; }, [state.envWritePending]);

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
    // It can leave the service stopped: said also after a tab or page change.
    const fail = (text, busy = false) => {
      setRestartError({ text, busy });
      notifyIfGone(text, { kind: busy ? 'warning' : 'error' });
    };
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
          fail(`Restart of ${svc} refused: ${pending.message}`);
          return;
        }
        const restarted = onRestart?.(slot);
        try {
          await call('stop');
          stopped = true;
          await new Promise(r => setTimeout(r, 1000));
          await call('start');
          restarted?.();
        } catch (e) {
          const busy = busyText(e, svc);
          const why = e.action ? `${e.action} failed: ${e.message}` : e.message;
          // Not "has not been started": whoever holds the service may be starting it.
          const left = stopped ? ` This restart stopped ${svc} but did not start it.` : '';
          // No answer to the stop or the start: it may have been done.
          const doing = stopped ? `starting ${svc} again after stopping it` : `stopping ${svc} to restart it`;
          if (!busy && noAnswer(e)) fail(errorNotice(doing, e));
          else fail(busy ? (left ? asSentence(busy) + left : busy) : `Restart of ${svc} failed: ${why}`, Boolean(busy));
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

  return (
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
                    <BusyButton
                      className="action-btn restart-btn"
                      onClick={() => handleRestart(slot)}
                      busy={restarting === slot}
                      disabled={restarting !== null || Boolean(pending)}
                      title={`Restart ${SLOT_TO_SERVICE[slot]}`}
                    >
                      {restarting === slot ? 'Restarting…'
                        : pending === 'starting' ? 'Starting…'
                        : pending === 'stopping' ? 'Stopping…' : 'Restart Service'}
                    </BusyButton>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </>
  );
}
