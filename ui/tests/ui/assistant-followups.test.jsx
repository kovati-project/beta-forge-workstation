// The loadout assistant: the length limit of a message, reading the config again
// after that failed, what a created config says, and the focus of a proposal.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, buttonState, renderPage, settle } from './helpers.jsx';
import { createMockApi, error, reply } from '../../tools/mock-api/index.js';
import { MAX_MESSAGE_CHARS } from '../../src/utils/loadoutAPI';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const change = async (api, el, value) => {
  await act(async () => { fireEvent.change(el, { target: { value } }); });
  await settle(api);
};
// As a keyboard does: the button has the focus when it is pressed.
const press = async (api, el) => {
  el.focus();
  await click(api, el);
};
const panel = (view) => within(view.container.querySelector('.loadout-assistant'));

// Requests to `path` with `method` wait for release(); held.on turns that on.
function holding(method, path, opts) {
  const api = createMockApi(opts);
  const answerNow = api.fetch;
  const held = { on: true, release: null };
  api.fetch = async (url, init) => {
    if (held.on && (init?.method ?? 'GET') === method && String(url).endsWith(path)) {
      await new Promise((resolve) => { held.release = resolve; });
    }
    return answerNow(url, init);
  };
  held.go = async (settleHeld) => {
    await act(async () => { held.release(); });
    await settle(api, settleHeld);
  };
  return { api, held };
}

describe('Assistant: a message over the length limit', () => {
  const box = (view) => panel(view).getByLabelText('Message to the loadout assistant');
  const send = (view) => panel(view).getByRole('button', { name: 'Send' });
  const chats = (view) => view.api.callsTo('/api/assistant/chat', 'POST');
  const count = (view) => view.container.querySelector('#la-length');
  const tooLong = (view) => panel(view).queryByText(/too long to send/);

  it('says nothing about the length of a short message', async () => {
    const view = await renderPage('/loadout');
    await change(view.api, box(view), 'hello');
    expect(count(view)).toBeNull();
    expect(tooLong(view)).toBeNull();
    expect(box(view).getAttribute('aria-describedby')).toBeNull();
    expect(box(view).getAttribute('aria-invalid')).toBeNull();
  });

  it('counts, before the limit is reached, and still sends at the limit', async () => {
    const view = await renderPage('/loadout');
    await change(view.api, box(view), 'x'.repeat(MAX_MESSAGE_CHARS));
    expect(count(view).textContent).toBe(`${MAX_MESSAGE_CHARS} / ${MAX_MESSAGE_CHARS} characters`);
    expect(box(view).getAttribute('aria-describedby')).toBe('la-length');
    expect(tooLong(view)).toBeNull();
    await click(view.api, send(view));
    expect(chats(view)).toHaveLength(1);
  });

  it('is not sent, by the button or by Enter, and stays in the field', async () => {
    const view = await renderPage('/loadout');
    const text = 'x'.repeat(MAX_MESSAGE_CHARS + 1);
    await change(view.api, box(view), text);
    expect(tooLong(view).textContent).toMatch(`shorten it to ${MAX_MESSAGE_CHARS} characters`);
    expect(tooLong(view).closest('[role="status"]')).not.toBeNull();
    expect(box(view).getAttribute('aria-invalid')).toBe('true');
    expect(send(view).disabled).toBe(true);
    await act(async () => { fireEvent.keyDown(box(view), { key: 'Enter' }); });
    await settle(view.api);
    expect(chats(view)).toHaveLength(0);
    expect(box(view).value).toBe(text);
    await change(view.api, box(view), 'short');
    expect(tooLong(view)).toBeNull();
    expect(send(view).disabled).toBe(false);
  });

  it('counts as the server does: characters, not the spaces around them', async () => {
    const view = await renderPage('/loadout');
    await change(view.api, box(view), `  ${'\u{1F600}'.repeat(MAX_MESSAGE_CHARS)}\n\n`);
    expect(tooLong(view)).toBeNull();
    expect(send(view).disabled).toBe(false);
  });
});

describe('Assistant: the config could not be read', () => {
  const configs = (view) => panel(view).getByRole('button', { name: 'Configs' });
  const retry = (view) => panel(view).queryByRole('button', { name: 'Retry assistant configuration' });
  const broken = () => reply(503, { detail: { message: 'The assistant config file cannot be read' } });

  // The reads fail while `state.failing`; `held` holds them.
  async function open() {
    const state = { failing: true };
    const { api, held } = holding('GET', '/api/assistant/config');
    held.on = false;
    const answerNow = api.fetch;
    api.fetch = async (url, init) => {
      const response = await answerNow(url, init);
      return state.failing && String(url).endsWith('/api/assistant/config')
        ? new Response(JSON.stringify(broken().body), { status: 503 }) : response;
    };
    const view = await renderPage('/loadout', { api });
    return { ...view, state, held };
  }

  it('is offered again, and afterwards the focus is on Configs, which works', async () => {
    const view = await open();
    expect(panel(view).getByRole('alert').textContent).toMatch(/cannot be read/);
    expect(configs(view).disabled).toBe(true);
    view.state.failing = false;
    await press(view.api, retry(view));
    expect(retry(view)).toBeNull();
    expect(panel(view).queryByRole('alert')).toBeNull();
    expect(configs(view).disabled).toBe(false);
    expect(document.activeElement).toBe(configs(view));
    expect(pageText(view.container)).toMatch(/OpenAI-compatible · qwen3\.8-27b/);
  });

  it('keeps Retry and its focus while it reads and when it fails again, and announces that again', async () => {
    const view = await open();
    view.held.on = true;
    const button = retry(view);
    button.focus();
    await act(async () => { fireEvent.click(button); fireEvent.click(button); });
    expect(buttonState(button)).toBe('busy');
    expect(button.textContent).toBe('Retrying…');
    expect(document.activeElement).toBe(button);
    expect(panel(view).queryByRole('alert')).toBeNull();
    await view.held.go();
    expect(view.api.callsTo('/api/assistant/config', 'GET')).toHaveLength(2);
    expect(retry(view)).toBe(button);
    expect(buttonState(button)).toBe('ready');
    expect(document.activeElement).toBe(button);
    expect(panel(view).getByRole('alert').textContent).toMatch(/cannot be read/);
  });

  it('leaves the focus where the user has moved to', async () => {
    const view = await open();
    view.held.on = true;
    view.state.failing = false;
    retry(view).focus();
    await act(async () => { fireEvent.click(retry(view)); });
    const box = panel(view).getByLabelText('Message to the loadout assistant');
    box.focus();
    await view.held.go();
    expect(retry(view)).toBeNull();
    expect(document.activeElement).toBe(box);
  });

  it('stays said after a chat, which works without the config', async () => {
    const view = await open();
    await change(view.api, panel(view).getByLabelText('Message to the loadout assistant'), 'hello');
    await click(view.api, panel(view).getByRole('button', { name: 'Send' }));
    expect(pageText(view.container)).toMatch(/Please confirm/);
    expect(panel(view).getByRole('alert').textContent).toMatch(/cannot be read/);
    expect(retry(view)).not.toBeNull();
  });
});

describe('Assistant config editor: after Create', () => {
  const editor = (view) => within(view.container.querySelector('.la-settings'));
  const field = (view, label) => editor(view).getByLabelText(label);
  const said = (view) => editor(view).queryByText('Saved');

  async function create() {
    const view = await renderPage('/loadout');
    await click(view.api, panel(view).getByRole('button', { name: 'Configs' }));
    await change(view.api, field(view, 'Edit config'), '__new__');
    await change(view.api, field(view, 'Config name'), 'spare');
    await press(view.api, editor(view).getByRole('button', { name: 'Create' }));
    return view;
  }

  it('the rebuilt form says it was saved, in a status region', async () => {
    const view = await create();
    expect(field(view, 'Edit config').value).toBe('spare');
    expect(said(view)).not.toBeNull();
    expect(said(view).getAttribute('role')).toBe('status');
  });

  it('that is not said again when the config is picked later', async () => {
    const view = await create();
    await change(view.api, field(view, 'Edit config'), 'claude');
    expect(said(view)).toBeNull();
    await change(view.api, field(view, 'Edit config'), 'spare');
    expect(said(view)).toBeNull();
  });
});

describe('Assistant: the focus of a proposal', () => {
  async function propose(opts) {
    const { api, held } = holding('POST', opts?.hold ?? '/api/assistant/confirm', opts);
    const view = await renderPage('/loadout', { api });
    await change(api, panel(view).getByLabelText('Message to the loadout assistant'), 'switch to pair a');
    await click(api, panel(view).getByRole('button', { name: 'Send' }));
    const button = (name) => panel(view).queryByRole('button', { name });
    return { ...view, held, button };
  }

  it('Confirm keeps it while it runs, and then it is on the result', async () => {
    const view = await propose();
    const confirm = view.button('Confirm');
    confirm.focus();
    await act(async () => { fireEvent.click(confirm); fireEvent.click(confirm); });
    expect(buttonState(confirm)).toBe('busy');
    expect(document.activeElement).toBe(confirm);
    expect(view.button('Dismiss').disabled).toBe(true);
    expect(pageText(view.container)).toMatch(/Working…/);
    await view.held.go();
    expect(view.api.callsTo('/api/assistant/confirm', 'POST')).toHaveLength(1);
    expect(view.button('Confirm')).toBeNull();
    expect(document.activeElement.textContent).toBe("✓ Switching to 'inference-pair-a'");
  });

  it('a refused Confirm keeps it on Confirm', async () => {
    const view = await propose({
      overrides: { 'POST /api/assistant/confirm': () => reply(409, { detail: { message: 'Not enough free VRAM' } }) },
    });
    const confirm = view.button('Confirm');
    confirm.focus();
    await act(async () => { fireEvent.click(confirm); });
    await view.held.go();
    expect(panel(view).getByRole('alert').textContent).toBe('Not enough free VRAM');
    expect(document.activeElement).toBe(confirm);
    expect(buttonState(confirm)).toBe('ready');
    expect(view.button('Dismiss').disabled).toBe(false);
  });

  it('a Confirm answered after the user moved on leaves the focus there', async () => {
    const view = await propose();
    view.button('Confirm').focus();
    await act(async () => { fireEvent.click(view.button('Confirm')); });
    const box = panel(view).getByLabelText('Message to the loadout assistant');
    box.focus();
    await view.held.go();
    expect(view.button('Confirm')).toBeNull();
    expect(document.activeElement).toBe(box);
  });

  it('Dismiss puts it on the word that replaces the buttons', async () => {
    const view = await propose();
    view.held.on = false;
    await press(view.api, view.button('Dismiss'));
    expect(document.activeElement.textContent).toBe('Dismissed');
  });

  it('a Dismiss without the focus on it does not take the focus', async () => {
    const view = await propose();
    view.held.on = false;
    const box = panel(view).getByLabelText('Message to the loadout assistant');
    box.focus();
    await click(view.api, view.button('Dismiss'));
    expect(document.activeElement).toBe(box);
  });
});

describe('Assistant: a send that failed', () => {
  it('reads the loadouts again: an earlier step may have created one', async () => {
    const api = createMockApi({ overrides: {
      'POST /api/assistant/chat': () => error(502, 'HTTP 500. Already done before that: created loadout "foo".'),
    } });
    const view = await renderPage('/loadout', { api });
    const reads = () => api.callsTo('/loadouts', 'GET').length;
    const before = reads();
    await change(api, panel(view).getByLabelText('Message to the loadout assistant'), 'make foo');
    await click(api, panel(view).getByRole('button', { name: 'Send' }));
    expect(panel(view).getByText(/created loadout "foo"/)).toBeTruthy();
    expect(reads()).toBeGreaterThan(before);
  });
});
