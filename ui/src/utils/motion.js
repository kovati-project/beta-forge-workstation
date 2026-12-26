// The "reduce motion" system setting, for motion a script starts. CSS motion is
// handled in tokens.css; a script has to ask (tests/ui/reduced-motion.test.jsx).
const QUERY = '(prefers-reduced-motion: reduce)';

// Read each time, not once at load: the setting can change while the page is open.
export function prefersReducedMotion() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia(QUERY).matches === true;
}

// For scrollIntoView and scrollTo: jump instead of gliding when motion is reduced.
export const scrollBehavior = () => (prefersReducedMotion() ? 'auto' : 'smooth');
