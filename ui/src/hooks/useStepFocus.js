import { useEffect, useRef } from 'react';

// For a wizard: Continue and Back take the pressed button off the page, and the
// keyboard focus with it. Put the returned ref around the steps and give each
// step an <h2 tabIndex={-1}>: the new step's heading takes the focus. Not on a
// render of the same step, and for the step the wizard opens on only with
// `opening`: for a wizard the user opened, never one that is there on page load.
// After a mouse click no ring shows (:focus-visible, tokens.css).
export function useStepFocus(step, { opening = false } = {}) {
  const steps = useRef(null);
  const shown = useRef(opening ? null : step);
  useEffect(() => {
    if (shown.current === step) return;
    shown.current = step;
    steps.current?.querySelector('h2[tabindex="-1"]')?.focus();
  }, [step]);
  return steps;
}
