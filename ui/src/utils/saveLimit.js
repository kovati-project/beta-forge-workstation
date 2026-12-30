// A time limit for a short save: a dialog is locked while it saves, and a server
// that never answers would keep it locked for ever. Only for requests the backend
// answers in seconds, never for those that can take minutes (switches, starts,
// updates, backups, restores, downloads, training, recreating services).
import { startDeadline } from './poll.js';

export const SAVE_TIMEOUT_MS = 60000;

// What a save given up on says after "No answer from the server after N seconds.".
export const CHANGE_UNKNOWN = 'It is not known whether the change was made; the server may still be working on it.';

// `save(signal)` sends the request and reads its answer; the limit covers both.
// Errors pass through unchanged. With no answer in time it rejects with an Error
// marked `unanswered`: the server may have made the change or may still make it,
// so callers must not call that a failure, and nothing is sent again. `unknown`
// says what is not known, for an action that is not a change (a test).
export async function withSaveLimit(save, ms = SAVE_TIMEOUT_MS, unknown = CHANGE_UNKNOWN) {
  const request = new AbortController();
  const callOff = startDeadline(request, ms);
  try {
    const result = await save(request.signal);
    // `save` may have caught the abort of the body and made something of nothing.
    request.signal.throwIfAborted();
    return result;
  } catch (error) {
    if (!request.signal.aborted) throw error;
    const givenUp = new Error(`No answer from the server after ${ms / 1000} seconds. ${unknown}`, { cause: error });
    givenUp.unanswered = true;
    throw givenUp;
  } finally {
    callOff();
  }
}
