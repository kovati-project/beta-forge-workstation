// The narrow-screen navigation drawer (Shell, Topbar, Sidebar). jsdom applies no
// CSS, so this covers the behaviour; the layout is in shell.css.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';

const menuButton = () => screen.getByRole('button', { name: /^navigation menu/i });
const drawer = () => screen.queryByRole('dialog', { name: 'Navigation' });
const open = () => fireEvent.click(menuButton());

describe('navigation drawer', () => {
  it('starts closed, with the button naming what it controls and the alert count', async () => {
    await renderPage('/dashboard');
    const button = menuButton();
    expect(button.getAttribute('aria-expanded')).toBe('false');
    const sidebar = document.getElementById(button.getAttribute('aria-controls'));
    expect(sidebar.className).toContain('sidebar');
    expect(sidebar.classList.contains('open')).toBe(false);
    expect(drawer()).toBeNull();
    expect(button.getAttribute('aria-label')).toMatch(/active alerts: \d+/);
    expect(button.querySelector('.sidebar-nav-item-badge').textContent).toMatch(/^\d+$/);
  });

  it('opens with every page in it and focus inside; Escape closes and returns focus', async () => {
    await renderPage('/dashboard');
    open();
    expect(menuButton().getAttribute('aria-expanded')).toBe('true');
    const box = drawer();
    expect(box.getAttribute('aria-modal')).toBe('true');
    expect(box.contains(document.activeElement)).toBe(true);
    for (const name of ['Dashboard', 'Loadout', 'Tools', 'Training', 'Resources', 'Expose', 'Voice',
      'Monitor', 'Operations', 'Admin', 'Settings', 'Help']) {
      expect(within(box).getByRole('link', { name: new RegExp(`^${name}`) })).toBeTruthy();
    }
    fireEvent.keyDown(document.activeElement, { key: 'Escape' });
    expect(drawer()).toBeNull();
    expect(menuButton().getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(menuButton());
  });

  it('keeps Tab inside while open', async () => {
    await renderPage('/dashboard');
    open();
    const close = within(drawer()).getByRole('button', { name: 'Close navigation menu' });
    const help = within(drawer()).getByRole('link', { name: 'Help' });
    expect(document.activeElement).toBe(close);
    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(help);
    fireEvent.keyDown(help, { key: 'Tab' });
    expect(document.activeElement).toBe(close);
  });

  it('closes on the close button and on the backdrop', async () => {
    await renderPage('/dashboard');
    open();
    fireEvent.click(within(drawer()).getByRole('button', { name: 'Close navigation menu' }));
    expect(drawer()).toBeNull();
    open();
    fireEvent.click(document.querySelector('.sidebar-backdrop'));
    expect(drawer()).toBeNull();
    expect(document.querySelector('.sidebar-backdrop')).toBeNull();
  });

  it('closes on navigation, by a link or otherwise', async () => {
    const { api } = await renderPage('/dashboard');
    open();
    fireEvent.click(within(drawer()).getByRole('link', { name: 'Tools' }));
    await settle(api);
    expect(window.location.hash).toBe('#/tools');
    expect(drawer()).toBeNull();
    expect(document.activeElement).toBe(menuButton());

    // the link of the page already shown
    open();
    fireEvent.click(within(drawer()).getByRole('link', { name: 'Tools' }));
    expect(drawer()).toBeNull();

    // no click in the drawer: back button, a redirect
    open();
    await act(async () => { window.location.hash = '#/settings'; });
    await settle(api);
    expect(drawer()).toBeNull();
  });

  it('closes when the window widens past the breakpoint', async () => {
    let onChange;
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({
      matches: true,
      media: query,
      addEventListener: (_, fn) => { onChange = fn; },
      removeEventListener: vi.fn(),
    }));
    await renderPage('/dashboard');
    open();
    act(() => onChange({ matches: false }));
    expect(drawer()).toBeNull();
  });
});
