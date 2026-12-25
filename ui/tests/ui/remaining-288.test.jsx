// #288, the items #349 left open: one <h1> per page, LiveTrainingView metrics,
// LoadoutEditor name check, "loadout" wording, and loaders that no longer set
// state straight from an effect (ModelsTab Rescan, StorageDetail).
import { act, fireEvent, render, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { captureConsole, pageText, renderPage, settle } from './helpers.jsx';
import { PAGES } from './pages.js';
import { createMockApi } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { AppProvider } from '../../src/context/AppContext';
import { LiveTrainingView } from '../../src/components/LiveTrainingView';
import { LoadoutEditor } from '../../src/components/LoadoutEditor';

// A response the test releases by hand.
function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

async function mount(ui, api = createMockApi()) {
  window.fetch = api.fetch;
  globalThis.fetch = api.fetch;
  captureConsole();
  const view = render(<AppProvider>{ui}</AppProvider>);
  await settle(api);
  return { api, ...view };
}

describe('page headings', () => {
  const shellPages = PAGES.filter((p) => p.shell !== false);
  it.each(shellPages.map((p) => [p.id, p]))('%s has exactly one <h1>, naming the page', async (_id, page) => {
    const { container } = await renderPage(page.route);
    const h1s = container.querySelectorAll('h1');
    expect(h1s).toHaveLength(1);
    expect(h1s[0].textContent).toMatch(new RegExp(`^${page.title}`));
  });

  it('Admin has its heading while it loads, too', async () => {
    const held = deferred();
    const { container, api } = await renderPage('/admin', {
      overrides: { 'GET /api/admin/users': () => held.promise },
      wait: false,
    });
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    expect(container.querySelectorAll('h1')).toHaveLength(1);
    held.resolve({ users: [] });
    await settle(api);
    expect(container.querySelectorAll('h1')).toHaveLength(1);
  });
});

describe('LiveTrainingView metrics', () => {
  const config = {
    model: 'Qwen/Qwen2.5-7B-Instruct',
    lora_config: { rank: 16, lr: '2e-4', epochs: 3 },
  };
  const stream = () => globalThis.EventSource.instances.at(-1);
  // Lines that arrive together are rendered together: only the last of them
  // is the "last line".
  const emit = async (api, ...lines) => {
    await act(async () => { lines.forEach((l) => stream().emit(l)); });
    await settle(api);
  };

  it('does not show the epoch count as the step total before the log reports steps', async () => {
    const { container } = await mount(<LiveTrainingView mode="text" config={config} />);
    expect(container.querySelector('.progress-text').textContent).toBe('—');
    expect(container.querySelector('.training-epoch').textContent).toBe('epoch — / 3');
    expect(pageText(container)).not.toMatch(/0 \/ 3/);
  });

  it('keeps the last reported step when a later line is about something else', async () => {
    const { api, container } = await mount(<LiveTrainingView mode="text" config={config} />);
    await emit(api,
      'step 40/120 loss: 1.5211 grad_norm: 0.578 ETA 2h 14m',
      'Saving model checkpoint to /data/checkpoints/run/checkpoint-40');
    expect(container.querySelector('.progress-text').textContent).toBe('40 / 120');
    expect(container.querySelector('.training-epoch').textContent).toBe('epoch 1 / 3');
    expect(pageText(container)).toMatch(/1\.5211/);
    expect(pageText(container)).toMatch(/0\.578/);
    expect(pageText(container)).toMatch(/2h 14m/);
    await emit(api, 'step 81/120 loss: 0.9');
    expect(container.querySelector('.progress-text').textContent).toBe('81 / 120');
    expect(container.querySelector('.training-epoch').textContent).toBe('epoch 3 / 3');
    expect(pageText(container)).toMatch(/0\.9000/);
  });
});

describe('LoadoutEditor name', () => {
  const setup = async () => {
    const view = await mount(<LoadoutEditor onClose={() => {}} onSaved={() => {}} />);
    const dialog = within(view.container.ownerDocument.body);
    const name = dialog.getByLabelText('Name');
    const save = dialog.getByRole('button', { name: 'Save' });
    // Pick a service, so only the name decides whether Save is enabled.
    const firstService = view.container.ownerDocument.body.querySelector('.le-service input');
    await act(async () => { fireEvent.click(firstService); });
    const type = async (value) => {
      await act(async () => { fireEvent.change(name, { target: { value } }); });
    };
    return { ...view, dialog, name, save, type };
  };

  it('shows the format before anything is typed', async () => {
    const { dialog, name } = await setup();
    const hint = dialog.getByText(/3-48 characters: a-z, 0-9 and '-'/);
    expect(name.getAttribute('aria-describedby')).toContain(hint.id);
  });

  it.each([
    ['ab', /too short/],
    ['a'.repeat(49), /too long/],
    ['my_coder', /only use a-z, 0-9 and '-'/],
    ['my coder', /only use a-z, 0-9 and '-'/],
    ['-coder', /start and end with a letter or digit/],
    ['coder-', /start and end with a letter or digit/],
  ])('refuses %s while typing, and Save stays disabled', async (value, why) => {
    const { dialog, name, save, type, api } = await setup();
    await type(value);
    expect(dialog.getByText(why)).toBeTruthy();
    expect(name.getAttribute('aria-invalid')).toBe('true');
    expect(save.disabled).toBe(true);
    await act(async () => { fireEvent.click(save); });
    expect(api.calls.filter((c) => c.method === 'POST')).toEqual([]);
  });

  it('accepts a valid name and sends it', async () => {
    const { dialog, name, save, type, api } = await setup();
    await type('my-coder-2');
    expect(name.getAttribute('aria-invalid')).toBeNull();
    expect(dialog.queryByText(/too short|too long|only use|start and end/)).toBeNull();
    expect(save.disabled).toBe(false);
    await act(async () => { fireEvent.click(save); });
    await settle(api);
    const posts = api.calls.filter((c) => c.method === 'POST' && c.path === '/loadouts');
    expect(posts).toHaveLength(1);
    expect(posts[0].body.name).toBe('my-coder-2');
  });

  it('does not check the name of a loadout being edited (it cannot change)', async () => {
    const profile = { name: 'my-coder-pair', description: '', services: ['vllm-embed'], accent: 'cyan' };
    const { container } = await mount(<LoadoutEditor profile={profile} onClose={() => {}} onSaved={() => {}} />);
    const body = within(container.ownerDocument.body);
    expect(body.queryByText(/3-48 characters/)).toBeNull();
    expect(body.getByRole('button', { name: 'Save' }).disabled).toBe(false);
  });
});

describe('"loadout", not "profile", in what the user reads', () => {
  it('the Dashboard banner says there is no active loadout', async () => {
    const { container } = await renderPage('/dashboard', {
      overrides: { 'GET /status': () => ({ ...d.status(), active_profile: null }) },
    });
    expect(pageText(container)).toMatch(/No active loadout/);
    expect(pageText(container)).not.toMatch(/profile/i);
  });

  it('the setup wizard calls step 2 "Loadout"', async () => {
    const { container } = await renderPage('/setup', {
      overrides: { 'GET /api/setup/status': () => ({ complete: false, current_step: 1 }) },
    });
    expect(pageText(container)).toMatch(/Loadout/);
    expect(pageText(container)).not.toMatch(/\bProfile\b/);
  });
});

describe('ModelsTab local models scan', () => {
  it('shows Scanning… while a Rescan runs and Rescan again after it', async () => {
    let held = null;
    const { container, api } = await renderPage('/resources', {
      overrides: {
        'GET /api/models/local': () => (held ? held.promise : d.localModels()),
      },
    });
    const rescan = within(container).getByRole('button', { name: 'Rescan' });
    held = deferred();
    await act(async () => { fireEvent.click(rescan); });
    expect(rescan.textContent).toBe('Scanning…');
    expect(rescan.disabled).toBe(true);
    held.resolve(d.localModels());
    await settle(api);
    expect(rescan.textContent).toBe('Rescan');
    expect(rescan.disabled).toBe(false);
  });

  it('says Scanning… during the first scan instead of "No models found"', async () => {
    const held = deferred();
    const { container, api } = await renderPage('/resources', {
      overrides: { 'GET /api/models/local': () => held.promise },
      wait: false,
    });
    await act(async () => { await new Promise((r) => setTimeout(r, 200)); });
    expect(pageText(container)).not.toMatch(/No models found/);
    expect(within(container).getByRole('button', { name: 'Scanning…' }).disabled).toBe(true);
    held.resolve(d.localModels());
    await settle(api);
    expect(within(container).getByRole('button', { name: 'Rescan' })).toBeTruthy();
  });
});

describe('StorageDetail', () => {
  it('shows Loading… until the detail answers, then the item', async () => {
    const held = deferred();
    const { container, api } = await renderPage('/resources?tab=storage&detail=filesystem:data', {
      overrides: { 'GET /api/storage/detail': () => held.promise },
      wait: false,
    });
    await act(async () => { await new Promise((r) => setTimeout(r, 200)); });
    expect(pageText(container)).toMatch(/Loading…/);
    held.resolve(d.storageDetail('filesystem', 'data'));
    await settle(api);
    expect(pageText(container)).not.toMatch(/Loading…/);
    expect(pageText(container)).toMatch(/train\.jsonl/);
  });

  it('shows the error for a failed detail', async () => {
    const { container } = await renderPage('/resources?tab=storage&detail=filesystem:data', {
      overrides: { 'GET /api/storage/detail': () => ({ __reply: true, status: 500, body: { detail: 'scan failed' } }) },
    });
    expect(container.querySelector('.detail-error')).not.toBeNull();
    expect(pageText(container)).not.toMatch(/Loading…/);
  });
});
