// #288: smaller component bugs. Each test failed before its fix.
import { act, fireEvent, render, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import { confirmIfAsked, openDialog } from './dialogHelpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { DotStatus } from '../../src/components/DotStatus';
import { IMAGE_UPDATE_CONFIRM } from '../../src/utils/settingsAPI';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const buttonByText = (root, text) =>
  [...root.querySelectorAll('button')].find((b) => b.textContent.trim() === text);

describe('DotStatus', () => {
  it.each([
    ['running', 'dot-green'], ['stopped', 'dot-gray'], ['not_deployed', 'dot-gray'],
    ['starting', 'dot-amber'], ['error', 'dot-red'], [undefined, 'dot-gray'],
    ['green', 'dot-green'], ['red', 'dot-red'],
  ])('%s has a colour class (%s)', (status, cls) => {
    const { container } = render(<DotStatus status={status} />);
    expect(container.firstChild.className).toBe(`dot-status ${cls}`);
  });
});

describe('Expose > MCP servers', () => {
  it.each(['not_deployed', 'stopped', undefined])(
    'the toggle starts a server whose status is %s, it does not send stop', async (status) => {
      const services = d.services();
      if (status === undefined) delete services['mcp-filesystem'];
      else services['mcp-filesystem'] = { ...services['mcp-filesystem'], status };
      const { container, api } = await renderPage('/expose', {
        overrides: { 'GET /api/services': () => services },
      });
      const card = [...container.querySelectorAll('.mcp-card')]
        .find((c) => c.textContent.includes('mcp-filesystem'));
      expect(card.querySelector('.dot-status').className).toMatch(/dot-gray/);
      await click(api, card.querySelector('.toggle-btn'));
      expect(api.callsTo('/api/services/mcp-filesystem/start', 'POST')).toHaveLength(1);
      expect(api.callsTo('/api/services/mcp-filesystem/stop', 'POST')).toHaveLength(0);
    });
});

describe('Settings > Configuration', () => {
  const row = (container, key) =>
    [...container.querySelectorAll('.config-entry')].find((r) => r.textContent.includes(key));

  it('cannot save an empty value over a sensitive key', async () => {
    const { container, api } = await renderPage('/settings');
    await click(api, within(row(container, 'HF_TOKEN')).getByText('Edit'));
    const save = buttonByText(row(container, 'HF_TOKEN'), 'Save');
    expect(save.disabled).toBe(true);
    await act(async () => {
      fireEvent.keyDown(row(container, 'HF_TOKEN').querySelector('input'), { key: 'Enter' });
    });
    await settle(api);
    expect(api.callsTo('/api/config/HF_TOKEN', 'PATCH')).toHaveLength(0);
  });

  it('asks before a save that recreates services, and sends nothing when declined', async () => {
    const { container, api } = await renderPage('/settings');
    await click(api, within(row(container, 'HF_TOKEN')).getByText('Edit'));
    await act(async () => {
      fireEvent.change(row(container, 'HF_TOKEN').querySelector('input'), { target: { value: 'hf_new' } });
    });
    await click(api, buttonByText(row(container, 'HF_TOKEN'), 'Save'));
    expect(openDialog('Save HF_TOKEN?').textContent).toMatch(/recreates vllm-4gpu.*a stopped one stays stopped/);
    expect(openDialog('Save HF_TOKEN?').textContent).not.toMatch(/training job/);
    await confirmIfAsked(api, { yes: false });
    expect(api.callsTo('/api/config/HF_TOKEN', 'PATCH')).toHaveLength(0);

    await click(api, buttonByText(row(container, 'HF_TOKEN'), 'Save'));
    await confirmIfAsked(api);
    const sent = api.callsTo('/api/config/HF_TOKEN', 'PATCH');
    expect(sent).toHaveLength(1);
    expect(sent[0].body).toEqual({ value: 'hf_new' });
  });

  it('says that a stopped training job keeps the old value', async () => {
    const entry = { key: 'HUGGINGFACE_TOKEN', category: 'AI Providers', description: 'Token', sensitive: true,
      value_set: true, current_value: '', affects: ['axolotl', 'unsloth'] };
    const { container, api } = await renderPage('/settings', {
      overrides: { 'GET /api/config': () => ({ config: [entry] }) },
    });
    await click(api, within(row(container, 'HUGGINGFACE_TOKEN')).getByText('Edit'));
    expect(row(container, 'HUGGINGFACE_TOKEN').textContent)
      .toMatch(/training job \(axolotl, unsloth\) is not recreated and keeps the old value/);
    await act(async () => {
      fireEvent.change(row(container, 'HUGGINGFACE_TOKEN').querySelector('input'), { target: { value: 'hf_new' } });
    });
    await click(api, buttonByText(row(container, 'HUGGINGFACE_TOKEN'), 'Save'));
    expect(openDialog('Save HUGGINGFACE_TOKEN?').textContent)
      .toMatch(/training job \(axolotl, unsloth\) is not recreated.*keeps the old value/);
    await confirmIfAsked(api, { yes: false });
  });

  it('says a value with `$` is saved as typed', async () => {
    const { container, api } = await renderPage('/settings');
    await click(api, within(row(container, 'WORKSTATION_HOST')).getByText('Edit'));
    const type = (value) => act(async () => {
      fireEvent.change(row(container, 'WORKSTATION_HOST').querySelector('input'), { target: { value } });
    });
    await type('box.lan');
    expect(row(container, 'WORKSTATION_HOST').textContent).not.toMatch(/saved as typed/);
    await type('http://${HOST}:5173');
    expect(row(container, 'WORKSTATION_HOST').textContent).toMatch(/saved as typed: \$\{NAME\} in it is not filled in/);
  });

  it('saves a setting that affects nothing without asking', async () => {
    const { container, api } = await renderPage('/settings');
    await click(api, within(row(container, 'WORKSTATION_HOST')).getByText('Edit'));
    await click(api, buttonByText(row(container, 'WORKSTATION_HOST'), 'Save'));
    expect(openDialog()).toBeNull();
    expect(api.callsTo('/api/config/WORKSTATION_HOST', 'PATCH')).toHaveLength(1);
  });
});

describe('Settings > Auth', () => {
  it('links to Authentik where this browser reaches it, not localhost:9080', async () => {
    const { container } = await renderPage('/settings');
    const links = [...container.querySelectorAll('.auth-status a')].map((a) => a.getAttribute('href'));
    expect(links.length).toBeGreaterThan(0);
    for (const href of links) expect(href).toBe('https://auth.ai.local/');
  });
});

describe('Settings > Stack', () => {
  it('labels the rollback "Roll back" and asks the same question as Operations', async () => {
    const { container, api } = await renderPage('/settings');
    expect(buttonByText(container.querySelector('.stack-section'), 'Roll back')).toBeTruthy();
    await click(api, buttonByText(container, 'Update Images'));
    // OperationsPanel asks with the same constant.
    expect(openDialog('Update images?').textContent).toContain(IMAGE_UPDATE_CONFIRM);
    await confirmIfAsked(api, { yes: false });
    expect(api.callsTo('/api/stack/update', 'POST')).toHaveLength(0);
  });
});

describe('Resources > Models', () => {
  it('asks before replacing the model a slot is serving, and loads nothing when declined', async () => {
    const { container, api } = await renderPage('/resources');
    // huihui-qwen3-coder → Pair A, which serves qwen3.8-27b.
    const row = [...container.querySelectorAll('.models-table tr')]
      .find((r) => r.textContent.includes('huihui-qwen3-coder') && r.querySelector('.load-row'));
    await click(api, row.querySelector('.load-row button'));
    expect(openDialog().textContent).toMatch(/Pair A is serving qwen3\.8-27b/);
    await confirmIfAsked(api, { yes: false });
    expect(api.callsTo('/api/models/vllm/activate', 'POST')).toHaveLength(0);
  });

  it('asks before a restart and shows a failure on the page, not in an alert', async () => {
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const { container, api } = await renderPage('/resources', {
      overrides: { 'POST /api/services/vllm-pair-a/stop': () => reply(409, { detail: 'a loadout switch is running' }) },
    });
    const restart = container.querySelector('.restart-btn');
    await click(api, restart);
    expect(await confirmIfAsked(api, { yes: false })).toBe('Restart vllm-pair-a?');
    expect(api.callsTo('/api/services/vllm-pair-a/stop', 'POST')).toHaveLength(0);

    await click(api, restart);
    await confirmIfAsked(api);
    expect(alert).not.toHaveBeenCalled();
    expect(pageText(container)).toMatch(/Restart of vllm-pair-a failed: stop failed: a loadout switch is running/);
  });
});

describe('Resources > Datasets', () => {
  it('has a file picker and reports each file with the server\'s reason', async () => {
    const { container, api } = await renderPage('/resources?tab=datasets', {
      overrides: { 'POST /api/storage/upload': () => reply(404, { detail: 'Not Found' }) },
    });
    const input = container.querySelector('.datasets-tab input[type="file"]');
    expect(input.multiple).toBe(true);
    const files = [new File(['{}'], 'a.jsonl'), new File(['{}'], 'b.jsonl')];
    await act(async () => { fireEvent.change(input, { target: { files } }); });
    await settle(api);
    const results = [...container.querySelectorAll('.upload-results li')].map((li) => li.textContent);
    expect(results).toEqual(['✗ a.jsonl: Not Found', '✗ b.jsonl: Not Found']);
    expect(pageText(container)).toMatch(/2 of 2 files failed to upload/);
  });
});

describe('Top bar', () => {
  it('counts services in error apart from idle ones, and names the tab after the page', async () => {
    const services = {
      a: { status: 'running' }, b: { status: 'error' }, c: { status: 'stopped' }, e: { status: 'not_deployed' },
    };
    const { container } = await renderPage('/settings', { overrides: { 'GET /api/services': () => services } });
    const tags = [...container.querySelectorAll('.topbar .tag')].map((t) => t.textContent);
    expect(tags).toEqual(expect.arrayContaining(['1 running', '1 error', '2 idle']));
    expect(document.title).toBe('Settings · Kovati OS');
  });
});

describe('Tools > service card', () => {
  it('renders a service with no status as Unknown instead of crashing the page', async () => {
    const services = d.services();
    services['vllm-4gpu'] = { ...services['vllm-4gpu'], status: undefined };
    const { container } = await renderPage('/tools', { overrides: { 'GET /api/services': () => services } });
    const card = container.querySelector('#svc-vllm-4gpu');
    expect(card).toBeTruthy();
    expect(card.textContent).toMatch(/Unknown/);
  });
});

describe('Setup', () => {
  it('Retry asks for the status again without reloading the page', async () => {
    let fail = true;
    const { container, api } = await renderPage('/setup', {
      overrides: {
        'GET /api/setup/status': () => (fail ? reply(500, { detail: 'boom' })
          : { complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
      },
    });
    expect(pageText(container)).toMatch(/Could not read the setup status/);
    fail = false;
    await click(api, buttonByText(container, 'Retry'));
    expect(api.callsTo('/api/setup/status', 'GET').length).toBeGreaterThanOrEqual(2);
    expect(pageText(container)).not.toMatch(/Could not read the setup status/);
  });
});
