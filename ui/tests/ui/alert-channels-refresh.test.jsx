// The alert channels can be read again without sending another test, and only the
// newest read is shown.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const GET = 'GET /api/alerts/channels';
const down = () => reply(503, { detail: 'loadout-manager is restarting' });

const open = async (overrides) => {
  const view = await renderPage('/monitor/alerts', { overrides });
  const panel = () => view.container.querySelector('.alert-channels-section');
  const button = (name) => within(panel()).queryByRole('button', { name });
  const click = async (el, opts) => {
    el.focus();
    await act(async () => { fireEvent.click(el); });
    await settle(view.api, opts);
  };
  const names = () => [...panel().querySelectorAll('.alert-channel-name')].map((el) => el.textContent);
  return { ...view, panel, button, click, names };
};

describe('Alert channels: reading them again', () => {
  it('retries a failed first read without sending a test, keeping the focus', async () => {
    let fail = true;
    const w = await open({ [GET]: () => (fail ? down() : d.alertChannels()) });
    const alert = () => w.panel().querySelector('.unavailable[role="alert"]');
    expect(w.panel().textContent).toMatch(/loadout-manager is restarting/);
    expect(alert()).toBeNull(); // page content

    await w.click(w.button('Retry alert channels'));
    const first = alert();
    expect(first.textContent).toMatch(/loadout-manager is restarting/);
    await w.click(w.button('Retry alert channels'));
    expect(alert()).not.toBe(first); // announced again

    fail = false;
    const retry = w.button('Retry alert channels');
    await w.click(retry);
    expect(w.names()).toHaveLength(2);
    expect(w.button('Refresh alert channels')).toBe(retry);
    expect(document.activeElement).toBe(retry);
    expect(w.api.callsTo('/api/alerts/channels/test')).toHaveLength(0);
  });

  it('retries the stale list and leaves the test result', async () => {
    let fail = false;
    const w = await open({ [GET]: () => (fail ? down() : d.alertChannels()) });
    fail = true;
    await w.click(w.button('Send test'));
    const results = () => w.panel().querySelector('.alert-channels-result-list').textContent;
    const sent = results();
    expect(w.panel().querySelector('.stale-list')).not.toBeNull();

    fail = false;
    await w.click(w.button('Retry alert channels'));
    expect(w.panel().querySelector('.stale-list')).toBeNull();
    expect(results()).toBe(sent);
    expect(w.button('Refresh alert channels')).not.toBeNull();
    expect(w.api.callsTo('/api/alerts/channels/test', 'POST')).toHaveLength(1);
  });

  it.each([
    ['failure', down],
    ['list', () => ({ ...d.alertChannels(), min_severity: 'critical' })],
  ])('drops an older %s that answers after a newer list', async (_, late) => {
    const held = [];
    let calls = 0;
    const w = await open({
      [GET]: () => {
        calls += 1;
        // the read after the first test is held
        if (calls === 2) return new Promise((resolve) => { held.push(() => resolve(late())); });
        return d.alertChannels();
      },
    });
    const meta = () => w.panel().querySelector('.alert-channels-meta').textContent;
    const before = meta();
    const quick = { held: 1, limitMs: 2000 };
    await w.click(w.button('Send test'), quick);
    expect(held).toHaveLength(1);
    await w.click(w.button('Send test'), quick);
    expect(calls).toBe(3);

    await act(async () => { held[0](); });
    await settle(w.api);
    expect(w.panel().querySelector('.stale-list')).toBeNull();
    expect(meta()).toBe(before);
  });
});
