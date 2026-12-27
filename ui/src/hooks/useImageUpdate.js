import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useDialogs } from './useDialogs';
import { usePageActions } from './usePageActions';
import { isPageActionRunning, pageActionProgress, pageActionsSnapshot, runPageAction } from '../utils/serviceActions';
import {
  MANUAL_PREFIX, UPDATE_JOB_HEADER, followUpdate, getUpdateJob, updateAllServices,
} from '../utils/settingsAPI';
import { busyText } from '../utils/apiErrors';
import { readSSE } from '../utils/sse';

const SCOPE = 'stack-update';
const NAME = 'images';
const NOTHING = { lines: [] }; // of a run that has not said anything yet

// Between tries to reach loadout-manager again, and how many: recreating Caddy,
// which the update does last, takes the connection away for some seconds.
const RETRY_MS = 2000;
const RETRIES = 60;
const RECONNECTING = '(connection lost; following the update on the server again...)';
const UNKNOWN = 'The result of the image update is not known: loadout-manager no longer has the run, '
  + 'as after a restart. It may not have finished; check the images and run it again.';
const LOST = 'Lost the connection to loadout-manager during the image update, which may still be '
  + 'running. Reload the page to see it.';

// How many pages that show the update are on screen: with none, its end is said
// in app-wide notices.
let shownOn = 0;
// The runs (the job's `started`) whose result this tab has had: the server's last
// result is not shown a second time.
const had = new Set();

// Whether a run can end with this line (loadout-manager/api/stack.py, api/jobs.py).
const isResult = (line = '') => line === 'Update complete' || line.startsWith('Update finished with')
  || line.startsWith('✗') || busyText(new Error(line)) !== null;

// How the run whose output is `lines` ended.
function resultOf(lines) {
  const last = lines[lines.length - 1];
  if (last === undefined) return { lines, failed: 'the stream ended without a result', missing: true };
  if (last === 'Update complete') return { lines, done: true };
  const busy = busyText(new Error(last));
  return busy ? { lines, busy } : { lines, failed: last, line: true };
}

// Reads a stream into `lines`; resolves to what broke it off, if anything did.
async function read(response, lines, onProgress) {
  try {
    await readSSE(response, (line) => {
      lines.push(line);
      onProgress({ lines: [...lines] });
    });
    return null;
  } catch (error) {
    return error;
  }
}

// Attaches to the running update again; its stream starts at the first line, so it
// replaces `lines`. They stay when nothing comes.
async function readAgain(lines, onProgress) {
  const replay = [];
  try {
    await read(await followUpdate(), replay, onProgress);
  } catch (error) {
    console.error('Failed to follow the image update:', error);
  }
  return replay.length ? replay : lines;
}

// Starts an update (`attach`: follows the one with that `started` instead) and
// resolves to how it ended. The stream is not the run: one that ends without a
// result is followed again for as long as the server has the run. The signal of
// runPageAction is not used on purpose: a pull can be silent for longer than the
// idle timeout.
async function update(onProgress, attach) {
  let id = attach;
  let lines = [];
  let broken = null;
  if (attach) {
    lines = await readAgain(lines, onProgress);
  } else {
    try {
      const response = await updateAllServices();
      id = response.headers.get(UPDATE_JOB_HEADER);
      // The stream is HTTP 200 once it starts; its last line says how it went.
      broken = await read(response, lines, onProgress);
    } catch (error) {
      const busy = busyText(error);
      // refused: nothing was started
      return busy ? { lines, busy, refused: true } : { lines, failed: error.message };
    }
  }
  let unreachable = 0;
  // no id: no run was started (a refusal that came as a stream)
  while (id && !isResult(lines[lines.length - 1])) {
    onProgress({ lines: [...lines, RECONNECTING] });
    const job = await getUpdateJob();
    if (job === undefined) {
      unreachable += 1;
      if (unreachable > RETRIES) return { lines, failed: LOST, unknown: true };
    } else if (job?.started !== id) {
      return { lines, failed: UNKNOWN, unknown: true };
    } else if (job.status !== 'running') {
      lines = job.log;
      break;
    } else {
      unreachable = 0;
    }
    await new Promise((resolve) => { setTimeout(resolve, RETRY_MS); });
    if (job) lines = await readAgain(lines, onProgress);
  }
  if (id) had.add(id);
  if (broken && !id) return { lines, failed: broken.message };
  return resultOf(lines);
}

// The image update of Settings > Stack and Operations: one for both, kept outside
// the page (utils/serviceActions.js). It runs on the server, so a page opened
// while it runs follows it, and one opened after it ended gets its result.
// `onEnd(result, outcome, late)` gets how it ended, once. `noticed` results were
// already said in app-wide notices. A page that does not show the update, or not
// yet (it is still loading), passes `shown: false`: it is not counted and takes no
// result.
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
  const run = (failureNotice, attach) => runPageAction(SCOPE, NAME, async (onProgress) => {
    const result = await update(onProgress, attach);
    if (shownOn > 0) return result;
    if (result.busy) notify(`Images were not updated. ${result.busy}`, { kind: 'warning' });
    if (result.failed !== undefined) {
      notify(result.unknown ? result.failed : failureNotice(result), { kind: result.unknown ? 'warning' : 'error' });
    }
    const manual = result.lines.filter((line) => line.startsWith(MANUAL_PREFIX));
    manual.forEach((line) => notify(line, { kind: 'warning' }));
    return { ...result, noticed: Boolean(result.busy || result.failed !== undefined), manualNoticed: manual.length > 0 };
  });

  // What the server has when the page first shows the update: a run to follow, or
  // one that ended without this tab having had its result.
  const server = useRef();
  useEffect(() => {
    server.current = (job) => {
      if (isPageActionRunning(pageActionsSnapshot(), SCOPE, NAME)) return;
      if (job.status === 'running') {
        run((result) => `Image update failed: ${result.failed.replace(/^✗\s*/, '')}`, job.started);
      } else if (!had.has(job.started)) {
        had.add(job.started);
        const result = resultOf(job.log);
        setKept(result);
        onEnd(result, { finishedAt: new Date(job.finished) }, true);
      }
    };
  });
  useEffect(() => {
    if (!shown) return undefined;
    let there = true;
    getUpdateJob().then((job) => {
      if (there && job) server.current(job);
    });
    return () => { there = false; };
  }, [shown]);

  return {
    running,
    // null: there is no log (no run, or it was refused)
    log: last && !last.refused ? last.lines : null,
    // the databases to do by hand that no notice has named
    manual: last && !last.manualNoticed ? last.lines.filter((line) => line.startsWith(MANUAL_PREFIX)) : [],
    start: (failureNotice) => run(failureNotice),
  };
}
