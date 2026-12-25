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
