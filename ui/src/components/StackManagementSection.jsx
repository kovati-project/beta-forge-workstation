import { Fragment, useState } from 'react';
import { getStackImages, rollbackService, IMAGE_UPDATE_CONFIRM } from '../utils/settingsAPI';
import { RefreshButton } from './RefreshButton';
import { BusyButton } from './BusyButton';
import { LiveStatus } from './LiveStatus';
import { useRefreshable } from '../hooks/useRefreshable';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { useDialogs } from '../hooks/useDialogs';
import { useImageUpdate } from '../hooks/useImageUpdate';
import { useLiveRegionReady } from '../hooks/useLiveRegionReady';
import { lateNote, usePageActions } from '../hooks/usePageActions';
import { isPageActionRunning, pageActionProgress, runPageAction } from '../utils/serviceActions';
import { busyText, errorNotice, isBusyRefusal, namingService, noAnswer } from '../utils/apiErrors';
import { ManualUpdates } from './ManualUpdates';
import { NoAnswerYet } from './NoAnswerYet';
import './StackManagementSection.css';
import './StackedAlerts.css';

export function StackManagementSection({ isAppliance }) {
  const [images, setImages] = useState([]);
  const [imagesError, setImagesError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [openedAt] = useState(() => new Date());
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [busy, setBusy] = useState(null);  // an update refused because one runs
  const { confirm } = useDialogs();
  // One banner per rollback outcome: several can arrive together.
  const [rollbackResults, setRollbackResults] = useState([]);
  // Outcomes are taken only when they can be rendered: one taken while loading
  // would be dropped by leaving then.
  const shown = !loading && !isAppliance;
  // the status regions come with the loaded section
  const announce = useLiveRegionReady(!loading);
  const quietResults = announce ? rollbackResults.filter((r) => r.tone !== 'error') : [];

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

  const failureText = ({ failed: message, line, unknown }) => {
    if (unknown) return message;
    if (!line) return `Update failed: ${message}`;
    return message.startsWith('Update finished with') ? message : `Update did not finish: ${message.replace(/^✗\s*/, '')}`;
  };
  const imageUpdate = useImageUpdate(async (result, outcome, late) => {
    if (!result.noticed) {
      if (result.done) setNotice(`Update complete${lateNote(outcome, late)}.`);
      if (result.busy) setBusy(result.busy + lateNote(outcome, late));
      if (result.failed !== undefined) setError(failureText(result) + lateNote(outcome, late));
    }
    // Reload images, whatever the outcome: some services may have been updated.
    // Not when it ended before the page was opened: the list loaded since has it.
    // One that ended while the page was loading may be newer than that list.
    if (outcome.finishedAt >= openedAt && !result.refused) await reloadAndTell();
  }, { shown });
  const updating = imageUpdate.running;
  const updateLines = imageUpdate.log ? ['Starting update process...', ...imageUpdate.log] : [];

  const handleUpdateAll = async () => {
    if (updating) return;
    if (!(await confirm({
      title: 'Update images?',
      message: IMAGE_UPDATE_CONFIRM,
      confirmLabel: 'Update Images',
    }))) return;

    setError(null);
    setNotice(null);
    setBusy(null);
    setRollbackResults([]);
    await imageUpdate.start(failureText);
  };

  // A rollback is kept outside the page (utils/serviceActions.js), so it is still
  // busy, and its outcome still shown, after leaving and coming back.
  const rollbacks = usePageActions(shown ? 'rollback' : null, async (outcome, late) => {
    const { id, name, value: result, error: failure } = outcome;
    let tone = 'success';
    let text;
    if (!failure && result.status === 'not confirmed') {
      tone = 'warning';
      text = namingService(result.service, result.message);
      // First: the message ends with a command to copy.
      if (result.also_rolled_back) text = `${result.also_rolled_back.join(' and ')} was recreated with ${result.service}. ${text}`;
    } else if (!failure) {
      const names = [result.service, ...(result.also_rolled_back ?? [])].join(' and ');
      text = `${names} rolled back to ${result.image} (${result.image_id.slice(0, 19)})${result.verified ? ', verified running' : ''}.`;
    } else if (isBusyRefusal(failure)) {
      tone = 'warning';
      text = busyText(failure, name);
    } else {
      tone = 'error';
      text = noAnswer(failure) ? errorNotice(`rolling back ${name}`, failure)
        : `Rollback failed: ${namingService(name, failure.message)}`;
    }
    setRollbackResults((prev) => [...prev, { id, tone, text: text + lateNote(outcome, late) }]);
    // With no answer it may have been rolled back: the images read again say.
    if (!failure || noAnswer(failure)) await reloadAndTell();
  });
  const rollingBack = (serviceName) => isPageActionRunning(rollbacks, 'rollback', serviceName);

  const handleRollback = async ({ service: serviceName, rolls_back_with: others }) => {
    if (rollingBack(serviceName)) return;
    if (!(await confirm({
      title: `Roll back ${serviceName}?`,
      message: 'It is recreated from its previous image.'
        + (others ? ` ${others.join(' and ')} uses the same image and is rolled back too, if it is running.` : ''),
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
    <div className="stack-section" role="group" aria-label="Stack management" tabIndex={-1}>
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
      <ManualUpdates {...imageUpdate.manual} />

      <BusyButton
        className="update-all-btn"
        onClick={handleUpdateAll}
        busy={updating}
      >
        {updating ? '⟳ Updating images...' : 'Update Images'}
      </BusyButton>
      {' '}
      <RefreshButton onClick={reloadAndTell} refreshing={refreshing} disabled={updating} what="image list" />
      {/* the update's stream before its first line */}
      <NoAnswerYet waiting={updating && !imageUpdate.log?.length} />

      {updateLines.length > 0 && (
        <div className="update-progress">
          <pre>{updateLines.join('\n')}</pre>
        </div>
      )}

      {imagesError && <Unavailable key={failed.key('images')} role={failed.role('images')} what="image list" reason={imagesError} />}

      {!imagesError && (
      <table className="stack-table stacked-alerts" role="table">
        <thead role="rowgroup">
          <tr role="row">
            <th role="columnheader">Service</th>
            <th role="columnheader">Image</th>
            <th role="columnheader">Digest</th>
            <th role="columnheader">Actions</th>
          </tr>
        </thead>
        <tbody role="rowgroup">
          {images.length === 0 ? (
            <tr role="row">
              <td role="cell" colSpan="4" className="empty">
                No images
              </td>
            </tr>
          ) : (
            images.map((image) => (
              <Fragment key={image.service}>
                <tr role="row">
                  <td role="cell" className="service-name stacked-title">{image.service}</td>
                  <td role="cell" className="image-name" data-label="Image">{image.image}</td>
                  <td role="cell" className="digest" data-label="Digest" title={image.digest}>
                    {truncateDigest(image.digest)}
                  </td>
                  <td role="cell" className="actions">
                    {image.previous_digest && (
                      <BusyButton
                        className="rollback-btn"
                        onClick={() => handleRollback(image)}
                        busy={rollingBack(image.service)}
                        title="Roll back to the previous image"
                        aria-label={`Roll back ${image.service}`}
                      >
                        {rollingBack(image.service) ? 'Rolling back…' : 'Roll back'}
                      </BusyButton>
                    )}
                  </td>
                </tr>
                {pageActionProgress(rollbacks, 'rollback', image.service) && (
                  <tr role="row" className="rollback-progress">
                    <td role="cell" colSpan="4">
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
