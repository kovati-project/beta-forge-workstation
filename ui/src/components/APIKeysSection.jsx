import { useState } from 'react';
import { getAPIKeys, createAPIKey, revokeAPIKey } from '../utils/exposeAPI';
import { useRefreshable } from '../hooks/useRefreshable';
import { RefreshButton } from './RefreshButton';
import { Btn } from './Btn';
import { Unavailable } from './Unavailable';
import { KEY_SCOPES as SCOPES } from '../utils/keyScopes';
import './APIKeysSection.css';

export function APIKeysSection() {
  const [keys, setKeys] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [showModal, setShowModal] = useState(false);
  const [newKeyName, setNewKeyName] = useState('');
  const [newKeyScope, setNewKeyScope] = useState('read-only');
  const [generatedToken, setGeneratedToken] = useState(null);
  const [copied, setCopied] = useState(false);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState(null);

  const showKeys = (data) => {
    setKeys(data.keys || []);
    setLoadError(data.error || null);
    setLoading(false);
  };

  // On mount, on Refresh and after a create or revoke. The list stays on
  // screen while it reloads; a late or superseded answer is dropped (#287).
  const { reload: loadKeys, refreshing } = useRefreshable(async (isCurrent) => {
    const data = await getAPIKeys();
    if (isCurrent()) showKeys(data);
  });

  const handleCreateKey = async () => {
    if (!newKeyName.trim()) return;

    setCreating(true);
    try {
      const result = await createAPIKey(newKeyName, newKeyScope);
      setGeneratedToken(result.key);
      setNewKeyName('');
      setNewKeyScope('read-only');
      await loadKeys();
    } catch (error) {
      alert(`Failed to create key: ${error.message}`);
    } finally {
      setCreating(false);
    }
  };

  const handleCopyToken = async () => {
    try {
      await navigator.clipboard.writeText(generatedToken);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch (error) {
      console.error('Failed to copy:', error);
    }
  };

  const handleRevokeKey = async (name) => {
    if (!confirm(`Revoke API key "${name}"?`)) return;

    setRevoking(name);
    try {
      await revokeAPIKey(name);
      await loadKeys();
    } catch (error) {
      alert(`Failed to revoke key: ${error.message}`);
    } finally {
      setRevoking(null);
    }
  };

  return (
    <div className="api-keys-section">
      <div className="section-header">
        <h3>API Keys</h3>
        <span>
          <RefreshButton onClick={loadKeys} refreshing={refreshing} what="API keys" />{' '}
          <Btn
            label="+ Create New Key"
            onClick={() => setShowModal(true)}
            size="sm"
            variant="amber"
          />
        </span>
      </div>

      {loading ? (
        <div className="loading">Loading API keys...</div>
      ) : loadError ? (
        <Unavailable what="API keys" reason={loadError} />
      ) : (
        <table className="keys-table">
          <thead>
            <tr>
              <th>Name</th>
              <th>Scope</th>
              <th>Created</th>
              <th>Last Used</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {keys.length === 0 ? (
              <tr>
                <td colSpan="5" className="empty">
                  No API keys created
                </td>
              </tr>
            ) : (
              keys.map((key) => (
                <tr key={key.name}>
                  <td className="key-name">{key.name}</td>
                  <td>{key.scope || (key.access ? `${key.access} (no scope)` : '—')}</td>
                  <td>{key.created}</td>
                  <td>{key.last_used || '—'}</td>
                  <td>
                    <button
                      className="revoke-btn"
                      onClick={() => handleRevokeKey(key.name)}
                      disabled={revoking === key.name}
                      title="Revoke key"
                    >
                      Revoke
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      )}

      {showModal && (
        <div className="modal-overlay" onClick={() => setShowModal(false)}>
          <div className="modal-dialog" onClick={(e) => e.stopPropagation()}>
            <h2>Create New API Key</h2>

            <div className="form-group">
              <label>Key Name</label>
              <input
                type="text"
                placeholder="e.g., laptop-kasemo"
                value={newKeyName}
                onChange={(e) => setNewKeyName(e.target.value)}
                disabled={creating}
              />
            </div>

            <div className="form-group">
              <label>Scope</label>
              <select
                value={newKeyScope}
                onChange={(e) => setNewKeyScope(e.target.value)}
                disabled={creating}
              >
                {SCOPES.map((scope) => (
                  <option key={scope.id} value={scope.id}>
                    {scope.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="modal-buttons">
              <button
                className="btn-cancel"
                onClick={() => setShowModal(false)}
                disabled={creating}
              >
                Cancel
              </button>
              <Btn
                label="Generate Key"
                onClick={handleCreateKey}
                disabled={creating || !newKeyName.trim()}
              />
            </div>
          </div>
        </div>
      )}

      {generatedToken && (
        // No close on a backdrop click: the token is shown once, and a stray
        // click would lose it for good (#269). Close is explicit.
        <div className="modal-overlay">
          <div className="modal-dialog" role="dialog" aria-modal="true" aria-labelledby="token-dialog-title">
            <h2 id="token-dialog-title">⚠ Save Your Token</h2>
            <p className="warning-text">Copy this token now — it will not be shown again.</p>

            <div className="token-display">{generatedToken}</div>

            <div className="modal-buttons">
              <Btn
                label={copied ? '✓ Copied' : 'Copy Token'}
                onClick={handleCopyToken}
                variant="amber"
              />
              <button
                className="btn-close"
                onClick={() => setGeneratedToken(null)}
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
