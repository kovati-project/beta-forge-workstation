import { useLiveRegionReady } from '../hooks/useLiveRegionReady';

// A role="status" region that is there before its text. Some screen readers only
// announce a change to a region they already know, not one inserted with its text,
// so render this always and give it content when there is something to say. What
// it is given from the start goes in a moment later. Empty it has no class of its
// own and takes no space (`.live-empty`, tokens.css).
export function LiveStatus({ className, children }) {
  const content = useLiveRegionReady() ? children : null;
  return <div role="status" className={content ? className : 'live-empty'}>{content}</div>;
}
