import { useState } from 'react';

// True from the first render in which `now` is true. Tells data that has been
// shown (its loss is news) from data that was never there (page content).
export function useSeen(now) {
  const [seen, setSeen] = useState(false);
  if (now && !seen) setSeen(true);
  return seen || Boolean(now);
}
