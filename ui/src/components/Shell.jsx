import { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import '../shell.css';
import { Sidebar } from './Sidebar';
import { Topbar } from './Topbar';
import { EnvWriteBanner } from './EnvWriteBanner';
import { StateNotSavedBanner } from './StateNotSavedBanner';
import { useGpuStatus } from '../hooks/useGpuStatus';
import { useServices } from '../hooks/useServices';
import { useAlerts } from '../hooks/useAlerts';

// The same breakpoint as the drawer rules in shell.css.
const NARROW = '(max-width: 768px)';
const SIDEBAR_ID = 'app-sidebar';

// Where focus goes when the control that had it is not shown on a wide screen.
function focusPageLink() {
  const sidebar = document.getElementById(SIDEBAR_ID);
  (sidebar?.querySelector('a[aria-current="page"]') || document.getElementById('main-content'))?.focus();
}

export function Shell({ children }) {
  // Start polling hooks
  useGpuStatus();
  useServices();
  useAlerts();

  // Narrow screens: the sidebar is a drawer behind the top bar's menu button.
  const location = useLocation();
  // location.key alone is "default" for the first entry and for hashes set without
  // history state, so two such pages would compare equal: include the route.
  const route = [location.key, location.pathname, location.search, location.hash].join(' ');
  const [nav, setNav] = useState({ open: false, route });
  // Any navigation closes it, the back button included.
  if (nav.route !== route) setNav({ open: false, route });
  const menuButtonRef = useRef(null);
  const skipLinkRef = useRef(null);
  const mainColumnRef = useRef(null);
  const openNav = () => setNav({ open: true, route });
  const closeNav = useCallback(() => setNav((n) => ({ ...n, open: false })), []);

  // Crossing the breakpoint hides the sidebar (narrow) or the menu button (wide).
  // A hidden element drops focus to the body, so hand it to what took its place.
  // An open drawer is handled by the effect below.
  useEffect(() => {
    // Not document.activeElement: browsers can blur the hidden element before
    // they report the change. So remember it, unless focus left it while it was
    // still shown (a click on blank space).
    let focused = document.activeElement;
    const onFocusIn = (e) => { focused = e.target; };
    const onFocusOut = (e) => {
      // The window lost focus, not the element: it is still the active one.
      if (document.activeElement === e.target) return;
      const { visibility, display } = window.getComputedStyle(e.target);
      if (visibility !== 'hidden' && display !== 'none') focused = null;
    };
    const narrow = window.matchMedia(NARROW);
    const onChange = (e) => {
      if (e.matches) {
        const sidebar = document.getElementById(SIDEBAR_ID);
        if (sidebar?.contains(focused)) menuButtonRef.current?.focus();
      } else if (focused === menuButtonRef.current) {
        focusPageLink();
      }
    };
    document.addEventListener('focusin', onFocusIn);
    document.addEventListener('focusout', onFocusOut);
    narrow.addEventListener('change', onChange);
    return () => {
      document.removeEventListener('focusin', onFocusIn);
      document.removeEventListener('focusout', onFocusOut);
      narrow.removeEventListener('change', onChange);
    };
  }, []);

  useEffect(() => {
    if (!nav.open) return undefined;
    const menuButton = menuButtonRef.current;
    // Only the drawer can be used while it is open.
    const behind = [skipLinkRef.current, mainColumnRef.current];
    behind.forEach((el) => el.setAttribute('inert', ''));
    // Widened past the breakpoint (rotated tablet): the sidebar is a column again.
    let widened = false;
    const narrow = window.matchMedia(NARROW);
    const onChange = (e) => {
      if (e.matches) return;
      widened = true;
      closeNav();
    };
    narrow.addEventListener('change', onChange);
    return () => {
      narrow.removeEventListener('change', onChange);
      // First: nothing inside an inert element can take focus.
      behind.forEach((el) => el.removeAttribute('inert'));
      if (!widened) {
        menuButton?.focus();
        return;
      }
      // The menu and close buttons are not shown at this width. Keep focus on a
      // sidebar link; otherwise go to the current page's link.
      if (document.getElementById(SIDEBAR_ID)?.querySelector('a:focus')) return;
      focusPageLink();
    };
  }, [nav.open, closeNav]);

  return (
    <div className="shell">
      {/* Keyboard users skip the sidebar's dozen links (#286). Hash routing, so
          the link must not change the URL: focus the main region instead. */}
      <a
        ref={skipLinkRef}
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
      <div ref={mainColumnRef} className="main-column">
        <Topbar
          menuOpen={nav.open}
          onMenuClick={openNav}
          menuButtonRef={menuButtonRef}
          menuControls={SIDEBAR_ID}
        />
        <main id="main-content" className="main-content" tabIndex={-1}>
          {/* Here, so that every page an action is started from shows it. */}
          <EnvWriteBanner />
          <StateNotSavedBanner />
          {children}
        </main>
      </div>
    </div>
  );
}
