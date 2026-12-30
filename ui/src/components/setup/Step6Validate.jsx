/**
 * Step 6: Stack Validation
 *
 * A passed validation is remembered (`validated`), so resuming the wizard does
 * not run every check again; "Re-run checks" does. The stream is aborted when
 * the step unmounts.
 */

import { useState, useEffect, useCallback, useRef } from 'react';
import { setupAPI } from '../../utils/setupAPI';
import { readSSE } from './sseLines';
import { useStepFocus } from '../../hooks/useStepFocus';
import { NoAnswerYet } from '../NoAnswerYet';

export default function Step6Validate({ onComplete, onData, validated }) {
  const [checks, setChecks] = useState(validated ? ['✓ Validation passed (earlier in this setup)'] : []);
  const [status, setStatus] = useState(validated ? 'ok' : 'running'); // running | ok | failed
  const [passed, setPassed] = useState(0);
  const [total, setTotal] = useState(0);
  const controller = useRef(null);

  const validate = useCallback(async () => {
    controller.current?.abort();
    const ctl = new AbortController();
    controller.current = ctl;
    setStatus('running');
    setChecks([]);
    setPassed(0);
    setTotal(0);
    let ok = false;
    try {
      await readSSE(await setupAPI.validateStack(ctl.signal), (msg) => {
        if (ctl.signal.aborted) return;
        const match = msg.startsWith('Progress:') && msg.match(/(\d+)\/(\d+)/);
        if (match) {
          setPassed(parseInt(match[1]));
          setTotal(parseInt(match[2]));
          return;
        }
        if (msg.startsWith('✓ Validation complete')) ok = true;
        // ◇: opted out on this host, so not checked and not counted.
        if (/^[✓✗◇]/.test(msg)) setChecks(prev => [...prev, msg].slice(-60));
      });
    } catch (err) {
      if (ctl.signal.aborted) return;
      setChecks(prev => [...prev, `✗ Error: ${err.message}`]);
    }
    if (ctl.signal.aborted) return;
    onData?.({ validated: ok });
    setStatus(ok ? 'ok' : 'failed');
  }, [onData]);

  // Start once on mount unless this setup already passed; abort on unmount.
  const alreadyDone = useRef(validated);
  useEffect(() => {
    if (!alreadyDone.current) validate();
    return () => controller.current?.abort();
  }, [validate]);

  // "Re-run checks" goes while they run: the heading takes the focus.
  const [reruns, setReruns] = useState(0);
  const stepRef = useStepFocus(reruns);
  const rerun = () => {
    setReruns((n) => n + 1);
    validate();
  };

  return (
    <div className="setup-step" ref={stepRef}>
      <h2 tabIndex={-1}>Step 6: Stack Validation</h2>
      <p className="step-description">
        Checking secrets and the core services' health...
      </p>

      <div className="checks-list">
        {checks.map((check, i) => (
          <div key={i} className={`check-item ${check.includes('✓') ? 'passed' : ''}`}>
            {check}
          </div>
        ))}
      </div>
      {/* the checks' stream before its first line */}
      <NoAnswerYet waiting={status === 'running' && checks.length === 0 && total === 0} />

      {/* Resumed after a pass: no counts from this visit to show. */}
      {!(status === 'ok' && total === 0) && <div className="validation-summary">
        {/* No total: the run stopped before it counted anything. */}
        <p>{status === 'running' ? 'Checking…'
          : total === 0 ? 'The checks did not finish.'
            : `${passed} / ${total} checks passing`}</p>
        <div className="progress-dots">
          {Array.from({ length: total }).map((_, i) => (
            <span key={i} className={i < passed ? 'dot passed' : 'dot pending'}></span>
          ))}
        </div>
      </div>}

      {status === 'ok' && (
        <div className="step-actions">
          <button className="btn-secondary" onClick={rerun}>Re-run checks</button>
          <button className="btn-primary" onClick={() => onComplete()}>
            Next: Complete →
          </button>
        </div>
      )}
      {status === 'failed' && (
        <div className="step-actions">
          <button className="btn-primary" onClick={rerun}>Re-run checks</button>
        </div>
      )}
    </div>
  );
}
