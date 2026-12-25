import './BackupRunOutput.css';

// The log and result of a backup run started with useBackupRun: the log streams in
// while it runs and stays (folded) afterwards, under a banner that says how it ended.
export function BackupRunOutput({ running, lines, notice }) {
  if (!running && !notice) return null;
  const log = <pre className="backup-run-log">{lines.length ? lines.join('\n') : 'Starting backup...'}</pre>;
  return (
    <div className="backup-run" data-testid="backup-run">
      {notice && (
        <div className={`notice-banner backup-run-result${notice.tone === 'ok' ? '' : ` ${notice.tone}`}`}
             role={notice.tone === 'fail' ? 'alert' : 'status'}>
          {notice.text}
          {notice.items?.length > 0 && (
            <ul className="notice-list">
              {notice.items.map((item) => <li key={item}>{item}</li>)}
            </ul>
          )}
        </div>
      )}
      {running ? log : lines.length > 0 && (
        <details className="backup-run-details">
          <summary>Log ({lines.length} lines)</summary>
          {log}
        </details>
      )}
    </div>
  );
}
