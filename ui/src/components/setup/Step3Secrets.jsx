/**
 * Step 3: Secret Generation
 */

import { useState, useEffect, useRef } from 'react';
import { setupAPI } from '../../utils/setupAPI';
import { useStepFocus } from '../../hooks/useStepFocus';
import { errorNotice, noAnswer } from '../../utils/apiErrors';

// The generated secrets live in this step's state only: they are not handed to the
// wizard (which stored them in sessionStorage and spread them into steps 4-7).
// The backend returns new values only once, so the step asks once per wizard run
// and remembers that it did (`secretsGenerated`, #399).
//
// An empty answer alone does not mean nothing was generated: a request that
// failed, or was left, reloaded or closed with its tab, may have written the
// file, and the next one then answers empty. So the backup is confirmed after
// every successful answer, empty ones too: it says the secrets are in
// docker/.env, the server does not record whether anyone backed them up, and a
// new tab has nothing this one stored.
//
// Flags stored for this tab (never the values), each only ever set to true,
// choose the wording:
//   secretsRequested  a request was sent
//   secretsUncertain  one was sent while an earlier one had no recorded answer
//   secretsCreated    an answer held new values
//   secretsNone       an answer held none
export default function Step3Secrets({
  onComplete, onData, secretsGenerated, secretsRequested, secretsUncertain, secretsCreated, secretsNone,
}) {
  const [earlier] = useState(Boolean(secretsGenerated));   // as of this mount
  const [loading, setLoading] = useState(!earlier);
  const [secrets, setSecrets] = useState(null);
  const [checked, setChecked] = useState(false);
  const [revealed, setRevealed] = useState(false);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  // Retry goes with the error it was under: the heading takes the focus.
  const stepRef = useStepFocus(attempt);

  // The request, kept across StrictMode's second run of the effect: a second
  // POST would answer "nothing new" and the values of the first would be lost.
  const requestRef = useRef(null);

  useEffect(() => {
    if (earlier) return undefined;
    let cancelled = false;
    if (!requestRef.current) {
      // Stored before the POST: its answer may never arrive.
      onData(secretsRequested ? { secretsUncertain: true } : { secretsRequested: true });
      requestRef.current = setupAPI.generateSecrets().then((data) => {
        // also when the step has been left
        const some = Object.keys(data.secrets || {}).length > 0;
        onData({ secretsGenerated: true, ...(some ? { secretsCreated: true } : { secretsNone: true }) });
        return data;
      });
    }
    requestRef.current.then((data) => {
      if (cancelled) return;
      setSecrets(data.secrets || {});
      setLoading(false);
    }, (err) => {
      console.error('Secret generation failed:', err);
      if (cancelled) return;
      // No answer: secrets may have been written. Retry asks again, and its
      // answer then lists only those still missing (secretsUncertain).
      setError(noAnswer(err) ? errorNotice('generating the secrets', err)
        : `Secret generation failed: ${err.message || 'no reason given'}`);
      setLoading(false);
    });
    return () => { cancelled = true; };
  }, [attempt, earlier, onData, secretsRequested]);

  const retry = () => {
    requestRef.current = null;
    setError(null);
    setLoading(true);
    setAttempt((n) => n + 1);
  };
  const count = Object.keys(secrets || {}).length;
  // As far as this tab knows: an earlier one may have generated them.
  const noneNew = Boolean(secretsNone && !secretsCreated && !secretsUncertain);
  let description;
  if (count > 0) {
    description = `${count} new secrets were generated and written to docker/.env. Secrets already in the file were kept.`;
  } else if (noneNew) {
    description = 'Every platform secret already exists in docker/.env, so none was generated now. Make sure you have a secure backup of that file.';
  } else if (secretsUncertain && !secretsCreated) {
    description = 'No answer was recorded for an earlier request, so it is not known whether secrets were generated in this setup run. Any that were are in docker/.env on the host.';
  } else {
    description = 'Secrets were generated earlier in this setup run; the values are in docker/.env on the host.';
  }

  const downloadSecrets = () => {
    const content = Object.entries(secrets)
      .map(([k, v]) => `${k}=${v}`)
      .join('\n');
    
    const blob = new Blob([content], { type: 'text/plain' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    // Only the values generated now, not a copy of docker/.env.
    a.download = 'kovati-new-secrets.env';
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="setup-step" ref={stepRef}>
      <h2 tabIndex={-1}>Step 3: Secret Generation</h2>

      {loading ? (
        <p>Generating secrets...</p>
      ) : error ? (
        <>
          <div className="step-error" role="alert">{error}</div>
          <div className="step-actions">
            <button className="btn-primary" onClick={retry}>Retry</button>
          </div>
        </>
      ) : (
        <>
          <p className="step-description">{description}</p>

          {count > 0 && (
            <>
              <div className="secrets-list">
                {Object.entries(secrets).map(([key, value]) => (
                  <div key={key} className="secret-item">
                    <span className="secret-key">{key}</span>
                    <code className={revealed ? 'revealed' : 'redacted'}>
                      {revealed ? value : '••••••••••••••••••••••••••'}
                    </code>
                  </div>
                ))}
              </div>

              <button className="btn-secondary" onClick={() => setRevealed(!revealed)}>
                {revealed ? 'Hide Values' : 'Reveal All'}
              </button>

              <button className="btn-secondary" onClick={downloadSecrets}>
                ⬇ Download New Secrets
              </button>
            </>
          )}

          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={checked}
              onChange={(e) => setChecked(e.target.checked)}
            />
            I have saved a secure backup of my secrets
          </label>

          <div className="step-actions">
            <button
              className="btn-primary"
              onClick={() => onComplete()}
              disabled={!checked}
            >
              Next: Network →
            </button>
          </div>
        </>
      )}
    </div>
  );
}
