import { Btn } from '../Btn';
import { LiveStatus } from '../LiveStatus';
import { NoAnswerYet } from '../NoAnswerYet';
import { ACTIVE_DL, GO_ON, KEPT_FILES, formatBytes } from '../../utils/models';

function DownloadProgress({ s }) {
  const known = s.bytes_total != null;
  const files = s.files || [];
  const current = files.find(f => f.path === s.current_file);
  return (
    <>
      <div>
        {s.phase === 'listing' ? 'Listing files…' : (
          <>
            {formatBytes(s.bytes_done)}{known && ` of ${formatBytes(s.bytes_total)}`}
            {s.percent != null && ` (${s.percent}%)`}
            {s.files_total != null && ` · ${s.files_done ?? 0} of ${s.files_total} files`}
          </>
        )}
      </div>
      <progress
        max={100}
        value={s.percent ?? undefined}
        aria-label={`Download progress of ${s.repo_id}`}
      />
      {current && (
        <div className="model-path">
          {current.path}: {formatBytes(current.bytes_done)}
          {current.size != null && ` of ${formatBytes(current.size)}`}
        </div>
      )}
      {files.length > 0 && (
        <details>
          <summary>Files</summary>
          <ul>
            {files.map(f => (
              <li key={f.path} className="model-path">
                {f.path}: {f.done ? 'done' : `${formatBytes(f.bytes_done)} of ${formatBytes(f.size)}`}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

// What the cancel left (see cancelQuestion in utils/models.js).
function cancelledText(s) {
  const cancelled = `Download of ${s.repo_id} cancelled`;
  if (s.unfinished === true) {
    const size = s.kept_bytes != null ? ` (${formatBytes(s.kept_bytes)})` : '';
    const older = s.new_folder === false ? ` ${KEPT_FILES}` : '';
    const kept = `${cancelled}. The folder ${s.local_name}${size} is kept as an unfinished model.${older}`;
    // Why a folder this download made is kept though nothing was downloaded.
    // The note says itself where the folder is listed and what Delete does there.
    if (s.folder_note) return `${kept} ${s.folder_note}.`;
    return `${kept} It is listed under ${GO_ON}`;
  }
  if (s.unfinished === false) {
    return s.new_folder
      ? `${cancelled} before anything was downloaded, so no folder was kept.`
      : `${cancelled} before anything was written; the folder ${s.local_name} is as it was.`;
  }
  return `${cancelled}.`;
}

// How a download ended, as shown and as announced; null for any other status.
function endText(s) {
  if (s.status === 'done') return [`Download complete: ${s.local_name}`, ...(s.notes || [])].join('. ');
  if (s.status === 'cancelled') return cancelledText(s);
  if (s.status === 'error') return `Download failed: ${s.error}`;
  return null;
}

// Says the end of a download to a screen reader. The page renders it once, outside
// DownloadStatus: that one is mounted anew on a switch between Installed and
// Browse, and a new region would say the same end again.
export function DownloadAnnouncement({ dl }) {
  return <LiveStatus className="visually-hidden">{dl.ended && endText(dl.ended)}</LiveStatus>;
}

export function DownloadStatus({ dl }) {
  const { dlStatus, dlError, stale } = dl;
  const status = dlStatus?.status;
  const cancelling = status === 'cancelling' || dl.cancelSent;
  return (
    <>
      {/* starting a download first asks the Hub how large it is */}
      <NoAnswerYet waiting={dl.sending} />
      {dlError && <div className="error-message" role="alert">{dlError}</div>}
      {ACTIVE_DL.has(status) && (
        <div className="dl-status" data-testid="download-progress">
          <div className="load-row">
            <span>
              {status === 'cancelling' ? 'Cancelling' : 'Downloading'}{' '}
              <strong>{dlStatus.repo_id}</strong> → {dlStatus.local_name}…
            </span>
            <Btn size="sm" onClick={dl.cancel} busy={cancelling}>
              {cancelling ? 'Cancelling…' : 'Cancel'}
            </Btn>
          </div>
          <DownloadProgress s={dlStatus} />
          {/* e.g. the free disk space could not be checked before the start */}
          {(dlStatus.warnings || []).map((w) => (
            <div key={w} className="busy-message">{w}</div>
          ))}
          <LiveStatus className="busy-message">
            {stale && 'The download status could not be read; this is the last progress received. Retrying.'}
          </LiveStatus>
        </div>
      )}
      {status === 'done' && <div className="dl-status dl-done">{endText(dlStatus)}</div>}
      {status === 'cancelled' && <div className="dl-status">{endText(dlStatus)}</div>}
      {status === 'error' && <div className="error-message">{endText(dlStatus)}</div>}
    </>
  );
}
