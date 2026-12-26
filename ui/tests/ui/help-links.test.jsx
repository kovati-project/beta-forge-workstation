// Every in-app address a Help section gives must open a real page: the links
// (<Link to="/admin/users">) and the addresses written out as text ("/#/tools",
// the Common Tasks tags). A tab or section in the address must exist too, since
// an unknown one quietly shows the first tab instead.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { cleanup, fireEvent, render } from '@testing-library/react';
import { MemoryRouter, matchRoutes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MONITOR_TABS } from '../../src/utils/historyChart';

// Relative to this file, not the working directory (see help-step-strong.test.jsx).
const uiRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const read = (file) => fs.readFileSync(path.resolve(uiRoot, file), 'utf8');

// The routes, tabs and sections as the app defines them (as routes.test.jsx reads App.jsx).
const routes = [...read('src/App.jsx').matchAll(/<Route\s+path="([^"]+)"/g)]
  .map((m) => m[1]).filter((p) => p !== '/*' && p !== '*').map((p) => ({ path: p }));
const listIn = (file, name) => {
  const body = read(file).match(new RegExp(`const ${name} = \\[([^\\]]*)\\]`))[1];
  return [...body.matchAll(/'([a-z-]+)'/g)].map((m) => m[1]);
};
const TABS = {
  '/admin/:tab?': listIn('src/components/AdminPanel.jsx', 'ADMIN_TABS'),
  '/monitor/:tab?': MONITOR_TABS.map((t) => t.id),
  '/help/:section?': [...read('src/pages/Help.jsx').matchAll(/^ {2}'([a-z-]+)': \(/gm)].map((m) => m[1]),
};
const RESOURCE_TABS = listIn('src/pages/Resources.jsx', 'RESOURCE_TABS');

/** Why an in-app address opens no real page, or null when it does. */
function problem(address) {
  const [pathname, query = ''] = address.split('?');
  const match = matchRoutes(routes, pathname)?.[0];
  if (!match) return 'no route';
  const param = Object.values(match.params)[0];
  const tabs = TABS[match.route.path];
  if (param && tabs && !tabs.includes(param)) return `no tab or section "${param}"`;
  const tab = new URLSearchParams(query).get('tab');
  if (match.route.path === '/resources' && tab && !RESOURCE_TABS.includes(tab)) return `no tab "${tab}"`;
  return null;
}

const modules = import.meta.glob('../../src/components/help/sections/*.jsx', { eager: true });
const sections = Object.entries(modules).map(([file, module]) => {
  const name = file.split('/').pop().replace('.jsx', '');
  return [name, module[name]];
});

/** The in-app addresses a rendered section gives, as router paths. */
function addresses(container) {
  const links = [...container.querySelectorAll('a[href^="/"]')].map((a) => a.getAttribute('href'));
  // One text node at a time: textContent runs a tag into the next card's title.
  const texts = [];
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) texts.push(walker.currentNode.nodeValue);
  const written = texts.flatMap((t) => [...t.matchAll(/#(\/[\w/?=&-]*)/g)].map((m) => m[1]));
  return [...links, ...written];
}

/** The addresses a section gives, rendered on its own. */
function addressesOf(Section) {
  const { container, unmount } = render(
    <MemoryRouter><Section onNavigate={() => {}} /></MemoryRouter>,
  );
  const found = addresses(container);
  unmount();
  return found;
}

afterEach(cleanup);

describe('help links', () => {
  it('reads the routes and tabs of the app', () => {
    expect(routes.length).toBeGreaterThanOrEqual(13);
    expect(TABS['/admin/:tab?']).toContain('users');
    expect(TABS['/help/:section?']).toContain('admin');
    expect(RESOURCE_TABS).toContain('models');
  });

  it('checks the addresses it is given', () => {
    expect(problem('/admin/users')).toBeNull();
    expect(problem('/monitor/logs')).toBeNull();
    expect(problem('/resources?tab=storage')).toBeNull();
    expect(problem('/admin/people')).toMatch(/no tab/);
    expect(problem('/resources?tab=files')).toMatch(/no tab/);
    expect(problem('/storage')).toBe('no route');
  });

  it.each(sections)('%s gives only addresses that open a page', (_name, Section) => {
    for (const address of addressesOf(Section)) expect(problem(address), address).toBeNull();
  });

  it('Common Tasks cards open Help sections that exist', () => {
    // An unknown section quietly shows Common Tasks again.
    const Section = sections.find(([name]) => name === 'HelpCommonTasks')[1];
    const onNavigate = vi.fn();
    const { container } = render(<MemoryRouter><Section onNavigate={onNavigate} /></MemoryRouter>);
    const cards = container.querySelectorAll('.help-task-card');
    expect(cards.length).toBeGreaterThan(5);
    cards.forEach((card) => fireEvent.click(card));
    expect(onNavigate).toHaveBeenCalledTimes(cards.length);
    for (const [section] of onNavigate.mock.calls) {
      expect(TABS['/help/:section?'], section).toContain(section);
    }
  });

  it('found addresses to check', () => {
    // Common Tasks alone has a tag on every card.
    const found = sections.flatMap(([, Section]) => addressesOf(Section));
    expect(found.length).toBeGreaterThanOrEqual(15);
  });
});
