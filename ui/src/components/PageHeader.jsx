// The one page header (#288): every page renders exactly one <h1>, through this.
// The <h1> can take the focus after navigation (RouteFocus.jsx).
//
// Pages with a visible title bar pass their class (`page-header`, `admin-header`
// and so on) and any controls as children. Pages whose name is only shown in the
// top bar pass `hidden`: the <h1> is still there for screen readers and heading
// navigation, but takes no space, so the layout does not change.
const VISUALLY_HIDDEN = {
  position: 'absolute',
  width: 1,
  height: 1,
  padding: 0,
  margin: -1,
  overflow: 'hidden',
  clip: 'rect(0, 0, 0, 0)',
  whiteSpace: 'nowrap',
  border: 0,
};

export function PageHeader({ title, hidden = false, className = 'page-header', children }) {
  // The same elements either way, so that the <h1> stays the same one, focus and
  // all, when a page's hidden heading (loading) turns into its title bar. The
  // hidden one's <header> has no box of its own, and no banner landmark.
  return (
    <header
      role={hidden ? 'none' : undefined}
      className={hidden ? undefined : className}
      style={hidden ? { display: 'contents' } : undefined}
    >
      <h1 tabIndex={-1} style={hidden ? VISUALLY_HIDDEN : undefined}>{title}</h1>
      {!hidden && children}
    </header>
  );
}
