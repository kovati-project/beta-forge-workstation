// A time limit for a read that a page makes once: without one, a server that takes
// the request and never answers leaves the page "loading" for ever. The polls have
// their own (utils/poll.js) and short saves too (utils/saveLimit.js). Not for
// actions, nor for streams.
import { SLOW_POLL_TIMEOUT_MS, startDeadline } from './poll.js';

export const READ_TIMEOUT_MS = SLOW_POLL_TIMEOUT_MS;
// For routes that ask Docker. With a Docker that hangs they say so after 10 seconds
// (READ_TIMEOUT_S in api/runtime.py, for each call), and after about 22 when one call
// hangs after others were answered: that answer must still get through.
export const DOCKER_READ_TIMEOUT_MS = 35000;
// For GET /api/network, which asks Docker, Caddy and `wg` one after the other: about 42
// seconds when a call to Docker and the one to Caddy hang.
export const NETWORK_READ_TIMEOUT_MS = 45000;
// For routes that walk directories or buckets, or ask Qdrant about each collection:
// on a large disk that takes minutes. Also for files that can be large.
export const SCAN_TIMEOUT_MS = 300000;

// `read(signal)` sends the request and reads its answer; the limit covers both. With
// no answer in time it rejects with "no answer within 30 seconds". `signal` (optional)
// is the caller's own: when it is aborted the read is too, and rejects with its reason.
export async function withReadLimit(read, ms = READ_TIMEOUT_MS, { signal } = {}) {
  signal?.throwIfAborted();
  const request = new AbortController();
  const giveUp = () => request.abort(signal.reason);
  signal?.addEventListener('abort', giveUp);
  const callOff = startDeadline(request, ms);
  try {
    const result = await read(request.signal);
    request.signal.throwIfAborted();
    return result;
  } catch (error) {
    // `read` may have caught the abort of an error's body and thrown its fallback text.
    throw request.signal.aborted ? request.signal.reason : error;
  } finally {
    callOff();
    signal?.removeEventListener('abort', giveUp);
  }
}
