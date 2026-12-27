// How secret rotations ended, and the databases they left to recreate, kept
// outside Settings: the page can be left while a rotation runs. What says there
// is something to do stays until it is dismissed, or a later rotation of the same
// key succeeds. In memory only, so a reload drops it.

import { NO_ANSWER, pageActionsSnapshot, runPageAction, runningPageAction } from './serviceActions';

export const ROTATION = 'secret-rotation';

// `last`: the newest result's id; `byHandAt`: the id that brought the latest
// commands; `seen`: the newest id a page has shown.
const EMPTY = { results: [], byHand: [], byHandAt: 0, last: 0, seen: 0 };
// The snapshot is replaced, never changed, so a component can subscribe to it.
let kept = EMPTY;
const listeners = new Set();
// Secrets sections on screen: with none, an end is also said in app-wide notices.
let shownOn = 0;

function set(next) {
  kept = { ...kept, ...next };
  listeners.forEach((listener) => listener());
}

export const rotationsSnapshot = () => kept;

export function subscribeRotations(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

// Call while the results are on screen; returns the undo.
export function showRotations() {
  shownOn += 1;
  return () => { shownOn -= 1; };
}

export const markSeen = (id) => { if (id > kept.seen) set({ seen: id }); };
export const dismissResult = (id) => set({ results: kept.results.filter((r) => r.id !== id) });
export const dismissByHand = () => set({ byHand: [] });
export const forgetRotations = () => set(EMPTY); // for tests: one page load each

// Databases are added to the list, never replacing it: a rotation that changes no
// database password must not drop an earlier entry. A success settles what failed
// before it began (`since`): for its key, or for every key after "Rotate All".
function keep({ name, tone, text, lead, byHand = [] }, since, replaces) {
  const entry = { id: kept.last + 1, name, tone, text, lead, finishedAt: new Date(), live: shownOn > 0 };
  const settled = (r) => tone === 'ok' && r.tone === 'fail' && r.id <= since
    && (name === 'all' || r.name === name);
  set({
    last: entry.id,
    results: [...kept.results.filter((r) => r.id !== replaces && !settled(r)), entry],
    byHand: [...kept.byHand.filter((p) => !byHand.some((n) => n.container === p.container)), ...byHand],
    byHandAt: byHand.length > 0 ? entry.id : kept.byHandAt,
  });
  return entry;
}

// Rotates `name` (a key, or 'all') unless a rotation is running. `send()` asks the
// backend; `done(answer)` or `failed(error)` turns how it ended into
// {tone, text, lead?, byHand?}. `tell(end)` gets one that no page showed.
export async function runRotation(name, { send, done, failed, tell }) {
  if (runningPageAction(pageActionsSnapshot(), ROTATION) !== null) return;
  // An earlier success or "busy" for this name gives way; a failure does not.
  set({ results: kept.results.filter((r) => r.name !== name || r.tone === 'fail') });
  const since = kept.last;
  const end = (outcome, replaces) => {
    const entry = keep({ name, ...outcome }, since, replaces);
    if (!entry.live) tell(outcome);
    return entry.id;
  };
  await runPageAction(ROTATION, name, async (_onProgress, signal) => {
    const answer = send().then(done).catch(failed);
    const givenUp = new Promise((resolve) => { signal.addEventListener('abort', () => resolve(null)); });
    const first = await Promise.race([answer, givenUp]);
    if (first) {
      end(first);
      return;
    }
    // The request is not aborted: only its answer has the commands to run by hand.
    const gaveUp = end(failed(new Error(NO_ANSWER)));
    answer.then((late) => end(late, gaveUp));
  });
}
