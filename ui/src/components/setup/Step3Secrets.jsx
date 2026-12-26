/**
 * Step 3: Secret Generation
 */

import { useState, useEffect, useRef } from 'react';
import { setupAPI } from '../../utils/setupAPI';

// The generated secrets live in this step's state only: they are not handed to the
// wizard (which stored them in sessionStorage and spread them into steps 4-7).
// The backend returns new values only once, so the step asks once per wizard run
// and remembers that it did (`secretsGenerated`, #399), and how many values that
// gave (`newSecretCount`): with none there is nothing to back up.
export default function Step3Secrets({ onComplete, onData, secretsGenerated, newSecretCount }) {
  const [earlier] = useState(Boolean(secretsGenerated));   // as of this mount
  const [loading, setLoading] = useState(!earlier);
  const [secrets, setSecrets] = useState(null);
  const [checked, setChecked] = useState(false);
  const [revealed, setRevealed] = useState(false);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);

  // The request, kept across StrictMode's second run of the effect: a second
  // POST would answer "nothing new" and the values of the first would be lost.
  const requestRef = useRef(null);

  useEffect(() => {
    if (earlier) return undefined;
    let cancelled = false;
    requestRef.current ??= setupAPI.generateSecrets().then((data) => {
      // also when the step has been left
      onData({ secretsGenerated: true, newSecretCount: Object.keys(data.secrets || {}).length });
      return data;
    });
    requestRef.current.then((data) => {
      if (cancelled) return;
      setSecrets(data.secrets || {});
      setLoading(false);
    }, (err) => {
      console.error('Secret generation failed:', err);
      if (cancelled) return;
      setError(err.message || 'Secret generation failed');
      setLoading(false);
    });
    return () => { cancelled = true; };
  }, [attempt, earlier, onData]);

  const retry = () => {
    requestRef.current = null;
    setError(null);
    setLoading(true);
    setAttempt((n) => n + 1);
  };
  const count = Object.keys(secrets || {}).length;
  // A tab from an older version stored no count: keep asking.
  const nothingNew = earlier ? newSecretCount === 0 : count === 0;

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
    <div className="setup-step">
      <h2>Step 3: Secret Generation</h2>

      {loading ? (
        <p>Generating secrets...</p>
      ) : error ? (
        <>
          <div className="step-error" role="alert">Secret generation failed: {error}</div>
          <div className="step-actions">
            <button className="btn-primary" onClick={retry}>Retry</button>
          </div>
        </>
      ) : (
        <>
          <p className="step-description">
            {nothingNew
              ? 'Every platform secret already exists in docker/.env; nothing was changed.'
              : earlier
                ? 'Secrets were generated earlier in this setup run; the values are in docker/.env on the host.'
                : `${count} new secrets were generated and written to docker/.env. Secrets already in the file were kept.`}
          </p>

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

          {!nothingNew && (
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={checked}
                onChange={(e) => setChecked(e.target.checked)}
              />
              I have saved a secure backup of my secrets
            </label>
          )}

          <div className="step-actions">
            <button
              className="btn-primary"
              onClick={() => onComplete()}
              disabled={!nothingNew && !checked}
            >
              Next: Network →
            </button>
          </div>
        </>
      )}
    </div>
  );
}
