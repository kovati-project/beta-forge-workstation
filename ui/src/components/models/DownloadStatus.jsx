import { Btn } from '../Btn';
import { LiveStatus } from '../LiveStatus';
import { ACTIVE_DL } from '../../utils/models';

// Steps by 1024, so the units are binary: KiB, MiB, GiB, TiB.
function formatBytes(n) {
  if (n == null) return '?';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return `${i === 0 ? v : v.toFixed(1)} ${units[i]}`;
}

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

// How a download ended, as shown and as announced; null for any other status.
function endText(s) {
  if (s.status === 'done') return `Download complete: ${s.local_name}`;
  if (s.status === 'cancelled') return `Download of ${s.repo_id} cancelled; its partial files were removed.`;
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
  return (
    <>
      {dlError && <div className="error-message" role="alert">{dlError}</div>}
      {ACTIVE_DL.has(status) && (
        <div className="dl-status" data-testid="download-progress">
          <div className="load-row">
            <span>
              {status === 'cancelling' ? 'Cancelling' : 'Downloading'}{' '}
              <strong>{dlStatus.repo_id}</strong> → {dlStatus.local_name}…
            </span>
            <Btn size="sm" onClick={dl.cancel} busy={status === 'cancelling'}>
              {status === 'cancelling' ? 'Cancelling…' : 'Cancel'}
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
