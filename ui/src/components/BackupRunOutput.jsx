import { LiveStatus } from './LiveStatus';
import { useLiveRegionReady } from '../hooks/useLiveRegionReady';
import './BackupRunOutput.css';

// The log and result of a backup run started with useBackupRun: the log streams in
// while it runs and stays (folded) afterwards, under a banner that says how it ended.
export function BackupRunOutput({ running, lines, notice }) {
  const shown = running || Boolean(notice);
  const announce = useLiveRegionReady();
  const log = <pre className="backup-run-log">{lines.length ? lines.join('\n') : 'Starting backup...'}</pre>;
  const failed = notice?.tone === 'fail';
  const bannerClass = `notice-banner backup-run-result${!notice || notice.tone === 'ok' ? '' : ` ${notice.tone}`}`;
  const result = notice && (
    <>
      {notice.text}
      {notice.items?.length > 0 && (
        <ul className="notice-list">
          {notice.items.map((item) => <li key={item}>{item}</li>)}
        </ul>
      )}
    </>
  );
  // Rendered when there is nothing to show too: the status region has to exist
  // before the result of the run arrives in it. A run that ended while this was not
  // on the page (another tab) has its result put in a moment later (`announce`).
  return (
    <div className={shown ? 'backup-run' : 'live-empty'} data-testid={shown ? 'backup-run' : undefined}>
      <LiveStatus className={bannerClass}>{failed || !announce ? null : result}</LiveStatus>
      {failed && <div className={bannerClass} role="alert">{result}</div>}
      {running ? log : lines.length > 0 && (
        <details className="backup-run-details">
          <summary>Log ({lines.length} lines)</summary>
          {log}
        </details>
      )}
    </div>
  );
}
