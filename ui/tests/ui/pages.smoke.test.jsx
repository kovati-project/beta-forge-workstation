// Page smoke tests: every route, rendered by the real <App/> against the mock API
// (tools/mock-api) in four situations:
//
//   normal       data as the backend sends it
//   unavailable  {"available": false, "reason": ...} answers and empty lists
//   failing      the request fails: connection refused, 401, 500
//
// Each render must not throw, leave the shell standing, log nothing unexpected to
// console.error, show the page's headings, and print no NaN/undefined. In the
// unavailable and failing situations the page must say so ("Unavailable: ...",
// "Failed to ...") instead of showing zeros, empty tables or "stopped" as if they
// were real. `gaps` lists the pages that do not do that yet: the case runs as
// it.fails, so fixing the page makes the case pass unexpectedly and the run fails
// until the entry is removed.
import { describe, expect, it } from 'vitest';
import { pageText, renderPage } from './helpers.jsx';
import { PAGES } from './pages.js';

const FAILURES = ['network', '401', '500'];

// A rendered page: still standing, with no broken values in it.
function expectSound(page, view) {
  const { container, con } = view;
  if (page.shell === false) {
    expect(container.querySelector('.shell')).toBeNull();
    expect(pageText(container).length).toBeGreaterThan(0);
  } else {
    expect(container.querySelector('.shell'), 'the shell is gone: the app crashed').not.toBeNull();
    expect(container.querySelector('.topbar-page-name')?.textContent).toBe(page.title);
  }
  const whole = pageText(container);
  expect(whole).not.toMatch(/\bNaN\b|\bundefined\b|\[object Object\]/);
  // The page itself, without the shell's own status ("API unreachable" in the top bar ...).
  const main = container.querySelector('.main-content');
  return { text: main ? pageText(main) : whole, unexpected: con.unexpected() };
}

const matchAll = (text, needles) => {
  for (const n of needles) expect(text, `expected ${n}`).toMatch(n);
};

describe.each(PAGES)('$id', (page) => {
  
  const caseFor = (state) => (page.gaps?.[state] ? it.fails : it);

  caseFor('normal')('renders with data', async () => {
    const view = await renderPage(page.route, { mode: 'normal', overrides: page.overrides });
    const { text, unexpected } = expectSound(page, view);
    expect(unexpected, 'console.error').toEqual([]);
    expect(view.con.all(), 'console.error (including the app\'s own failure logs)').toEqual([]);
    matchAll(text, page.normal);
    // Requests to endpoints the backend does not have: only the ones named here.
    expect([...new Set(view.api.unmocked)].sort()).toEqual([...(page.unmocked || [])].sort());
  });

  caseFor('unavailable')('says so when the backend reports unavailable / empty', async () => {
    const view = await renderPage(page.route, { mode: 'unavailable' });
    const { text, unexpected } = expectSound(page, view);
    expect(unexpected, 'console.error').toEqual([]);
    matchAll(text, page.unavailable);
  });

  describe.each(FAILURES)('when requests fail (%s)', (mode) => {
    caseFor('failed')('shows an error rather than made-up values', async () => {
      const view = await renderPage(page.route, { mode });
      const { text, unexpected } = expectSound(page, view);
      expect(unexpected, 'console.error').toEqual([]);
      matchAll(text, page.failed);
    });
  });
});
