// Pages are loaded the first time they are opened (App.jsx). What is shown while
// one loads, and when it cannot be loaded (after a deploy an open tab asks for
// files the server no longer has). React.lazy remembers each page for the whole
// file, so every test here opens a page of its own.
import { act, fireEvent, render, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ErrorBoundary } from '../../src/components/ErrorBoundary.jsx';
import { PageLoadError } from '../../src/utils/pageLoadError.js';
import { captureConsole, renderPage, settle } from './helpers.jsx';

// The Help page's code arrives only when the test says so.
const help = vi.hoisted(() => {
  let arrive;
  const arrived = new Promise((resolve) => { arrive = resolve; });
  return { arrived, arrive: () => arrive() };
});
vi.mock('../../src/pages/Help.jsx', async (importOriginal) => {
  await help.arrived;
  return importOriginal();
});
const voice = vi.hoisted(() => {
  let arrive;
  const arrived = new Promise((resolve) => { arrive = resolve; });
  return { arrived, arrive: () => arrive() };
});
vi.mock('../../src/pages/Voice.jsx', async (importOriginal) => {
  await voice.arrived;
  return importOriginal();
});
// These two never arrive: the import is rejected, as for a file that is gone.
vi.mock('../../src/pages/Operations.jsx', () => { throw new TypeError('Failed to fetch dynamically imported module'); });
vi.mock('../../src/pages/Setup.jsx', () => { throw new TypeError('Failed to fetch dynamically imported module'); });

const sidebarLink = (container, name) =>
  [...container.querySelectorAll('.sidebar a')].find((a) => a.textContent === name);

describe('a page that is still loading', () => {
  it('keeps the shell, announces that it loads, then shows the page', async () => {
    const { container, api } = await renderPage('/help', { wait: false });
    const main = container.querySelector('.main-content');
    // The live region is there before its text, so that the text is announced.
    const status = main.querySelector('.page-loading [role="status"]');
    expect(status.textContent).toBe('');
    await waitFor(() => expect(status.textContent).toBe('Loading…'));
    expect(container.querySelector('.sidebar')).not.toBeNull();
    expect(container.querySelector('.topbar-page-name').textContent).toBe('Help');

    await act(async () => { help.arrive(); });
    await settle(api);
    expect(container.querySelector('.page-loading')).toBeNull();
    expect(main.querySelector('h1').textContent).toBe('Help');
    // the same shell as before, not a new one
    expect(container.querySelector('.main-content')).toBe(main);
  });
});

describe('a menu link to a page that is still loading', () => {
  it('leaves the old page at once and says that the new one loads', async () => {
    const { container, api } = await renderPage('/dashboard');
    expect(container.querySelector('.topbar-page-name').textContent).toBe('Dashboard');

    await act(async () => { fireEvent.click(sidebarLink(container, 'Voice')); });
    expect(container.querySelector('.topbar-page-name').textContent).toBe('Voice');
    await waitFor(() => expect(container.querySelector('.page-loading [role="status"]')?.textContent).toBe('Loading…'));

    await act(async () => { voice.arrive(); });
    await settle(api);
    expect(container.querySelector('.page-loading')).toBeNull();
    expect(container.querySelector('.main-content h1').textContent).toBe('Voice');
  });
});

describe('a page that cannot be loaded', () => {
  it('says so, offers a reload and keeps the shell usable', async () => {
    const { container, api } = await renderPage('/operations');
    const alert = () => container.querySelector('.main-content [role="alert"]');
    expect(alert().textContent).toMatch(/This page could not be loaded/);
    expect(alert().textContent).toMatch(/may have been updated since this tab was opened/);
    expect(alert().textContent).not.toMatch(/failed to render/);
    expect(within(alert()).getByRole('button', { name: 'Reload' })).toBeTruthy();
    expect(container.querySelector('.sidebar')).not.toBeNull();
    expect(container.querySelector('.topbar-page-name').textContent).toBe('Operations');

    await act(async () => { fireEvent.click(sidebarLink(container, 'Tools')); });
    await settle(api);
    expect(alert()).toBeNull();
    expect(container.querySelector('.main-content h1').textContent).toBe('Tools');

    // React.lazy remembers the failure: going back shows the message again.
    await act(async () => { fireEvent.click(sidebarLink(container, 'Operations')); });
    await settle(api);
    expect(alert().textContent).toMatch(/This page could not be loaded/);
  });

  it('says so for the setup wizard too, which is outside the shell', async () => {
    const { container } = await renderPage('/setup');
    const alert = within(container).getByRole('alert');
    expect(alert.textContent).toMatch(/This page could not be loaded/);
    expect(within(alert).getByRole('button', { name: 'Reload' })).toBeTruthy();
  });

  it('reloads only when the button is pressed', async () => {
    captureConsole();
    const onReload = vi.fn();
    const Gone = () => { throw new PageLoadError(new TypeError('gone')); };
    const { container } = render(<ErrorBoundary scope="page" onReload={onReload}><Gone /></ErrorBoundary>);
    expect(onReload).not.toHaveBeenCalled();
    await act(async () => { fireEvent.click(within(container).getByRole('button', { name: 'Reload' })); });
    expect(onReload).toHaveBeenCalledTimes(1);
  });
});
