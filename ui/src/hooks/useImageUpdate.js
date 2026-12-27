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
const UNANSWERED = 'Lost the connection to loadout-manager while starting the image update, so its '
  + 'result is not known. Reload the page to see whether it is running.';

// How many pages that show the update are on screen: with none, its end is said
// in app-wide notices.
let shownOn = 0;
// The server's last result is not shown a second time. `had`: the runs (the job's
// `started`) whose result this page load has, shown yet or not. The last one shown
// is kept in the tab's storage too, for after a reload; without storage, `had` is
// all there is.
const had = new Set();
const SHOWN_KEY = 'stack_update_shown';
const shownBefore = (id) => {
  if (had.has(id)) return true;
  try { return sessionStorage.getItem(SHOWN_KEY) === id; } catch { return false; }
};
const markShown = (id) => {
  if (!id) return;
  had.add(id);
  try { sessionStorage.setItem(SHOWN_KEY, id); } catch { /* shown again after a reload */ }
};

// The run whose "manual update needed" list was dismissed: kept as `had` is.
const dismissed = new Set();
const DISMISSED_KEY = 'stack_update_manual_dismissed';
const isDismissed = (id) => {
  if (dismissed.has(id)) return true;
  try { return Boolean(id) && sessionStorage.getItem(DISMISSED_KEY) === id; } catch { return false; }
};
const markDismissed = (id) => {
  if (!id) return;
  dismissed.add(id);
  try { sessionStorage.setItem(DISMISSED_KEY, id); } catch { /* listed again after a reload */ }
};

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

// Attaches to the run `id` again; its stream starts at the first line, so it
// replaces `lines`. They stay when nothing comes, or when the server's stream is by
// now that of another run.
async function readAgain(id, lines, onProgress) {
  const replay = [];
  try {
    const response = await followUpdate();
    if (response.headers.get(UPDATE_JOB_HEADER) !== id) {
      await response.body?.cancel();
      return lines;
    }
    await read(response, replay, onProgress);
  } catch (error) {
    console.error('Failed to follow the image update:', error);
  }
  return replay.length ? replay : lines;
}

// Starts an update (`attach`: follows the one with that `started` instead) and
// resolves to how it ended. The stream is not the run: one that ends without a
// result is followed again for as long as the server has the run. A start that is
// refused because an update runs, or gets no answer while one does, follows that
// one. The signal of runPageAction is not used on purpose: a pull can be silent for
// longer than the idle timeout.
async function update(onProgress, attach) {
  let id = attach;
  let following = Boolean(attach); // a run that is already there
  let lines = [];
  let broken = null;
  if (!attach) {
    try {
      const response = await updateAllServices();
      id = response.headers.get(UPDATE_JOB_HEADER);
      // The stream is HTTP 200 once it starts; its last line says how it went.
      broken = await read(response, lines, onProgress);
    } catch (error) {
      const busy = busyText(error);
      // no answer at all (fetch rejects with a TypeError): it may have started
      const unanswered = error instanceof TypeError;
      const job = busy || unanswered ? await getUpdateJob() : null;
      if (job?.status !== 'running') {
        // refused: nothing was started
        if (busy) return { lines, busy, refused: true };
        if (job === undefined) return { lines, failed: UNANSWERED, unknown: true };
        return { lines, failed: error.message };
      }
      id = job.started;
      following = true;
    }
  }
  if (following) lines = await readAgain(id, lines, onProgress);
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
    if (job) lines = await readAgain(id, lines, onProgress);
  }
  if (broken && !id) return { lines, failed: broken.message };
  if (!id) return resultOf(lines);
  had.add(id);
  return { ...resultOf(lines), run: id };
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
    markShown(outcome.value.run);
    setKept(outcome.value);
    onEnd(outcome.value, outcome, late);
  });
  // The run whose databases to do by hand are listed. A `quiet` one, from before
  // this page load or already named in notices, is listed without an alert.
  const [from, setFrom] = useState(null);
  const running = isPageActionRunning(actions, SCOPE, NAME);
  // The run as the store has it: its lines so far, or its result until a page takes it.
  const stored = running
    ? pageActionProgress(actions, SCOPE, NAME) || NOTHING
    : actions.finished.find((o) => o.scope === SCOPE)?.value;
  // during render, so that no commit is without it
  if (stored && stored !== kept) {
    setKept(stored);
    // one that has said nothing yet, or was refused (a status, or a stream of that
    // one line), leaves the list as it is
    const said = stored.lines[stored.lines.length - 1];
    if (said !== undefined && !busyText(new Error(said))) setFrom(stored);
  }
  const last = stored || kept;

  // `failureNotice(result)` words the notice of a failure.
  const run = (failureNotice, attach) => runPageAction(SCOPE, NAME, async (onProgress) => {
    const result = await update(onProgress, attach);
    if (shownOn > 0) return result;
    if (result.busy) notify(`Images were not updated. ${result.busy}`, { kind: 'warning' });
    if (result.failed !== undefined) {
      notify(result.unknown ? result.failed : failureNotice(result), { kind: result.unknown ? 'warning' : 'error' });
    }
    if (result.failed !== undefined) markShown(result.run); // said
    const manual = result.lines.filter((line) => line.startsWith(MANUAL_PREFIX));
    manual.forEach((line) => notify(line, { kind: 'warning' }));
    // notices have named what is left to do: listed, but not as an alert too
    return { ...result, noticed: Boolean(result.busy || result.failed !== undefined), quiet: manual.length > 0 };
  });

  // What the server has when the page first shows the update: a run to follow, one
  // that ended without this tab having had its result, or one that did, of which
  // only what is left to do by hand is listed.
  const server = useRef();
  useEffect(() => {
    server.current = (job) => {
      if (isPageActionRunning(pageActionsSnapshot(), SCOPE, NAME)) return;
      if (job.status === 'running') {
        run((result) => `Image update failed: ${result.failed.replace(/^✗\s*/, '')}`, job.started);
      } else if (!shownBefore(job.started)) {
        markShown(job.started);
        const result = resultOf(job.log);
        setKept(result);
        setFrom({ ...result, run: job.started });
        onEnd(result, { finishedAt: new Date(job.finished) }, true);
      } else {
        // not over a result this page got while the job was being asked for
        setFrom((has) => has || { run: job.started, lines: job.log, quiet: true });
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
    // the databases to do by hand, unless they were dismissed. `dismiss` is there
    // once the run is over.
    manual: {
      lines: from && !isDismissed(from.run)
        ? from.lines.filter((line) => line.startsWith(MANUAL_PREFIX)) : [],
      quiet: Boolean(from?.quiet),
      dismiss: running ? null : () => { markDismissed(from?.run); setFrom(null); },
    },
    start: (failureNotice) => run(failureNotice),
  };
}
