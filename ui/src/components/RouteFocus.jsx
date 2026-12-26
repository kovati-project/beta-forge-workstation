// What a change of page does to the keyboard focus and the scroll position.
//
// A link inside a page goes away with its page, and the keyboard focus falls to
// <body>: a keyboard or screen reader user starts again at the top. So after
// navigation inside the app, a focus that is lost goes to the new page's heading
// (PageHeader), or to what the link pointed at inside it (data-route-target).
//
// A control that is still there keeps the focus: a sidebar link, a tab with its
// own route, the drawer's menu button. Nor is it taken from a dialog, or from a
// page that places it itself. A change of query only is the same page, which
// looks after its own focus (StorageTab).
import { useEffect, useLayoutEffect, useRef } from 'react';
import { useLocation, useNavigationType } from 'react-router-dom';

// Not display: none, as the page before is while the next one loads (Suspense).
function isShown(el) {
  for (let node = el; node; node = node.parentElement) {
    if (window.getComputedStyle(node).display === 'none') return false;
  }
  return true;
}

const firstShown = (selector) => [...document.querySelectorAll(selector)].find(isShown);

// On the main region counts as lost too: the content it stood for is replaced.
const isLost = (el) => !el || el === document.body || el.id === 'main-content' || !isShown(el);

// Returns how to stop, or nothing when the focus is not lost.
function focusNewPage() {
  if (!isLost(document.activeElement)) return undefined;
  let placed = null;
  // The heading can come late (the page's code is loading): the main region
  // stands in meanwhile, and again if what was focused is taken away.
  const place = () => {
    const active = document.activeElement;
    if (active !== placed && !isLost(active)) return;
    const next = firstShown('[data-route-target]') || firstShown('h1[tabindex="-1"]')
      || document.getElementById('main-content');
    if (!next) return;
    // Ours also when it is there already: a browser window that comes back fires
    // focusin on it, which is not the user moving on.
    placed = next;
    // Not scrolled there: the page stays as it is (top, or a card scrolled to).
    if (next !== active) next.focus({ preventScroll: true });
  };
  const observer = new MutationObserver(place);
  // Until the user moves on: Tab, a click, or focus going anywhere else.
  const stop = () => {
    observer.disconnect();
    document.removeEventListener('focusin', onFocusIn, true);
    document.removeEventListener('keydown', onKeyDown, true);
    document.removeEventListener('pointerdown', stop, true);
    document.removeEventListener('mousedown', stop, true);
  };
  function onFocusIn(e) {
    if (e.target !== placed) stop();
  }
  // Tab from the last control leaves the document with no focusin.
  function onKeyDown(e) {
    if (e.key === 'Tab') stop();
  }
  document.addEventListener('focusin', onFocusIn, true);
  document.addEventListener('keydown', onKeyDown, true);
  document.addEventListener('pointerdown', stop, true);
  document.addEventListener('mousedown', stop, true);
  observer.observe(document.body, { childList: true, subtree: true });
  place();
  return stop;
}

// The main region is what scrolls, at every width, and it stays while the pages
// in it change: a new page starts at its top, not where the one before was
// scrolled to. Back and Forward return to where the page was if it is long enough
// for that at once. Otherwise the top, not part of the way: content that arrives
// later is not waited for, as a late jump would fight the user's own scrolling.
// A change of query alone moves nothing.
// A layout effect, so that it is done before a page's own effects: a card a link
// points at still scrolls into view (ServiceCard). /setup has no main region:
// the window scrolls there, and is at its top on the way in and out.
function useRouteScroll() {
  const { key, pathname } = useLocation();
  const type = useNavigationType();
  // One history entry. Its key alone is "default" for the first one.
  const entry = `${key} ${pathname}`;
  const at = useRef({ entry, pathname });
  const positions = useRef(new Map());

  useEffect(() => {
    const onScroll = (e) => {
      if (e.target.id === 'main-content') positions.current.set(at.current.entry, e.target.scrollTop);
    };
    document.addEventListener('scroll', onScroll, true);
    return () => document.removeEventListener('scroll', onScroll, true);
  }, []);

  useLayoutEffect(() => {
    const moved = at.current.pathname !== pathname;
    at.current = { entry, pathname };
    const main = document.getElementById('main-content');
    if (!main) return;
    if (moved) {
      const saved = (type === 'POP' && positions.current.get(entry)) || 0;
      // 1px: a zoomed page scrolls to fractions, its heights are whole numbers.
      main.scrollTop = saved <= main.scrollHeight - main.clientHeight + 1 ? saved : 0;
    }
    positions.current.set(entry, main.scrollTop);
  }, [entry, pathname, type]);
}

const USE = ['keydown', 'pointerdown', 'mousedown', 'click', 'focusin'];

// Put inside the router, after the routes: a page's own effects run first.
export function RouteFocus() {
  const { pathname } = useLocation();
  const at = useRef(pathname);
  // Whether the user has done anything yet. Until then a change of route is the
  // app's own redirect on first load ("/", the setup wizard), not a navigation.
  const used = useRef(false);
  useRouteScroll();

  useEffect(() => {
    const mark = () => { used.current = true; };
    USE.forEach((name) => document.addEventListener(name, mark, true));
    return () => USE.forEach((name) => document.removeEventListener(name, mark, true));
  }, []);

  useEffect(() => {
    if (at.current === pathname) return undefined;
    at.current = pathname;
    return used.current ? focusNewPage() : undefined;
  }, [pathname]);
  return null;
}
