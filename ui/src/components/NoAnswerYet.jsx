import { NO_ANSWER_YET, useNoAnswerYet } from '../hooks/useNoAnswerYet';
import { LiveStatus } from './LiveStatus';

// The line a long action shows after NO_ANSWER_YET_MS without an answer
// (hooks/useNoAnswerYet.js). `waiting`: truthy while it waits; a new value counts
// from the start again. The status region is there for as long as it waits, so
// that the line, when it comes, is announced.
export function NoAnswerYet({ waiting, className = '' }) {
  const late = useNoAnswerYet(waiting);
  if (!waiting) return null;
  return <LiveStatus className={`no-answer-yet ${className}`.trim()}>{late ? NO_ANSWER_YET : null}</LiveStatus>;
}
