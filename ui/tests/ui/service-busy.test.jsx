// The backend refuses a second action on a service while one runs (409, from
// another tab or client, or Operations > Restart). Each place that starts or
// stops a service shows what it said and frees its control again.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { reply } from '../../tools/mock-api/index.js';
import { renderPage, settle, pageText } from './helpers.jsx';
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
    expect(within(container).getByRole('alert').textContent)
      .toContain(`Error starting searxng: ${busy('searxng')}`);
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
    expect(document.body.textContent).toContain(`Failed to stop mcp-fetch: ${busy('mcp-fetch')}`);
    expect(button().disabled).toBe(false);
  });

  it('is shown on the Models tab, and no start follows the refused stop', async () => {
    const { container, api } = await renderPage('/resources?tab=models', {
      overrides: { 'POST /api/services/vllm-pair-a/stop': refuse('vllm-pair-a') },
    });
    await click(api, container.querySelector('.restart-btn'));
    await confirmIfAsked(api);
    await settle(api);
    expect(pageText(container))
      .toContain(`Restart of vllm-pair-a failed: stop failed: ${busy('vllm-pair-a')}`);
    expect(api.callsTo('/api/services/vllm-pair-a/start', 'POST')).toHaveLength(0);
    expect(container.querySelector('.restart-btn').disabled).toBe(false);
  });
});
