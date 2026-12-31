import { Fragment, useState, useEffect, useId, useRef } from 'react';
import { getAPIKeys, createAPIKey, revokeAPIKey } from '../utils/exposeAPI';
import { useRefreshable } from '../hooks/useRefreshable';
import { RefreshButton } from './RefreshButton';
import { Btn } from './Btn';
import { BusyButton } from './BusyButton';
import { Modal } from './Modal';
import { useDialogs } from '../hooks/useDialogs';
import { copyText } from '../utils/clipboard';
import { localTime } from '../utils/localTime';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { KEY_SCOPES as SCOPES, keyNotShown, keyTakenAfterUnconfirmed, keyUnconfirmed } from '../utils/keyScopes';
import { errorNotice, noAnswer } from '../utils/apiErrors';
import { POLL_TIMEOUT_MS } from '../utils/poll';
import { StaleList } from './StaleList';
import './APIKeysSection.css';

export function APIKeysSection() {
  const [keys, setKeys] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [showModal, setShowModal] = useState(false);
  const [newKeyName, setNewKeyName] = useState('');
  const [newKeyScope, setNewKeyScope] = useState('read-only');
  const [generatedToken, setGeneratedToken] = useState(null);
  // A new object for each copy, so each one gets its own two seconds (as on the
  // endpoints above, OpenAIEndpointsSection).
  const [copied, setCopied] = useState(null);
  const [copyFailed, setCopyFailed] = useState(false);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState(null);
  // Refs, not the state: two clicks in one tick both see the old state.
  const creatingRef = useRef(false);
  const revokingRef = useRef(false);
  // A create got no answer: closing the dialog then reads the list again.
  const unconfirmed = useRef(false);
  // A create or revoke got no answer and the list has not been read since.
  const unread = useRef(false);
  // Names whose create got no answer and has not succeeded since.
  const unsureNames = useRef(new Set());
  const [staleReason, setStaleReason] = useState(null);
  // Why a create or a revoke was refused, shown where it was pressed.
  const [createError, setCreateError] = useState(null);
  const [revokeError, setRevokeError] = useState(null);  // { name, text }
  const { confirm, notify, notifyIfGone } = useDialogs();
  const nameId = useId();
  const scopeId = useId();

  useEffect(() => {
    if (!copied) return undefined;
    const timer = setTimeout(() => setCopied(null), 2000);
    return () => clearTimeout(timer);
  }, [copied]);

  const showKeys = (data) => {
    setLoading(false);
    // Until the list is read after such a save, a failed read keeps the old rows.
    if (data.error && unread.current && !loadError) {
      setStaleReason(data.error);
      return;
    }
    if (!data.error) unread.current = false;
    setStaleReason(null);
    setKeys(data.keys || []);
    setLoadError(data.error || null);
  };

  // On mount, on Refresh and after a create or revoke. The list stays on
  // screen while it reloads; a late or superseded answer is dropped (#287).
  const { reload: loadKeys, refreshing } = useRefreshable(async (isCurrent, signal) => {
    const data = await getAPIKeys({ signal });
    if (isCurrent()) showKeys(data);
  }, { timeoutMs: POLL_TIMEOUT_MS });

  // Refresh, and the reload after a create or revoke.
  const failed = useDeliveredFailure();
  const reloadAndTell = async () => {
    await loadKeys();
    failed.deliver('keys');
  };

  const refresh = () => {
    setRevokeError(null);
    return reloadAndTell();
  };

  const closeCreate = () => {
    if (creating) return;
    setShowModal(false);
    setCreateError(null);
    if (unconfirmed.current) {
      unconfirmed.current = false;
      reloadAndTell();
    }
  };

  const handleCreateKey = async () => {
    if (!newKeyName.trim() || creatingRef.current) return;

    creatingRef.current = true;
    setCreating(true);
    setCreateError(null);
    const name = newKeyName;
    try {
      const result = await createAPIKey(name, newKeyScope);
      setGeneratedToken(result.key);
      notifyIfGone(keyNotShown(result.name ?? name), { kind: 'warning' });
      setCopied(null);
      setCopyFailed(false);
      setShowModal(false);
      unconfirmed.current = false; // the list is read again below
      unsureNames.current.delete(name);
      setNewKeyName('');
      setNewKeyScope('read-only');
      await reloadAndTell();
    } catch (error) {
      const taken = error.status === 409 && unsureNames.current.has(name);
      if (noAnswer(error) || taken) {
        unsureNames.current.add(name);
        unconfirmed.current = true;
        unread.current = true;
        notify((taken ? keyTakenAfterUnconfirmed : keyUnconfirmed)(name, error), { kind: 'warning' });
      } else {
        const said = `Failed to create key: ${error.message}`;
        setCreateError(said);
        notifyIfGone(said, { kind: 'error' });
      }
    } finally {
      creatingRef.current = false;
      setCreating(false);
    }
  };

  const handleCopyToken = async () => {
    // Over plain HTTP there is no clipboard API: copyText falls back, and says when
    // it could not copy, so "Copied" is never claimed for a token that was not.
    if (await copyText(generatedToken)) {
      setCopyFailed(false);
      setCopied({});
    } else {
      setCopyFailed(true);
    }
  };

  const handleRevokeKey = async (name) => {
    if (revokingRef.current) return;
    if (!(await confirm({
      title: `Revoke API key "${name}"?`,
      message: 'Anything using this key loses access.',
      confirmLabel: 'Revoke',
      danger: true,
    }))) return;
    if (revokingRef.current) return;

    revokingRef.current = true;
    setRevoking(name);
    setRevokeError(null);
    try {
      await revokeAPIKey(name);
      await reloadAndTell();
    } catch (error) {
      if (noAnswer(error)) {
        unread.current = true;
        notify(errorNotice(`revoking API key "${name}"`, error), { kind: 'warning' });
        await reloadAndTell();
      } else {
        const said = `Failed to revoke key: ${error.message}`;
        setRevokeError({ name, text: said });
        notifyIfGone(said, { kind: 'error' });
      }
    } finally {
      revokingRef.current = false;
      setRevoking(null);
    }
  };

  return (
    <div className="api-keys-section">
      <div className="section-header">
        <h3>API Keys</h3>
        <span>
          <RefreshButton onClick={refresh} refreshing={refreshing} what="API keys" />{' '}
          <Btn
            label="+ Create New Key"
            onClick={() => setShowModal(true)}
            size="sm"
            variant="amber"
          />
        </span>
      </div>

      <StaleList key={`stale-${failed.key('keys')}`} what="API keys" reason={staleReason} />

      {loading ? (
        <div className="loading">Loading API keys...</div>
      ) : loadError ? (
        <>
          {/* No row to stand under: still said, or the next Refresh would drop it unseen. */}
          {revokeError && <div role="alert" className="error-banner key-error">{revokeError.text}</div>}
          <Unavailable key={failed.key('keys')} role={failed.role('keys')} what="API keys" reason={loadError} />
        </>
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
                <Fragment key={key.name}>
                  <tr>
                    <td className="key-name">{key.name}</td>
                    <td>{key.scope || (key.access ? `${key.access} (no scope)` : '—')}</td>
                    <td>{localTime(key.created)}</td>
                    <td>{localTime(key.last_used)}</td>
                    <td>
                      <BusyButton
                        className="revoke-btn"
                        onClick={() => handleRevokeKey(key.name)}
                        busy={revoking === key.name}
                        disabled={revoking !== null}
                        title="Revoke key"
                        aria-label={`Revoke API key ${key.name}`}
                      >
                        Revoke
                      </BusyButton>
                    </td>
                  </tr>
                  {revokeError?.name === key.name && (
                    <tr>
                      <td colSpan="5">
                        <div role="alert" className="error-banner key-error">{revokeError.text}</div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))
            )}
          </tbody>
        </table>
      )}

      {showModal && (
        // Escape and Cancel close it; a backdrop click does not (a stray click
        // would throw away what was typed).
        <Modal title="Create New API Key" onClose={closeCreate} className="modal-dialog">
          <div className="form-group">
            <label htmlFor={nameId}>Key Name</label>
            <input
              id={nameId}
              type="text"
              placeholder="e.g., laptop-kasemo"
              value={newKeyName}
              onChange={(e) => { setNewKeyName(e.target.value); setCreateError(null); }}
              readOnly={creating}
            />
          </div>

          <div className="form-group">
            <label htmlFor={scopeId}>Scope</label>
            <select
              id={scopeId}
              value={newKeyScope}
              onChange={(e) => { setNewKeyScope(e.target.value); setCreateError(null); }}
              disabled={creating}
            >
              {SCOPES.map((scope) => (
                <option key={scope.id} value={scope.id}>
                  {scope.label}
                </option>
              ))}
            </select>
          </div>

          {createError && <div role="alert" className="error-banner key-error">{createError}</div>}

          <div className="modal-buttons">
            <button
              className="btn-cancel"
              onClick={closeCreate}
              disabled={creating}
            >
              Cancel
            </button>
            <Btn
              label={creating ? 'Generating…' : 'Generate Key'}
              onClick={handleCreateKey}
              busy={creating}
              disabled={!newKeyName.trim()}
            />
          </div>
        </Modal>
      )}

      {generatedToken && (
        // No close on a backdrop click or Escape: the token is shown once, and a
        // stray click or key would lose it for good (#269). Close is explicit.
        <Modal title="⚠ Save Your Token" className="modal-dialog">
          <p className="warning-text">Copy this token now — it will not be shown again.</p>

          <div className="token-display">{generatedToken}</div>
          {copyFailed && (
            <p className="warning-text" role="alert">
              Could not copy to the clipboard. Select the token above and copy it by hand.
            </p>
          )}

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
        </Modal>
      )}
    </div>
  );
}
