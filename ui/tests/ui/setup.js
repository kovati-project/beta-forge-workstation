// Browser APIs the pages use that jsdom does not implement. Loaded by Vitest
// before every test file (vite.config.js: test.setupFiles).
import { afterEach, vi } from 'vitest';
import { cleanup } from '@testing-library/react';

// Lets settle() (helpers.jsx) see the live regions that are still empty.
vi.mock('../../src/hooks/useLiveRegionReady', async (importOriginal) => {
  const original = await importOriginal();
  const { countPending } = await import('./liveRegions');
  return { ...original, useLiveRegionReady: countPending(original.useLiveRegionReady) };
});

// Unmount between tests so a page's polling timers stop with it.
afterEach(() => {
  cleanup();
  window.location.hash = '';
  window.localStorage.clear();
  window.sessionStorage.clear();
});

// EventSource: nothing connects; tests can push lines with FakeEventSource.emit().
export class FakeEventSource {
  static instances = [];
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.closed = false;
    FakeEventSource.instances.push(this);
  }
  close() { this.closed = true; this.readyState = 2; }
  emit(data) { this.onmessage?.({ data }); }
  open() { this.readyState = 1; this.onopen?.(); }
  // The connection drops (or the server answers an error): what a real EventSource reports with `error`.
  fail() { this.onerror?.(); }
}
globalThis.EventSource = FakeEventSource;
window.EventSource = FakeEventSource;
afterEach(() => { FakeEventSource.instances.length = 0; });

window.scrollTo = vi.fn();
window.HTMLElement.prototype.scrollIntoView = vi.fn();
window.matchMedia = window.matchMedia || ((query) => ({
  matches: false, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  addListener: vi.fn(), removeListener: vi.fn(), onchange: null, dispatchEvent: vi.fn(),
}));
globalThis.ResizeObserver = globalThis.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };
URL.createObjectURL = URL.createObjectURL || vi.fn(() => 'blob:mock');
URL.revokeObjectURL = URL.revokeObjectURL || vi.fn();
