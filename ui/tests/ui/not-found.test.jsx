// An address no route matches says so inside the normal layout, instead of
// leaving an empty page. Unknown tab and section values open the page itself.
import { fireEvent } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';

const heading = (container) => container.querySelector('.main-content h1')?.textContent;
const address = (container) => container.querySelector('.not-found-address');

describe('an unknown address', () => {
  it.each(['/no-such-page', '/dashboard/x', '/monitor/logs/x', '/setup/x'])('%s: says so, in the shell', async (route) => {
    const { container, con } = await renderPage(route);
    expect(container.querySelector('.sidebar')).not.toBeNull();
    expect(heading(container)).toBe('Page not found');
    expect(container.querySelectorAll('h1')).toHaveLength(1);
    expect(address(container).textContent).toBe(route);
    expect(container.querySelector('.topbar-page-name').textContent).toBe('Page not found');
    expect(document.title).toBe('Page not found · Kovati OS');
    expect(con.all()).toEqual([]);
  });

  it('shows the address, query included, as text and never as markup', async () => {
    const { container } = await renderPage('/<img src=x onerror=alert(1)>?a=<b>');
    expect(address(container).children).toHaveLength(0);
    expect(decodeURIComponent(address(container).textContent)).toBe('/<img src=x onerror=alert(1)>?a=<b>');
    expect(container.querySelector('.main-content img, .main-content b')).toBeNull();
  });

  it('links to the Dashboard', async () => {
    const { container, api, getByRole } = await renderPage('/no-such-page');
    fireEvent.click(getByRole('link', { name: 'Go to the Dashboard' }));
    await settle(api);
    expect(window.location.hash).toBe('#/dashboard');
    expect(container.querySelector('.not-found-page')).toBeNull();
    expect(document.title).toBe('Dashboard · Kovati OS');
  });
});

describe('a known address', () => {
  it.each([
    ['/', 'Dashboard'], ['/Loadout/', 'Loadout'], ['/monitor/logs', 'Monitor'],
    ['/admin/users', 'Admin'], ['/help/tools', 'Help'],
  ])('%s is not reported as unknown', async (route, name) => {
    const { container } = await renderPage(route);
    expect(container.querySelector('.not-found-page')).toBeNull();
    expect(container.querySelector('.topbar-page-name').textContent).toBe(name);
  });
});

describe('an unknown tab or section', () => {
  it('Monitor: goes to the overview', async () => {
    const { container } = await renderPage('/monitor/nope');
    expect(window.location.hash).toBe('#/monitor');
    expect(pageText(container)).toMatch(/Hotspots/);
  });

  it('Admin: shows the overview tab', async () => {
    const { container, getByRole } = await renderPage('/admin/nope');
    expect(getByRole('tab', { name: /overview/i }).getAttribute('aria-selected')).toBe('true');
    expect(container.querySelector('.not-found-page')).toBeNull();
  });

  it('Help: shows Common Tasks', async () => {
    const { container } = await renderPage('/help/nope');
    expect(container.querySelector('.help-content').textContent).toMatch(/Common Tasks/);
    expect(container.querySelector('.not-found-page')).toBeNull();
  });
});
