import { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import '../shell.css';
import { Sidebar } from './Sidebar';
import { Topbar } from './Topbar';
import { useGpuStatus } from '../hooks/useGpuStatus';
import { useServices } from '../hooks/useServices';
import { useAlerts } from '../hooks/useAlerts';

// The same breakpoint as the drawer rules in shell.css.
const NARROW = '(max-width: 768px)';
const SIDEBAR_ID = 'app-sidebar';

export function Shell({ children }) {
  // Start polling hooks
  useGpuStatus();
  useServices();
  useAlerts();

  // Narrow screens: the sidebar is a drawer behind the top bar's menu button.
  const location = useLocation();
  const [nav, setNav] = useState({ open: false, key: location.key });
  // Any navigation closes it, the back button included.
  if (nav.key !== location.key) setNav({ open: false, key: location.key });
  const menuButtonRef = useRef(null);
  const openNav = () => setNav({ open: true, key: location.key });
  const closeNav = useCallback(() => setNav((n) => ({ ...n, open: false })), []);

  useEffect(() => {
    if (!nav.open) return undefined;
    const menuButton = menuButtonRef.current;
    // Widened past the breakpoint (rotated tablet): the sidebar is a column again.
    const narrow = window.matchMedia(NARROW);
    const onChange = (e) => { if (!e.matches) closeNav(); };
    narrow.addEventListener('change', onChange);
    return () => {
      narrow.removeEventListener('change', onChange);
      menuButton?.focus();
    };
  }, [nav.open, closeNav]);

  return (
    <div className="shell">
      {/* Keyboard users skip the sidebar's dozen links (#286). Hash routing, so
          the link must not change the URL: focus the main region instead. */}
      <a
        href="#main-content"
        className="skip-link"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById('main-content')?.focus();
        }}
      >
        Skip to content
      </a>
      <Sidebar id={SIDEBAR_ID} drawerOpen={nav.open} onClose={closeNav} />
      {nav.open && <div className="sidebar-backdrop" aria-hidden="true" onClick={closeNav} />}
      <div className="main-column">
        <Topbar
          menuOpen={nav.open}
          onMenuClick={openNav}
          menuButtonRef={menuButtonRef}
          menuControls={SIDEBAR_ID}
        />
        <main id="main-content" className="main-content" tabIndex={-1}>
          {children}
        </main>
      </div>
    </div>
  );
}
