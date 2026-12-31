import { Fragment } from 'react';
import { KEY_SCOPES, keyAccess } from '../../utils/keyScopes';
import { localTime } from '../../utils/localTime';
import { Btn } from '../Btn';
import { Unavailable } from '../Unavailable';
import { StaleList } from '../StaleList';
import { KeyReveal } from './KeyReveal';

export function KeysSection({ apiKeys, keysReason, keysStale, failed, deleting, actions }) {
  const {
    newKeyName, setNewKeyName, newKeyScope, setNewKeyScope,
    createdKey, keyFormError, keyFormUnsure, keyFormBusy, revokeError, handleGenerateKey, handleDeleteKey,
  } = actions;

  return (
    <div className="admin-section">
      <h2>API Keys</h2>

      <form className="create-form" onSubmit={handleGenerateKey}>
        <h3>Generate New Key</h3>
        {keyFormError && <div key={failed.key('keyForm')} role={failed.role('keyForm')} className={keyFormUnsure ? 'form-error form-unconfirmed' : 'form-error'}>{keyFormError}</div>}
        <KeyReveal createdKey={createdKey} />
        <div className="inline-form">
          <input
            type="text" placeholder="Key name (e.g. ci-runner)" aria-label="Key name"
            value={newKeyName} onChange={e => setNewKeyName(e.target.value)}
          />
          <select
            aria-label="Key access" value={newKeyScope}
            onChange={e => setNewKeyScope(e.target.value)}
          >
            {KEY_SCOPES.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
          </select>
          <Btn type="submit" variant="cyan" busy={keyFormBusy}>
            {keyFormBusy ? 'Generating…' : 'Generate'}
          </Btn>
        </div>
      </form>

      {/* An "unavailable" list has no old rows to call out of date. */}
      <StaleList key={`stale-${failed.key('keys')}`} what="API keys" reason={keysReason ? null : keysStale} />

      {keysReason ? (
        <Unavailable key={failed.key('keys')} role={failed.role('keys')} what="API keys" reason={keysReason} />
      ) : apiKeys.length === 0 ? (
        <p className="empty">No API keys configured.</p>
      ) : (
        <div className="users-table keys-table">
          <div className="table-header">
            <span className="col-username">Name</span>
            <span className="col-access">Access</span>
            <span className="col-email">Key (prefix)</span>
            <span className="col-created">Created</span>
            <span className="col-last">Last Used</span>
            <span className="col-actions"></span>
          </div>
          {apiKeys.map((k) => (
            <Fragment key={k.name}>
              <div className="table-row">
                <span className="col-username">{k.name}</span>
                <span className={`col-access access-${keyAccess(k)}`} data-label="Access" title={k.scope ? `scope: ${k.scope}` : 'no scope (legacy key): full access'}>
                  {keyAccess(k) === 'admin' ? 'Full access' : 'Read-only'}
                </span>
                <span className="col-email" data-label="Key (prefix)"><code>{k.prefix}</code></span>
                <span className="col-created" data-label="Created">{localTime(k.created)}</span>
                <span className="col-last" data-label="Last Used">{k.last_used ? localTime(k.last_used) : 'Never'}</span>
                <span className="col-actions">
                  <Btn
                    variant="red"
                    size="sm"
                    onClick={() => handleDeleteKey(k.name)}
                    busy={deleting.isBusy(`key:${k.name}`)}
                    aria-label={`Revoke API key ${k.name}`}
                  >
                    {deleting.isBusy(`key:${k.name}`) ? 'Revoking…' : 'Revoke'}
                  </Btn>
                </span>
              </div>
              {revokeError?.name === k.name && (
                <div key={failed.key('revokeKey')} role={failed.role('revokeKey')} className="error-banner key-error">
                  {revokeError.text}
                </div>
              )}
            </Fragment>
          ))}
        </div>
      )}
    </div>
  );
}
