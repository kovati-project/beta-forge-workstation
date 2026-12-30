import { useEffect, useState } from 'react';

// A long action (a switch, a rotation, an image pull, a backup, a chat answer)
// can take minutes, so it gets no short time limit (utils/saveLimit.js). After
// this long without an answer the page says that it is still waiting; the
// button stays busy, and the action is not given up on any earlier than before.
export const NO_ANSWER_YET_MS = 30000;
export const NO_ANSWER_YET = 'No answer yet; the server may still be working on it.';

// Whether `waiting` (truthy while the request has no answer: a stream before its
// first line) has gone on for NO_ANSWER_YET_MS. A new truthy value, such as
// another key, counts from the start again.
export function useNoAnswerYet(waiting, ms = NO_ANSWER_YET_MS) {
  const [late, setLate] = useState(null);
  useEffect(() => {
    if (!waiting) return undefined;
    const timer = setTimeout(() => setLate(waiting), ms);
    return () => {
      clearTimeout(timer);
      setLate(null);
    };
  }, [waiting, ms]);
  return Boolean(waiting) && late === waiting;
}
