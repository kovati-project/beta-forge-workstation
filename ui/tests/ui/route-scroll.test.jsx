// The main region stays while the pages in it change: a new page starts at its
// top, and Back and Forward return to where the page was when it can be had at
// once (components/RouteFocus.jsx).
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';

const VIEW = 500;

// jsdom has no layout: give the main region a height and a position of its own.
function layOut() {
  const main = document.getElementById('main-content');
  const page = { height: 3000 };
  let top = 0;
  const clamp = (v) => Math.max(0, Math.min(v, page.height - VIEW));
  Object.defineProperties(main, {
    scrollTop: { configurable: true, get: () => clamp(top), set: (v) => { top = clamp(v); } },
    scrollHeight: { configurable: true, get: () => page.height },
    clientHeight: { configurable: true, get: () => VIEW },
  });
  return {
    main,
    page,
    at: () => main.scrollTop,
    // The user scrolls.
    to: (v) => act(async () => { main.scrollTop = v; fireEvent.scroll(main); }),
  };
}

async function open(route) {
  const view = await renderPage(route);
  return { ...view, scroll: layOut() };
}

const click = async (api, el) => {
  await act(async () => { el.focus(); fireEvent.click(el); });
  await settle(api);
};
const go = async (api, path) => {
  await act(async () => { window.location.hash = `#${path}`; });
  await settle(api);
};
const history = async (api, way, hash) => {
  await act(async () => { window.history[way](); });
  await waitFor(() => expect(window.location.hash).toBe(hash));
  await settle(api);
};
const sidebar = (name) => within(document.getElementById('app-sidebar')).getByRole('link', { name });
const switchLoadout = () => screen.getByRole('button', { name: /Switch Loadout/ });

describe('a new page starts at its top', () => {
  it.each([
    ['a link in the page', '/dashboard', () => switchLoadout()],
    ['a sidebar link', '/dashboard', () => sidebar('Settings')],
    ['a tab with its own route', '/monitor', () => screen.getByRole('link', { name: 'Logs' })],
    ['a Help section, from its list beside a long one', '/help', () => screen.getByRole('button', { name: 'Voice' })],
  ])('%s', async (_, route, link) => {
    const { api, scroll } = await open(route);
    await scroll.to(900);
    await click(api, link());
    expect(scroll.at()).toBe(0);
  });

  it('a change of query alone stays where it is', async () => {
    const { api, scroll } = await open('/resources');
    await scroll.to(120);
    await click(api, screen.getByRole('tab', { name: 'Datasets' }));
    expect(window.location.hash).toBe('#/resources?tab=datasets');
    expect(scroll.at()).toBe(120);
  });

  it('a link to a card still ends at the card', async () => {
    const { api, scroll } = await open('/dashboard');
    // Its code is here already, so the card comes in the same commit as the page:
    // the order of the reset and the card's own scroll matters.
    await click(api, sidebar('Tools'));
    await click(api, sidebar('Dashboard'));
    await scroll.to(900);
    const found = [];
    window.HTMLElement.prototype.scrollIntoView = vi.fn(() => {
      found.push(scroll.at());
      scroll.main.scrollTop = 1700;
    });
    await click(api, screen.getByRole('button', { name: /^qdrant: .*Show in Tools$/ }));
    // Reset first, then the card's own scroll, which is the one that stays.
    expect(found).toEqual([0]);
    expect(scroll.at()).toBe(1700);
  });
});

describe('Back and Forward', () => {
  it('return to where each page was', async () => {
    const { api, scroll } = await open('/dashboard');
    await scroll.to(800);
    await click(api, switchLoadout());
    await scroll.to(300);
    await history(api, 'back', '#/dashboard');
    expect(scroll.at()).toBe(800);
    await history(api, 'forward', '#/loadout');
    expect(scroll.at()).toBe(300);
  });

  it('a scrolled box in the page (a log, a list) does not count as the page', async () => {
    const { api, scroll } = await open('/dashboard');
    await scroll.to(800);
    const box = scroll.main.appendChild(document.createElement('div'));
    await act(async () => { box.scrollTop = 40; fireEvent.scroll(box); });
    box.remove();
    await click(api, switchLoadout());
    await history(api, 'back', '#/dashboard');
    expect(scroll.at()).toBe(800);
  });

  it('return there also after the query had changed', async () => {
    const { api, scroll } = await open('/dashboard');
    await go(api, '/resources');
    await scroll.to(120);
    // Replaces the history entry: the position goes with the new one.
    await click(api, screen.getByRole('tab', { name: 'Datasets' }));
    await click(api, sidebar('Loadout'));
    await history(api, 'back', '#/resources?tab=datasets');
    expect(scroll.at()).toBe(120);
  });

  it('start at the top when the content is not there yet, rather than part of the way', async () => {
    const { api, scroll } = await open('/dashboard');
    await scroll.to(800);
    await click(api, switchLoadout());
    scroll.page.height = 900;
    await history(api, 'back', '#/dashboard');
    expect(scroll.at()).toBe(0);
    // And it is not tried again once the content has come.
    scroll.page.height = 3000;
    await settle(api);
    expect(scroll.at()).toBe(0);
  });

  it('start at the top a page that was never scrolled', async () => {
    const { api, scroll } = await open('/dashboard');
    await click(api, sidebar('Settings'));
    await scroll.to(600);
    await history(api, 'back', '#/dashboard');
    expect(scroll.at()).toBe(0);
  });
});
