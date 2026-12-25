// A role="status" region that is there before its text. Some screen readers only
// announce a change to a region they already know, not one inserted with its text,
// so render this always and give it content when there is something to say. Empty
// it has no class of its own and takes no space (`.live-empty`, tokens.css).
export function LiveStatus({ className, children }) {
  return <div role="status" className={children ? className : 'live-empty'}>{children}</div>;
}
