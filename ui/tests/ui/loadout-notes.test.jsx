// The Loadout page shows the catalog's notes about the custom loadouts file apart
// from what is left out: nothing in them is a loadout that cannot be used.
import { act, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LOADOUTS_POLL_MS } from '../../src/hooks/useLoadouts';
import { catalog } from '../../tools/mock-api/data.js';
import { fakePollTimers, renderPage } from './helpers.jsx';

const COPY = 'custom-profiles.yaml.damaged beside it holds what a save would have lost';
const PENDING = 'It has more than one block; custom-profiles.yaml is copied before the next save';

const page = async (over) => {
  const { container } = await renderPage('/loadout', {
    overrides: { 'GET /loadouts/catalog': () => ({ ...catalog(), ...over }) },
  });
  return container;
};
const notes = (c) => c.querySelector('.profile-grid-notes');
const leftOut = (c) => c.querySelector('.profile-grid-error');

afterEach(() => vi.useRealTimers());

describe('Loadout page notes about the custom loadouts file', () => {
  it('lists them in a status of their own, and calls nothing left out', async () => {
    const c = await page({ skipped: {}, notes: [PENDING, COPY] });
    expect(notes(c).getAttribute('role')).toBe('status');
    expect(notes(c).textContent).toContain('About the custom loadouts file:');
    expect([...notes(c).querySelectorAll('li')].map((li) => li.textContent)).toEqual([PENDING, COPY]);
    expect(leftOut(c)).toBeNull();
    expect(c.textContent).not.toContain('Left out');
  });

  it('keeps the heading for what is left out, without the notes in it', async () => {
    const c = await page({ skipped: { gone: 'service missing' }, notes: [COPY] });
    expect(leftOut(c).textContent).toBe('⚠ Left out, cannot be used: gone (service missing)');
    expect(notes(c).textContent).toContain(COPY);
    expect(notes(c).textContent).not.toContain('gone');
  });

  it('follows a change that leaves the number of loadouts as it was', async () => {
    fakePollTimers();
    let sent = [PENDING];
    const { container: c } = await renderPage('/loadout', {
      overrides: { 'GET /loadouts/catalog': () => ({ ...catalog(), skipped: {}, notes: sent }) },
    });
    expect(notes(c).textContent).toContain(PENDING);
    sent = [COPY];
    await act(async () => { vi.advanceTimersByTime(LOADOUTS_POLL_MS); });
    await waitFor(() => expect(notes(c).textContent).toContain(COPY));
    expect(notes(c).textContent).not.toContain(PENDING);
  });

  it.each([['none', []], ['a server that sends none', undefined]])('shows nothing for %s', async (_what, sent) => {
    const c = await page({ skipped: {}, notes: sent });
    // the page itself is there, not the error box of one that failed to render
    expect(screen.getByRole('button', { name: '+ New loadout' })).toBeTruthy();
    expect(notes(c)).toBeNull();
    expect(c.textContent).not.toContain('About the custom loadouts file');
  });
});
