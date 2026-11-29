// How a backup run (or the config's `last_backup`) is shown.
//
// The API's `status` is success | fail | incomplete. backup.sh's skips (a source that
// is not present, a database container that is not running, ...) are not failures,
// so a run with skips still has status "success"; `skipped` lists them. Showing
// that as plain "success" hides that part of the system was not backed up, so it
// gets its own state.

// { kind: 'success' | 'skipped' | 'fail' | 'incomplete', icon, label, title }
export function backupState(backup) {
  const failed = Array.isArray(backup?.failed) ? backup.failed : [];
  const skipped = Array.isArray(backup?.skipped) ? backup.skipped : [];
  const status = backup?.status;

  if (status === 'success') {
    if (skipped.length > 0) {
      return {
        kind: 'skipped',
        icon: '!',
        label: `completed with ${skipped.length} skipped`,
        title: `Skipped: ${skipped.join('; ')}`,
      };
    }
    return { kind: 'success', icon: '✓', label: 'success', title: undefined };
  }
  if (status === 'incomplete') {
    return {
      kind: 'incomplete',
      icon: '✗',
      label: 'incomplete',
      title: 'No manifest: still running, or the script died before the end',
    };
  }
  return {
    kind: 'fail',
    icon: '✗',
    label: status && status !== 'fail' ? String(status) : 'failed',
    title: failed.length > 0 ? `Failed: ${failed.join(', ')}` : undefined,
  };
}
