import { useState } from 'react';
import { getSecrets, rotateSecret, rotateAllSecrets } from '../utils/settingsAPI';
import { useDialogs } from '../hooks/useDialogs';
import { useRefreshable } from '../hooks/useRefreshable';
import { busyText } from '../utils/apiErrors';
import { RefreshButton } from './RefreshButton';
import { BusyButton } from './BusyButton';
import { LiveStatus } from './LiveStatus';
import './SecretsSection.css';

// No time means there is no record, not that the secret was never rotated (#580).
function LastRotated({ secret }) {
  if (!secret.last_rotated) return 'Not recorded';
  return (
    <>
      <time dateTime={secret.last_rotated}>{new Date(secret.last_rotated).toLocaleString()}</time>
      {secret.all_services_recreated === false && (
        <span className="rotation-incomplete">Not every service confirmed recreated</span>
      )}
    </>
  );
}

// The recovery text of the databases left to recreate, said once: each entry's
// differs only in the container it names.
function recoveryText(databases) {
  const entry = databases.find((d) => d.recovery);
  if (!entry) return '';
  if (databases.length === 1) return entry.recovery;
  return ['docker start ', 'docker logs ', '<hash>_'].reduce((text, before) =>
    text.replaceAll(`${before}${entry.container}\``, `${before}<container>\``), entry.recovery);
}

export function SecretsSection({ isAppliance }) {
  const [secrets, setSecrets] = useState([]);
  const [loading, setLoading] = useState(true);
  const [showAll, setShowAll] = useState(false);
  const [rotating, setRotating] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);  // a rotation refused because something runs
  const [loadError, setLoadError] = useState(null);
  const [byHand, setByHand] = useState([]);
  const { confirm, notifyIfGone } = useDialogs();

  // A rotation can outlast the visit: what went wrong must still be said.
  const fail = (message) => {
    setError(message);
    notifyIfGone(message, { kind: 'error' });
  };
  const refuse = (message, what) => {
    setBusy(message);
    notifyIfGone(`${what} ${message}`, { kind: 'warning' });
  };

  // On mount, on Refresh and after a rotation; an answer that arrives after
  // the panel closed, or after a newer load started, is dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    try {
      const data = await getSecrets();
      if (!isCurrent()) return;
      setSecrets(data.secrets || []);
      setLoadError(null);
    } catch (err) {
      if (isCurrent()) setLoadError(`Could not load secrets: ${err.message}`);
    } finally {
      if (isCurrent()) setLoading(false);
    }
  });

  const failedServices = (result) =>
    (result.services || []).filter((s) => s.status === 'error');
  const names = (services) => services.map((s) => s.service).join(', ');
  // What failed and how to go on: a stopped service must not just be started.
  const withDetail = (services) =>
    services.filter((s) => s.detail).map((s) => `${s.service}: ${s.detail}`);

  // Running services left alone because their database or Redis is not ready;
  // `detail` says which, and how to apply the new value afterwards.
  const heldBack = (result) =>
    (result.services || []).filter((s) => s.status === 'held back')
      .map((s) => `${s.service}: ${s.detail}`);

  // Databases a rotation leaves to the operator (#379). Kept across rotations:
  // one that changes no database password must not drop an earlier entry.
  const addByHand = (result) => {
    const next = result.recreate_by_hand || [];
    if (next.length > 0) {
      notifyIfGone('A database password was rotated and already works. Not recreated, because they hold a database: '
        + `${next.map((d) => d.container).join(', ')}. ${recoveryText(next) && `${recoveryText(next)} `}`
        + 'On the host, in the repository directory, back up first (bash scripts/backup.sh volumes), '
        + `then run: ${next.map((d) => d.command).join(' ; ')}`, { kind: 'warning' });
    }
    setByHand((prev) => [
      ...prev.filter((p) => !next.some((n) => n.container === p.container)),
      ...next,
    ]);
  };

  const handleRotate = async (key) => {
    if (rotating) return;
    if (!(await confirm({
      title: `Rotate ${key}?`,
      message: 'Services that use it are recreated with the new value: a running one restarts, a stopped one stays stopped. Their old container logs are lost.',
      confirmLabel: 'Rotate',
      danger: true,
    }))) return;

    setRotating(key);
    setError(null);
    setBusy(null);
    try {
      const result = await rotateSecret(key);
      addByHand(result);
      if (result.status !== 'rotated') {
        const failed = failedServices(result);
        const parts = [`${key} was rotated, but not every service has the new value.`];
        if (failed.length) parts.push(`Recreating ${names(failed)} failed.`, ...withDetail(failed));
        parts.push(...heldBack(result));
        fail(parts.join(' '));
      }
      await reload();
    } catch (err) {
      const refused = busyText(err);
      if (refused) refuse(refused, `${key} was not rotated.`);
      else fail(`Failed to rotate ${key}: ${err.message}`);
    } finally {
      setRotating(null);
    }
  };

  const handleRotateAll = async () => {
    const rotatable = secrets.filter((s) => s.rotatable);
    if (rotating) return;
    if (!(await confirm({
      title: `Rotate ${rotatable.length} secrets?`,
      message: 'Services that use them are recreated with the new values: running ones restart, stopped ones stay stopped. Their old container logs are lost.',
      typeToConfirm: 'rotate all',
      confirmLabel: 'Rotate All',
      danger: true,
    }))) return;

    setRotating('all');
    setError(null);
    setBusy(null);
    try {
      const result = await rotateAllSecrets();
      addByHand(result);
      if (result.status !== 'rotated') {
        const notRotated = result.failed || [];
        const parts = [];
        // Why: the outcome can be uncertain, with the password changed after all.
        // Keys often fail for one reason, so each reason is said once.
        if (notRotated.length) {
          const byDetail = new Map();
          for (const { key, detail } of notRotated) {
            if (detail) byDetail.set(detail, [...(byDetail.get(detail) || []), key]);
          }
          parts.push(`not rotated: ${notRotated.map((f) => f.key).join(', ')}`,
            ...[...byDetail].map(([detail, keys]) => `${keys.join(', ')}: ${detail}`));
        }
        const failed = failedServices(result);
        if (failed.length) parts.push(`recreate failed: ${names(failed)}`, ...withDetail(failed));
        parts.push(...heldBack(result));
        fail(`Rotation incomplete (${parts.join('; ')}).`);
      }
      await reload();
    } catch (err) {
      const refused = busyText(err);
      if (refused) refuse(refused, 'No secrets were rotated.');
      else fail(`Failed to rotate all secrets: ${err.message}`);
    } finally {
      setRotating(null);
    }
  };

  if (isAppliance) {
    return (
      <div className="secrets-section appliance">
        <p>Secrets managed by administrator. Contact your administrator to rotate keys.</p>
      </div>
    );
  }

  if (loading) {
    return <div className="secrets-section loading">Loading secrets...</div>;
  }

  const displayedSecrets = showAll ? secrets : secrets.slice(0, 8);
  const hiddenCount = secrets.length - 8;

  return (
    <div className="secrets-section">
      <RefreshButton row onClick={reload} refreshing={refreshing} disabled={rotating !== null} what="secrets" />
      {error && <div role="alert" className="error-banner">{error}</div>}
      <LiveStatus className="warning-banner">{busy}</LiveStatus>
      {loadError && <div role="alert" className="error-banner">{loadError}</div>}
      <LiveStatus className="secrets-by-hand">
        {byHand.length > 0 && (<>
          <p>
            The new password already works. {byHand.map((d) => d.container).join(', ')} holds a
            database, so it was not recreated, and Update stack will report &quot;Manual update
            needed&quot; until you do it. On the host, in the repository directory, back up first
            (<code>bash scripts/backup.sh volumes</code>), then run (clients lose the connection
            for a moment):
          </p>
          {byHand.map((d) => <code key={d.container}>{d.command}</code>)}
          {recoveryText(byHand) && <p>{recoveryText(byHand)}</p>}
        </>)}
      </LiveStatus>

      <p className="rotation-hint">
        Last Rotated records only rotations made on this page or through the API. The value can
        have changed since the time shown (a hand edit of docker/.env, a scripts/init-secrets.sh
        run or a restore from a backup), and &quot;Not recorded&quot; does not mean never rotated.
        &quot;Not every service confirmed recreated&quot; also shows while a rotation is still
        recreating services, and clears when it finishes having recreated them all; otherwise only
        a later rotation that recreates them all clears it, not recreating one by hand.
      </p>

      <table className="secrets-table">
        <thead>
          <tr>
            <th>Key Name</th>
            <th>Last Rotated</th>
            <th>Affects</th>
            <th>Action</th>
          </tr>
        </thead>
        <tbody>
          {displayedSecrets.length === 0 ? (
            <tr>
              <td colSpan="4" className="empty">
                {loadError ? 'Secrets not loaded' : 'No secrets found'}
              </td>
            </tr>
          ) : (
            displayedSecrets.map((secret) => (
              <tr key={secret.key}>
                <td className="key-name">{secret.key}</td>
                <td className="last-rotated"><LastRotated secret={secret} /></td>
                <td className="affects">
                  {secret.affects?.join(', ') || '—'}
                </td>
                <td className="action">
                  <BusyButton
                    className="rotate-btn"
                    onClick={() => handleRotate(secret.key)}
                    busy={rotating === secret.key}
                    disabled={rotating !== null || !secret.rotatable}
                    title={secret.rotatable ? undefined : secret.note}
                  >
                    {rotating === secret.key ? (
                      <>
                        ⟳ Rotating...
                      </>
                    ) : (
                      'Rotate'
                    )}
                  </BusyButton>
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>

      {hiddenCount > 0 && !showAll && (
        <div className="show-more">
          + {hiddenCount} more{' '}
          <button className="show-all-btn" onClick={() => setShowAll(true)}>
            [Show All]
          </button>
        </div>
      )}

      <BusyButton
        className="rotate-all-btn"
        onClick={handleRotateAll}
        busy={rotating === 'all'}
        disabled={rotating !== null || secrets.length === 0}
      >
        {rotating === 'all' ? '⟳ Rotating all...' : 'Rotate All Secrets'}
      </BusyButton>
    </div>
  );
}
