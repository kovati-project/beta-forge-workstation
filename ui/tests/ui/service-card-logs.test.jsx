// The service card's log panel follows the stream like the log viewer does: a
// dropped stream (a restart, say) is reopened after a back-off instead of being
// given up for good, and nothing reconnects once the card is closed.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { error } from '../../tools/mock-api/index.js';
import { FakeEventSource } from './setup.js';

const BACKFILL = ['2026-11-29T10:00:01.000000000Z ready', '2026-11-29T10:00:02.000000000Z listening'];
const streams = () => FakeEventSource.instances.filter((s) => s.url.startsWith('/api/services/postgres/logs/stream'));
const advance = async (ms) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
const header = (card) => card.querySelector('.expanded-logs-header').textContent;
const lineTexts = (card) => [...card.querySelectorAll('.log-line')].map((el) => el.textContent);

const row = (st, extra = {}) => ({
  status: st, status_detail: null, port: 5432, image: 'postgres:16', uptime_seconds: 60,
  compose_file: 'compose.storage.yml', gpus: [], log_only_reason: null, disabled_reason: null, ...extra,
});

async function openCard(overrides = {}) {
  const view = await renderPage('/tools', {
    overrides: { 'GET /api/services/postgres/logs': () => ({ logs: BACKFILL }), ...overrides },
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

  it('opens no stream while the card is collapsed during the first load', async () => {
    const view = await renderPage('/tools', {
      overrides: { 'GET /api/services/postgres/logs': () => ({ logs: BACKFILL }) },
    });
    const card = view.container.querySelector('#svc-postgres');
    const toggle = within(card).getByRole('button', { name: 'postgres details' });
    // Synchronous acts: the card opens (the backfill is asked for) and is
    // closed again before the answer is in.
    act(() => { fireEvent.click(toggle); });
    expect(card.querySelector('.service-card-expanded')).not.toBeNull();
    act(() => { fireEvent.click(toggle); });
    expect(card.querySelector('.service-card-expanded')).toBeNull();
    await settle(view.api);
    expect(streams()).toHaveLength(0);
  });
});

// A stopped container answers the stream with its tail and ends it at once, and a
// service without one answers 404: following either would reopen the stream for
// as long as the card is open. The card follows only while the container is up.
describe('Service card log stream, service not up', () => {
  afterEach(() => { vi.useRealTimers(); });
  const poll = async (api) => {
    await act(async () => { await vi.advanceTimersByTimeAsync(10100); }); // the next /api/services poll
    await settle(api);
  };

  it('does not follow a service without a container, and starts once it has one', async () => {
    fakePollTimers();
    let svc = row('stopped', { image: null, uptime_seconds: null });
    const { card, api } = await openCard({
      'GET /api/services': () => ({ postgres: svc }),
      'GET /api/services/postgres/logs': () => (svc.image ? { logs: BACKFILL } : error(404, 'No container')),
    });
    expect(card.textContent).toMatch(/No logs yet: the service has no container/);
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(streams()).toHaveLength(0);
    expect(header(card)).not.toMatch(/reconnecting|live|not following/);

    svc = row('running');
    await poll(api);
    expect(streams()).toHaveLength(1);
    await act(async () => { streams()[0].open(); });
    expect(header(card)).toMatch(/● live/);
    expect(lineTexts(card)).toEqual(BACKFILL);
  });

  it('does not follow a stopped service, stops when it stops, and resumes when it runs again', async () => {
    fakePollTimers();
    let st = 'stopped';
    const { card, api } = await openCard({ 'GET /api/services': () => ({ postgres: row(st) }) });
    expect(lineTexts(card)).toEqual(BACKFILL); // its last lines are still shown
    expect(header(card)).toMatch(/not following: stopped/);
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(streams()).toHaveLength(0);

    st = 'running';
    await poll(api);
    expect(streams()).toHaveLength(1);
    expect(header(card)).not.toMatch(/not following/);
    await act(async () => { streams()[0].open(); });
    expect(header(card)).toMatch(/● live/);

    // It stops: the stream ends and is not reopened.
    st = 'exited';
    await act(async () => { streams()[0].fail(); });
    await poll(api);
    expect(streams()[0].closed).toBe(true);
    const opened = streams().length;
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(streams()).toHaveLength(opened);
    expect(streams().every((s) => s.closed)).toBe(true);
    expect(header(card)).toMatch(/not following: exited/);
    expect(header(card)).not.toMatch(/reconnecting|live/);
  });

  it('keeps following while the service is stopped from its switch, so its last lines are shown', async () => {
    // postgres is a system service with no switch; mcp-filesystem has one.
    const NAME = 'mcp-filesystem';
    const mine = () => FakeEventSource.instances.filter((x) => x.url.startsWith(`/api/services/${NAME}/logs/stream`));
    fakePollTimers();
    let st = 'running';
    const log = [...BACKFILL]; // the container's log, as GET .../logs reads it
    const write = async (line) => { log.push(line); await act(async () => { mine()[0].emit(line); }); };
    const view = await renderPage('/tools', {
      overrides: {
        'GET /api/services': () => ({ [NAME]: row(st, { port: 3100, image: 'kovati/mcp-filesystem:1.0', compose_file: 'compose.agentic.yml' }) }),
        [`GET /api/services/${NAME}/logs`]: () => ({ logs: [...log] }),
        [`POST /api/services/${NAME}/stop`]: () => { st = 'stopping'; return { name: NAME, status: 'stopping' }; },
      },
    });
    const card = view.container.querySelector(`#svc-${NAME}`);
    await act(async () => { fireEvent.click(within(card).getByRole('button', { name: `${NAME} details` })); });
    await settle(view.api);
    const stream = mine()[0];
    await act(async () => { stream.open(); });
    expect(header(card)).toMatch(/● live/);

    await act(async () => { fireEvent.click(card.querySelector('input[role="switch"]')); });
    const dialog = screen.getByRole('dialog', { name: `Stop ${NAME}?` });
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Stop' })); });
    await settle(view.api);
    // "stopping": the container is still writing its last lines.
    expect(stream.closed).toBe(false);
    await write('2026-11-29T10:06:00.000000000Z shutting down');
    await write('2026-11-29T10:06:01.000000000Z stopped');

    st = 'stopped';
    await act(async () => { stream.fail(); });
    await poll(view.api);
    expect(lineTexts(card)).toEqual([
      ...BACKFILL, '2026-11-29T10:06:00.000000000Z shutting down', '2026-11-29T10:06:01.000000000Z stopped',
    ]);
    expect(header(card)).toMatch(/not following: stopped/);
    const opened = mine().length;
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(mine()).toHaveLength(opened);
  });
});
