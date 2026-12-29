// #288: smaller component bugs. Each test failed before its fix.
import { act, fireEvent, render, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import { confirmIfAsked, openDialog } from './dialogHelpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { DotStatus } from '../../src/components/DotStatus';
import { GpuCard } from '../../src/components/GpuCard';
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

describe('GpuCard', () => {
  const gpu = { index: 0, vram_used_gb: 1, vram_total_gb: 24, utilization_pct: 0, temp_c: 40, power_w: 20 };
  it.each([
    ['NVIDIA GeForce RTX 4090', 'GeForce RTX 4090'],
    [null, 'Unknown GPU model'],
    [undefined, 'Unknown GPU model'],
  ])('shows the name the API sends (%s)', (name, shown) => {
    const { container } = render(<GpuCard gpu={{ ...gpu, name }} />);
    expect(container.querySelector('.gpu-card-name').textContent).toBe(shown);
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
      .toMatch(/training job \(axolotl\) is not recreated and keeps the old value/);
    await act(async () => {
      fireEvent.change(row(container, 'HUGGINGFACE_TOKEN').querySelector('input'), { target: { value: 'hf_new' } });
    });
    await click(api, buttonByText(row(container, 'HUGGINGFACE_TOKEN'), 'Save'));
    expect(openDialog('Save HUGGINGFACE_TOKEN?').textContent)
      .toMatch(/training job \(axolotl\) is not recreated.*keeps the old value/);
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

describe('Settings > Stack, a service rolled back with another', () => {
  const SERVER = {
    service: 'authentik', image: 'goauthentik/server:2025.2', digest: 'sha256:aaaaaaaaaaaa1111',
    previous_digest: 'sha256:cccccccccccc3333', rolls_back_with: ['authentik-worker'],
  };
  const RESULT = {
    status: 'rolled back', service: 'authentik', image: SERVER.image, image_id: SERVER.previous_digest,
    verified: true, also_rolled_back: ['authentik-worker'],
  };
  const rollBack = async (result) => {
    const view = await renderPage('/settings', {
      overrides: {
        'GET /api/stack/images': () => ({ images: [SERVER] }),
        'POST /api/stack/rollback/authentik': () => result,
      },
    });
    await click(view.api, view.container.querySelector('button[aria-label="Roll back authentik"]'));
    const question = openDialog('Roll back authentik?').textContent;
    await confirmIfAsked(view.api);
    return { ...view, question, shown: view.container.querySelector('.stack-results').textContent };
  };

  it('names both in the question and in the result', async () => {
    const { question, shown } = await rollBack(RESULT);
    expect(question).toContain('authentik-worker uses the same image and is rolled back too, if it is running.');
    expect(shown).toContain('authentik and authentik-worker rolled back to goauthentik/server:2025.2');
  });

  it('names only the one rolled back when the other was not running', async () => {
    const alone = { ...RESULT, also_rolled_back: undefined };
    const { shown } = await rollBack(alone);
    expect(shown).toContain('authentik rolled back to');
    expect(shown).not.toContain('authentik-worker');
  });

  it('names both when the rollback is not confirmed yet', async () => {
    const { shown } = await rollBack({
      ...RESULT, status: 'not confirmed', verified: false,
      message: 'authentik is still starting. To get the newer one back: docker compose up -d authentik authentik-worker',
    });
    expect(shown).toContain('authentik-worker was recreated with authentik. authentik is still starting.');
  });
});

describe('Resources > Models', () => {
  it('asks before replacing the model a slot is serving, and loads nothing when declined', async () => {
    const { container, api } = await renderPage('/resources');
    // huihui-qwen3-coder → 4-GPU (the active loadout's slot), which holds qwen3.8-27b.
    const row = [...container.querySelectorAll('.models-table tr')]
      .find((r) => r.textContent.includes('huihui-qwen3-coder') && r.querySelector('.load-row'));
    await click(api, row.querySelector('.load-row button'));
    expect(openDialog().textContent).toMatch(/4-GPU is set to qwen3\.8-27b/);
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

  it('says how many services are degraded, apart from idle ones', async () => {
    const services = {
      a: { status: 'running' }, b: { status: 'degraded' }, c: { status: 'degraded' }, e: { status: 'stopped' },
    };
    const { container } = await renderPage('/settings', { overrides: { 'GET /api/services': () => services } });
    const tags = [...container.querySelectorAll('.topbar .tag')];
    expect(tags.map((t) => t.textContent)).toEqual(expect.arrayContaining(['1 running', '2 degraded', '1 idle']));
    expect(tags.find((t) => t.textContent === '2 degraded').className).toContain('tag-amber');
  });

  // The count tags of the top bar for services with these statuses.
  const countTags = async (...statuses) => {
    const services = Object.fromEntries(statuses.map((status, i) => [`s${i}`, { status }]));
    const { container } = await renderPage('/settings', { overrides: { 'GET /api/services': () => services } });
    return [...container.querySelectorAll('.topbar .tag')].map((t) => t.textContent).filter((t) => /^\d/.test(t));
  };

  it('counts starting, restarting and stopping services in one tag, apart from idle ones', async () => {
    expect(await countTags('starting', 'restarting', 'restarting', 'stopping', 'stopped'))
      .toEqual(['4 starting/restarting/stopping', '1 idle']);
  });

  it('names only the transitional statuses that are there', async () => {
    expect(await countTags('restarting', 'restarting')).toEqual(['2 restarting']);
  });

  it('counts paused services apart from idle ones', async () => {
    expect(await countTags('paused', 'stopped')).toEqual(['1 paused', '1 idle']);
  });

  it('counts a status it does not know, or none, as unknown', async () => {
    expect(await countTags('hibernating', undefined, 'toString', 'stopped')).toEqual(['3 unknown', '1 idle']);
  });

  it('counts every service in exactly one tag', async () => {
    expect(await countTags('running', 'error', 'crash_loop', 'degraded', 'starting', 'paused',
      'new-state', 'stopped', 'exited', 'created', 'not_deployed'))
      .toEqual(['1 running', '2 errors', '1 degraded', '1 starting', '1 paused', '1 unknown', '4 idle']);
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
