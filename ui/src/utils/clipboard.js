// Copy text to the clipboard (#286). navigator.clipboard exists only in a secure
// context (HTTPS or localhost); the UI is often opened over plain HTTP on the LAN,
// where it is undefined. Fall back to a hidden textarea + execCommand('copy').
//
// Resolves true when the text was copied, false when it could not be: callers
// show the failure (and the text, so it can be copied by hand) instead of
// claiming success.
export async function copyText(text, { doc = globalThis.document, nav = globalThis.navigator } = {}) {
  const value = String(text ?? '');
  if (nav?.clipboard?.writeText) {
    try {
      await nav.clipboard.writeText(value);
      return true;
    } catch {
      // permission refused or not focused: try the fallback
    }
  }
  if (!doc?.body || typeof doc.execCommand !== 'function') return false;
  const area = doc.createElement('textarea');
  area.value = value;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.top = '0';
  area.style.left = '0';
  area.style.opacity = '0';
  doc.body.appendChild(area);
  const active = doc.activeElement;
  try {
    area.select();
    return doc.execCommand('copy') === true;
  } catch {
    return false;
  } finally {
    doc.body.removeChild(area);
    if (active && typeof active.focus === 'function') active.focus();
  }
}
