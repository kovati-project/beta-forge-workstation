// The service card's log panel follows the stream like the log viewer does: a
// dropped stream (a restart, say) is reopened after a back-off instead of being
// given up for good, and nothing reconnects once the card is closed.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { FakeEventSource } from './setup.js';

const BACKFILL = ['2026-11-29T10:00:01.000000000Z ready', '2026-11-29T10:00:02.000000000Z listening'];
const streams = () => FakeEventSource.instances.filter((s) => s.url.startsWith('/api/services/postgres/logs/stream'));
const advance = async (ms) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
const header = (card) => card.querySelector('.expanded-logs-header').textContent;
const lineTexts = (card) => [...card.querySelectorAll('.log-line')].map((el) => el.textContent);

async function openCard() {
  const view = await renderPage('/tools', {
    overrides: { 'GET /api/services/postgres/logs': () => ({ logs: BACKFILL }) },
  });
  const card = view.container.querySelector('#svc-postgres');
  const toggle = within(card).getByRole('button', { name: 'postgres details' });
  await act(async () => { fireEvent.click(toggle); });
  await settle(view.api);
  return { ...view, card, toggle };
}

describe('Service card log stream', () => {
  afterEach(() => { vi.useRealTimers(); });

  it('shows "reconnecting" on an error and reopens after the back-off without repeating lines', async () => {
    const { card } = await openCard();
    expect(streams()).toHaveLength(1);
    const first = streams()[0];
    await act(async () => { first.open(); });
    expect(header(card)).toMatch(/● live/);

    vi.useFakeTimers();
    await act(async () => { first.fail(); });
    expect(first.closed).toBe(true); // the browser's own auto-reconnect is not used
    expect(header(card)).toMatch(/disconnected, reconnecting/);
    expect(header(card)).not.toMatch(/live/);
    expect(lineTexts(card)).toEqual(BACKFILL); // what was shown stays up

    await advance(1999);
    expect(streams()).toHaveLength(1);
    await advance(1);
    expect(streams()).toHaveLength(2);
    const second = streams()[1];
    expect(second.url).toBe('/api/services/postgres/logs/stream?tail=100');

    await act(async () => { second.open(); });
    expect(header(card)).toMatch(/● live/);
    expect(header(card)).not.toMatch(/reconnecting/);
    // the restarted stream replays its tail (already shown), then goes on
    await act(async () => { second.emit(BACKFILL[1]); });
    await act(async () => { second.emit('2026-11-29T10:05:00.000000000Z restarted'); });
    expect(lineTexts(card)).toEqual([...BACKFILL, '2026-11-29T10:05:00.000000000Z restarted']);
  });

  it('backs off 2s, 4s, 8s, 16s, 30s while it keeps failing and starts over once connected', async () => {
    await openCard();
    vi.useFakeTimers();
    let count = 1;
    for (const wait of [2000, 4000, 8000, 16000, 30000, 30000]) {
      await act(async () => { streams().at(-1).fail(); });
      await advance(wait - 1);
      expect(streams()).toHaveLength(count);
      await advance(1);
      count += 1;
      expect(streams()).toHaveLength(count);
    }
    expect(streams().slice(0, -1).every((s) => s.closed)).toBe(true); // one open at a time
    await act(async () => { streams().at(-1).open(); });
    await act(async () => { streams().at(-1).fail(); });
    await advance(2000); // the delay is back to 2s
    expect(streams()).toHaveLength(count + 1);
  });

  it('closes the stream and stops reconnecting when the card is collapsed', async () => {
    const { card, toggle, api } = await openCard();
    vi.useFakeTimers();
    await act(async () => { streams()[0].fail(); });
    expect(header(card)).toMatch(/reconnecting/);
    await act(async () => { fireEvent.click(toggle); });
    await advance(60000);
    expect(streams()).toHaveLength(1);
    vi.useRealTimers();

    // A stream that is open when the card closes is closed with it.
    await act(async () => { fireEvent.click(toggle); });
    await settle(api);
    expect(streams()).toHaveLength(2);
    await act(async () => { fireEvent.click(toggle); });
    expect(streams()[1].closed).toBe(true);
  });

  it('stops reconnecting when the page is left', async () => {
    const { unmount } = await openCard();
    vi.useFakeTimers();
    await act(async () => { streams()[0].fail(); });
    unmount();
    await advance(60000);
    expect(streams()).toHaveLength(1);
  });
});
