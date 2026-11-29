/**
 * Step 3: Secret Generation
 */

import { useState, useEffect } from 'react';
import { setupAPI } from '../../utils/setupAPI';

export default function Step3Secrets({ onComplete, onData }) {
  const [loading, setLoading] = useState(true);
  const [secrets, setSecrets] = useState(null);
  const [checked, setChecked] = useState(false);
  const [revealed, setRevealed] = useState(false);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const generate = async () => {
      setLoading(true);
      setError(null);
      try {
        const data = await setupAPI.generateSecrets();
        setSecrets(data.secrets || {});
        onData(data);
      } catch (err) {
        console.error('Secret generation failed:', err);
        setError(err.message || 'Secret generation failed');
      } finally {
        setLoading(false);
      }
    };

    generate();
  }, [onData, attempt]);

  const downloadSecrets = () => {
    const content = Object.entries(secrets)
      .map(([k, v]) => `${k}=${v}`)
      .join('\n');
    
    const blob = new Blob([content], { type: 'text/plain' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = '.env.backup';
    a.click();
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
            <button className="btn-primary" onClick={() => setAttempt((n) => n + 1)}>Retry</button>
          </div>
        </>
      ) : (
        <>
          <p className="step-description">
            {Object.keys(secrets || {}).length > 0
              ? `${Object.keys(secrets).length} new secrets were generated and written to docker/.env. Secrets already in the file were kept.`
              : 'Every platform secret already exists in docker/.env; nothing was changed.'}
          </p>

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
            ⬇ Download .env Backup
          </button>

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
