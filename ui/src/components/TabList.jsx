import { useEffect, useRef } from 'react';

// An ARIA tablist (WAI-ARIA Authoring Practices "Tabs"): the selected tab is the
// only one in the Tab order, the arrow keys move between tabs (Home and End go to
// the ends) and select the tab they land on, and each tab names the panel it
// controls. The page renders the panel with <TabPanel>, using the same `idBase`.
//
// Tabs that are routes are links in a nav with aria-current instead (Monitor,
// #286): those have no panel here and move with Tab, not the arrow keys.
//
//   <TabList idBase="admin" label="Admin sections" tabs={[{ id, label }]}
//            active={tab} onChange={setTab} className="admin-tabs" tabClassName="tab" />
//   <TabPanel idBase="admin" id={tab}>…</TabPanel>

const tabId = (idBase, id) => `${idBase}-tab-${id}`;
const panelId = (idBase, id) => `${idBase}-panel-${id}`;

const MOVES = {
  ArrowRight: (i, n) => (i + 1) % n,
  ArrowLeft: (i, n) => (i - 1 + n) % n,
  Home: () => 0,
  End: (i, n) => n - 1,
};

export function TabList({ idBase, label, tabs, active, onChange, className = '', tabClassName = '' }) {
  const refs = useRef({});

  const strip = useRef(null);

  // A strip that scrolls sideways can open on a tab that is out of sight. Not
  // scrollIntoView: that can scroll the page as well.
  useEffect(() => {
    const tab = refs.current[active]?.getBoundingClientRect();
    if (!tab) return;
    const seen = strip.current.getBoundingClientRect();
    if (tab.right > seen.right) strip.current.scrollLeft += tab.right - seen.right;
    else if (tab.left < seen.left) strip.current.scrollLeft -= seen.left - tab.left;
  }, [active]);

  const onKeyDown = (e) => {
    // Alt+Left is Back, Ctrl+Home and the Meta arrows belong to the browser.
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const move = MOVES[e.key];
    if (!move) return;
    e.preventDefault();
    const at = tabs.findIndex((t) => t.id === active);
    const next = tabs[move(at < 0 ? 0 : at, tabs.length)];
    refs.current[next.id]?.focus();
    if (next.id !== active) onChange(next.id);
  };

  return (
    <div ref={strip} role="tablist" aria-label={label} className={className} onKeyDown={onKeyDown}>
      {tabs.map((t) => {
        const selected = t.id === active;
        return (
          <button
            key={t.id}
            ref={(el) => { refs.current[t.id] = el; }}
            type="button"
            role="tab"
            id={tabId(idBase, t.id)}
            aria-selected={selected}
            aria-controls={selected ? panelId(idBase, t.id) : undefined}
            tabIndex={selected ? 0 : -1}
            className={`${tabClassName} ${selected ? 'active' : ''}`.trim()}
            onClick={() => { if (!selected) onChange(t.id); }}
          >
            {t.label}
          </button>
        );
      })}
    </div>
  );
}

// The panel of the selected tab. Only that one is rendered, so only the selected
// tab has aria-controls: the others would name an element that is not there.
export function TabPanel({ idBase, id, className, children }) {
  return (
    // tabIndex 0: Tab from the selected tab goes to the panel even when nothing in it
    // takes focus (Operations > Health has only text).
    <div role="tabpanel" id={panelId(idBase, id)} aria-labelledby={tabId(idBase, id)} className={className} tabIndex={0}>
      {children}
    </div>
  );
}
