// Following a link inside a page takes the page, and the link, away: the keyboard
// focus goes to the new page's heading instead of falling to <body>. Only a
// focus that is lost is moved, not on first load, and never from a user who has
// moved on (components/RouteFocus.jsx).
import { StrictMode, useState } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { AppProvider } from '../../src/context/AppContext';
import { App } from '../../src/App';
import { PageHeader } from '../../src/components/PageHeader';
import { RouteFocus } from '../../src/components/RouteFocus';
import { createMockApi } from '../../tools/mock-api/index.js';
import { answer } from './dialogHelpers.jsx';
import { renderPage, settle } from './helpers.jsx';

// A page whose code arrives when a test says so. A page is loaded once per file,
// so it is used by one test only.
const chunks = vi.hoisted(() => {
  const held = () => {
    let arrive;
    const wait = new Promise((resolve) => { arrive = resolve; });
    return { wait, arrive: () => arrive() };
  };
  return { voice: held() };
});
vi.mock('../../src/pages/Voice', async (importOriginal) => {
  await chunks.voice.wait;
  return importOriginal();
});
// A page that puts the focus somewhere itself.
vi.mock('../../src/pages/Training', async () => {
  const { useEffect, useRef } = await import('react');
  const { PageHeader } = await import('../../src/components/PageHeader');
  return {
    Training() {
      const own = useRef(null);
      useEffect(() => { own.current.focus(); }, []);
      return (
        <>
          <PageHeader title="Training" />
          <button type="button" ref={own}>its own place</button>
        </>
      );
    },
  };
});
// A page that fails to render: it has no heading.
vi.mock('../../src/pages/Operations', () => ({
  Operations() { throw new Error('boom'); },
}));

const click = async (api, el) => {
  await act(async () => { el.focus(); fireEvent.click(el); });
  await settle(api);
};
const go = async (api, path) => {
  await act(async () => { window.location.hash = `#${path}`; });
  await settle(api);
};
// A change of address the app is told of later: wait until it has moved there.
const goToLoading = async (path) => {
  await act(async () => { window.location.hash = `#${path}`; });
  await waitFor(() => expect(document.querySelector('.page-loading')).toBeTruthy());
};
const history = async (api, way, hash) => {
  await act(async () => { window.history[way](); });
  await waitFor(() => expect(window.location.hash).toBe(hash));
  await settle(api);
};
const main = () => document.getElementById('main-content');
const sidebar = (name) => within(document.getElementById('app-sidebar')).getByRole('link', { name });
// The user has done something, and nothing has the focus.
const touch = () => act(async () => { fireEvent.pointerDown(document.body); });
const atHeading = (name) => {
  const heading = screen.getByRole('heading', { level: 1, name });
  expect(document.activeElement).toBe(heading);
  expect(heading.getAttribute('tabindex')).toBe('-1');
};

const incomplete = { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) };

describe('a link inside a page puts the focus on the new page\'s heading', () => {
  it.each([
    ['Switch Loadout on the Dashboard', '/dashboard', () => screen.getByRole('button', { name: /Switch Loadout/ }), 'Loadout'],
    ['View alerts on Monitor', '/monitor', () => screen.getAllByRole('link', { name: 'View alerts' })[0], 'Monitor'],
    ['a Common Tasks card in Help', '/help', () => screen.getByRole('button', { name: /Run a large language model/ }), 'Help'],
    ['a link in Help', '/help/admin', () => screen.getByRole('link', { name: '#/admin/users' }), 'Admin & Security'],
    ['Admin › Users in Settings', '/settings', () => screen.getByRole('link', { name: /Admin › Users/ }), 'Admin & Security'],
    ['the link on the 404 page', '/no-such-page', () => screen.getByRole('link', { name: 'Go to the Dashboard' }), 'Dashboard'],
  ])('%s', async (_, route, link, heading) => {
    const { api } = await renderPage(route);
    await click(api, link());
    atHeading(heading);
  });

  it('without scrolling the page there', async () => {
    const { api } = await renderPage('/no-such-page');
    const focus = vi.spyOn(window.HTMLElement.prototype, 'focus');
    await click(api, screen.getByRole('link', { name: 'Go to the Dashboard' }));
    const heading = screen.getByRole('heading', { level: 1 });
    const at = focus.mock.contexts.indexOf(heading);
    expect(at).toBeGreaterThanOrEqual(0);
    expect(focus.mock.calls[at]).toEqual([{ preventScroll: true }]);
  });

  it('a Dashboard tile goes to the service it names, not to the heading', async () => {
    const { api } = await renderPage('/dashboard');
    await click(api, screen.getByRole('button', { name: /^qdrant: .*Show in Tools$/ }));
    expect(window.location.hash).toBe('#/tools?focus=qdrant');
    const details = screen.getByRole('button', { name: 'qdrant details' });
    expect(document.activeElement).toBe(details);
    expect(details.getAttribute('aria-expanded')).toBe('true');
  });

  it('into the setup wizard and out of it again', async () => {
    const { api } = await renderPage('/settings');
    await click(api, screen.getByRole('button', { name: 'Re-run First-Boot Wizard' }));
    await answer(api, 'Re-open wizard');
    expect(window.location.hash).toBe('#/setup');
    atHeading('First-boot setup');
  });

  it('out of the setup wizard', async () => {
    const { api } = await renderPage('/setup', { overrides: incomplete });
    await click(api, screen.getByRole('button', { name: /Skip for now/ }));
    atHeading('Dashboard');
  });

  it('also under StrictMode, which runs effects twice', async () => {
    const api = createMockApi();
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    window.location.hash = '#/no-such-page';
    render(<StrictMode><AppProvider><App /></AppProvider></StrictMode>);
    await settle(api);
    expect(document.activeElement).toBe(document.body);
    await click(api, screen.getByRole('link', { name: 'Go to the Dashboard' }));
    atHeading('Dashboard');
  });
});

describe('the focus is not moved on first load', () => {
  it.each(['/dashboard', '/', '/monitor/bogus', '/help?section=tools', '/loadout', '/tools?focus=qdrant', '/no-such-page'])(
    'at %s', async (route) => {
      await renderPage(route);
      expect(document.activeElement).toBe(document.body);
    },
  );

  it('nor by the first-run redirect to the wizard', async () => {
    await renderPage('/dashboard', { overrides: incomplete });
    await waitFor(() => expect(window.location.hash).toBe('#/setup'));
    expect(document.activeElement).toBe(document.body);
  });

  it('nor when a finished wizard sends the user on', async () => {
    const { api } = await renderPage('/setup');
    await waitFor(() => expect(window.location.hash).toBe('#/dashboard'), { timeout: 3000 });
    await settle(api);
    expect(document.activeElement).toBe(document.body);
  });

  it('but a redirect later on is a navigation like any other', async () => {
    const { api } = await renderPage('/dashboard');
    await touch();
    await go(api, '/monitor/bogus');
    expect(window.location.hash).toBe('#/monitor');
    atHeading('Monitor');
  });
});

describe('a control that is still there keeps the focus', () => {
  it('a sidebar link', async () => {
    const { api } = await renderPage('/dashboard');
    for (const name of ['Loadout', 'Help', 'Dashboard']) {
      await click(api, sidebar(name));
      expect(document.activeElement).toBe(sidebar(name));
    }
  });

  it.each([
    ['a Monitor tab, which has its own route', '/monitor', () => screen.getByRole('link', { name: 'Logs' }), '#/monitor/logs'],
    ['an Admin tab', '/admin', () => screen.getByRole('tab', { name: 'Security Policies' }), '#/admin/policies'],
    ['a Help section button', '/help', () => screen.getByRole('button', { name: 'Voice' }), '#/help/voice'],
  ])('%s', async (_, route, tab, hash) => {
    const { api } = await renderPage(route);
    const el = tab();
    await click(api, el);
    expect(window.location.hash).toBe(hash);
    expect(document.activeElement).toBe(el);
  });

  it('a query alone is the same page, which looks after its own focus', async () => {
    const { api } = await renderPage('/tools');
    await touch();
    await go(api, '/tools?focus=qdrant');
    expect(document.activeElement).toBe(document.body);
  });

  it('a page that places the focus itself', async () => {
    const { api } = await renderPage('/dashboard');
    await touch();
    await go(api, '/training');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'its own place' }));
  });
});

describe('browser Back and Forward', () => {
  it('move the focus to the heading when what had it goes', async () => {
    const { api } = await renderPage('/dashboard');
    await click(api, screen.getByRole('button', { name: /Switch Loadout/ }));
    atHeading('Loadout');
    await history(api, 'back', '#/dashboard');
    atHeading('Dashboard');
    screen.getByRole('button', { name: /Switch Loadout/ }).focus();
    await history(api, 'forward', '#/loadout');
    atHeading('Loadout');
  });

  it('leave it on a sidebar link', async () => {
    const { api } = await renderPage('/dashboard');
    await click(api, sidebar('Help'));
    await history(api, 'back', '#/dashboard');
    expect(document.activeElement).toBe(sidebar('Help'));
  });
});

describe('a heading that is not there yet', () => {
  it('while the page\'s code loads the main region has the focus, then the heading', async () => {
    const { api } = await renderPage('/dashboard');
    screen.getByRole('button', { name: /Switch Loadout/ }).focus();
    await touch();
    // The page before stays, hidden, with the control that had the focus.
    await goToLoading('/voice');
    expect(document.activeElement).toBe(main());
    await act(async () => { chunks.voice.arrive(); });
    await settle(api);
    atHeading('Voice');
  });

  it('a loading screen\'s heading stays, and keeps the focus, when the page is there', async () => {
    let release;
    const wait = new Promise((resolve) => { release = resolve; });
    const api = createMockApi({ overrides: { 'GET /api/admin/status': () => wait.then(() => ({})) } });
    await renderPage('/dashboard', { api });
    await touch();
    await act(async () => { window.location.hash = '#/admin'; });
    await settle(api, { held: 1 });
    atHeading('Admin & Security');
    const loading = document.activeElement;
    expect(screen.getByText('Loading admin data...')).toBeTruthy();
    await act(async () => { release(); });
    await settle(api);
    // One element, so that a screen reader hears the page name once.
    expect(screen.queryByText('Loading admin data...')).toBeNull();
    expect(document.activeElement).toBe(loading);
    atHeading('Admin & Security');
  });

  it('a page that fails to render has none: the main region', async () => {
    const { api } = await renderPage('/dashboard');
    await touch();
    await go(api, '/operations');
    expect(screen.getByRole('alert').textContent).toContain('This page failed to render');
    expect(document.activeElement).toBe(main());
  });
});

describe('a user who has moved on while the heading was on its way keeps their place', () => {
  // A page whose heading comes when the test says so, and two controls outside
  // it that stay until the test takes them away.
  let arrive;
  let takeAway;
  function Slow() {
    const [there, setThere] = useState(false);
    arrive = () => setThere(true);
    return there ? <PageHeader title="Slow" /> : <p>Loading</p>;
  }
  function Around() {
    const [gone, setGone] = useState(false);
    takeAway = () => setGone(true);
    return (
      <>
        {!gone && <Link to="/slow">side</Link>}
        {!gone && <button type="button">elsewhere</button>}
        <main id="main-content" tabIndex={-1}>
          <Routes>
            <Route path="/" element={<Link to="/slow">go</Link>} />
            <Route path="/slow" element={<Slow />} />
          </Routes>
        </main>
        <RouteFocus />
      </>
    );
  }
  const show = () => render(<MemoryRouter><Around /></MemoryRouter>);
  const follow = (name, from = () => screen.getByRole('link', { name })) => act(async () => {
    const link = screen.getByRole('link', { name });
    from().focus();
    fireEvent.click(link);
  });
  async function open() {
    show();
    await follow('go');
    expect(document.activeElement).toBe(main());
  }

  it.each([
    ['nothing done: the heading takes it', () => {}, () => screen.getByRole('heading')],
    ['Tab', () => fireEvent.keyDown(main(), { key: 'Tab' }), () => main()],
    ['a click', () => fireEvent.pointerDown(main()), () => main()],
    ['a click on text, which leaves nothing focused',
      () => { fireEvent.mouseDown(main()); main().blur(); }, () => document.body],
    ['focus elsewhere', () => screen.getByRole('button').focus(), () => screen.getByRole('button')],
  ])('%s', async (_, move, where) => {
    await open();
    await act(async () => { move(); });
    await act(async () => { arrive(); });
    expect(screen.getByRole('heading', { name: 'Slow' })).toBeTruthy();
    expect(document.activeElement).toBe(where());
  });

  it('what they went to is taken away later: nothing is pulled to the heading', async () => {
    await open();
    await act(async () => { screen.getByRole('button').focus(); });
    await act(async () => { takeAway(); });
    expect(document.activeElement).toBe(document.body);
    await act(async () => { arrive(); });
    expect(document.activeElement).toBe(document.body);
  });

  it('a control that outlived the page change is not watched when it goes', async () => {
    show();
    await follow('side');
    expect(document.activeElement).toBe(screen.getByRole('link', { name: 'side' }));
    await act(async () => { arrive(); });
    await act(async () => { takeAway(); });
    expect(document.activeElement).toBe(document.body);
  });

  it('but not a window that comes back while the main region had the focus already', async () => {
    show();
    await follow('go', main);
    // What a browser fires on the focused element when its window is back.
    await act(async () => { fireEvent.focusIn(main()); });
    await act(async () => { arrive(); });
    expect(document.activeElement).toBe(screen.getByRole('heading'));
  });
});
