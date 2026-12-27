// Monitor > Alerts: the last delivery of a channel, and when an alert that is
// not confirmed was last seen, in the browser's time zone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderPage } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';

const ZONE = 'Asia/Kolkata'; // UTC+05:30: no time reads the same as in UTC
const local = (iso) => new Date(iso).toLocaleString(undefined, { timeZone: ZONE });
// The API's two ways of writing UTC.
const FIRED = '2026-11-28T21:10:00Z';
const SEEN = '2026-11-29T01:40:00.123456+00:00';

beforeEach(() => vi.stubEnv('TZ', ZONE));
afterEach(() => vi.unstubAllEnvs());

const texts = (container, selector) => [...container.querySelectorAll(selector)].map((el) => el.textContent);

describe('alert times', () => {
  it('shows each channel\'s last delivery in local time, a dash when it cannot be read', async () => {
    const channels = (webhook, email) => ({
      ...d.alertChannels(),
      channels: {
        webhook: { ...d.alertChannels().channels.webhook, last_result: webhook },
        email: { enabled: true, error: null, last_result: email },
      },
    });
    const { container } = await renderPage('/monitor/alerts', {
      overrides: {
        'GET /api/alerts/channels': () => channels(
          { ok: true, at: SEEN, error: null }, { ok: false, at: null, error: 'SMTP 535' },
        ),
      },
    });
    expect(texts(container, '.alert-channel-last')).toEqual([
      `Last delivery succeeded at ${local(SEEN)}`,
      'Last delivery failed at —: SMTP 535',
    ]);
  });

  it('says when an alert from the history was last seen, not for a live one', async () => {
    const live = { ...d.alerts()[0], starts_at: FIRED, source: 'alertmanager' };
    const recorded = { ...live, source: 'history' };
    const { container } = await renderPage('/monitor/alerts', {
      overrides: {
        'GET /api/alerts': () => [live, { ...recorded, last_seen: SEEN }, { ...recorded, last_seen: null }],
      },
    });
    expect(texts(container, '.active-alerts-table tbody td:nth-child(3)')).toEqual([
      local(FIRED),
      `${local(FIRED)}Not confirmed. Last seen ${local(SEEN)}`,
      `${local(FIRED)}Not confirmed. Last seen —`,
    ]);
  });

  it('says in the history when a firing alert was last seen, not a resolved one', async () => {
    const [resolved, firing] = d.alertHistory().alerts;
    const { container } = await renderPage('/monitor/alerts', {
      overrides: {
        'GET /api/alerts/history': () => ({ alerts: [
          { ...firing, last_seen: SEEN }, { ...firing, id: 'x', last_seen: 'not a time' }, resolved,
        ] }),
      },
    });
    const cells = texts(container, '.alerts-table tbody td.duration');
    expect(cells[0]).toMatch(new RegExp(`^firing \\(\\d+[smh]\\)Last seen `));
    expect(cells[0].endsWith(`Last seen ${local(SEEN)}`)).toBe(true);
    expect(cells[1].endsWith('Last seen —')).toBe(true);
    expect(cells[2]).toBe('22m');
  });
});
