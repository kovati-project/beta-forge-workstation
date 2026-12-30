// Stopping, switching and updating the stack when the API refuses or does not
// answer: the page says why, claims no success and lets the action be tried again.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buttonState, pageText, renderPage, settle } from './helpers.jsx';
import { answer, notices } from './dialogHelpers.jsx';
import { error, sse } from '../../tools/mock-api/index.js';

const click = async (api, el, opts) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api, opts);
};
// An answer the test gives later: the request stays in flight until release().
function gate() {
  let release;
  const promise = new Promise((resolve) => { release = resolve; });
  return { handler: () => promise, release };
}
// The request never gets an answer from the server.
const lost = () => { throw new TypeError('Failed to fetch'); };
const answerHeld = async (api, held, value) => {
  await act(async () => { held.release(value); });
  await settle(api);
};

describe('Stop All', () => {
  async function stopAll(handler, opts) {
    const view = await renderPage('/dashboard', { overrides: { 'POST /stop': handler } });
    const button = () => within(view.container).getByRole('button', { name: /Stop All|Stopping…/ });
    await click(view.api, button());
    await act(async () => {
      fireEvent.click(within(within(document.body).getByRole('dialog')).getByRole('button', { name: 'Stop all' }));
    });
    await settle(view.api, opts);
    return { ...view, button };
  }

  it('is busy while the request runs, then says why the server failed and can be used again', async () => {
    const held = gate();
    const { api, button } = await stopAll(held.handler, { held: 1 });
    expect(button().textContent).toBe('Stopping…');
    expect(buttonState(button())).toBe('busy');

    await answerHeld(api, held, error(500, 'docker compose down failed for compose.inference.yml'));
    expect(notices()).toEqual(['Failed to stop services: docker compose down failed for compose.inference.yml']);
    expect(document.querySelector('.notice-error')).not.toBeNull();
    expect(button().textContent).toBe('Stop All');
    expect(buttonState(button())).toBe('ready');
  });

  it('says so when the connection is lost', async () => {
    const { button } = await stopAll(lost);
    expect(notices()).toEqual(['Not confirmed, stopping the services: no answer came (Failed to fetch). It may or may not have been done.']);
    expect(button().textContent).toBe('Stop All');
    expect(buttonState(button())).toBe('ready');
  });
});

describe('Activate a loadout', () => {
  it('blocks a second switch while asking, and a lost connection starts no switch', async () => {
    const held = gate();
    const { container, api } = await renderPage('/loadout', {
      overrides: {
        'POST /activate/my-coder-pair': async () => { await held.handler(); lost(); },
      },
    });
    const activate = (name) => within([...container.querySelectorAll('.profile-card')]
      .find((c) => c.querySelector('.profile-name')?.textContent.startsWith(name)))
      .getByRole('button', { name: 'Activate' });
    expect(buttonState(activate('my-coder-pair'))).toBe('ready');

    await click(api, activate('my-coder-pair'));
    await act(async () => {
      fireEvent.click(within(within(document.body).getByRole('dialog')).getByRole('button', { name: 'Switch' }));
    });
    await settle(api, { held: 1 });
    expect(buttonState(activate('my-coder-pair'))).toBe('busy');

    await answerHeld(api, held);
    expect(notices()).toEqual(['Not confirmed, activating loadout "my-coder-pair": no answer came (Failed to fetch). It may or may not have been done.']);
    expect(pageText(container)).not.toMatch(/SWITCHING/);
    expect(buttonState(activate('my-coder-pair'))).toBe('ready');
  });
});

describe('Expose > MCP servers: Test', () => {
  it('shows why one server failed on its own card, and Test can be used again', async () => {
    const held = gate();
    const { container, api } = await renderPage('/expose', { overrides: { 'POST /api/mcp/test': held.handler } });
    const card = (name) => [...container.querySelectorAll('.mcp-card')]
      .find((c) => c.querySelector('.card-name').textContent === name);
    const testButtons = () => [...container.querySelectorAll('.mcp-card button')]
      .filter((b) => /^Test(ing…)?$/.test(b.textContent));

    await click(api, within(card('mcp-fetch')).getByRole('button', { name: 'Test' }), { held: 1 });
    // The running one is busy and keeps the focus; the others wait.
    expect(testButtons().map(buttonState)).toEqual(['disabled', 'disabled', 'disabled', 'busy']);

    await answerHeld(api, held, error(502, 'HTTP 401: the server rejected MCP_FETCH_TOKEN'));
    expect(card('mcp-fetch').querySelector('.test-result.error').textContent)
      .toBe('✗ HTTP 401: the server rejected MCP_FETCH_TOKEN');
    expect(container.querySelectorAll('.test-result')).toHaveLength(1);
    expect(testButtons().map(buttonState)).toEqual(['ready', 'ready', 'ready', 'ready']);
  });
});

describe('Settings > Stack: Update Images that does not complete', () => {
  it.each([
    ['ends with failures',
      () => sse(['Pulling images...', 'Update finished with 1 error: grafana']),
      'Update finished with 1 error: grafana'],
    ['breaks off part way',
      () => sse(['Pulling images...', 'ERROR: no space left on device']),
      'Update did not finish: ERROR: no space left on device'],
    ['ends with no line at all', () => sse([]), 'Update failed: the stream ended without a result'],
    ['is refused with an error', () => error(500, 'compose file is invalid'), 'Update failed: compose file is invalid'],
  ])('an update that %s is an alert, not "Update complete"', async (_, handler, message) => {
    const { container, api } = await renderPage('/settings', { overrides: { 'POST /api/stack/update': handler } });
    const section = () => container.querySelector('.stack-section');
    await click(api, within(section()).getByRole('button', { name: 'Update Images' }));
    await answer(api, 'Update Images');

    expect(within(section()).getByRole('alert').textContent).toBe(message);
    expect(within(section()).queryAllByRole('status').map((s) => s.textContent).join('')).toBe('');
    expect(buttonState(within(section()).getByRole('button', { name: 'Update Images' }))).toBe('ready');
  });
});
