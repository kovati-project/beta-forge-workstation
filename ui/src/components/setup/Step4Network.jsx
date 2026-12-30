/**
 * Step 4: Network Configuration
 */

import { useState, useEffect } from 'react';
import { setupAPI } from '../../utils/setupAPI';
import { useStepFocus } from '../../hooks/useStepFocus';
import { copyText } from '../../utils/clipboard';
import { LiveStatus } from '../LiveStatus';
import { BusyButton } from '../BusyButton';
import { errorNotice, noAnswer } from '../../utils/apiErrors';

export default function Step4Network({ onComplete, onData }) {
  // The saved choice (null until read, or when it cannot be) and what was clicked
  // here. With neither, none is sent and the API keeps what is saved: the box used
  // to start ticked and switch Caddy back on.
  const [saved, setSaved] = useState(null);
  const [clicked, setClicked] = useState(null);
  const [unread, setUnread] = useState(false);
  const unknown = unread && clicked === null;   // shown as neither on nor off
  const enableCaddy = clicked ?? saved ?? !unread;
  // The saved choice as read again after a save with no answer: when it is not
  // what was clicked here, the box keeps the click and says so.
  const [reread, setReread] = useState(null);
  const differs = reread !== null && clicked !== null && reread !== clicked;
  const [configured, setConfigured] = useState(true);   // as the API answered
  const [pubkey, setPubkey] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const [copied, setCopied] = useState(null); // null | 'ok' | 'failed'
  // The result replaces the form, and Continue with it: the heading takes the
  // focus, unless that was moved out of the step while the request ran.
  const [toResult, setToResult] = useState(false);
  const stepRef = useStepFocus(toResult);

  // copyText falls back when navigator.clipboard is undefined (plain HTTP); it used to throw.
  const copyPubkey = async () => setCopied((await copyText(pubkey)) ? 'ok' : 'failed');

  useEffect(() => {
    let cancelled = false;
    setupAPI.getNetwork().then(
      (data) => { if (!cancelled) setSaved(data.caddy_enabled); },
      (err) => {
        console.error('Reading the saved network choice failed:', err);
        if (!cancelled) setUnread(true);
      },
    );
    return () => { cancelled = true; };
  }, []);

  const handleSetup = async () => {
    setLoading(true);
    setError(null);
    setReread(null);
    try {
      const data = await setupAPI.setupNetwork(clicked ?? saved);
      const at = document.activeElement;
      setToResult(Boolean(data.wireguard_pubkey)
        && (at === document.body || Boolean(stepRef.current?.contains(at))));
      setConfigured(data.caddy_enabled);
      setPubkey(data.wireguard_pubkey);
      onData(data);
    } catch (err) {
      console.error('Network setup failed:', err);
      if (noAnswer(err)) {
        setError(errorNotice('saving the network settings', err));
        // It may have been saved. The box keeps what was clicked, also a click
        // made while this read runs; what is saved now is said when it differs.
        setupAPI.getNetwork().then((data) => {
          setSaved(data.caddy_enabled);
          setUnread(false);
          setReread(data.caddy_enabled);
        }, () => {});
      } else {
        setError(err.message || 'Network setup failed');
      }
    } finally {
      setLoading(false);
    }
  };

  if (pubkey) {
    return (
      <div className="setup-step" ref={stepRef}>
        <h2 tabIndex={-1}>Step 4: Network Configuration</h2>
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
              <p className="detail" role="alert">Could not copy here; select the key and copy it by hand.</p>
            )}
          </div>

          <div className="config-item">
            <h4>Caddy Reverse Proxy</h4>
            <p>{configured ? 'Enabled' : 'Disabled'}</p>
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
    <div className="setup-step" ref={stepRef}>
      <h2 tabIndex={-1}>Step 4: Network Configuration</h2>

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
              ref={(el) => { if (el) el.indeterminate = unknown; }}
              onChange={(e) => setClicked(e.target.checked)}
            />
            Enable (recommended for external access)
          </label>
          <LiveStatus className="detail">
            {unknown && 'Could not read the saved choice. It stays as it is unless you click the box.'}
            {differs && `Saved on the server now: Caddy ${reread ? 'enabled' : 'disabled'}. `
              + `The box keeps your choice (${clicked ? 'enabled' : 'disabled'}); Continue saves it.`}
          </LiveStatus>
        </div>

        {error && <div className="step-error" role="alert">{error}</div>}

        <div className="step-actions">
          <BusyButton
            className="btn-primary"
            onClick={handleSetup}
            busy={loading}
          >
            {loading ? 'Configuring...' : 'Continue →'}
          </BusyButton>
        </div>
      </div>
    </div>
  );
}
