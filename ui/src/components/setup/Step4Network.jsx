/**
 * Step 4: Network Configuration
 */

import { useState } from 'react';
import { setupAPI } from '../../utils/setupAPI';

export default function Step4Network({ onComplete, onData }) {
  const [jumpboxIp, setJumpboxIp] = useState('');
  const [enableCaddy, setEnableCaddy] = useState(true);
  const [pubkey, setPubkey] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const [copied, setCopied] = useState(null); // null | 'ok' | 'failed'

  // navigator.clipboard only exists in a secure context (HTTPS or localhost): over
  // plain HTTP from another machine it is undefined and calling it threw.
  const copyPubkey = async () => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(pubkey);
      } else {
        const area = document.createElement('textarea');
        area.value = pubkey;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        const ok = typeof document.execCommand === 'function' && document.execCommand('copy');
        area.remove();
        if (!ok) throw new Error('copy refused');
      }
      setCopied('ok');
    } catch {
      setCopied('failed');
    }
  };

  const handleSetup = async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await setupAPI.setupNetwork(jumpboxIp, enableCaddy);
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
            <h4>Jumpbox IP</h4>
            <code>{jumpboxIp.trim() || 'not set'}</code>
          </div>

          <div className="config-item">
            <h4>WireGuard Public Key</h4>
            <code>{pubkey}</code>
            <button className="btn-small" onClick={copyPubkey}>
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
          <label>Jumpbox / Reverse Proxy IP (optional)</label>
          <input
            type="text"
            value={jumpboxIp}
            onChange={(e) => setJumpboxIp(e.target.value)}
            placeholder="e.g. 203.0.113.5"
          />
        </div>

        <div className="form-group">
          <label>Enable Caddy Reverse Proxy</label>
          <label className="checkbox-label">
            <input
              type="checkbox"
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
