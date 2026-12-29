// Follow-ups to #554: what appears after an action or a change arrives in a
// role="status" region that was already there; a failure is an alert; what only
// stands where the data would be has no role.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { reply } from '../../tools/mock-api/index.js';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked } from './dialogHelpers.jsx';

afterEach(() => { vi.useRealTimers(); });

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const later = async (api, ms) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  await settle(api);
};
const button = (root, name) => within(root).getByRole('button', { name });
const emptyStatuses = (root) => [...root.querySelectorAll('.live-empty[role="status"]')];
const fail = (message) => reply(500, { detail: { message } });
const row = (status) => ({
  status, status_detail: null, port: null, image: 'img:1', uptime_seconds: 0,
  compose_file: 'compose.storage.yml', gpus: [], log_only_reason: null, disabled_reason: null,
});
// Answers `ok` until `state.down`.
const flaky = (state, ok) => () => (state.down ? fail('gone away') : ok());

describe('outcomes of an action', () => {
  it('Alert channels: the test results', async () => {
    const { container, api } = await renderPage('/monitor/alerts');
    const section = container.querySelector('.alert-channels-section');
    // the last one: the one above the list is for a list that could not be read again
    const region = emptyStatuses(section).at(-1);
    expect(region?.textContent).toBe('');
    await click(api, button(section, 'Send test'));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toMatch(/Webhook: delivered/);
    expect(section.querySelector('.alert-channels-result-list').getAttribute('role')).toBeNull();
  });

  const assistant = async (answerTest) => {
    const overrides = {};
    const view = await renderPage('/loadout', { overrides });
    await click(view.api, button(view.container, 'Configs'));
    const form = view.container.querySelector('.la-form');
    // the mock takes the path as sent, so the config's name is needed
    const name = view.container.querySelector('select[aria-label="Edit config"]').value;
    overrides[`POST /api/assistant/configs/${encodeURIComponent(name)}/test`] = answerTest;
    const [region] = emptyStatuses(form);
    expect(region?.textContent).toBe('');
    await click(view.api, button(form, 'Test'));
    return { form, region };
  };

  it('Assistant settings: the note of a test', async () => {
    const { form, region } = await assistant(() => ({ ok: true, models: ['fake-model'] }));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toBe('OK \u2014 models: fake-model');
    expect(region.className).toBe('la-muted la-note');
    expect(form.querySelector('[role="alert"]')).toBeNull();
  });

  it.each([
    ['a failed test', () => ({ ok: false, error: 'no answer' })],
    ['a failed request', () => fail('no answer')],
  ])('Assistant settings: %s is an alert, not a status', async (_, answerTest) => {
    const { form, region } = await assistant(answerTest);
    expect(form.querySelector('.la-note[role="alert"]').textContent).toBe('no answer');
    expect(region.textContent).toBe('');
  });

  const restartModel = async (answerStop) => {
    const view = await renderPage('/resources?tab=models', {
      overrides: { 'POST /api/services/vllm-pair-a/stop': answerStop },
    });
    const section = view.container.querySelector('.vllm-section');
    // the second: the first is for a failed list refresh, the third for a Load
    const region = emptyStatuses(section)[1];
    expect(region?.textContent).toBe('');
    await click(view.api, view.container.querySelector('.restart-btn'));
    await confirmIfAsked(view.api);
    return { section, region };
  };

  it('Models: a refused restart is said in the region that was there', async () => {
    const { section, region } = await restartModel(
      () => reply(409, { detail: { message: 'wait your turn', code: 'busy' } }));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toMatch(/^Busy: .*wait your turn$/);
    expect(region.className).toBe('busy-message');
    expect(section.querySelector('[role="alert"]')).toBeNull();
  });

  it('Models: a failed restart is an alert', async () => {
    const { section, region } = await restartModel(() => fail('broken'));
    expect(section.querySelector('.error-message[role="alert"]').textContent)
      .toBe('Restart of vllm-pair-a failed: stop failed: broken');
    expect(region.textContent).toBe('');
  });

  const toggle = async (answerStart) => {
    const view = await renderPage('/tools', {
      overrides: {
        'GET /api/services': () => ({ searxng: row('stopped') }),
        'POST /api/services/searxng/start': answerStart,
      },
    });
    const page = view.container.querySelector('.tools-page');
    // the page's own region, not a card's
    const region = [...page.children].find((el) => el.matches('.live-empty[role="status"]:not(.tools-notice)')
      && el.nextElementSibling?.className === 'tools-groups');
    expect(region?.textContent).toBe('');
    await click(view.api, view.container.querySelector('#svc-searxng input[type="checkbox"]'));
    return { page, region };
  };

  it('Tools: a refused start is said in the region that was there', async () => {
    const { page, region } = await toggle(() => reply(409, { detail: { message: 'wait your turn', code: 'busy' } }));
    expect(region.isConnected).toBe(true);
    expect(region.className).toBe('tools-busy');
    expect(region.querySelector('.busy-message').textContent).toMatch(/^Busy: .*wait your turn$/);
    expect(page.querySelector('[role="alert"]')).toBeNull();
  });

  it('Tools: a failed start is an alert', async () => {
    const { page, region } = await toggle(() => fail('broken'));
    expect(page.querySelector('.tools-error[role="alert"]').textContent).toContain('broken');
    expect(region.textContent).toBe('');
  });

  it('Platform setup: a failed wizard reset is an alert', async () => {
    const { container, api } = await renderPage('/settings', {
      overrides: { 'DELETE /api/setup/completion-flag': () => fail('read only') },
    });
    const section = container.querySelector('.platform-section');
    await click(api, section.querySelector('.rerun-wizard-btn'));
    await confirmIfAsked(api);
    expect(section.querySelector('.unavailable[role="alert"]').textContent).toContain('wizard reset');
  });
});

describe('changes a poll finds', () => {
  it('Tools: the service list going stale', async () => {
    fakePollTimers();
    const state = { down: false };
    const { container, api } = await renderPage('/tools', {
      overrides: { 'GET /api/services': flaky(state, () => ({ searxng: row('running') })) },
    });
    const region = container.querySelector('.tools-page > [role="status"]');
    expect(region?.textContent).toBe('');
    state.down = true;
    await later(api, 10000);
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toMatch(/Unavailable: services.*gone away/);
    expect(region.className).toBe('tools-notice');
    expect(region.querySelector('[role]')).toBeNull();
  });

  it('Dashboard: the metrics poll failing is said once, by the metrics box', async () => {
    fakePollTimers();
    const state = { down: false };
    const { container, api } = await renderPage('/', {
      overrides: {
        'GET /api/metrics/system': flaky(state, () => ({ cpu_load_pct: 1 })),
        'GET /api/activity': flaky(state, () => ({ events: [] })),
      },
    });
    const region = container.querySelector('.system-metrics [role="status"]');
    expect(region?.textContent).toBe('');
    state.down = true;
    await later(api, 30000);
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toMatch(/API error: gone away/);
    expect(region.className).toBe('error-state');
    const feed = container.querySelector('.activity-error');
    expect(feed.textContent).toMatch(/API error: gone away/);
    expect(feed.closest('[role="status"], [aria-live]')).toBeNull();
  });

  it.each([
    ['/expose', '.openai-section', /endpoint status/],
  ])('%s %s: the status going stale', async (route, selector, what) => {
    fakePollTimers();
    const state = { down: false };
    const { container, api } = await renderPage(route, {
      overrides: { 'GET /api/services': flaky(state, () => ({ 'mcp-fetch': row('running') })) },
    });
    const [region] = emptyStatuses(container.querySelector(selector));
    expect(region?.textContent).toBe('');
    state.down = true;
    await later(api, 10000);
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toMatch(what);
    expect(region.textContent).toMatch(/gone away/);
  });
});

describe('a placeholder for data that is not there', () => {
  it('has no role', async () => {
    const { container } = await renderPage('/resources?tab=checkpoints');
    expect(container.querySelector('.checkpoints-tab .unavailable').getAttribute('role')).toBeNull();
  });
});
