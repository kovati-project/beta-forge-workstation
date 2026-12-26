// #288, the last code items: the setup wizard has exactly one <h1> in every
// state, and AppContext.jsx exports only its component (react-refresh), with the
// context object, reducer and useApp in their own modules.
import { render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import * as AppContextModule from '../../src/context/AppContext';
import { AppContext } from '../../src/context/appContextObject';
import { appReducer, initialState, SWITCH_CONFIRM_GRACE_MS } from '../../src/context/appReducer';
import { useApp } from '../../src/context/useApp';

const incomplete = { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) };

function expectOneSetupH1(container) {
  const h1s = container.querySelectorAll('h1');
  expect(h1s).toHaveLength(1);
  expect(h1s[0].textContent).toBe('First-boot setup');
}

describe('setup wizard heading', () => {
  afterEach(() => sessionStorage.clear());

  it('step 1 has one <h1>; the step title is an <h2>', async () => {
    const { container } = await renderPage('/setup', { overrides: incomplete });
    expectOneSetupH1(container);
    expect([...container.querySelectorAll('h2')].map((h) => h.textContent)).toContain('Step 1: Hardware Detection');
  });

  it('the last step keeps one <h1>: "Setup is complete" is an <h2>', async () => {
    sessionStorage.setItem('setup_step', '6');
    const { container } = await renderPage('/setup', { overrides: incomplete });
    expectOneSetupH1(container);
    expect([...container.querySelectorAll('h2')].map((h) => h.textContent)).toContain('✓ Setup is complete.');
  });

  it('has its <h1> when the status cannot be read', async () => {
    const { container } = await renderPage('/setup', {
      overrides: { 'GET /api/setup/status': () => reply(500, { detail: 'boom' }) },
    });
    expect(container.textContent).toMatch(/Could not read the setup status/);
    expectOneSetupH1(container);
  });

  it('has its <h1> while it loads', async () => {
    // The status request never answers, so the page stays in its loading state.
    const overrides = { 'GET /api/setup/status': () => new Promise(() => {}) };
    const { container, api } = await renderPage('/setup', { overrides, wait: false });
    // The page module itself is lazy: not loaded yet when this test runs first.
    await settle(api, { held: 1 });
    expectOneSetupH1(container);
    expect(container.querySelector('h2')).toBeNull();
  });
});

describe('AppContext modules', () => {
  it('AppContext.jsx exports only the provider component', () => {
    expect(Object.keys(AppContextModule)).toEqual(['AppProvider']);
  });

  it('useApp reads the context AppProvider fills', () => {
    let seen;
    function Probe() {
      seen = useApp();
      return null;
    }
    render(<AppContextModule.AppProvider><Probe /></AppContextModule.AppProvider>);
    expect(seen.state).toEqual(initialState);
    expect(typeof seen.dispatch).toBe('function');
    expect(typeof seen.refreshServices).toBe('function');
  });

  it('useApp outside AppProvider still throws', () => {
    function Probe() {
      useApp();
      return null;
    }
    const err = console.error;
    console.error = () => {};
    try {
      expect(() => render(<Probe />)).toThrow('useApp must be used within AppProvider');
    } finally {
      console.error = err;
    }
  });

  it('a value given through the shared context object reaches useApp', () => {
    let seen;
    function Probe() {
      seen = useApp();
      return null;
    }
    const value = { state: initialState };
    render(<AppContext.Provider value={value}><Probe /></AppContext.Provider>);
    expect(seen).toBe(value);
  });

  it('the reducer and its constants are unchanged', () => {
    expect(SWITCH_CONFIRM_GRACE_MS).toBe(10000);
    const s = appReducer(initialState, { type: 'SWITCH_STARTED', payload: 'x', now: 0 });
    expect(s.switching).toBe(true);
    expect(appReducer(s, { type: 'SET_GPU_STATUS', payload: { switching: false }, now: SWITCH_CONFIRM_GRACE_MS + 1 }).switching).toBe(false);
  });
});
