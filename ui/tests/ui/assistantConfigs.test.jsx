// The loadout assistant's saved configs and providers (#249), against the shared
// mock API (tools/mock-api/assistant.js keeps the configs in the mock instance,
// so a create or activate here is visible to the next request).
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buttonState, pageText, renderPage, settle } from './helpers.jsx';
import { answer } from './dialogHelpers.jsx';
import { createMockApi, reply } from '../../tools/mock-api/index.js';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const change = async (api, el, value) => {
  await act(async () => { fireEvent.change(el, { target: { value } }); });
  await settle(api);
};
const button = (container, name) => within(container).getByRole('button', { name });
const field = (container, label) => within(container).getByLabelText(label);
const maybeField = (container, label) => within(container).queryByLabelText(label);

async function openConfigs(opts) {
  const view = await renderPage('/loadout', opts);
  await click(view.api, button(view.container, 'Configs'));
  return view;
}
const pick = (view, name) => change(view.api, field(view.container, 'Edit config'), name);
// The loadout cards have Delete buttons too: look only inside the config editor.
const editor = (container) => within(container.querySelector('.la-settings'));
const calls = (api, path, method) => api.callsTo(path, method).map((c) => c.body);

describe('Assistant header and config picker', () => {
  it('shows the active config, its provider and endpoint, and that it cannot switch', async () => {
    const { container } = await renderPage('/loadout');
    const text = pageText(container);
    expect(text).toMatch(/OpenAI-compatible · qwen3\.8-27b @ http:\/\/vllm-4gpu:8000\/v1/);
    expect(text).toMatch(/edit-only \(runs on vllm-4gpu\)/);
    expect(text).not.toMatch(/Hosted providers receive/);
    const picker = field(container, 'Active config');
    expect([...picker.options].map((o) => o.value)).toEqual(['bedrock', 'claude', 'default']);
    expect(picker.value).toBe('default');
  });

  it('activating a hosted config switches the header, allows switch proposals and shows the data notice', async () => {
    const { container, api } = await renderPage('/loadout');
    await change(api, field(container, 'Active config'), 'claude');
    expect(api.callsTo('/api/assistant/configs/claude/activate', 'POST')).toHaveLength(1);
    const text = pageText(container);
    expect(text).toMatch(/Anthropic API · claude-sonnet-5-5 @ https:\/\/api\.anthropic\.com/);
    expect(text).toMatch(/can propose switches \(you confirm\)/);
    expect(text).toMatch(/Hosted providers receive your messages and what the assistant.s tools return: loadout names, descriptions, services and GPU status\. Never secrets or logs\./);
    expect(field(container, 'Active config').value).toBe('claude');
  });

  it('shows a Bedrock config by its derived endpoint, not a URL', async () => {
    const { container, api } = await renderPage('/loadout');
    await change(api, field(container, 'Active config'), 'bedrock');
    expect(pageText(container)).toMatch(/Amazon Bedrock · us\.anthropic\.claude-sonnet-5-5-v1:0 @ bedrock-runtime\.us-east-1\.amazonaws\.com/);
  });

  it('shows the server\'s reason when activation fails and keeps the old config', async () => {
    const { container, api } = await renderPage('/loadout', {
      overrides: { 'POST /api/assistant/configs/claude/activate': () => reply(404, { detail: "No saved config named 'claude'" }) },
    });
    await change(api, field(container, 'Active config'), 'claude');
    expect(pageText(container)).toMatch(/No saved config named 'claude'/);
    expect(pageText(container)).toMatch(/OpenAI-compatible · qwen3\.8-27b/);
  });

  it('has no picker while there is only one config', async () => {
    const { container } = await renderPage('/loadout', {
      overrides: { 'GET /api/assistant/config': () => ({
        name: 'default', provider: 'openai', base_url: 'http://vllm-4gpu:8000/v1', endpoint: 'http://vllm-4gpu:8000/v1',
        model: '', api_key_set: false, hosted: false, runs_on: 'auto', timeout_s: 120,
        self: { service: null, reason: 'external' }, can_switch: true, switch_refusal: null,
        managed_services: [], providers: ['openai', 'anthropic', 'bedrock'],
        configs: [{ name: 'default', active: true, provider: 'openai', api_key_set: false }],
      }) },
    });
    expect(maybeField(container, 'Active config')).toBeNull();
    expect(pageText(container)).toMatch(/auto model/);
  });
});

describe('Assistant config editor', () => {
  it('lists the saved configs and opens the active one', async () => {
    const view = await openConfigs();
    const select = field(view.container, 'Edit config');
    expect([...select.options].map((o) => o.textContent)).toEqual(
      ['bedrock', 'claude', 'default (active)', '+ New config…']);
    expect(select.value).toBe('default');
    expect(field(view.container, 'Provider').value).toBe('openai');
    expect(field(view.container, 'Base URL').value).toBe('http://vllm-4gpu:8000/v1');
    expect(field(view.container, 'Runs on')).toBeTruthy();
    // the local server picker (discovery) and "runs on" belong to the OpenAI-compatible form only
    expect(pageText(view.container)).toMatch(/vllm-4gpu qwen3\.8-27b/);
  });

  it('shows an Anthropic config without its key and says the key is kept when left empty', async () => {
    const view = await openConfigs();
    await pick(view, 'claude');
    const { container } = view;
    expect(field(container, 'Provider').value).toBe('anthropic');
    expect(field(container, 'Base URL').value).toBe('https://api.anthropic.com');
    expect(field(container, 'Model').value).toBe('claude-sonnet-5-5');
    const key = field(container, 'API key');
    expect(key.type).toBe('password');
    expect(key.value).toBe('');
    expect(pageText(container)).toMatch(/API key \(set — leave empty to keep\)/);
    expect(maybeField(container, 'Runs on')).toBeNull();
    expect(pageText(container)).toMatch(/Hosted providers receive/);
    // a key the server holds is never in the page
    expect(container.innerHTML).not.toMatch(/sk-ant-mock|mock-bedrock-key/);
  });

  it('saves only the fields of the provider, without a key when none was typed', async () => {
    const view = await openConfigs();
    await pick(view, 'claude');
    await change(view.api, field(view.container, 'Model'), 'claude-haiku-5-5');
    await click(view.api, button(view.container, 'Save'));
    expect(calls(view.api, '/api/assistant/configs/claude', 'PUT')).toEqual([
      { provider: 'anthropic', model: 'claude-haiku-5-5', base_url: 'https://api.anthropic.com' }]);
    expect(pageText(view.container)).toMatch(/Saved/);
  });

  it('sends a typed key, and clears the stored one on request', async () => {
    const view = await openConfigs();
    await pick(view, 'claude');
    await change(view.api, field(view.container, 'API key'), 'sk-ant-new');
    await click(view.api, button(view.container, 'Save'));
    expect(calls(view.api, '/api/assistant/configs/claude', 'PUT')[0].api_key).toBe('sk-ant-new');
    expect(field(view.container, 'API key').value).toBe('');           // not kept in the form

    await click(view.api, within(view.container).getByLabelText('Clear the stored key'));
    await click(view.api, button(view.container, 'Save'));
    expect(calls(view.api, '/api/assistant/configs/claude', 'PUT')[1].api_key).toBe('');
    expect(pageText(view.container)).not.toMatch(/leave empty to keep/);
  });

  it('warns that changing the endpoint removes the stored key', async () => {
    const view = await openConfigs();
    await pick(view, 'claude');
    expect(pageText(view.container)).not.toMatch(/only goes to the endpoint it was saved for/);
    await change(view.api, field(view.container, 'Base URL'), 'https://gw.example.com');
    expect(pageText(view.container)).toMatch(/only goes to the endpoint it was saved for/);
    await click(view.api, button(view.container, 'Save'));
    expect(pageText(view.container)).toMatch(/Saved/);
    expect(pageText(view.container)).not.toMatch(/leave empty to keep/);   // the mock, like the server, dropped it
  });

  it('shows the server\'s reason for a refused save', async () => {
    const view = await openConfigs({
      overrides: { 'PUT /api/assistant/configs/default': () => reply(422, { detail: 'http://169.254.169.254 is a cloud metadata address' }) },
    });
    await click(view.api, button(view.container, 'Save'));
    expect(pageText(view.container)).toMatch(/cloud metadata address/);
  });

  it('switching a form to Bedrock swaps the URL for a region and offers the two auth modes', async () => {
    const view = await openConfigs();
    await pick(view, 'claude');
    await change(view.api, field(view.container, 'Provider'), 'bedrock');
    const { container } = view;
    expect(maybeField(container, 'Base URL')).toBeNull();
    expect(field(container, 'Region').value).toBe('');
    expect(field(container, 'Authentication').value).toBe('aws');
    expect(maybeField(container, 'Bedrock API key')).toBeNull();        // credential chain: no key to enter
    expect(pageText(container)).toMatch(/derived from the region/);
    expect(field(container, 'Model').placeholder).toMatch(/required, no default/);
    await change(view.api, field(container, 'Authentication'), 'api_key');
    expect(field(container, 'Bedrock API key').type).toBe('password');
  });

  it('creates a Bedrock config with the credential chain and no key', async () => {
    const view = await openConfigs();
    await pick(view, '__new__');
    const { container } = view;
    expect(button(container, 'Create').disabled).toBe(true);            // needs a name
    await change(view.api, field(container, 'Config name'), 'bedrock-eu');
    await change(view.api, field(container, 'Provider'), 'bedrock');
    await change(view.api, field(container, 'Region'), 'eu-central-1');
    await change(view.api, field(container, 'Model'), 'eu.anthropic.example-v1:0');
    await click(view.api, button(container, 'Create'));
    expect(calls(view.api, '/api/assistant/configs', 'POST')).toEqual([{
      name: 'bedrock-eu', provider: 'bedrock', model: 'eu.anthropic.example-v1:0',
      region: 'eu-central-1', auth: 'aws' }]);
    expect(field(container, 'Edit config').value).toBe('bedrock-eu');
    expect([...field(container, 'Active config').options].map((o) => o.value)).toContain('bedrock-eu');
    expect(field(container, 'Active config').value).toBe('default');    // creating does not activate
  });

  it('creates an Anthropic config with a key', async () => {
    const view = await openConfigs();
    await pick(view, '__new__');
    await change(view.api, field(view.container, 'Config name'), 'claude-2');
    await change(view.api, field(view.container, 'Provider'), 'anthropic');
    expect(field(view.container, 'Base URL').value).toBe('https://api.anthropic.com');
    expect(field(view.container, 'Model').placeholder).toMatch(/claude-sonnet-5-5/);
    expect(field(view.container, 'Model').value).toBe('');              // a suggestion, not a default
    await change(view.api, field(view.container, 'API key'), 'sk-ant-xyz');
    await click(view.api, button(view.container, 'Create'));
    expect(calls(view.api, '/api/assistant/configs', 'POST')[0]).toEqual({
      name: 'claude-2', provider: 'anthropic', model: '', base_url: 'https://api.anthropic.com', api_key: 'sk-ant-xyz' });
  });

  it('shows the server\'s reason for a bad region or a taken name and keeps the form', async () => {
    const view = await openConfigs();
    await pick(view, '__new__');
    await change(view.api, field(view.container, 'Config name'), 'b');
    await change(view.api, field(view.container, 'Provider'), 'bedrock');
    await change(view.api, field(view.container, 'Region'), 'evil.com/x');
    await click(view.api, button(view.container, 'Create'));
    expect(pageText(view.container)).toMatch(/region must be an AWS region name/);
    expect(field(view.container, 'Region').value).toBe('evil.com/x');
    await change(view.api, field(view.container, 'Config name'), 'claude');
    await change(view.api, field(view.container, 'Region'), 'us-east-1');
    await click(view.api, button(view.container, 'Create'));
    expect(pageText(view.container)).toMatch(/A config named 'claude' already exists/);
  });

  it('tests the form as typed against the saved config, and reports the models', async () => {
    const view = await openConfigs();
    await pick(view, 'claude');
    await change(view.api, field(view.container, 'Model'), 'claude-opus-5-5');
    await click(view.api, button(view.container, 'Test'));
    expect(calls(view.api, '/api/assistant/configs/claude/test', 'POST')).toEqual([
      { provider: 'anthropic', model: 'claude-opus-5-5', base_url: 'https://api.anthropic.com' }]);
    expect(pageText(view.container)).toMatch(/OK — models: claude-opus-5-5, claude-sonnet-5-5, claude-haiku-5-5/);
    expect(calls(view.api, '/api/assistant/configs/claude', 'PUT')).toEqual([]);    // testing saves nothing
  });

  it('tests a not-yet-saved config through the route that matches Create', async () => {
    const view = await openConfigs();
    await pick(view, '__new__');
    await change(view.api, field(view.container, 'Provider'), 'anthropic');
    await change(view.api, field(view.container, 'API key'), 'sk-ant-xyz');
    await click(view.api, button(view.container, 'Test'));
    expect(calls(view.api, '/api/assistant/configs/test', 'POST')[0]).toMatchObject({ provider: 'anthropic', api_key: 'sk-ant-xyz' });
    expect(view.api.callsTo('/api/assistant/configs', 'POST')).toHaveLength(0);
    expect(pageText(view.container)).toMatch(/OK — models: claude-opus-5-5/);
  });

  it('a new form with no key is not tested with the active config\'s stored key', async () => {
    const view = await renderPage('/loadout');
    await change(view.api, field(view.container, 'Active config'), 'claude');   // same URL, key stored
    await click(view.api, button(view.container, 'Configs'));
    await pick(view, '__new__');
    await change(view.api, field(view.container, 'Provider'), 'anthropic');
    await click(view.api, button(view.container, 'Test'));
    expect(pageText(view.container)).toMatch(/HTTP 401 \(the key or credentials were refused\)/);
    expect(pageText(view.container)).not.toMatch(/OK — models/);
  });

  it('a Bedrock test says the model answered; a failed test shows the error', async () => {
    const view = await openConfigs();
    await pick(view, 'bedrock');
    await click(view.api, button(view.container, 'Test'));
    expect(pageText(view.container)).toMatch(/OK — us\.anthropic\.claude-sonnet-5-5-v1:0 answered/);
  });

  it('shows why a test failed', async () => {
    const view = await openConfigs({
      overrides: { 'POST /api/assistant/configs/default/test': () => ({
        ok: false, provider: 'openai', endpoint: 'x', base_url: 'x', error: 'http://vllm-4gpu:8000/v1 unreachable: ConnectError' }) },
    });
    await click(view.api, button(view.container, 'Test'));
    expect(pageText(view.container)).toMatch(/unreachable: ConnectError/);
  });

  it('deletes an inactive config, and offers no Delete for the active one', async () => {
    const view = await openConfigs();
    expect(editor(view.container).queryByRole('button', { name: 'Delete' })).toBeNull();
    await pick(view, 'bedrock');
    await click(view.api, editor(view.container).getByRole('button', { name: 'Delete' }));
    await answer(view.api, 'Delete');
    expect(view.api.callsTo('/api/assistant/configs/bedrock', 'DELETE')).toHaveLength(1);
    expect([...field(view.container, 'Active config').options].map((o) => o.value)).toEqual(['claude', 'default']);
    expect(field(view.container, 'Edit config').value).toBe('default');
  });

  it('the active config can be changed from the editor\'s config and then edited as the active one', async () => {
    const view = await renderPage('/loadout');
    await change(view.api, field(view.container, 'Active config'), 'claude');
    await click(view.api, button(view.container, 'Configs'));
    expect(field(view.container, 'Edit config').value).toBe('claude');
    expect(editor(view.container).queryByRole('button', { name: 'Delete' })).toBeNull();
  });

  it('an Anthropic-compatible server on this machine is not "hosted": runs-on applies and there is no data notice', async () => {
    const view = await openConfigs();
    await pick(view, '__new__');
    const { container } = view;
    await change(view.api, field(container, 'Config name'), 'local-claude');
    await change(view.api, field(container, 'Provider'), 'anthropic');
    expect(pageText(container)).toMatch(/Hosted providers receive/);           // api.anthropic.com
    expect(maybeField(container, 'Runs on')).toBeNull();                       // hosted: nothing to say
    await change(view.api, field(container, 'Base URL'), 'http://vllm-4gpu:8000');
    expect(pageText(container)).not.toMatch(/Hosted providers receive/);
    expect(field(container, 'Runs on').value).toBe('auto');
    await click(view.api, button(container, 'Create'));
    expect(calls(view.api, '/api/assistant/configs', 'POST')[0]).toEqual({
      name: 'local-claude', provider: 'anthropic', model: '', base_url: 'http://vllm-4gpu:8000', runs_on: 'auto' });
    await change(view.api, field(container, 'Active config'), 'local-claude');
    const text = pageText(container);
    expect(text).toMatch(/edit-only \(runs on vllm-4gpu\)/);
    expect(text).not.toMatch(/Hosted providers receive/);
  });

  it('closing the panel hides the editor', async () => {
    const view = await openConfigs();
    await click(view.api, button(view.container, 'Close'));
    expect(maybeField(view.container, 'Edit config')).toBeNull();
  });
});

// Creating and deleting rebuild the form, taking the pressed button with it: the
// focus must not fall to the top of the page, nor be taken from where the user went.
describe('Assistant config editor focus', () => {
  // As a keyboard does: the button has the focus when it is pressed.
  const press = async (api, el) => {
    el.focus();
    await click(api, el);
  };
  const inEditor = (view, name) => editor(view.container).getByRole('button', { name });
  const fillNew = async (view, name = 'claude-2') => {
    await pick(view, '__new__');
    await change(view.api, field(view.container, 'Config name'), name);
  };
  // Holds the requests of one method until release(), then lets the mock answer.
  async function openHeld(method) {
    const api = createMockApi();
    const answerNow = api.fetch;
    let release;
    const gate = new Promise((r) => { release = r; });
    api.fetch = async (url, init) => {
      if (init?.method === method) await gate;
      return answerNow(url, init);
    };
    const view = await openConfigs({ api });
    return { ...view, release: async () => { await act(async () => { release(); }); await settle(api); } };
  }

  it('after Create the focus is on the Save button of the rebuilt form', async () => {
    const view = await openConfigs();
    await fillNew(view);
    await press(view.api, inEditor(view, 'Create'));
    expect(field(view.container, 'Edit config').value).toBe('claude-2');
    expect(document.activeElement).toBe(inEditor(view, 'Save'));
    expect(buttonState(document.activeElement)).toBe('ready');
  });

  it('after Delete the focus is on the config picker', async () => {
    const view = await openConfigs();
    await pick(view, 'bedrock');
    await press(view.api, inEditor(view, 'Delete'));
    await answer(view.api, 'Delete');
    expect(document.activeElement).toBe(field(view.container, 'Edit config'));
  });

  it.each(['Save', 'Test'])('%s keeps the focus on its button', async (name) => {
    const view = await openConfigs();
    const pressed = inEditor(view, name);
    await press(view.api, pressed);
    expect(document.activeElement).toBe(pressed);
  });

  it('a refused Create keeps the focus on Create', async () => {
    const view = await openConfigs();
    await fillNew(view, 'claude');
    const create = inEditor(view, 'Create');
    await press(view.api, create);
    expect(pageText(view.container)).toMatch(/already exists/);
    expect(document.activeElement).toBe(create);
  });

  it('picking a config and activating one keep the focus on their selects', async () => {
    const view = await openConfigs();
    for (const [label, value] of [['Edit config', 'claude'], ['Edit config', '__new__'], ['Active config', 'claude']]) {
      const select = field(view.container, label);
      select.focus();
      await change(view.api, select, value);
      expect(document.activeElement).toBe(select);
    }
  });

  it('Create leaves the focus where the user has moved to', async () => {
    const view = await openHeld('POST');
    await fillNew(view);
    await press(view.api, inEditor(view, 'Create'));
    const elsewhere = field(view.container, 'Active config');
    elsewhere.focus();
    await view.release();
    expect(field(view.container, 'Edit config').value).toBe('claude-2');
    expect(document.activeElement).toBe(elsewhere);
  });

  it('Delete leaves the focus where the user has moved to', async () => {
    const view = await openHeld('DELETE');
    await pick(view, 'bedrock');
    await press(view.api, inEditor(view, 'Delete'));
    await answer(view.api, 'Delete');
    const elsewhere = button(view.container, 'Close');
    elsewhere.focus();
    await view.release();
    expect(field(view.container, 'Edit config').value).toBe('default');
    expect(document.activeElement).toBe(elsewhere);
  });

  it('a Create pressed without the focus on it does not take the focus', async () => {
    const view = await openConfigs();
    await fillNew(view);
    await click(view.api, inEditor(view, 'Create'));
    expect(field(view.container, 'Edit config').value).toBe('claude-2');
    expect(document.activeElement).toBe(document.body);
  });

  it('a Create answered after the editor was closed moves nothing and logs no error', async () => {
    const view = await openHeld('POST');
    await fillNew(view);
    await press(view.api, inEditor(view, 'Create'));
    const close = button(view.container, 'Close');
    await press(view.api, close);
    await view.release();
    expect(maybeField(view.container, 'Edit config')).toBeNull();
    expect(document.activeElement).toBe(close);
    expect(view.con.all()).toEqual([]);
  });
});
