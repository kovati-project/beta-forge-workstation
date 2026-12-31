// Behaviour that changed recently and that a render alone does not show: the
// Monitor tabs and time range, the loadout assistant's Confirm/Dismiss card, API
// key creation, the alert channel test button, backup "completed with N skipped",
// plus the regressions found while writing the smoke tests.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { FakeEventSource } from './setup.js';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { confirmIfAsked } from './dialogHelpers.jsx';
// Loaded up front. The setup page is lazy, and "does not redirect away after it
// has been left" has to see it before its redirect timer fires: fetching its
// code must not be part of that wait.
import '../../src/pages/Setup';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const type = async (el, value) => {
  await act(async () => { fireEvent.change(el, { target: { value } }); });
};
const button = (container, name) => within(container).getByRole('button', { name });

describe('Monitor tabs', () => {
  it('routes between Overview, Alerts, Logs and Traces and shows the alert count', async () => {
    const { container, api } = await renderPage('/monitor');
    // Links in a nav with aria-current, not role="tab" (#286): each tab is a route.
    const tabs = () => within(within(container).getByRole('navigation', { name: 'Monitor sections' })).getAllByRole('link');
    expect(tabs().map((t) => t.textContent)).toEqual(['Overview', 'Alerts3', 'Logs', 'Traces']);
    expect(within(container).queryAllByRole('tab')).toEqual([]);
    const selected = () => tabs().filter((t) => t.getAttribute('aria-current') === 'page').map((t) => t.textContent);
    expect(selected()).toEqual(['Overview']);
    expect(pageText(container)).toMatch(/Resource history/);

    await click(api, tabs()[1]);
    expect(window.location.hash).toBe('#/monitor/alerts');
    expect(selected()).toEqual(['Alerts3']);
    expect(pageText(container)).toMatch(/Active alerts/);
    expect(pageText(container)).not.toMatch(/Resource history/);

    await click(api, tabs()[2]);
    expect(window.location.hash).toBe('#/monitor/logs');
    expect(pageText(container)).toMatch(/Log viewer/);

    await click(api, tabs()[3]);
    expect(window.location.hash).toBe('#/monitor/traces');
    expect(pageText(container)).toMatch(/LLM traces/i);

    await click(api, tabs()[0]);
    expect(window.location.hash).toBe('#/monitor');
    expect(pageText(container)).toMatch(/Hotspots/);
    // the top bar keeps the page's name on every tab
    expect(container.querySelector('.topbar-page-name').textContent).toBe('Monitor');
  });

  it('sends an unknown tab back to the overview', async () => {
    const { container } = await renderPage('/monitor/bogus');
    expect(window.location.hash).toBe('#/monitor');
    expect(pageText(container)).toMatch(/Hotspots/);
  });

  it('hides the alert badge when the alerts cannot be read', async () => {
    const { container } = await renderPage('/monitor', { mode: '500' });
    const nav = within(container).getByRole('navigation', { name: 'Monitor sections' });
    expect(within(nav).getAllByRole('link').map((t) => t.textContent)).toEqual(['Overview', 'Alerts', 'Logs', 'Traces']);
  });
});

describe('alerts polling', () => {
  it('the page shares the app-wide poll: one /api/alerts request per 30 s interval', async () => {
    fakePollTimers();
    try {
      const api = createMockApi({});
      await renderPage('/monitor', { api });
      // The app-wide poller (Shell) has fetched once already; the page must not add its own.
      expect(api.callsTo('/api/alerts')).toHaveLength(1);

      await act(async () => { vi.advanceTimersByTime(30000); });
      await settle(api);
      expect(api.callsTo('/api/alerts')).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('Monitor time range', () => {
  const rangesOf = (api, path) => api.callsTo(path).map((c) => new URLSearchParams(c.query).get('range'));

  it('starts at 1h, and one selection reloads every graph with the new range', async () => {
    const { container, api } = await renderPage('/monitor');
    const button = (name) => within(container).getByRole('button', { name });
    expect(['1h', '4h', '8h', '12h', '24h'].map((r) => button(r).getAttribute('aria-pressed'))).toEqual(['true', 'false', 'false', 'false', 'false']);
    expect(rangesOf(api, '/api/metrics/gpu/history')).toEqual(['1h']);
    expect(rangesOf(api, '/api/metrics/system/history')).toEqual(['1h']);

    await click(api, button('24h'));
    expect(button('24h').getAttribute('aria-pressed')).toBe('true');
    expect(button('1h').getAttribute('aria-pressed')).toBe('false');
    expect(rangesOf(api, '/api/metrics/gpu/history')).toEqual(['1h', '24h']);
    expect(rangesOf(api, '/api/metrics/system/history')).toEqual(['1h', '24h']);
    expect(window.localStorage.getItem('kovati.monitor.range')).toBe('24h');
  });

  it('opens at the range chosen last time, and ignores a stored value the API would refuse', async () => {
    window.localStorage.setItem('kovati.monitor.range', '8h');
    const first = await renderPage('/monitor');
    expect(within(first.container).getByRole('button', { name: '8h' }).getAttribute('aria-pressed')).toBe('true');
    expect(rangesOf(first.api, '/api/metrics/gpu/history')).toEqual(['8h']);
    first.unmount();

    window.localStorage.setItem('kovati.monitor.range', '90d');
    const second = await renderPage('/monitor');
    expect(rangesOf(second.api, '/api/metrics/gpu/history')).toEqual(['1h']);
  });

  // role="radio" promises arrow keys these do not answer to.
  it('offers the ranges as a named group of buttons, not radios', async () => {
    const { container } = await renderPage('/monitor');
    const group = within(container).getByRole('group', { name: 'Time range for all history graphs' });
    expect(within(group).getAllByRole('button').map((b) => b.textContent)).toEqual(['1h', '4h', '8h', '12h', '24h']);
    expect(within(container).queryByRole('radio')).toBeNull();
    expect(within(container).queryByRole('radiogroup')).toBeNull();
  });

  it('draws a graph per metric with a line per GPU', async () => {
    const { container } = await renderPage('/monitor');
    expect(pageText(container)).toMatch(/GPU utilization/);
    expect(pageText(container)).toMatch(/VRAM used/);
    expect(pageText(container)).toMatch(/GPU temperature/);
    expect(pageText(container)).toMatch(/GPU power draw/);
    expect(container.querySelectorAll('.rh svg').length).toBeGreaterThanOrEqual(7);
  });
});

describe('Loadout assistant proposal', () => {
  async function propose(opts) {
    const view = await renderPage('/loadout', opts);
    const box = within(view.container).getByPlaceholderText(/Ask about or change loadouts/);
    await type(box, 'switch to pair a');
    await click(view.api, button(view.container, 'Send'));
    return view;
  }

  it('sends the conversation and shows the proposal with Confirm and Dismiss', async () => {
    const { container, api } = await propose();
    const chat = api.callsTo('/api/assistant/chat', 'POST');
    expect(chat).toHaveLength(1);
    expect(chat[0].body).toEqual({ messages: [{ role: 'user', content: 'switch to pair a' }] });
    expect(pageText(container)).toMatch(/I can switch to inference-pair-a/);
    expect(pageText(container)).toMatch(/Switch to loadout 'inference-pair-a'/);
    expect(button(container, 'Confirm')).toBeTruthy();
    expect(button(container, 'Dismiss')).toBeTruthy();
    // nothing runs until the user decides
    expect(api.callsTo('/api/assistant/confirm')).toHaveLength(0);
    expect(api.callsTo('/activate/inference-pair-a')).toHaveLength(0);
  });

  it('Confirm runs the proposal by id, shows the result and refreshes the loadouts', async () => {
    const { container, api } = await propose();
    const before = api.callsTo('/loadouts', 'GET').length;
    await click(api, button(container, 'Confirm'));
    expect(api.callsTo('/api/assistant/confirm', 'POST').map((c) => c.body)).toEqual([{ id: 'prop-1' }]);
    expect(pageText(container)).toMatch(/✓ Switching to 'inference-pair-a'/);
    expect(within(container).queryByRole('button', { name: 'Confirm' })).toBeNull();
    expect(within(container).queryByRole('button', { name: 'Dismiss' })).toBeNull();
    expect(api.callsTo('/loadouts', 'GET').length).toBeGreaterThan(before);
  });

  it('Dismiss tells the server and does not run anything', async () => {
    const { container, api } = await propose();
    await click(api, button(container, 'Dismiss'));
    expect(api.callsTo('/api/assistant/dismiss', 'POST').map((c) => c.body)).toEqual([{ id: 'prop-1' }]);
    expect(api.callsTo('/api/assistant/confirm')).toHaveLength(0);
    expect(pageText(container)).toMatch(/Dismissed/);
    expect(within(container).queryByRole('button', { name: 'Confirm' })).toBeNull();
  });

  it('a refused Confirm shows the reason and can be tried again', async () => {
    const { container, api } = await propose({
      overrides: { 'POST /api/assistant/confirm': () => reply(409, { detail: 'Not enough free VRAM on GPU 3' }) },
    });
    await click(api, button(container, 'Confirm'));
    expect(pageText(container)).toMatch(/Not enough free VRAM on GPU 3/);
    expect(button(container, 'Confirm')).toBeTruthy();
    expect(pageText(container)).not.toMatch(/✓ Switching/);
  });

  it('shows the assistant backend\'s failure instead of a reply', async () => {
    const view = await renderPage('/loadout', {
      overrides: { 'POST /api/assistant/chat': () => reply(502, { detail: 'Assistant backend unavailable: ConnectError' }) },
    });
    await type(within(view.container).getByPlaceholderText(/Ask about/), 'hello');
    await click(view.api, button(view.container, 'Send'));
    expect(pageText(view.container)).toMatch(/Assistant backend unavailable: ConnectError/);
  });
});

describe('API key creation', () => {
  async function openDialog(opts) {
    const view = await renderPage('/expose', opts);
    await click(view.api, button(view.container, '+ Create New Key'));
    return view;
  }
  const generated = (api) => api.callsTo('/api/keys/generate', 'POST').map((c) => Object.fromEntries(new URLSearchParams(c.query)));

  it.each([
    ['read-only', 'read-only'],
    ['admin', 'admin'],
  ])('sends the chosen scope (%s) with the name', async (_label, scope) => {
    const { container, api } = await openDialog();
    await type(within(container).getByPlaceholderText(/laptop-kasemo/), 'ci-bot');
    await type(within(container).getByRole('combobox'), scope);
    await click(api, button(container, 'Generate Key'));
    expect(generated(api)).toEqual([{ name: 'ci-bot', scope }]);
    // the key is shown once, and the list is read again
    expect(pageText(container)).toMatch(/kov_MockGeneratedKey_0123456789abcdef/);
    expect(api.callsTo('/api/keys', 'GET')).toHaveLength(2);
  });

  it('offers only admin and read-only', async () => {
    const { container } = await openDialog();
    const options = within(container).getAllByRole('option').map((o) => o.value);
    expect(options).toEqual(['admin', 'read-only']);
  });

  it('defaults to read-only, never to admin', async () => {
    const { container, api } = await openDialog();
    expect(within(container).getByRole('combobox').value).toBe('read-only');
    await type(within(container).getByPlaceholderText(/laptop-kasemo/), 'bot');
    await click(api, button(container, 'Generate Key'));
    expect(generated(api)).toEqual([{ name: 'bot', scope: 'read-only' }]);
  });

  it('will not generate a key without a name', async () => {
    const { container, api } = await openDialog();
    expect(button(container, 'Generate Key').disabled).toBe(true);
    await type(within(container).getByPlaceholderText(/laptop-kasemo/), '   ');
    expect(button(container, 'Generate Key').disabled).toBe(true);
    expect(generated(api)).toEqual([]);
  });

  it('reports a refused name and shows no key', async () => {
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const { container, api } = await openDialog({
      overrides: { 'POST /api/keys/generate': () => reply(409, { detail: "Key name 'ci-bot' already exists" }) },
    });
    await type(within(container).getByPlaceholderText(/laptop-kasemo/), 'ci-bot');
    await click(api, button(container, 'Generate Key'));
    expect(within(container).getByRole('alert').textContent)
      .toBe("Failed to create key: Key name 'ci-bot' already exists");
    expect(alert).not.toHaveBeenCalled();
    expect(pageText(container)).not.toMatch(/Save Your Token/);
  });
});

describe('Alert channels test button', () => {
  it('sends one test and reports what each channel did', async () => {
    const { container, api } = await renderPage('/monitor/alerts');
    await click(api, button(container, 'Send test'));
    expect(api.callsTo('/api/alerts/channels/test', 'POST')).toHaveLength(1);
    expect(container.querySelector('.alert-channels-result-list').closest('[role="status"]').textContent)
      .toMatch(/Webhook: delivered/);
    // the channels are read again: the test updates each one's last result
    expect(api.callsTo('/api/alerts/channels', 'GET')).toHaveLength(2);
  });

  it('names a channel whose delivery failed, with the reason', async () => {
    const { container, api } = await renderPage('/monitor/alerts', {
      overrides: {
        'POST /api/alerts/channels/test': () => ({
          results: { webhook: { ok: false, error: 'HTTP 502 from hooks.example.org' }, email: { ok: true } },
        }),
      },
    });
    await click(api, button(container, 'Send test'));
    expect(pageText(container)).toMatch(/Webhook: failed \(HTTP 502 from hooks\.example\.org\)/);
    expect(pageText(container)).toMatch(/Email: delivered/);
  });

  it('shows the server\'s refusal', async () => {
    const { container, api } = await renderPage('/monitor/alerts', {
      overrides: { 'POST /api/alerts/channels/test': () => reply(403, { detail: 'Admin access required' }) },
    });
    await click(api, button(container, 'Send test'));
    expect(within(container).getByRole('alert').textContent).toBe('Test failed: Admin access required');
  });

  it('keeps the result and the last list, marked old, when reading the channels again fails', async () => {
    let fail = false;
    const { container, api } = await renderPage('/monitor/alerts', {
      overrides: {
        'GET /api/alerts/channels': () => (fail ? reply(503, { detail: 'loadout-manager is restarting' }) : d.alertChannels()),
      },
    });
    const panel = () => container.querySelector('.alert-channels-section');
    const oldMark = () => panel().querySelector('.stale-list');
    const results = () => panel().querySelector('.alert-channels-result-list');
    const listed = () => [...panel().querySelectorAll('.alert-channel-name')].map((el) => el.textContent);
    const before = listed();
    expect(before).toHaveLength(2);

    fail = true;
    await click(api, button(container, 'Send test'));
    expect(results().textContent).toMatch(/Webhook: delivered/);
    expect(listed()).toEqual(before);
    expect(oldMark().getAttribute('role')).toBe('status');
    expect(oldMark().textContent).toBe('⚠ Could not reload the alert channels (loadout-manager is restarting). '
      + 'This is the last list received, so it may be out of date.');

    // the next read that works takes the mark away
    fail = false;
    await click(api, button(container, 'Send test'));
    expect(oldMark()).toBeNull();
    expect(listed()).toEqual(before);
  });

  it('says so again when the next read fails too', async () => {
    let fail = false;
    const { container, api } = await renderPage('/monitor/alerts', {
      overrides: {
        'GET /api/alerts/channels': () => (fail ? reply(503, { detail: 'still down' }) : d.alertChannels()),
      },
    });
    fail = true;
    await click(api, button(container, 'Send test'));
    const first = container.querySelector('.stale-list');
    await click(api, button(container, 'Send test'));
    const second = container.querySelector('.stale-list');
    expect(second.textContent).toBe(first.textContent);
    // a new element, so that it is announced again
    expect(second).not.toBe(first);
  });

  it('is disabled when no channel is configured, and says why', async () => {
    const { container, api } = await renderPage('/monitor/alerts', { mode: 'unavailable' });
    const send = button(container, 'Send test');
    expect(send.disabled).toBe(true);
    expect(pageText(container)).toMatch(/Nothing to test: no channel is configured/);
    await click(api, send);
    expect(api.callsTo('/api/alerts/channels/test')).toHaveLength(0);
  });
});

describe('Backups that completed with skipped parts', () => {
  it('says "completed with N skipped" and lists what was skipped (Settings)', async () => {
    const { container } = await renderPage('/settings');
    const backups = container.querySelector('.backups-section');
    const text = pageText(backups);
    // last backup, and the history rows
    expect(text).toMatch(/Last backup:.*2026-11-29 06:00.*12\.3 GiB.*completed with 2 skipped/);
    expect(text).toMatch(/Skipped:langfuse-clickhouse \(container not running\)dify volumes \(not present\)/);
    const rows = [...backups.querySelectorAll('.history-table tbody tr')].map((r) => r.querySelector('.status').textContent);
    expect(rows[0]).toMatch(/^! completed with 2 skipped/);
    expect(rows[1]).toBe('✓ ok');
    expect(rows[2]).toBe('✗ failed');
    // a failed run can be retried; a skipped one is not a failure
    expect(backups.querySelectorAll('.retry-btn')).toHaveLength(1);
    expect(backups.querySelector('.history-table tbody tr.fail')?.textContent).toMatch(/2026-11-27/);
  });

  it('shows the same on the Storage tab', async () => {
    const { container } = await renderPage('/resources?tab=storage');
    expect(pageText(container)).toMatch(/completed with 2 skipped/);
  });
});

describe('Setup wizard', () => {
  const incomplete = { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) };

  it('probes the hardware once, not in a loop', async () => {
    const { api } = await renderPage('/setup', { overrides: incomplete });
    expect(api.callsTo('/api/setup/probe', 'POST')).toHaveLength(1);
    await act(async () => { await new Promise((r) => setTimeout(r, 300)); });
    expect(api.callsTo('/api/setup/probe', 'POST')).toHaveLength(1);
  });

  it('goes on to the profile step with what the probe found', async () => {
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    await click(api, button(container, /Next: Loadout/));
    expect(pageText(container)).toMatch(/Step 2: Recommended Loadout/);
    expect(pageText(container)).toMatch(/4\s*GPUs|4 GPU/);
    expect(api.callsTo('/api/setup/recommend', 'POST')[0].body.gpus).toHaveLength(4);
    expect(api.callsTo('/api/setup/recommend', 'POST')).toHaveLength(1);
    expect(pageText(container)).toMatch(/★ Recommended/);
  });

  it('generates the secrets once and says how many are new', async () => {
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    await click(api, button(container, /Next: Loadout/));
    await click(api, button(container, /Next: Secrets/));
    expect(api.callsTo('/api/setup/generate-secrets', 'POST')).toHaveLength(1);
    expect(pageText(container)).toMatch(/Step 3: Secret Generation/);
    expect(pageText(container)).toMatch(/1 new secrets were generated/);
  });

  it('says the hardware probe failed instead of crashing on the error body', async () => {
    const { container } = await renderPage('/setup', {
      overrides: { ...incomplete, 'POST /api/setup/probe': () => reply(500, { detail: 'Hardware probe failed: NVML Shared Library Not Found' }) },
    });
    expect(pageText(container)).toMatch(/GPU detection failed: Hardware probe failed: NVML Shared Library Not Found/);
  });

  it('does not redirect away after it has been left', async () => {
    const view = await renderPage('/setup', { mode: 'unavailable', wait: false });
    expect(await within(view.container).findByText(/Setup already complete/)).toBeTruthy();
    view.unmount();
    window.location.hash = '#/help';
    await act(async () => { await new Promise((r) => setTimeout(r, 1200)); });
    expect(window.location.hash).toBe('#/help');
  });
});

describe('Tools', () => {
  const card = (container, name) => container.querySelector(`#svc-${name}`);

  it('starts a stopped service from its toggle and reads the list again', async () => {
    // vllm-pair-a starts only while its loadout is the active one (api/services.py _gpu_gate)
    const { container, api } = await renderPage('/tools', { mock: { activeProfile: 'inference-pair-a' } });
    const toggle = card(container, 'vllm-pair-a').querySelector('input[type="checkbox"]');
    expect(toggle.checked).toBe(false);
    await click(api, toggle);
    expect(api.callsTo('/api/services/vllm-pair-a/start', 'POST')).toHaveLength(1);
    expect(pageText(container)).not.toMatch(/Error starting/);
  });

  it('shows the reason when the API refuses (a GPU service outside the active loadout)', async () => {
    // the mock's own 409, as api/services.py words it (inference-4gpu is active)
    const { container, api } = await renderPage('/tools');
    await click(api, card(container, 'vllm-pair-a').querySelector('input[type="checkbox"]'));
    expect(container.querySelector('.tools-error').textContent).toContain(
      'Error starting vllm-pair-a: vllm-pair-a uses GPUs and is only managed through loadouts '
      + '(active profile: inference-4gpu). Activate a loadout that includes it with POST /activate/<profile> '
      + '(inference-pair-a).');
  });

  it('opens a card to show its image, uptime and logs, and no CPU row: the API sends no such figure', async () => {
    const { container, api } = await renderPage('/tools');
    await click(api, card(container, 'vllm-4gpu').querySelector('.service-expand-btn'));
    const text = pageText(card(container, 'vllm-4gpu'));
    expect(text).toMatch(/Image:vllm\/vllm-openai:v0\.11\.0/);
    expect(text).toMatch(/Uptime:2h 0m/);
    expect(text).not.toMatch(/CPU:|Memory:/);
    expect(text).toMatch(/processed batch/);
    expect(api.callsTo('/api/services/vllm-4gpu/logs')[0].query).toBe('?n=100');
  });
});

describe('Expose reads /api/services as the backend sends it', () => {
  it('marks endpoints and MCP servers by their status in the {name: {...}} map', async () => {
    const { container } = await renderPage('/expose');
    const rows = Object.fromEntries([...container.querySelectorAll('.endpoints-table tbody tr')]
      .map((tr) => [tr.querySelector('.service-name').textContent, tr.querySelector('.status-cell').textContent]));
    expect(rows['vllm-4gpu']).toMatch(/running/);
    expect(rows['vllm-pair-a']).toMatch(/stopped/);
    const cards = Object.fromEntries([...container.querySelectorAll('.mcp-card')]
      .map((c) => [c.querySelector('.card-name').textContent, c.querySelector('.toggle-btn').title]));
    expect(cards).toEqual({ 'mcp-filesystem': 'Stop', 'mcp-browser': 'Start', 'mcp-code-exec': 'Start', 'mcp-fetch': 'Start' });
  });
});

describe('Log viewer', () => {
  const open = async (opts) => {
    const view = await renderPage('/monitor/logs', opts);
    return { ...view, filter: within(view.container).getByPlaceholderText('grep: text or /regex/') };
  };

  it('reads {logs: [...]} from the API and follows the stream', async () => {
    const { container, api } = await open();
    expect(api.callsTo('/api/services/loadout-manager/logs')[0].query).toBe('?n=200');
    expect(pageText(container)).toMatch(/Showing 20 of 20 lines/);
    const stream = FakeEventSource.instances.find((s) => s.url.startsWith('/api/services/loadout-manager/logs/stream'));
    expect(stream.url).toBe('/api/services/loadout-manager/logs/stream?tail=200');
    // the stream starts by replaying the tail the load already showed: dropped
    await act(async () => { stream.emit('2026-11-29T10:19:00.000000000Z DEBUG vllm.engine: step 19 processed batch size=8'); });
    expect(pageText(container)).toMatch(/Showing 20 of 20 lines/);
    await act(async () => { stream.emit('2026-11-29T11:00:00.000000000Z INFO a new line'); });
    expect(pageText(container)).toMatch(/Showing 21 of 21 lines/);
    expect(pageText(container)).toMatch(/a new line/);
  });

  describe('stream reconnect', () => {
    const streams = () => FakeEventSource.instances.filter((s) => s.url.startsWith('/api/services/loadout-manager/logs/stream'));
    const advance = async (ms) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
    const replayTail = '2026-11-29T10:19:00.000000000Z DEBUG vllm.engine: step 19 processed batch size=8';

    it('shows live, then "reconnecting" on an error, and reopens after the back-off without repeating lines', async () => {
      const { container } = await open();
      const first = streams()[0];
      await act(async () => { first.open(); });
      expect(pageText(container)).toMatch(/Showing 20 of 20 lines · live/);

      vi.useFakeTimers();
      try {
        await act(async () => { first.fail(); });
        expect(first.closed).toBe(true);                 // the browser's own auto-reconnect is not used
        expect(pageText(container)).toMatch(/Showing 20 of 20 lines · disconnected, reconnecting/);
        await advance(1999);
        expect(streams()).toHaveLength(1);
        await advance(1);
        expect(streams()).toHaveLength(2);               // reopened after 2s
        const second = streams()[1];
        expect(second.url).toBe('/api/services/loadout-manager/logs/stream?tail=200');

        await act(async () => { second.open(); });
        expect(pageText(container)).toMatch(/· live/);
        // the new stream replays the tail (already shown), then goes on with new lines
        await act(async () => { second.emit(replayTail); });
        expect(pageText(container)).toMatch(/Showing 20 of 20 lines/);
        await act(async () => { second.emit('2026-11-29T11:00:00.000000000Z INFO after the reconnect'); });
        expect(pageText(container)).toMatch(/Showing 21 of 21 lines/);
      } finally {
        vi.useRealTimers();
      }
    });

    it('backs off 2s, 4s, 8s while it keeps failing and starts over once connected', async () => {
      await open();
      vi.useFakeTimers();
      try {
        for (const [wait, count] of [[2000, 2], [4000, 3], [8000, 4]]) {
          await act(async () => { streams().at(-1).fail(); });
          await advance(wait - 1);
          expect(streams()).toHaveLength(count - 1);
          await advance(1);
          expect(streams()).toHaveLength(count);
        }
        await act(async () => { streams().at(-1).open(); });
        await act(async () => { streams().at(-1).fail(); });
        await advance(2000);                               // the delay is back to 2s
        expect(streams()).toHaveLength(5);
      } finally {
        vi.useRealTimers();
      }
    });

    it('stops reconnecting when the page is left', async () => {
      const { unmount } = await open();
      vi.useFakeTimers();
      try {
        await act(async () => { streams()[0].fail(); });
        unmount();
        await advance(60000);
        expect(streams()).toHaveLength(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it('keeps the newest 500 lines', async () => {
      const { container } = await open();
      const s = streams()[0];
      await act(async () => {
        for (let i = 0; i < 600; i++) s.emit(`2026-11-29T12:00:00.${String(i).padStart(9, '0')}Z INFO line ${i}`);
      });
      expect(pageText(container)).toMatch(/Showing 500 of 500 lines/);
      expect(pageText(container)).toMatch(/line 599/);
      expect(pageText(container)).not.toMatch(/line 99\b/);
    });
  });

  it('survives a half-typed regular expression', async () => {
    const { container, filter } = await open();
    await type(filter, 'step (1');
    expect(container.querySelector('.shell')).not.toBeNull();
    expect(pageText(container)).toMatch(/Showing 0 of 20 lines/);
    await type(filter, '/step 1[0-9]/');
    expect(pageText(container)).toMatch(/Showing 10 of 20 lines/);
  });

  it('matches typed text literally; only /.../ is a regular expression (#287)', async () => {
    const { container, filter } = await open();
    // Not a regular expression unless written as one: no line contains "step 1[0-9]".
    await type(filter, 'step 1[0-9]');
    expect(pageText(container)).toMatch(/Showing 0 of 20 lines/);
    // A catastrophic pattern is taken literally instead of running against every line.
    await type(filter, '/(a+)+$/');
    expect(container.querySelector('.shell')).not.toBeNull();
    expect(pageText(container)).toMatch(/Showing 0 of 20 lines/);
  });

  it('shows log text as text, never as markup', async () => {
    const hostile = '2026-11-29T10:30:00.000000000Z INFO <img src=x onerror="window.pwned=1"> <b>bold</b>';
    const { container, filter } = await open({
      overrides: { 'GET /api/services/loadout-manager/logs': () => ({ logs: [hostile] }) },
    });
    expect(container.querySelector('.log-content img')).toBeNull();
    expect(container.querySelector('.log-content b')).toBeNull();
    expect(container.querySelector('.log-line').textContent).toContain('<img src=x onerror="window.pwned=1">');
    await type(filter, 'bold');
    expect(container.querySelector('.log-line mark').textContent).toBe('bold');
    expect(container.querySelector('.log-content b')).toBeNull();
  });

  it('filters by level', async () => {
    const { container, api } = await open();
    await click(api, button(container, 'ERROR'));
    expect(pageText(container)).toMatch(/Showing 4 of 20 lines/);
  });

  it('counts a line as an error only for a whole-word level, as the API does', async () => {
    const ts = (s) => `2026-11-29T10:00:0${s}.000000000Z`;
    const lines = [
      `${ts(1)} INFO no errors found`,
      `${ts(2)} worker stats error_count=0`,
      `${ts(3)} ERROR out of memory`,
      `${ts(4)} level=error msg="listen failed"`,
      `${ts(5)} CRITICAL disk full`,
      `${ts(6)} WARNING: 0 errors, 1 warning`,
    ];
    const { container, api } = await open({
      overrides: { 'GET /api/services/loadout-manager/logs': () => ({ logs: lines }) },
    });
    await click(api, button(container, 'ERROR'));
    expect(pageText(container)).toMatch(/Showing 3 of 6 lines/);
    const shown = [...container.querySelectorAll('.log-line')].map((l) => l.textContent);
    expect(shown.join('\n')).not.toMatch(/no errors|error_count|0 errors/);
    await click(api, button(container, 'INFO'));
    expect(pageText(container)).toMatch(/Showing 1 of 6 lines/);
    await click(api, button(container, 'WARN'));
    expect(pageText(container)).toMatch(/Showing 1 of 6 lines/);
    // error_count=0 has no level: only under ALL, colored as debug.
    await click(api, button(container, 'ALL'));
    const plain = [...container.querySelectorAll('.log-line')].find((l) => /error_count/.test(l.textContent));
    expect(plain.className).toContain('level-debug');
  });

  it('says why when the service has no container to read', async () => {
    const { container } = await open({
      overrides: { 'GET /api/services/loadout-manager/logs': () => reply(404, { detail: 'Container loadout-manager not found' }) },
    });
    expect(pageText(container)).toMatch(/Unavailable: loadout-manager logs/);
    expect(pageText(container)).toMatch(/Container loadout-manager not found/);
    expect(FakeEventSource.instances).toHaveLength(0);
  });
});

describe('Voice', () => {
  it('shows speech-to-text as unavailable, not as an error, when the loadout has no whisper (#250)', async () => {
    const reason = "unavailable: not in the active loadout ('inference-pair-b'); switch to one that includes it: inference-4gpu";
    const { container } = await renderPage('/voice', {
      overrides: {
        'GET /api/voice/status': () => ({ whisper: 'unavailable', whisper_reason: reason, piper: 'ready' }),
      },
    });
    const text = pageText(container);
    expect(text).toMatch(/STT: Not in this loadout/);
    expect(text).toMatch(/TTS: Ready/);
    expect(text).toMatch(/Speech-to-text is unavailable for the active loadout/);
    expect(text).toContain(reason);
    expect(text).not.toMatch(/Voice init failed/);
    expect(container.querySelector('.status-badge.unavailable')).not.toBeNull();
    expect(button(container, /Start/).disabled).toBe(true);
  });

  const notReady = (services) => reply(503, { detail: { message: 'Voice services not ready', ...services } });

  it('keeps text-to-speech working when only Whisper is down (#591)', async () => {
    const { container } = await renderPage('/voice', {
      overrides: { 'GET /api/voice/status': () => notReady({ whisper: 'error: unreachable', piper: 'ready' }) },
    });
    const text = pageText(container);
    expect(text).toMatch(/STT: Offline/);
    expect(text).toMatch(/TTS: Ready/);
    expect(text).toMatch(/Speech-to-text is not ready \(unreachable\)/);
    expect(text).not.toMatch(/Voice init failed/);
    expect(button(container, /Start/).disabled).toBe(true);
    expect(container.querySelector('select, textarea')).not.toBeNull();
  });

  it('keeps speech-to-text working when only Piper is down (#591)', async () => {
    const { container, api } = await renderPage('/voice', {
      overrides: { 'GET /api/voice/status': () => notReady({ whisper: 'ready', piper: 'error: unreachable' }) },
    });
    const text = pageText(container);
    expect(text).toMatch(/STT: Ready/);
    expect(text).toMatch(/TTS: Offline/);
    expect([...container.querySelectorAll('[role="status"]')].map((e) => e.textContent))
      .toContain('Text-to-speech is not ready (unreachable)');
    expect(api.callsTo('/api/voice/voices')).toHaveLength(0); // Piper lists them
    expect(button(container, /Start/).disabled).toBe(false);
  });

  it('names only Piper when the loadout has no Whisper and Piper is down (#591)', async () => {
    const { container } = await renderPage('/voice', {
      overrides: {
        'GET /api/voice/status': () => notReady({
          whisper: 'unavailable', whisper_reason: 'unavailable: not in the active loadout', piper: 'error: unreachable',
        }),
      },
    });
    const text = pageText(container);
    expect(text).toMatch(/STT: Not in this loadout/);
    expect(text).toMatch(/Text-to-speech is not ready/);
    expect(text).not.toMatch(/Speech-to-text is not ready/);
  });

  it('a status answer without the services is still an error', async () => {
    const { container } = await renderPage('/voice', {
      overrides: { 'GET /api/voice/status': () => reply(503, { detail: { message: 'no answer' } }) },
    });
    expect(pageText(container)).toMatch(/Voice init failed: Status: 503/);
  });
});

describe('Stack update', () => {
  it('lists the databases it did not recreate', async () => {
    const api = createMockApi();
    const { container } = await renderPage('/settings', { api });
    const button = [...container.querySelectorAll('button')].find((b) => b.textContent === 'Update Images');
    await act(async () => { fireEvent.click(button); });
    await settle(api);
    expect(await confirmIfAsked(api)).toBe('Update images?');
    const banner = container.querySelector('.stack-section .warning-banner');
    expect(banner.textContent).toMatch(/manual update needed/i);
    expect(banner.textContent).toMatch(/postgres holds a database/);
    expect(banner.querySelectorAll('li')).toHaveLength(1);
    expect(pageText(container)).toMatch(/Update complete\./);
  });
});
