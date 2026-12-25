// The one page header (#288): every page renders exactly one <h1>, through this.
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
  if (hidden) return <h1 style={VISUALLY_HIDDEN}>{title}</h1>;
  return (
    <header className={className}>
      <h1>{title}</h1>
      {children}
    </header>
  );
}
