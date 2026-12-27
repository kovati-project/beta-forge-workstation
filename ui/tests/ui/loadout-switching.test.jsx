// #7 / #8: what the Dashboard and the Loadout page show while a loadout switch
// is under way, how often /status is polled then, and how the active loadout
// is marked once it is running.
import { act, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, renderPage, settle } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { appReducer, initialState } from '../../src/context/appReducer';

afterEach(() => { vi.useRealTimers(); });

const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

// /status while a switch is on `phase` (loadout-manager SWITCH_PHASES).
const switchingStatus = (phase) => (req) => ({ ...d.status({ now: req.now }), switching: true, phase });

// The wording both banners use for each phase. Written out here rather than
// imported, so a change to the text is a deliberate change to this test too.
const PHASES = [
  ['pulling', 'downloading images (the running loadout keeps serving)'],
  ['stopping', 'stopping services'],
  ['checking_vram', 'checking free VRAM'],
  ['starting', 'starting services'],
  ['cleaning_up', 'start failed: stopping what was started'],
  ['rolling_back', 'start failed: restarting the previous loadout'],
];
const FALLBACK = 'stopping services → draining VRAM → starting services';

const text = (el) => el?.textContent.replace(/\s+/g, ' ').trim();

describe('switching banner text per phase', () => {
  it.each(PHASES)('Dashboard: phase %s reads "%s"', async (phase, expected) => {
    const { container } = await renderPage('/dashboard', { overrides: { 'GET /status': switchingStatus(phase) } });
    const banner = container.querySelector('.loadout-banner-switching');
    expect(banner).not.toBeNull();
    expect(text(banner.querySelector('.loadout-switching-header'))).toMatch(/SWITCHING LOADOUT/);
    expect(text(banner.querySelector('.loadout-switching-desc'))).toBe(expected);
    // The idle banner's parts are not shown during a switch.
    expect(container.querySelector('.loadout-banner-title')).toBeNull();
  });

  it.each(PHASES)('Loadout page: phase %s reads "%s"', async (phase, expected) => {
    const { container } = await renderPage('/loadout', { overrides: { 'GET /status': switchingStatus(phase) } });
    const banner = container.querySelector('.switching-banner');
    expect(banner).not.toBeNull();
    expect(text(banner.querySelector('.switching-text'))).toBe('SWITCHING LOADOUT');
    // Before the fix this always said "stopping services…".
    expect(text(banner.querySelector('.switching-phase'))).toBe(expected);
  });

  it('both pages describe the whole switch when /status has no phase yet', async () => {
    const overrides = { 'GET /status': switchingStatus(null) };
    const dash = await renderPage('/dashboard', { overrides });
    expect(text(dash.container.querySelector('.loadout-switching-desc'))).toBe(FALLBACK);
    dash.unmount();
    const page = await renderPage('/loadout', { overrides });
    expect(text(page.container.querySelector('.switching-phase'))).toBe(FALLBACK);
  });

  it('while pulling with no loadout running, neither page says a loadout keeps serving', async () => {
    // First start, or a switch after a stop: /status active_profile is null.
    const overrides = { 'GET /status': (req) => ({ ...switchingStatus('pulling')(req), active_profile: null, running_services: [] }) };
    const dash = await renderPage('/dashboard', { overrides });
    expect(text(dash.container.querySelector('.loadout-switching-desc'))).toBe('downloading images');
    dash.unmount();
    const page = await renderPage('/loadout', { overrides });
    expect(text(page.container.querySelector('.switching-phase'))).toBe('downloading images');
  });

  it('the Loadout page hides the "VRAM draining" note while images download, and shows it once services stop', async () => {
    const pulling = await renderPage('/loadout', { overrides: { 'GET /status': switchingStatus('pulling') } });
    expect(pulling.container.querySelector('.switching-banner')).not.toBeNull();
    expect(pulling.container.querySelector('.switching-note')).toBeNull();
    pulling.unmount();
    const stopping = await renderPage('/loadout', { overrides: { 'GET /status': switchingStatus('stopping') } });
    expect(text(stopping.container.querySelector('.switching-note'))).toBe('GPU VRAM draining — do not power off');
  });

  it('a phase cleared to null does not linger into the next switch', async () => {
    fakePollTimers();
    let current = { switching: true, phase: 'rolling_back' };
    const { container, api } = await renderPage('/loadout', {
      overrides: { 'GET /status': (req) => ({ ...d.status({ now: req.now }), ...current }) },
    });
    const phaseText = () => text(container.querySelector('.switching-phase'));
    expect(phaseText()).toBe('start failed: restarting the previous loadout');

    // The switch ends: /status sends phase: null.
    current = { switching: false, phase: null };
    await advance(1000);
    await settle(api);
    expect(container.querySelector('.switching-banner')).toBeNull();

    // A second switch, before the backend has set its first phase.
    current = { switching: true, phase: null };
    await advance(3000);
    await settle(api);
    expect(phaseText()).toBe(FALLBACK);
  });

  it('the reducer takes an explicit null phase, and keeps the phase when the field is absent', () => {
    const s1 = appReducer(initialState, { type: 'SET_GPU_STATUS', payload: { switching: true, phase: 'starting' }, now: 1 });
    expect(s1.phase).toBe('starting');
    const s2 = appReducer(s1, { type: 'SET_GPU_STATUS', payload: { switching: false, phase: null }, now: 2 });
    expect(s2.phase).toBeNull();
    const s3 = appReducer(s1, { type: 'SET_GPU_STATUS', payload: { switching: true }, now: 3 });
    expect(s3.phase).toBe('starting');
  });

  it('the Loadout page shows no switching banner when nothing is switching', async () => {
    const { container } = await renderPage('/loadout');
    expect(container.querySelector('.switching-banner')).toBeNull();
  });
});

describe('/status polling interval', () => {
  it('polls every 1 s while a switch is under way and every 3 s otherwise', async () => {
    fakePollTimers();
    let current = { switching: false, phase: null };
    const { api } = await renderPage('/dashboard', {
      overrides: { 'GET /status': (req) => ({ ...d.status({ now: req.now }), ...current }) },
    });
    const count = () => api.callsTo('/status').length;

    // Idle: 3 s apart.
    let before = count();
    await advance(9000);
    expect(count() - before).toBe(3);

    // A switch starts: the next poll sees it, then polls come 1 s apart.
    current = { switching: true, phase: 'starting' };
    await advance(3000);
    await settle(api);
    before = count();
    await advance(9000);
    expect(count() - before).toBe(9);

    // The switch ends: the next 1 s poll sees that, then back to 3 s.
    current = { switching: false, phase: null };
    await advance(1000);
    await settle(api);
    before = count();
    await advance(9000);
    expect(count() - before).toBe(3);
  });
});

describe('active loadout banner (Dashboard)', () => {
  it('shows one tag per running service from /status', async () => {
    const { container } = await renderPage('/dashboard');
    const banner = container.querySelector('.loadout-banner');
    expect(text(banner.querySelector('.loadout-profile-name'))).toBe('inference-4gpu');
    const tags = [...banner.querySelectorAll('.loadout-services > *')].map(text);
    expect(tags).toEqual(['vllm-4gpu', 'vllm-embed']);
  });

  it('takes the tags from running_services, not from the loadout definition', async () => {
    const { container } = await renderPage('/dashboard', {
      overrides: { 'GET /status': (req) => ({ ...d.status({ now: req.now }), running_services: ['vllm-4gpu'] }) },
    });
    const tags = [...container.querySelectorAll('.loadout-services > *')].map(text);
    expect(tags).toEqual(['vllm-4gpu']);
  });
});

describe('Loadout page cards', () => {
  const cardOf = (container, name) =>
    [...container.querySelectorAll('.profile-card')].find((c) => text(c.querySelector('.profile-name')).startsWith(name));

  it('mark the active loadout with the ACTIVE badge and lock its Activate button', async () => {
    const { container } = await renderPage('/loadout');
    const active = cardOf(container, 'inference-4gpu');
    expect(active.classList.contains('active')).toBe(true);
    expect(text(active.querySelector('.profile-badge'))).toBe('ACTIVE');
    const button = within(active).getByRole('button', { name: /Active/ });
    expect(text(button)).toBe('✓ Active');
    expect(button.disabled).toBe(true);
    // The active card is not also marked incompatible.
    expect(active.querySelector('.profile-badge.lock')).toBeNull();
    // Exactly one ACTIVE badge on the page.
    const badges = [...container.querySelectorAll('.profile-badge')].filter((b) => text(b) === 'ACTIVE');
    expect(badges).toHaveLength(1);
  });

  it('lock the loadouts incompatible with the active one, and only those', async () => {
    const { container } = await renderPage('/loadout');
    for (const name of ['inference-pair-a', 'image-studio']) {
      const card = cardOf(container, name);
      expect(text(card.querySelector('.profile-badge.lock'))).toBe('🔒');
      expect(within(card).getByRole('button', { name: 'Activate' }).disabled).toBe(true);
      expect(text(card.querySelector('.incompatible-tooltip'))).toMatch(/Incompatible with inference-4gpu/);
    }
    const free = cardOf(container, 'my-coder-pair');
    expect(free.querySelector('.profile-badge')).toBeNull();
    expect(buttonState(within(free).getByRole('button', { name: 'Activate' }))).toBe('ready');
  });

  it('lock every Activate button while a switch is under way', async () => {
    const { container } = await renderPage('/loadout', { overrides: { 'GET /status': switchingStatus('stopping') } });
    const buttons = [...container.querySelectorAll('.profile-card')]
      .map((c) => within(c).getByRole('button', { name: /Activate|Active/ }));
    expect(buttons.length).toBeGreaterThan(1);
    expect(buttons.every((b) => b.disabled)).toBe(true);
  });
});
