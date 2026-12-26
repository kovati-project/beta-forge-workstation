// A time limit for a short save: a dialog is locked while it saves, and a server
// that never answers would keep it locked for ever. Only for requests the backend
// answers in seconds, never for those that can take minutes (switches, starts,
// updates, backups, restores, downloads, training, recreating services).
import { startDeadline } from './poll.js';

export const SAVE_TIMEOUT_MS = 60000;

// `save(signal)` sends the request and reads its answer; the limit covers both.
// Errors pass through unchanged. With no answer in time it rejects with an Error
// marked `unanswered`: the server may have made the change or may still make it,
// so callers must not call that a failure, and nothing is sent again.
export async function withSaveLimit(save, ms = SAVE_TIMEOUT_MS) {
  const request = new AbortController();
  const callOff = startDeadline(request, ms);
  try {
    const result = await save(request.signal);
    // `save` may have caught the abort of the body and made something of nothing.
    request.signal.throwIfAborted();
    return result;
  } catch (error) {
    if (!request.signal.aborted) throw error;
    const unknown = new Error(`No answer from the server after ${ms / 1000} seconds. `
      + 'It is not known whether the change was made; the server may still be working on it.', { cause: error });
    unknown.unanswered = true;
    throw unknown;
  } finally {
    callOff();
  }
}
