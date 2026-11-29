// CSRF marker for the Loadout Manager API (FR-03).
//
// The backend rejects browser-originated writes (POST/PUT/PATCH/DELETE) that do
// not carry X-Requested-With. A page on another site cannot add that header to a
// cross-origin request without passing a CORS preflight, which the backend
// denies, so a hostile page can no longer fire /stop, /activate/* and friends
// with a plain form or fetch.
//
// Rather than touching the ~110 fetch call sites, this wraps window.fetch once
// (imported first in main.jsx) and adds the header to same-origin writes.
// Safe methods and cross-origin requests are passed through untouched, so the
// header is never leaked to other hosts.

export const CSRF_HEADER = 'X-Requested-With';
export const CSRF_VALUE = 'kovati-ui';

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

export function withCsrfHeader(originalFetch, base = window.location.href) {
  return function csrfFetch(input, init) {
    const request = typeof Request !== 'undefined' && input instanceof Request ? input : null;
    const method = String((init && init.method) || (request && request.method) || 'GET').toUpperCase();
    if (SAFE_METHODS.has(method)) return originalFetch(input, init);

    const url = request ? request.url : input instanceof URL ? input.href : String(input);
    let sameOrigin = false;
    try {
      sameOrigin = new URL(url, base).origin === new URL(base).origin;
    } catch (_) { /* unparsable URL: leave it alone */ }
    if (!sameOrigin) return originalFetch(input, init);

    const headers = new Headers((init && init.headers) || (request && request.headers) || undefined);
    if (!headers.has(CSRF_HEADER)) headers.set(CSRF_HEADER, CSRF_VALUE);
    return originalFetch(input, { ...(init || {}), headers });
  };
}

if (typeof window !== 'undefined' && !window.fetch.__kovatiCsrf) {
  window.fetch = withCsrfHeader(window.fetch.bind(window));
  window.fetch.__kovatiCsrf = true;
}
