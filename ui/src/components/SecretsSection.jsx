import { useEffect, useLayoutEffect, useState, useSyncExternalStore } from 'react';
import { flushSync } from 'react-dom';
import { getSecrets, rotateSecret, rotateAllSecrets } from '../utils/settingsAPI';
import { useDialogs } from '../hooks/useDialogs';
import { useRefreshable } from '../hooks/useRefreshable';
import { useLiveRegionReady } from '../hooks/useLiveRegionReady';
import { lateNote, usePageActions } from '../hooks/usePageActions';
import { NO_ANSWER, runningPageAction } from '../utils/serviceActions';
import {
  ROTATION, dismissByHand, dismissResult, markSeen, rotationsSnapshot, runRotation,
  showRotations, subscribeRotations,
} from '../utils/secretRotations';
import { asSentence, busyText } from '../utils/apiErrors';
import { RefreshButton } from './RefreshButton';
import { BusyButton } from './BusyButton';
import { LiveStatus } from './LiveStatus';
import { NoAnswerYet } from './NoAnswerYet';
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

// How a rotation of one secret ended: what to say, and the databases it leaves
// to the operator (#379).
function rotatedOne(key, result) {
  const byHand = result.recreate_by_hand || [];
  if (result.status === 'rotated') return { tone: 'ok', text: `${key} was rotated.`, byHand };
  const failed = failedServices(result);
  const parts = [`${key} was rotated, but not every service has the new value.`];
  if (failed.length) parts.push(`Recreating ${names(failed)} failed.`, ...withDetail(failed));
  parts.push(...heldBack(result));
  return { tone: 'fail', text: parts.join(' '), byHand };
}

// An ALTER ROLE that may have happened. The answer has no code for it: only the
// text of ROTATION_UNCERTAIN* (api/secrets.py) says so.
const uncertain = (text) => /outcome is uncertain/.test(text || '');
const keysOf = (failures) => failures.map((f) => f.key).join(', ');

function rotatedAll(result) {
  const byHand = result.recreate_by_hand || [];
  if (result.status === 'rotated') return { tone: 'ok', text: 'All rotatable secrets were rotated.', byHand };
  const failures = result.failed || [];
  const unsure = failures.filter((f) => uncertain(f.detail));
  const notRotated = failures.filter((f) => !uncertain(f.detail));
  const parts = [];
  if (notRotated.length) parts.push(`not rotated: ${keysOf(notRotated)}`);
  // the password may have changed after all
  if (unsure.length) parts.push(`outcome uncertain: ${keysOf(unsure)}`);
  // Why: keys often fail for one reason, so each reason is said once.
  const byDetail = new Map();
  for (const { key, detail } of failures) {
    if (detail) byDetail.set(detail, [...(byDetail.get(detail) || []), key]);
  }
  parts.push(...[...byDetail].map(([detail, keys]) => `${keys.join(', ')}: ${detail}`));
  const failed = failedServices(result);
  if (failed.length) parts.push(`recreate failed: ${names(failed)}`, ...withDetail(failed));
  parts.push(...heldBack(result));
  return { tone: 'fail', text: `Rotation incomplete (${parts.join('; ')}).`, byHand };
}

// How a rotation without an answer from the API ended. `what` is the key or "all
// secrets", `notDone` the sentence for a refusal.
function failedRotation(what, notDone, err) {
  const refused = busyText(err);
  // `lead` says which rotation, where the banner is read on a later visit.
  if (refused) return { tone: 'warn', text: refused, lead: notDone };
  // A 500 is an error nothing handled, which can come after the value changed.
  // fetch() rejects with a TypeError, a cut-off body does not parse, and a
  // proxy's 5xx has no detail: the rotation may have happened all the same.
  const late = err.message === NO_ANSWER;
  if (late || err.status === 500 || err instanceof TypeError || err instanceof SyntaxError
    || /^HTTP 5\d\d$/.test(err.message)) {
    return {
      tone: 'fail',
      text: `The rotation of ${what} may or may not have been done: ${asSentence(err.message)} `
        + 'Check Last Rotated before rotating again. '
        + (late ? 'An answer that still arrives is shown here.'
          : 'Any commands to recreate a database by hand are lost with that answer; Update stack '
            + 'reports "Manual update needed" for a database that still needs it.'),
    };
  }
  if (uncertain(err.message)) {
    return { tone: 'fail', text: `The outcome of rotating ${what} is uncertain. ${asSentence(err.message)}` };
  }
  return { tone: 'fail', text: `Failed to rotate ${what}: ${err.message}` };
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
  const [loadError, setLoadError] = useState(null);
  const { confirm, notify } = useDialogs();
  // Kept outside the page (utils/secretRotations.js): still here after leaving.
  const { results, byHand, byHandAt, last } = useSyncExternalStore(subscribeRotations, rotationsSnapshot);
  // What ends during this visit is news (`before`). What an earlier visit showed
  // (`seen`) is page content, outside the live regions: not read out again.
  const [before] = useState(() => rotationsSnapshot().last);
  const [seen] = useState(() => rotationsSnapshot().seen);
  // A rotation runs outside the page too, so it is still busy on coming back. Its
  // outcome is in the store above: taking it only empties the queue.
  const actions = usePageActions(ROTATION, () => {});
  const rotating = runningPageAction(actions, ROTATION);
  // the status region comes with the loaded section
  const announce = useLiveRegionReady(!loading);
  const shown = !loading && !isAppliance;
  useLayoutEffect(() => (shown ? showRotations() : undefined), [shown]);
  useEffect(() => { if (shown && announce) markSeen(last); }, [shown, announce, last]);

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

  // The table is older than a rotation that has just ended.
  useEffect(() => { if (last > before) reload(); }, [last, before, reload]);

  // A rotation can outlast the visit: with no page showing it, what went wrong
  // and what is left to do are said app-wide.
  const tell = ({ tone, text, lead, byHand: next = [] }) => {
    if (next.length > 0) {
      notify('A database password was rotated and already works. Not recreated, because they hold a database: '
        + `${next.map((d) => d.container).join(', ')}. ${recoveryText(next) && `${recoveryText(next)} `}`
        + 'On the host, in the repository directory, back up first (bash scripts/backup.sh volumes), '
        + `then run: ${next.map((d) => d.command).join(' ; ')}`, { kind: 'warning' });
    }
    if (tone !== 'ok') notify(lead ? `${lead} ${text}` : text, { kind: tone === 'fail' ? 'error' : 'warning' });
  };

  const handleRotate = async (key) => {
    if (rotating) return;
    if (!(await confirm({
      title: `Rotate ${key}?`,
      message: 'Services that use it are recreated with the new value: a running one restarts, a stopped one stays stopped. Their old container logs are lost.',
      confirmLabel: 'Rotate',
      danger: true,
    }))) return;

    await runRotation(key, {
      send: () => rotateSecret(key),
      done: (result) => rotatedOne(key, result),
      failed: (err) => failedRotation(key, `${key} was not rotated.`, err),
      tell,
    });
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

    await runRotation('all', {
      send: rotateAllSecrets,
      done: rotatedAll,
      failed: (err) => failedRotation('all secrets', 'No secrets were rotated.', err),
      tell,
    });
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

  // The list opens for a row being rotated or not confirmed recreated (after a
  // reload that warning is all there is to see), and then stays open: a row that
  // left with its button would take the focus along.
  if (!showAll && secrets.slice(8).some((s) => s.key === rotating || s.all_services_recreated === false)) {
    setShowAll(true);
  }
  const displayedSecrets = showAll ? secrets : secrets.slice(0, 8);
  const hiddenCount = secrets.length - 8;

  // The button leaves with what it dismisses: the focus goes to the Dismiss button
  // that takes its place, else to the one before, else to the section.
  const dismiss = (event, drop) => {
    const section = event.currentTarget.closest('.secrets-section');
    const buttons = () => [...section.querySelectorAll('[data-dismiss]')];
    const at = buttons().indexOf(event.currentTarget);
    flushSync(drop);
    const left = buttons();
    (left[at] || left.at(-1) || section).focus();
  };
  const isNew = (r) => r.live && r.id > before;
  const resultBanner = (r, className, role) => (
    <div key={r.id} className="secrets-result">
      <div className={className} role={role}>
        {!isNew(r) && r.lead ? `${r.lead} ` : ''}{r.text + lateNote(r, !isNew(r))}
      </div>
      <button
        type="button"
        data-dismiss
        aria-label={`Dismiss the ${r.name === 'all' ? 'Rotate All' : r.name} rotation ${r.tone === 'fail' ? 'error' : 'notice'}`}
        onClick={(event) => dismiss(event, () => dismissResult(r.id))}
      >
        ×
      </button>
    </div>
  );
  const quiet = results.filter((r) => r.tone !== 'fail');
  const quietBanner = (r) => resultBanner(r, r.tone === 'ok' ? 'secrets-ok' : 'warning-banner');
  const shownBefore = quiet.filter((r) => r.id <= seen);
  const news = announce ? quiet.filter((r) => r.id > seen) : [];
  const commandsShownBefore = byHandAt <= seen;
  const commands = byHand.length > 0 && (<>
    <p>
      The new password already works. {byHand.map((d) => d.container).join(', ')} holds a
      database, so it was not recreated, and Update stack will report &quot;Manual update
      needed&quot; until you do it. On the host, in the repository directory, back up first
      (<code>bash scripts/backup.sh volumes</code>), then run (clients lose the connection
      for a moment):
    </p>
    {byHand.map((d) => <code key={d.container}>{d.command}</code>)}
    {recoveryText(byHand) && <p>{recoveryText(byHand)}</p>}
    <button
      type="button"
      data-dismiss
      className="secrets-dismiss"
      aria-label="Dismiss the database commands"
      onClick={(event) => dismiss(event, dismissByHand)}
    >
      Dismiss
    </button>
  </>);

  return (
    <div className="secrets-section" role="group" aria-label="Secrets" tabIndex={-1}>
      <RefreshButton row onClick={reload} refreshing={refreshing} disabled={rotating !== null} what="secrets" />
      {/* Failures first, an alert if it ended while the page was shown. The region
          for the others is not atomic, so only the one just added is read. */}
      {results.filter((r) => r.tone === 'fail')
        .map((r) => resultBanner(r, 'error-banner', isNew(r) ? 'alert' : undefined))}
      {shownBefore.length > 0 && <div className="secrets-results">{shownBefore.map(quietBanner)}</div>}
      <div role="status" aria-atomic="false" className={news.length ? 'secrets-results' : 'live-empty'}>
        {news.map(quietBanner)}
      </div>
      {loadError && <div role="alert" className="error-banner">{loadError}</div>}
      {commandsShownBefore && commands && <div className="secrets-by-hand">{commands}</div>}
      <LiveStatus className="secrets-by-hand">{!commandsShownBefore && commands}</LiveStatus>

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
                  <NoAnswerYet waiting={rotating === secret.key && secret.key} />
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
      <NoAnswerYet waiting={rotating === 'all'} />
    </div>
  );
}
