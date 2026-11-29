// Where this app is mounted, so it works both at the root of the Loadout Manager
// (http://<host>:8800/, the Vite dev server) and behind Caddy under a sub-path
// (https://ai.local/loadout/, where Caddy strips the prefix before proxying).
//
// The build uses a relative Vite `base` ('./'), so assets resolve against the page
// URL. API calls in the code are written as root-absolute paths (the /api tree,
// /status, ...), which a browser would send to https://ai.local/api/... and
// Caddy would 404; withBase() puts the mount point in front of them. http.js
// applies it to window.fetch and EventSource, so call sites need no change.
//
// The mount point is read from the page URL at runtime instead of being baked in
// at build time: the same bundle serves :8800 and /loadout/, and a different
// prefix needs no rebuild. Routing is hash-based, so the path never changes after load.

/** "/loadout" for https://ai.local/loadout/ ; "" at the root. Never ends with "/". */
export function detectBasePath(baseURI) {
  try {
    // "." resolves to the page's directory: "/loadout/" for /loadout/ and /loadout/index.html
    return new URL('.', baseURI).pathname.replace(/\/+$/, '');
  } catch (_) {
    return '';
  }
}

export const BASE_PATH =
  typeof document !== 'undefined' && document.baseURI ? detectBasePath(document.baseURI) : '';

/**
 * Prefix a root-absolute path with the mount point. Anything else (relative paths,
 * full URLs, protocol-relative "//host/x", non-strings) is returned unchanged, as
 * is a path that already starts with the mount point.
 */
export function withBase(path, base = BASE_PATH) {
  if (typeof path !== 'string' || !path.startsWith('/') || path.startsWith('//')) return path;
  if (!base || path === base || path.startsWith(base + '/')) return path;
  return base + path;
}
