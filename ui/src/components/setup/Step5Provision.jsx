/**
 * Step 5: Container Provisioning
 *
 * The backend pulls one compose file at a time. "✗" lines are failures; the
 * step only offers Next when the stream ends with "✓ All images provisioned".
 *
 * A finished pull is remembered (`provisioned`), so resuming the wizard or
 * coming Back does not start the whole pull again; "Pull again" does. The
 * stream is aborted when the step unmounts.
 */

import { useState, useEffect, useCallback, useRef } from 'react';
import { setupAPI } from '../../utils/setupAPI';
import { readSSE } from './sseLines';
import { useStepFocus } from '../../hooks/useStepFocus';
import { NoAnswerYet } from '../NoAnswerYet';

export default function Step5Provision({ onComplete, onData, provisioned }) {
  const [progress, setProgress] = useState(provisioned ? 100 : 0);
  const [logs, setLogs] = useState(provisioned ? ['✓ All images provisioned (earlier in this setup)'] : []);
  const [status, setStatus] = useState(provisioned ? 'ok' : 'running'); // running | ok | failed
  // the API would not start the pull: what it said, as an alert
  const [refusal, setRefusal] = useState(null);
  const controller = useRef(null);

  const provision = useCallback(async () => {
    controller.current?.abort();
    const ctl = new AbortController();
    controller.current = ctl;
    setStatus('running');
    setProgress(0);
    setLogs([]);
    setRefusal(null);
    let ok = false;
    try {
      await readSSE(await setupAPI.provisionStack(ctl.signal), (msg) => {
        if (ctl.signal.aborted) return;
        setLogs(prev => [...prev, msg].slice(-50));
        const match = msg.startsWith('Progress:') && msg.match(/(\d+)\/(\d+)/);
        if (match) setProgress(Math.round((parseInt(match[1]) / parseInt(match[2])) * 100));
        if (msg.startsWith('✓ All images provisioned')) ok = true;
      });
    } catch (err) {
      if (ctl.signal.aborted) return;
      if (err.code === 'env_write_pending') setRefusal(err.message);
      else setLogs(prev => [...prev, `✗ Error: ${err.message}`]);
    }
    if (ctl.signal.aborted) return;
    onData?.({ provisioned: ok });
    setStatus(ok ? 'ok' : 'failed');
  }, [onData]);

  // Start once on mount unless this setup already pulled; abort on unmount.
  const alreadyDone = useRef(provisioned);
  useEffect(() => {
    if (!alreadyDone.current) provision();
    return () => controller.current?.abort();
  }, [provision]);

  // "Pull again" and "Retry pull" go while the pull runs: the heading takes the focus.
  const [reruns, setReruns] = useState(0);
  const stepRef = useStepFocus(reruns);
  const pullAgain = () => {
    setReruns((n) => n + 1);
    provision();
  };

  return (
    <div className="setup-step" ref={stepRef}>
      <h2 tabIndex={-1}>Step 5: Container Provisioning</h2>
      <p className="step-description">
        Pulling container images (~15–40 GB depending on configuration)...
      </p>

      <div className="progress-bar">
        <div className="progress-fill" style={{ width: `${progress}%` }}></div>
        <span className="progress-text">{progress}%</span>
      </div>

      <div className="logs-display">
        {logs.map((log, i) => (
          <div key={i} className="log-line">
            {log.startsWith('✓') || log.startsWith('✗') ? log : `→ ${log}`}
          </div>
        ))}
      </div>
      {/* the pull's stream before its first line */}
      <NoAnswerYet waiting={status === 'running' && logs.length === 0} />

      {refusal && <div className="step-error" role="alert">Images were not pulled: {refusal}</div>}

      {status === 'ok' && (
        <div className="step-actions">
          <button className="btn-secondary" onClick={pullAgain}>Pull again</button>
          <button className="btn-primary" onClick={() => onComplete()}>
            Next: Validate →
          </button>
        </div>
      )}
      {status === 'failed' && (
        <div className="step-actions">
          <button className="btn-primary" onClick={pullAgain}>Retry pull</button>
        </div>
      )}
    </div>
  );
}
