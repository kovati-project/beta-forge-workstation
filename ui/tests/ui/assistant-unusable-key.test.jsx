// A stored assistant key the server cannot send (`api_key_unusable`): the panel and
// the config form say so, and the form removes it. The mock holds such a key for
// the configs named in `unusableKeys`.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { notices, openDialog } from './dialogHelpers.jsx';
import { buttonState, pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi, reply } from '../../tools/mock-api/index.js';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const change = async (api, el, value) => {
  await act(async () => { fireEvent.change(el, { target: { value } }); });
  await settle(api);
};
const field = (view, label) => within(view.container).getByLabelText(label);
const editor = (view) => within(view.container.querySelector('.la-settings'));
const removeButton = (view) => editor(view).queryByRole('button', { name: 'Remove stored key' });
const WARNING = /The stored API key cannot be used and is not sent/;
const PANEL = /The stored API key cannot be used\. Open Configs/;

async function openConfig(name, opts = {}) {
  const view = await renderPage('/loadout', { mock: { unusableKeys: [name] }, ...opts });
  await click(view.api, within(view.container).getByRole('button', { name: 'Configs' }));
  if (name !== 'default') await change(view.api, field(view, 'Edit config'), name);
  return view;
}

// As a keyboard does: the button has the focus when it is pressed.
const press = async (api, el) => {
  el.focus();
  await click(api, el);
};

// The PUT waits for release().
async function openHeld(name, opts = {}) {
  const api = createMockApi({ unusableKeys: [name], ...opts });
  const answerNow = api.fetch;
  let release;
  const gate = new Promise((r) => { release = r; });
  api.fetch = async (url, init) => {
    if (init?.method === 'PUT') await gate;
    return answerNow(url, init);
  };
  const view = await openConfig(name, { api });
  return { ...view, release: async () => { await act(async () => { release(); }); await settle(api); } };
}

describe('Assistant: a stored key that cannot be used', () => {
  it('is named in the panel for the active config until the form, which says more, is open', async () => {
    const view = await renderPage('/loadout', { mock: { unusableKeys: ['default'] } });
    expect(pageText(view.container)).toMatch(PANEL);
    await click(view.api, within(view.container).getByRole('button', { name: 'Configs' }));
    expect(pageText(view.container)).not.toMatch(PANEL);
    expect(pageText(view.container)).toMatch(WARNING);
    expect(removeButton(view)).not.toBeNull();
  });

  it('is named in the panel only while the affected config is the active one', async () => {
    const view = await renderPage('/loadout', { mock: { unusableKeys: ['claude'] } });
    expect(pageText(view.container)).not.toMatch(PANEL);
    await change(view.api, field(view, 'Active config'), 'claude');
    expect(pageText(view.container)).toMatch(PANEL);
    await change(view.api, field(view, 'Active config'), 'default');
    expect(pageText(view.container)).not.toMatch(PANEL);
  });

  it('is described in the form of that config, which does not call it set', async () => {
    const view = await openConfig('claude');
    const text = pageText(view.container);
    expect(text).toMatch(WARNING);
    expect(text).toMatch(/Enter a new key and save, or remove the stored one/);
    expect(text).not.toMatch(/leave empty to keep/);
    expect(within(view.container).queryByLabelText('Clear the stored key')).toBeNull();
    expect(field(view, 'API key').value).toBe('');
    expect(view.container.innerHTML).not.toMatch(/mock-unusable/);
  });

  it('is removed by a request that holds nothing else, and the key field gets the focus', async () => {
    const view = await openConfig('claude');
    await press(view.api, removeButton(view));
    expect(view.api.callsTo('/api/assistant/configs/claude', 'PUT').map((c) => c.body)).toEqual([{ api_key: '' }]);
    expect(pageText(view.container)).not.toMatch(WARNING);
    expect(pageText(view.container)).toMatch(/Stored key removed/);
    expect(removeButton(view)).toBeNull();
    expect(document.activeElement).toBe(field(view, 'API key'));
    expect(field(view, 'Edit config').value).toBe('claude');
    expect(field(view, 'Model').value).toBe('claude-sonnet-5-5');
    expect(field(view, 'Base URL').value).toBe('https://api.anthropic.com');
  });

  it('can be removed without losing what was typed in the form', async () => {
    const view = await openConfig('claude');
    await change(view.api, field(view, 'Model'), 'typed-model');
    await change(view.api, field(view, 'API key'), 'sk-typed');
    await press(view.api, removeButton(view));
    expect(field(view, 'Model').value).toBe('typed-model');
    expect(field(view, 'API key').value).toBe('sk-typed');
  });

  it('stays after a save that changes the provider and brings no key', async () => {
    const view = await openConfig('claude');
    await change(view.api, field(view, 'Provider'), 'openai');
    await click(view.api, editor(view).getByRole('button', { name: 'Save' }));
    expect(pageText(view.container)).toMatch(/Saved/);
    expect(pageText(view.container)).toMatch(WARNING);
  });

  it('is why a Test of a Bedrock config says it has no key to use', async () => {
    const view = await openConfig('bedrock');
    await click(view.api, editor(view).getByRole('button', { name: 'Test' }));
    expect(editor(view).getByRole('alert').textContent).toBe('The stored API key cannot be used; enter it again.');
  });

  it('a new key saved over it ends the warning', async () => {
    const view = await openConfig('claude');
    await change(view.api, field(view, 'API key'), 'sk-ant-new');
    await click(view.api, editor(view).getByRole('button', { name: 'Save' }));
    expect(pageText(view.container)).not.toMatch(WARNING);
    expect(pageText(view.container)).toMatch(/API key \(set — leave empty to keep\)/);
  });

  it('shows the removal as busy, holds the other buttons and sends it once', async () => {
    const view = await openHeld('claude');
    const remove = removeButton(view);
    remove.focus();
    await act(async () => { fireEvent.click(remove); fireEvent.click(remove); });
    expect(buttonState(remove)).toBe('busy');
    expect(document.activeElement).toBe(remove);
    for (const name of ['Delete', 'Test', 'Save']) {
      expect(buttonState(editor(view).getByRole('button', { name }))).toBe('disabled');
    }
    await view.release();
    expect(view.api.callsTo('/api/assistant/configs/claude', 'PUT')).toHaveLength(1);
    expect(buttonState(editor(view).getByRole('button', { name: 'Save' }))).toBe('ready');
  });

  it('leaves the focus where the user has moved to', async () => {
    const view = await openHeld('claude');
    removeButton(view).focus();
    await act(async () => { fireEvent.click(removeButton(view)); });
    field(view, 'Model').focus();
    await view.release();
    expect(removeButton(view)).toBeNull();
    expect(document.activeElement).toBe(field(view, 'Model'));
  });

  it('keeps the warning, the button and the focus when the removal is refused', async () => {
    const view = await openConfig('claude', {
      overrides: { 'PUT /api/assistant/configs/claude': () => reply(503, { detail: { message: 'The config file cannot be written' } }) },
    });
    const remove = removeButton(view);
    await press(view.api, remove);
    expect(editor(view).getByRole('alert').textContent).toMatch(/cannot be written/);
    expect(pageText(view.container)).toMatch(WARNING);
    expect(pageText(view.container)).not.toMatch(/Stored key removed/);
    expect(buttonState(remove)).toBe('ready');
    expect(document.activeElement).toBe(remove);
  });

  it('drops the earlier refusal while a second try runs, so that it is announced again', async () => {
    const view = await openHeld('claude', {
      overrides: { 'PUT /api/assistant/configs/claude': () => reply(503, { detail: { message: 'The config file cannot be written' } }) },
    });
    await act(async () => { fireEvent.click(removeButton(view)); });
    await view.release();
    expect(editor(view).getByRole('alert').textContent).toMatch(/cannot be written/);
    // the gate is open now: hold the second try here
    const answerNow = window.fetch;
    let release;
    const gate = new Promise((r) => { release = r; });
    window.fetch = async (url, init) => { await gate; return answerNow(url, init); };
    globalThis.fetch = window.fetch;
    await act(async () => { fireEvent.click(removeButton(view)); });
    expect(editor(view).queryByRole('alert')).toBeNull();
    await act(async () => { release(); });
    await settle(view.api);
    expect(editor(view).getByRole('alert').textContent).toMatch(/cannot be written/);
  });

  it('reports a removal that fails after the page was left', async () => {
    const view = await openHeld('claude', {
      overrides: { 'PUT /api/assistant/configs/claude': () => reply(503, { detail: { message: 'The config file cannot be written' } }) },
    });
    await act(async () => { fireEvent.click(removeButton(view)); });
    await act(async () => { window.location.hash = '#/help'; });
    await settle(view.api, { held: 0 });
    expect(view.container.querySelector('.la-settings')).toBeNull();     // the page is left
    await view.release();
    expect(notices()).toContain(
      'Error removing the stored key of assistant config "claude": The config file cannot be written');
  });

  it('is offered for removal when the config uses AWS credentials, without asking for a key', async () => {
    const view = await openConfig('bedrock');
    await change(view.api, field(view, 'Authentication'), 'aws');
    await click(view.api, editor(view).getByRole('button', { name: 'Save' }));
    expect(pageText(view.container)).toMatch(/You can remove it\./);
    expect(pageText(view.container)).not.toMatch(/Enter a new key/);
    await press(view.api, removeButton(view));
    expect(pageText(view.container)).not.toMatch(WARNING);
    expect(document.activeElement).toBe(field(view, 'Authentication'));
    expect(field(view, 'Authentication').value).toBe('aws');
    expect(field(view, 'Region').value).toBe('us-east-1');
  });

  it('is not named in the panel of an AWS config, which uses no key', async () => {
    const view = await renderPage('/loadout', {
      overrides: { 'GET /api/assistant/config': () => ({
        name: 'default', provider: 'bedrock', region: 'us-east-1', auth: 'aws', endpoint: 'x', model: 'm',
        api_key_set: false, api_key_unusable: true, hosted: true, runs_on: 'auto', timeout_s: 120,
        self: { service: null, reason: 'hosted' }, can_switch: true, switch_refusal: null,
        managed_services: [], providers: ['openai', 'anthropic', 'bedrock'], configs: [],
      }) },
    });
    expect(pageText(view.container)).toMatch(/Amazon Bedrock/);
    expect(pageText(view.container)).not.toMatch(PANEL);
  });

  it('is named in the Delete question', async () => {
    const view = await openConfig('claude');
    await click(view.api, editor(view).getByRole('button', { name: 'Delete' }));
    expect(openDialog().textContent).toMatch(/and its stored API key,/);
  });

  it('is not mentioned for configs with a working key or none', async () => {
    const view = await openConfig('claude', { mock: {} });
    for (const name of ['claude', 'default', 'bedrock']) {
      await change(view.api, field(view, 'Edit config'), name);
      expect(pageText(view.container)).not.toMatch(/cannot be used/);
      expect(removeButton(view)).toBeNull();
    }
  });
});
