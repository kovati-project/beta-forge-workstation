import { Fragment, useState } from 'react';
import { getStackImages, updateAllServices, rollbackService, IMAGE_UPDATE_CONFIRM } from '../utils/settingsAPI';
import { RefreshButton } from './RefreshButton';
import { LiveStatus } from './LiveStatus';
import { useRefreshable } from '../hooks/useRefreshable';
import { readSSE } from '../utils/sse';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { useDialogs } from '../hooks/useDialogs';
import { useLiveRegionReady } from '../hooks/useLiveRegionReady';
import { lateNote, usePageActions } from '../hooks/usePageActions';
import { isPageActionRunning, pageActionProgress, runPageAction } from '../utils/serviceActions';
import { busyText, isBusyRefusal, namingService } from '../utils/apiErrors';
import './StackManagementSection.css';

// Start of an update stream line about a database to recreate by hand
// (MANUAL_PREFIX in loadout-manager/api/stack.py).
const MANUAL_PREFIX = 'Manual update needed: ';

export function StackManagementSection({ isAppliance }) {
  const [images, setImages] = useState([]);
  const [imagesError, setImagesError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [updating, setUpdating] = useState(false);
  const [updateLines, setUpdateLines] = useState([]);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [busy, setBusy] = useState(null);  // an update refused because one runs
  const { confirm, notifyIfGone } = useDialogs();
  // One banner per rollback outcome: several can arrive together.
  const [rollbackResults, setRollbackResults] = useState([]);
  // the status regions come with the loaded section
  const announce = useLiveRegionReady(!loading);
  const quietResults = announce ? rollbackResults.filter((r) => r.tone !== 'error') : [];

  // Databases the update pulled a new image for but never recreates (#233).
  const manualLines = updateLines
    .filter((line) => line.startsWith(MANUAL_PREFIX))
    .map((line) => line.slice(MANUAL_PREFIX.length));

  // On mount, on Refresh and after an update; a late or superseded answer is
  // dropped (#287).
  const { reload, refreshing } = useRefreshable(async (isCurrent) => {
    const data = await getStackImages();
    if (!isCurrent()) return;
    setImages(data.images || []);
    setImagesError(data.error || null);
    setLoading(false);
  });

  // A reload that replaces the table with "Unavailable" says so.
  const failed = useDeliveredFailure();
  const reloadAndTell = async () => {
    await reload();
    failed.deliver('images');
  };

  const handleUpdateAll = async () => {
    if (updating) return;
    if (!(await confirm({
      title: 'Update images?',
      message: IMAGE_UPDATE_CONFIRM,
      confirmLabel: 'Update Images',
    }))) return;

    setUpdating(true);
    setUpdateLines(['Starting update process...']);
    setError(null);
    setNotice(null);
    setBusy(null);
    setRollbackResults([]);

    // An update takes minutes: what went wrong must be said after a page change too.
    const fail = (message) => {
      setError(message);
      notifyIfGone(message, { kind: 'error' });
    };
    const refuse = (message) => {
      setBusy(message);
      notifyIfGone(`Images were not updated. ${message}`, { kind: 'warning' });
    };
    const manual = [];

    try {
      const response = await updateAllServices();
      // The stream is HTTP 200 once it starts; its last line says how it went.
      const lines = await readSSE(response, (line) => {
        setUpdateLines((prev) => [...prev, line]);
        if (line.startsWith(MANUAL_PREFIX)) manual.push(line);
      });
      const last = lines[lines.length - 1];
      if (last === undefined) {
        fail('Update failed: the stream ended without a result');
      } else if (last === 'Update complete') {
        setNotice('Update complete.');
      } else if (isBusyRefusal(new Error(last))) {
        refuse(busyText(new Error(last)));
      } else if (last.startsWith('Update finished with')) {
        fail(last);
      } else {
        fail(`Update did not finish: ${last}`);
      }

      // Reload images, whatever the outcome: some services may have been updated
      await reload();
      failed.deliver('images');
    } catch (err) {
      if (isBusyRefusal(err)) {
        refuse(busyText(err));
        setUpdateLines([]);  // nothing was started
      } else {
        fail(`Update failed: ${err.message}`);
      }
    } finally {
      manual.forEach((line) => notifyIfGone(line, { kind: 'warning' }));
      setUpdating(false);
    }
  };

  // A rollback is kept outside the page (utils/serviceActions.js), so it is still
  // busy, and its outcome still shown, after leaving and coming back.
  const rollbacks = usePageActions('rollback', async (outcome, late) => {
    const { id, name, value: result, error: failure } = outcome;
    let tone = 'success';
    let text;
    if (!failure) {
      text = `${result.service} rolled back to ${result.image} (${result.image_id.slice(0, 19)})${result.verified ? ', verified running' : ''}.`;
    } else if (isBusyRefusal(failure)) {
      tone = 'warning';
      text = busyText(failure, name);
    } else {
      tone = 'error';
      text = `Rollback failed: ${namingService(name, failure.message)}`;
    }
    setRollbackResults((prev) => [...prev, { id, tone, text: text + lateNote(outcome, late) }]);
    if (!failure) await reloadAndTell();
  });
  const rollingBack = (serviceName) => isPageActionRunning(rollbacks, 'rollback', serviceName);

  const handleRollback = async (serviceName) => {
    if (rollingBack(serviceName)) return;
    if (!(await confirm({
      title: `Roll back ${serviceName}?`,
      message: 'It is recreated from its previous image.',
      confirmLabel: 'Roll back',
      danger: true,
    }))) return;

    setError(null);
    setNotice(null);
    setBusy(null);
    setRollbackResults([]);
    await runPageAction('rollback', serviceName,
      (onProgress, signal) => rollbackService(serviceName, onProgress, signal));
  };

  if (loading) {
    return <div className="stack-section loading">Loading stack images...</div>;
  }

  const truncateDigest = (digest) => {
    if (!digest) return '—';
    return `${digest.substring(0, 8)}...${digest.substring(digest.length - 4)}`;
  };

  if (isAppliance) {
    return (
      <div className="stack-section appliance">
        <p>Updates managed via validated stack snapshots. Contact your administrator.</p>
      </div>
    );
  }

  return (
    <div className="stack-section">
      {error && <div className="error-banner" role="alert">{error}</div>}
      <LiveStatus className="success-banner">{notice}</LiveStatus>
      <LiveStatus className="warning-banner">{busy}</LiveStatus>
      {/* Rollback outcomes: the failures first, each an alert. The region for the
          others is not atomic, so only the one just added is read. */}
      {rollbackResults.filter((r) => r.tone === 'error').map(({ id, text }) => (
        <div key={id} className="error-banner" role="alert">{text}</div>
      ))}
      <div role="status" aria-atomic="false" className={quietResults.length ? 'stack-results' : 'live-empty'}>
        {quietResults.map(({ id, tone, text }) => (
          <div key={id} className={`${tone}-banner`}>{text}</div>
        ))}
      </div>
      {manualLines.length > 0 && (
        <div className="warning-banner" role="alert">
          <strong>Databases not recreated, manual update needed</strong>
          <ul>
            {manualLines.map((line) => <li key={line}>{line}</li>)}
          </ul>
        </div>
      )}

      <button
        className="update-all-btn"
        onClick={handleUpdateAll}
        disabled={updating}
      >
        {updating ? '⟳ Updating images...' : 'Update Images'}
      </button>
      {' '}
      <RefreshButton onClick={reloadAndTell} refreshing={refreshing} disabled={updating} what="image list" />

      {updateLines.length > 0 && (
        <div className="update-progress">
          <pre>{updateLines.join('\n')}</pre>
        </div>
      )}

      {imagesError && <Unavailable key={failed.key('images')} role={failed.role('images')} what="image list" reason={imagesError} />}

      {!imagesError && (
      <table className="stack-table">
        <thead>
          <tr>
            <th>Service</th>
            <th>Image</th>
            <th>Digest</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {images.length === 0 ? (
            <tr>
              <td colSpan="4" className="empty">
                No images
              </td>
            </tr>
          ) : (
            images.map((image) => (
              <Fragment key={image.service}>
                <tr>
                  <td className="service-name">{image.service}</td>
                  <td className="image-name">{image.image}</td>
                  <td className="digest" title={image.digest}>
                    {truncateDigest(image.digest)}
                  </td>
                  <td className="actions">
                    {image.previous_digest && (
                      <button
                        className="rollback-btn"
                        onClick={() => handleRollback(image.service)}
                        disabled={rollingBack(image.service)}
                        title="Roll back to the previous image"
                        aria-label={`Roll back ${image.service}`}
                      >
                        {rollingBack(image.service) ? 'Rolling back…' : 'Roll back'}
                      </button>
                    )}
                  </td>
                </tr>
                {pageActionProgress(rollbacks, 'rollback', image.service) && (
                  <tr className="rollback-progress">
                    <td colSpan="4">
                      {pageActionProgress(rollbacks, 'rollback', image.service)}
                    </td>
                  </tr>
                )}
              </Fragment>
            ))
          )}
        </tbody>
      </table>
      )}

      {/* Says the progress lines shown in the table. A region in a row of its own
          would arrive with its text, and an empty row would take space. */}
      <div role="status" aria-atomic="false" className="rollback-announcer live-empty">
        {announce && images.map(({ service }) => (
          <div key={service}>{pageActionProgress(rollbacks, 'rollback', service)}</div>
        ))}
      </div>
    </div>
  );
}
