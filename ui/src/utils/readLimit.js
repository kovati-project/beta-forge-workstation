// A time limit for a read that a page makes once: without one, a server that takes
// the request and never answers leaves the page "loading" for ever. The polls have
// their own (utils/poll.js) and short saves too (utils/saveLimit.js). Not for
// actions, nor for streams.
import { SLOW_POLL_TIMEOUT_MS, startDeadline } from './poll.js';

export const READ_TIMEOUT_MS = SLOW_POLL_TIMEOUT_MS;
// For routes that ask Docker. With a Docker that hangs they answer after 60 seconds
// (docker-py's own limit) and say so: that answer must still get through.
export const DOCKER_READ_TIMEOUT_MS = 90000;

// `read(signal)` sends the request and reads its answer; the limit covers both. With
// no answer in time it rejects with "no answer within 30 seconds".
export async function withReadLimit(read, ms = READ_TIMEOUT_MS) {
  const request = new AbortController();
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
  }
}
