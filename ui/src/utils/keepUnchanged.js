const sameValue = (a, b) => {
  if (Object.is(a, b)) return true;
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
};

// A poll that brings nothing new must not re-render every consumer (#287):
// keep the previous reference of every field whose value is the same, and the
// previous state itself when nothing changed at all.
export function keepUnchanged(prev, next) {
  let changed = false;
  const out = {};
  for (const key of Object.keys(next)) {
    if (sameValue(prev[key], next[key])) {
      out[key] = prev[key];
    } else {
      out[key] = next[key];
      changed = true;
    }
  }
  if (!changed && Object.keys(prev).length === Object.keys(out).length) return prev;
  return out;
}
