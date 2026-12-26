// The backend refuses a second action on a service while one runs (409, from
// another tab or client, or Operations > Restart). Each place that starts or
// stops a service, or updates the stack, shows what it said as "Busy:", not as a
// failure, and frees its control again.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import { buttonState, renderPage, settle, pageText } from './helpers.jsx';
import { answer, confirmIfAsked } from './dialogHelpers.jsx';

const busy = (name) => `${name} is busy: a restart is in progress. Try again when it has finished.`;
// the shape every error answer of the API has (api/errors.py)
const refuse = (name) => () => reply(409, { detail: { message: busy(name) } });

const row = (status) => ({
  status, status_detail: null, port: null, image: 'img:1', uptime_seconds: 0,
  compose_file: 'compose.x.yml', gpus: [], log_only_reason: null, disabled_reason: null,
});
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe('a 409 "busy" from the backend', () => {
  it('is shown on the Tools page', async () => {
    const { container, api } = await renderPage('/tools', {
      overrides: {
        'GET /api/services': () => ({ searxng: row('stopped') }),
        'POST /api/services/searxng/start': refuse('searxng'),
      },
    });
    const toggle = () => container.querySelector('#svc-searxng input[type="checkbox"]');
    await click(api, toggle());
    expect(container.querySelector('.tools-busy[role="status"] .busy-message').textContent)
      .toBe(`Busy: ${busy('searxng')}`);
    expect(container.querySelector('.tools-error')).toBeNull();
    expect(toggle().checked).toBe(false);
    expect(toggle().disabled).toBe(false);
  });

  it('is shown on the Expose page', async () => {
    const { container, api } = await renderPage('/expose', {
      overrides: {
        'GET /api/services': () => ({ 'mcp-fetch': row('running') }),
        'POST /api/services/mcp-fetch/stop': refuse('mcp-fetch'),
      },
    });
    const button = () => within(container).getByRole('button', { name: 'mcp-fetch running' });
    await click(api, button());
    await answer(api, 'Stop');
    expect(document.querySelector('.notice-warning .notice-text').textContent).toBe(`Busy: ${busy('mcp-fetch')}`);
    expect(document.querySelector('.notice-error')).toBeNull();
    expect(button().disabled).toBe(false);
  });

  it('is shown on the Models tab, and no start follows the refused stop', async () => {
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: { 'POST /api/services/vllm-pair-a/stop': refuse('vllm-pair-a') },
    });
    await click(api, container.querySelector('.restart-btn'));
    await confirmIfAsked(api);
    await settle(api);
    expect(container.querySelector('.busy-message[role="status"]').textContent).toBe(`Busy: ${busy('vllm-pair-a')}`);
    expect(pageText(container)).not.toContain('Restart of vllm-pair-a failed');
    expect(api.callsTo('/api/services/vllm-pair-a/start', 'POST')).toHaveLength(0);
    expect(buttonState(container.querySelector('.restart-btn'))).toBe('ready');
  });
});

// A start that waits for its database answers as a stream, whose last event
// carries the refusal.
const streamed = (detail) => () => new Response(
  `data: Waiting…\n\nevent: result\ndata: ${JSON.stringify({ status: 409, detail })}\n\n`,
  { headers: { 'Content-Type': 'text/event-stream' } },
);

// The mock API, except that a POST to `path` answers with `response`.
const answering = (path, response, overrides) => {
  const mock = createMockApi({ overrides });
  return {
    get calls() { return mock.calls; },
    get inflight() { return mock.inflight; },
    fetch: async (url, init) => (init?.method === 'POST' && String(url) === path ? response() : mock.fetch(url, init)),
  };
};

describe('a "busy" result of a streamed start', () => {
  const detail = { message: 'wait your turn', code: 'busy' };

  it('is shown on the Tools page like a plain one', async () => {
    const api = answering('/api/services/searxng/start', streamed(detail),
      { 'GET /api/services': () => ({ searxng: row('stopped') }) });
    const { container } = await renderPage('/tools', { api });
    await click(api, container.querySelector('#svc-searxng input[type="checkbox"]'));
    expect(container.querySelector('.tools-busy .busy-message').textContent).toBe('Busy: searxng: wait your turn');
    expect(container.querySelector('.tools-error')).toBeNull();
  });

  it('on the Models tab also says that the stop went through', async () => {
    const api = answering('/api/services/vllm-pair-a/start',
      streamed({ message: busy('vllm-pair-a'), code: 'busy' }),
      { 'POST /api/services/vllm-pair-a/stop': () => ({ status: 'stopped' }) });
    const { container } = await renderPage('/resources?tab=models', { api });
    await click(api, container.querySelector('.restart-btn'));
    await confirmIfAsked(api);
    // the restart waits a second between the stop and the start
    await act(async () => { await new Promise((r) => setTimeout(r, 1100)); });
    await settle(api);
    expect(container.querySelector('.busy-message').textContent)
      .toBe(`Busy: ${busy('vllm-pair-a')} This restart stopped vllm-pair-a but did not start it.`);
  });
});

const LOCKED = 'A stack update or rollback is already running; try again when it finishes';
// what a request that lost the race for the lock gets, as its whole stream
const RACE = 'ERROR: a stack update or rollback is already running; try again when it finishes';
const sse = (line) => () => new Response(`data: ${line}\n\n`, { headers: { 'Content-Type': 'text/event-stream' } });
const refusedUpdate = [
  ['the 409', () => reply(409, { detail: { message: LOCKED, code: 'busy' } }), `Busy: ${LOCKED}`],
  ['a 409 without a code', () => reply(409, { detail: { message: LOCKED } }), `Busy: ${LOCKED}`],
  ['the line of its stream', null, 'Busy: a stack update or rollback is already running; try again when it finishes'],
];

describe.each(refusedUpdate)('Update Images refused with %s', (_, plain, text) => {
  const update = async (route, open) => {
    const api = plain
      ? createMockApi({ overrides: { 'POST /api/stack/update': plain } })
      : answering('/api/stack/update', sse(RACE));
    const view = await renderPage(route, { api });
    if (open) await click(api, within(view.container).getByRole('tab', { name: open }));
    await click(api, within(view.container).getByRole('button', { name: 'Update Images' }));
    await answer(api, 'Update Images');
    return view;
  };

  it('is not a failure in Settings', async () => {
    const { container } = await update('/settings');
    expect(container.querySelector('.stack-section .warning-banner').textContent).toBe(text);
    expect(container.querySelector('.stack-section .error-banner')).toBeNull();
  });

  it('is not a failure in Operations', async () => {
    const { container } = await update('/operations', 'Maintenance');
    expect(container.querySelector('.notice-banner.warn').textContent).toBe(text);
    expect(container.querySelector('.error-banner')).toBeNull();
  });
});
