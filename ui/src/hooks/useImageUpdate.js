import { useLayoutEffect, useState } from 'react';
import { useDialogs } from './useDialogs';
import { usePageActions } from './usePageActions';
import { isPageActionRunning, pageActionProgress, runPageAction } from '../utils/serviceActions';
import { MANUAL_PREFIX, updateAllServices } from '../utils/settingsAPI';
import { busyText } from '../utils/apiErrors';
import { readSSE } from '../utils/sse';

const SCOPE = 'stack-update';
const NAME = 'images';
const NOTHING = { lines: [] }; // of a run that has not said anything yet

// How many pages that show the update are on screen: with none, its end is said
// in app-wide notices.
let shownOn = 0;

// Reads the whole stream. The signal of runPageAction is not used on purpose: a
// client that goes away ends the update on the server, and a pull can be silent
// for longer than the idle timeout.
async function update(onProgress) {
  const lines = [];
  try {
    const response = await updateAllServices();
    // The stream is HTTP 200 once it starts; its last line says how it went.
    await readSSE(response, (line) => {
      lines.push(line);
      onProgress({ lines: [...lines] });
    });
  } catch (error) {
    const busy = busyText(error);
    // refused: nothing was started
    return busy ? { lines, busy, refused: true } : { lines, failed: error.message };
  }
  const last = lines[lines.length - 1];
  if (last === undefined) return { lines, failed: 'the stream ended without a result', missing: true };
  if (last === 'Update complete') return { lines, done: true };
  const busy = busyText(new Error(last));
  return busy ? { lines, busy } : { lines, failed: last, line: true };
}

// The image update of Settings > Stack and Operations: one for both, kept outside
// the page (utils/serviceActions.js). `onEnd(result, outcome, late)` gets how it
// ended, once. `noticed` results were already said in app-wide notices. A page
// that does not show the update, or not yet (it is still loading), passes
// `shown: false`: it is not counted and takes no result.
export function useImageUpdate(onEnd, { shown = true } = {}) {
  const { notify } = useDialogs();
  useLayoutEffect(() => {
    if (!shown) return undefined;
    shownOn += 1;
    return () => { shownOn -= 1; };
  }, [shown]);
  // The last run as this page knows it. The store lets go of a finished run before
  // the page has set any state for it, and what shows the lines must stay on the
  // page (a removed alert is announced again, a removed log loses its scroll).
  const [kept, setKept] = useState(null);
  const actions = usePageActions(shown ? SCOPE : null, (outcome, late) => {
    setKept(outcome.value);
    onEnd(outcome.value, outcome, late);
  });
  const running = isPageActionRunning(actions, SCOPE, NAME);
  // The run as the store has it: its lines so far, or its result until a page takes it.
  const stored = running
    ? pageActionProgress(actions, SCOPE, NAME) || NOTHING
    : actions.finished.find((o) => o.scope === SCOPE)?.value;
  // during render, so that no commit is without it
  if (stored && stored !== kept) setKept(stored);
  const last = stored || kept;

  // `failureNotice(result)` words the notice of a failure.
  const start = (failureNotice) => runPageAction(SCOPE, NAME, async (onProgress) => {
    const result = await update(onProgress);
    if (shownOn > 0) return result;
    if (result.busy) notify(`Images were not updated. ${result.busy}`, { kind: 'warning' });
    if (result.failed !== undefined) notify(failureNotice(result), { kind: 'error' });
    const manual = result.lines.filter((line) => line.startsWith(MANUAL_PREFIX));
    manual.forEach((line) => notify(line, { kind: 'warning' }));
    return { ...result, noticed: Boolean(result.busy || result.failed !== undefined), manualNoticed: manual.length > 0 };
  });

  return {
    running,
    // null: there is no log (no run, or it was refused)
    log: last && !last.refused ? last.lines : null,
    // the databases to do by hand that no notice has named
    manual: last && !last.manualNoticed ? last.lines.filter((line) => line.startsWith(MANUAL_PREFIX)) : [],
    start,
  };
}
