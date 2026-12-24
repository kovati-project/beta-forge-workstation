/**
 * Step 4: Network Configuration
 */

import { useState } from 'react';
import { setupAPI } from '../../utils/setupAPI';
import { copyText } from '../../utils/clipboard';

export default function Step4Network({ onComplete, onData }) {
  const [enableCaddy, setEnableCaddy] = useState(true);
  const [pubkey, setPubkey] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const [copied, setCopied] = useState(null); // null | 'ok' | 'failed'

  // copyText falls back when navigator.clipboard is undefined (plain HTTP); it used to throw.
  const copyPubkey = async () => setCopied((await copyText(pubkey)) ? 'ok' : 'failed');

  const handleSetup = async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await setupAPI.setupNetwork(enableCaddy);
      setPubkey(data.wireguard_pubkey);
      onData(data);
    } catch (err) {
      console.error('Network setup failed:', err);
      setError(err.message || 'Network setup failed');
    } finally {
      setLoading(false);
    }
  };

  if (pubkey) {
    return (
      <div className="setup-step">
        <h2>Step 4: Network Configuration</h2>
        <p className="step-description">Network configured successfully</p>

        <div className="network-summary">
          <div className="config-item">
            <h4>WireGuard Public Key</h4>
            <code>{pubkey}</code>
            <button className="btn-small" onClick={copyPubkey}
              aria-label={copied === 'ok' ? 'Copied WireGuard public key' : 'Copy WireGuard public key'}>
              {copied === 'ok' ? 'Copied' : 'Copy'}
            </button>
            {copied === 'failed' && (
              <p className="detail" role="status">Could not copy here; select the key and copy it by hand.</p>
            )}
          </div>

          <div className="config-item">
            <h4>Caddy Reverse Proxy</h4>
            <p>{enableCaddy ? 'Enabled' : 'Disabled'}</p>
          </div>
        </div>

        <div className="step-actions">
          <button className="btn-primary" onClick={() => onComplete()}>
            Next: Provision →
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="setup-step">
      <h2>Step 4: Network Configuration</h2>

      <div className="network-form">
        <div className="form-group">
          {/* A heading, not a <label>: it labelled nothing (#286). The checkbox's
              own name says what it turns on. */}
          <div className="form-group-label" aria-hidden="true">Enable Caddy Reverse Proxy</div>
          <label className="checkbox-label">
            <input
              type="checkbox"
              aria-label="Enable Caddy reverse proxy (recommended for external access)"
              checked={enableCaddy}
              onChange={(e) => setEnableCaddy(e.target.checked)}
            />
            Enable (recommended for external access)
          </label>
        </div>

        {error && <div className="step-error" role="alert">{error}</div>}

        <div className="step-actions">
          <button
            className="btn-primary"
            onClick={handleSetup}
            disabled={loading}
          >
            {loading ? 'Configuring...' : 'Continue →'}
          </button>
        </div>
      </div>
    </div>
  );
}
