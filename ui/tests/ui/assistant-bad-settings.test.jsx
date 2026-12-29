// A saved assistant setting with a wrong type (`problems`): the panel and the
// config form say which, the form shows the default in its place, and a save
// sends that value, which repairs it, even for a setting the form has no field
// for (timeout_s). The mock holds such settings for the configs in `badSettings`.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';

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
const PANEL = /The active config has a saved setting that is not valid, so it is not used\. Open Configs to fix it\./;
const FORM = /This config is not used until it is fixed/;
const problem = (f) => `The saved ${f} is not valid, so it is not used; enter ${f} again and save`;

async function openConfig(badSettings, name = 'default') {
  const view = await renderPage('/loadout', { mock: { badSettings } });
  await click(view.api, within(view.container).getByRole('button', { name: 'Configs' }));
  if (name !== 'default') await change(view.api, field(view, 'Edit config'), name);
  return view;
}

describe('Assistant: a saved setting with a wrong type', () => {
  it('is named in the panel while the active config has one, until the form is open', async () => {
    const view = await renderPage('/loadout', { mock: { badSettings: { default: ['base_url'] } } });
    expect(pageText(view.container)).toMatch(PANEL);
    await click(view.api, within(view.container).getByRole('button', { name: 'Configs' }));
    expect(pageText(view.container)).not.toMatch(PANEL);
    expect(pageText(view.container)).toMatch(FORM);
  });

  it('is not named in the panel for another config', async () => {
    const view = await renderPage('/loadout', { mock: { badSettings: { claude: ['model'] } } });
    expect(pageText(view.container)).not.toMatch(PANEL);
  });

  it('lists each problem by setting in the form of that config', async () => {
    const view = await openConfig({ claude: ['base_url', 'timeout_s'] }, 'claude');
    const items = [...view.container.querySelectorAll('.la-bad-settings li')].map((li) => li.textContent);
    expect(items).toEqual([problem('base_url'), problem('timeout_s')]);
  });

  it('is repaired by a save, which sends the shown default for a setting without a field', async () => {
    const view = await openConfig({ default: ['base_url', 'timeout_s'] });
    expect(field(view, 'Base URL').value).toBe('http://vllm-4gpu:8000/v1');
    await click(view.api, editor(view).getByRole('button', { name: 'Save' }));
    const [body] = view.api.callsTo('/api/assistant/configs/default', 'PUT').map((c) => c.body);
    expect(body.base_url).toBe('http://vllm-4gpu:8000/v1');
    expect(body.timeout_s).toBe(120);
    expect(pageText(view.container)).toMatch(/Saved/);
    expect(pageText(view.container)).not.toMatch(FORM);
    expect(view.container.querySelector('.la-bad-settings')).toBeNull();
  });

  it('is replaced in a Test as a save would replace it', async () => {
    const view = await openConfig({ default: ['timeout_s'] });
    await click(view.api, editor(view).getByRole('button', { name: 'Test' }));
    const [body] = view.api.callsTo('/api/assistant/configs/default/test', 'POST').map((c) => c.body);
    expect(body.timeout_s).toBe(120);
    expect(pageText(view.container)).toMatch(/OK — models/);
  });

  it('sends no extra setting for a config without problems', async () => {
    const view = await openConfig({});
    await click(view.api, editor(view).getByRole('button', { name: 'Save' }));
    const [body] = view.api.callsTo('/api/assistant/configs/default', 'PUT').map((c) => c.body);
    expect(body).not.toHaveProperty('timeout_s');
  });
});
