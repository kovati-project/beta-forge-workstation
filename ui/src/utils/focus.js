// Focus handling shared by the dialogs and the narrow-screen navigation drawer.
const FOCUSABLE = [
  'a[href]', 'area[href]', 'button:not([disabled])', 'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])', 'textarea:not([disabled])', '[tabindex]:not([tabindex="-1"])',
].join(',');

export const focusables = (root) => (root ? [...root.querySelectorAll(FOCUSABLE)] : []);

// Call from a keydown handler: Tab and Shift+Tab wrap around inside `root`.
export function trapTab(e, root) {
  if (e.key !== 'Tab') return;
  const items = focusables(root);
  if (items.length === 0) {
    e.preventDefault();
    return;
  }
  const first = items[0];
  const last = items[items.length - 1];
  const active = document.activeElement;
  // Focus can be on the container itself (tabIndex -1: a click on blank space).
  const outside = active === root || !root.contains(active);
  if (e.shiftKey && (active === first || outside)) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && (active === last || outside)) {
    e.preventDefault();
    first.focus();
  }
}

// How long after a dialog closes a removed opener still sends focus to the page.
export const OPENER_WATCH_MS = 30000;

// Where focus goes when the control that had it is gone: the main region, which
// is focusable (tabIndex -1) and where a screen reader starts reading the page.
function focusMain() {
  document.getElementById('main-content')?.focus();
}

// Called when a dialog closes: focus goes back to the control that opened it.
// That control can be gone already, or go soon after: a confirmed delete removes
// the row whose Delete button opened the dialog once the request is done. Focus
// on a removed element falls to <body>, and a keyboard user starts again from
// the top of the page. So until focus moves on by itself, a removal of the
// opener sends focus to the main region instead.
export function returnFocus(opener) {
  if (!opener || typeof opener.focus !== 'function') return;
  if (!opener.isConnected) {
    focusMain();
    return;
  }
  opener.focus();
  if (document.activeElement !== opener) return; // hidden or disabled: nothing to follow
  let observer = null;
  let timer = null;
  const stop = () => {
    observer?.disconnect();
    clearTimeout(timer);
    document.removeEventListener('focusin', onFocusIn, true);
  };
  function onFocusIn(e) {
    if (e.target !== opener) stop();
  }
  observer = new MutationObserver(() => {
    if (opener.isConnected) return;
    stop();
    const active = document.activeElement;
    if (!active || active === document.body) focusMain();
  });
  observer.observe(document.body, { childList: true, subtree: true });
  document.addEventListener('focusin', onFocusIn, true);
  timer = setTimeout(stop, OPENER_WATCH_MS);
}
