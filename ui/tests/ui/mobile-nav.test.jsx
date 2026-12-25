// The narrow-screen navigation drawer (Shell, Topbar, Sidebar). jsdom applies no
// CSS, so this covers the behaviour; the layout is in shell.css.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { Modal } from '../../src/components/Modal';
import { renderPage, settle } from './helpers.jsx';

const menuButton = () => screen.getByRole('button', { name: /^navigation menu/i });
const drawer = () => screen.queryByRole('dialog', { name: 'Navigation' });
const open = () => fireEvent.click(menuButton());

// jsdom has no layout: stand in for the media query and cross the breakpoint on
// demand. It applies no CSS either: `hideAndBlur` does what a browser may do to the
// focused element before it reports the change.
function mockBreakpoint() {
  const listeners = new Set();
  vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({
    matches: true,
    media: query,
    addEventListener: (_, fn) => listeners.add(fn),
    removeEventListener: (_, fn) => listeners.delete(fn),
  }));
  const cross = (matches) => act(() => [...listeners].forEach((fn) => fn({ matches })));
  return { widen: () => cross(false), narrow: () => cross(true) };
}

function hideAndBlur(el, style) {
  Object.assign(el.style, style);
  act(() => el.blur());
  expect(document.activeElement).toBe(document.body);
}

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

  it('closes on Back between two entries that share location.key "default"', async () => {
    const { api } = await renderPage('/dashboard');
    // a typed address: a history entry without router state
    await act(async () => { window.location.hash = '#/settings'; });
    await settle(api);
    open();
    expect(drawer()).not.toBeNull();
    act(() => window.history.back());
    await waitFor(() => expect(window.location.hash).toBe('#/dashboard'));
    await settle(api);
    expect(drawer()).toBeNull();
  });

  it('makes the page and the skip link inert only while open', async () => {
    await renderPage('/dashboard');
    const behind = [document.querySelector('.main-column'), document.querySelector('.skip-link')];
    const inert = () => behind.map((el) => el.hasAttribute('inert'));
    expect(inert()).toEqual([false, false]);
    open();
    expect(inert()).toEqual([true, true]);
    expect(drawer().closest('[inert]')).toBeNull();
    fireEvent.keyDown(document.activeElement, { key: 'Escape' });
    expect(inert()).toEqual([false, false]);
  });

  it('wraps Tab when focus is on the drawer itself', async () => {
    await renderPage('/dashboard');
    open();
    const box = drawer();
    box.focus(); // what a click on the logo or blank space does
    fireEvent.keyDown(box, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(within(box).getByRole('link', { name: 'Help' }));
    box.focus();
    fireEvent.keyDown(box, { key: 'Tab' });
    expect(document.activeElement).toBe(within(box).getByRole('button', { name: 'Close navigation menu' }));
  });

  it('widening with focus on the close button moves it to the current page link', async () => {
    const { widen } = mockBreakpoint();
    await renderPage('/tools');
    open();
    expect(document.activeElement.className).toBe('sidebar-close');
    widen();
    expect(drawer()).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('link', { name: 'Tools' }));
    expect(document.querySelector('.main-column').hasAttribute('inert')).toBe(false);
  });

  it('widening keeps focus on a sidebar link', async () => {
    const { widen } = mockBreakpoint();
    await renderPage('/tools');
    open();
    const link = screen.getByRole('link', { name: 'Admin' });
    link.focus();
    widen();
    expect(drawer()).toBeNull();
    expect(document.activeElement).toBe(link);
  });

  it('narrowing with focus on a sidebar link moves it to the menu button', async () => {
    const { narrow } = mockBreakpoint();
    await renderPage('/tools');
    screen.getByRole('link', { name: 'Admin' }).focus();
    narrow();
    expect(document.activeElement).toBe(menuButton());
  });

  it('narrowing again after widening an open drawer moves focus to the menu button', async () => {
    const { widen, narrow } = mockBreakpoint();
    await renderPage('/tools');
    open();
    widen();
    expect(document.activeElement).toBe(screen.getByRole('link', { name: 'Tools' }));
    narrow();
    expect(document.activeElement).toBe(menuButton());
  });

  it('widening with focus on the menu button moves it to the current page link', async () => {
    const { widen } = mockBreakpoint();
    await renderPage('/tools');
    menuButton().focus();
    widen();
    expect(document.activeElement).toBe(screen.getByRole('link', { name: 'Tools' }));
  });

  it('narrowing moves focus to the menu button when the link was blurred first', async () => {
    const { narrow } = mockBreakpoint();
    await renderPage('/tools');
    const link = screen.getByRole('link', { name: 'Admin' });
    link.focus();
    hideAndBlur(link, { visibility: 'hidden' });
    narrow();
    expect(document.activeElement).toBe(menuButton());
  });

  it('widening moves focus to the page link when the menu button was blurred first', async () => {
    const { widen } = mockBreakpoint();
    await renderPage('/tools');
    menuButton().focus();
    hideAndBlur(menuButton(), { display: 'none' });
    widen();
    expect(document.activeElement).toBe(screen.getByRole('link', { name: 'Tools' }));
  });

  it('narrowing does not take focus after it left a sidebar link that was still shown', async () => {
    const { narrow } = mockBreakpoint();
    await renderPage('/tools');
    const link = screen.getByRole('link', { name: 'Admin' });
    link.focus();
    act(() => link.blur()); // a click on blank space
    narrow();
    expect(document.activeElement).toBe(document.body);
  });

  it('narrowing still moves focus after the window itself lost focus', async () => {
    const { narrow } = mockBreakpoint();
    await renderPage('/tools');
    const link = screen.getByRole('link', { name: 'Admin' });
    link.focus();
    fireEvent.focusOut(link); // another window: the link stays the active element
    narrow();
    expect(document.activeElement).toBe(menuButton());
  });

  it('crossing the breakpoint leaves focus in the page alone', async () => {
    const { widen, narrow } = mockBreakpoint();
    await renderPage('/tools');
    const main = document.getElementById('main-content');
    main.focus();
    narrow();
    widen();
    expect(document.activeElement).toBe(main);
  });

  it.each([
    ['Ctrl-click', { ctrlKey: true }],
    ['Cmd-click', { metaKey: true }],
    ['Shift-click', { shiftKey: true }],
    ['Alt-click', { altKey: true }],
    ['middle-click', { button: 1 }],
  ])('stays open on a %s on a link (new tab, window or download)', async (_, init) => {
    await renderPage('/dashboard');
    open();
    // After the app's handlers: keep jsdom from following the link itself.
    const stay = (e) => e.preventDefault();
    window.addEventListener('click', stay);
    fireEvent.click(within(drawer()).getByRole('link', { name: 'Tools' }), init);
    window.removeEventListener('click', stay);
    expect(drawer()).not.toBeNull();
  });
});

describe('Modal Tab trap with focus on the dialog box', () => {
  it('wraps to the last control on Shift+Tab and the first on Tab', () => {
    render(<Modal title="T" onClose={() => {}}><button type="button">one</button><button type="button">two</button></Modal>);
    const box = screen.getByRole('dialog');
    box.focus();
    fireEvent.keyDown(box, { key: 'Tab', shiftKey: true });
    expect(document.activeElement.textContent).toBe('two');
    box.focus();
    fireEvent.keyDown(box, { key: 'Tab' });
    expect(document.activeElement.textContent).toBe('one');
  });
});
