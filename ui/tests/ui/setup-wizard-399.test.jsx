// #399: Step 7 confirms a switch, sends it once and follows it; Step 3 asks for
// the secrets once per wizard run.
import { StrictMode } from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { captureConsole, fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { AppProvider } from '../../src/context/AppContext';
import { App } from '../../src/App';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

afterEach(() => { vi.useRealTimers(); });

const incomplete = { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) };
const atStep = (step, data = {}) => {
  sessionStorage.setItem('setup_step', String(step));
  sessionStorage.setItem('setup_data', JSON.stringify(data));
};
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const SECRETS = '/api/setup/generate-secrets';
const ACTIVATE = '/activate/inference-huihui-fp8-dual';

const status = (over) => ({ ...d.status(), ...over });

async function step7(overrides = {}) {
  atStep(6, { profile: 'inference-huihui-fp8-dual' });
  const view = await renderPage('/setup', { overrides: { ...incomplete, ...overrides } });
  const q = within(view.container);
  const start = () => q.getByRole('button', { name: 'Start inference-huihui-fp8-dual' });
  return { ...view, q, start, posts: () => view.api.callsTo(ACTIVATE, 'POST') };
}

describe('Step 7: starting the chosen loadout', () => {
  it('asks before stopping another loadout; Cancel sends nothing', async () => {
    const t = await step7();
    await click(t.api, t.start());
    const dialog = screen.getByRole('dialog', { name: 'Switch to "inference-huihui-fp8-dual"?' });
    expect(dialog.textContent).toMatch(/active loadout "inference-4gpu"/);
    await click(t.api, within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(t.posts()).toHaveLength(0);
    expect(t.start().disabled).toBe(false);
  });

  it('asks nothing when no loadout is active, and sends one POST for two clicks', async () => {
    const t = await step7({ 'GET /status': () => status({ active_profile: null }) });
    const button = t.start();
    await act(async () => {
      fireEvent.click(button);
      fireEvent.click(button);
    });
    await settle(t.api);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()).toHaveLength(1);
  });

  it('asks first when the loadout has no model, also when nothing is running', async () => {
    const warning = "vllm-huihui-fp8 has no model to load";
    const t = await step7({
      'GET /status': () => status({ active_profile: null }),
      'GET /loadouts': () => ({ 'inference-huihui-fp8-dual': { ...d.loadouts()['image-studio'], model_warnings: [warning] } }),
    });
    await click(t.api, t.start());
    const dialog = screen.getByRole('dialog', { name: 'Switch to "inference-huihui-fp8-dual"?' });
    expect(dialog.textContent).toContain(warning);
    expect(t.posts()).toHaveLength(0);
    await click(t.api, within(dialog).getByRole('button', { name: 'Switch anyway' }));
    expect(t.posts()).toHaveLength(1);
  });

  it('asks when the status cannot be read', async () => {
    let failing = false;
    const t = await step7({ 'GET /status': () => (failing ? reply(500, { detail: 'boom' }) : status()) });
    failing = true;
    await click(t.api, t.start());
    expect(screen.getByRole('dialog').textContent).toMatch(/status could not be read/);
    expect(t.posts()).toHaveLength(0);
  });

  it('follows the switch until it ends and shows its failure', async () => {
    fakePollTimers();
    let now = status({ active_profile: null });
    const t = await step7({
      'GET /status': () => now,
      [`POST ${ACTIVATE}`]: () => {
        now = status({ active_profile: null, switching: true });
        return { status: 'switching' };
      },
    });
    await click(t.api, t.start());
    expect(pageText(t.container)).toMatch(/\(switching…\)/);
    now = status({ active_profile: null, last_error: 'vllm-pair-a did not start' });
    await act(async () => { vi.advanceTimersByTime(3100); });
    await settle(t.api);
    expect(pageText(t.container)).not.toMatch(/\(switching…\)/);
    expect(pageText(t.container)).toMatch(/last error: vllm-pair-a did not start/);
  });
});

const ONE_TIME = () => {
  let calls = 0;
  return () => {
    calls += 1;
    return calls === 1 ? d.setupSecrets() : { keys: [], secrets: {}, kept: [], file: '/compose/.env' };
  };
};

describe('Step 3: secrets are asked for once', () => {
  it('under StrictMode the one answer with the values is shown', async () => {
    atStep(2, { profile: 'inference-huihui-fp8-dual' });
    const api = createMockApi({ overrides: { ...incomplete, [`POST ${SECRETS}`]: ONE_TIME() } });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    window.location.hash = '#/setup';
    captureConsole();
    const { container } = render(<StrictMode><AppProvider><App /></AppProvider></StrictMode>);
    await settle(api);
    expect(api.callsTo(SECRETS, 'POST')).toHaveLength(1);
    expect(pageText(container)).toMatch(/1 new secrets were generated/);
    expect(pageText(container)).toMatch(/POSTGRES_PASSWORD/);
  });

  it('going back to the step does not ask again, and offers no empty backup file', async () => {
    atStep(2, { profile: 'inference-huihui-fp8-dual' });
    const { container, api } = await renderPage('/setup', {
      overrides: { ...incomplete, [`POST ${SECRETS}`]: ONE_TIME() },
    });
    const q = within(container);
    await click(api, q.getByRole('checkbox'));
    await click(api, q.getByRole('button', { name: /Next: Network/ }));
    await click(api, q.getByRole('button', { name: /Back: Secrets/ }));
    expect(api.callsTo(SECRETS, 'POST')).toHaveLength(1);
    expect(pageText(container)).toMatch(/generated earlier in this setup run; the values are in docker\/\.env on the host/);
    expect(q.queryByRole('button', { name: /Download New Secrets/ })).toBeNull();
    // and the wizard can be continued
    await click(api, q.getByRole('checkbox'));
    expect(q.getByRole('button', { name: /Next: Network/ }).disabled).toBe(false);
  });

  it('a reload does not ask again either', async () => {
    atStep(2, { profile: 'inference-huihui-fp8-dual', secretsGenerated: true });
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    expect(api.callsTo(SECRETS, 'POST')).toHaveLength(0);
    expect(pageText(container)).toMatch(/generated earlier/);
  });

  it('neither offers a backup file nor asks for one when nothing new was generated', async () => {
    atStep(2, { profile: 'inference-huihui-fp8-dual' });
    const { container, api } = await renderPage('/setup', {
      overrides: { ...incomplete, [`POST ${SECRETS}`]: () => ({ keys: [], secrets: {} }) },
    });
    const q = within(container);
    const nothingToSave = () => {
      expect(pageText(container)).toMatch(/nothing was changed/);
      expect(q.queryByRole('button', { name: /Download New Secrets/ })).toBeNull();
      expect(q.queryByRole('checkbox')).toBeNull();
      expect(q.getByRole('button', { name: /Next: Network/ }).disabled).toBe(false);
    };
    nothingToSave();
    // and the same on coming back to the step
    await click(api, q.getByRole('button', { name: /Next: Network/ }));
    await click(api, q.getByRole('button', { name: /Back: Secrets/ }));
    nothingToSave();
    expect(api.callsTo(SECRETS, 'POST')).toHaveLength(1);
  });

  const EMPTY = { keys: [], secrets: {}, kept: [], file: '/compose/.env' };
  const stillAsked = (container) => {
    const q = within(container);
    expect(pageText(container)).not.toMatch(/nothing was changed/);
    expect(q.getByRole('button', { name: /Next: Network/ }).disabled).toBe(true);
    expect(q.getByRole('checkbox').checked).toBe(false);
    expect(sessionStorage.getItem('setup_data')).not.toMatch(/mock-generated-secret/);
  };

  it('failure, then Retry returns empty: the backup is still asked for', async () => {
    let calls = 0;
    atStep(2, { profile: 'inference-huihui-fp8-dual' });
    const { container, api } = await renderPage('/setup', {
      overrides: {
        ...incomplete,
        [`POST ${SECRETS}`]: () => { calls += 1; return calls === 1 ? reply(502, { detail: 'bad gateway' }) : EMPTY; },
      },
    });
    await click(api, within(container).getByRole('button', { name: 'Retry' }));
    expect(pageText(container)).toMatch(/not known whether secrets were generated/);
    stillAsked(container);
  });

  it.each([
    ['before', [0, 1]],
    ['after', [1, 0]],
  ])('Back and forward during the request, the first answer %s the empty one', async (_name, order) => {
    const release = [];
    atStep(2, { profile: 'inference-huihui-fp8-dual' });
    const api = createMockApi({
      overrides: {
        ...incomplete,
        [`POST ${SECRETS}`]: () => {
          const answer = release.length === 0 ? d.setupSecrets() : EMPTY;
          return new Promise((resolve) => { release.push(() => resolve(answer)); });
        },
      },
    });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    window.location.hash = '#/setup';
    captureConsole();
    const { container } = render(<AppProvider><App /></AppProvider>);
    const press = async (name, held) => {
      await act(async () => { fireEvent.click(within(container).getByRole('button', { name })); });
      await settle(api, { held });
    };
    await settle(api, { held: 1 });
    await press(/Back: Loadout/, 1);
    await press(/Next: Secrets/, 2);
    expect(release).toHaveLength(2);
    for (const [done, i] of order.entries()) {
      await act(async () => { release[i](); });
      await settle(api, { held: 1 - done });
    }
    stillAsked(container);
  });

  it('a reload during the request: the empty answer does not drop the prompt', async () => {
    atStep(2, { profile: 'inference-huihui-fp8-dual', secretsRequested: true });
    const { container } = await renderPage('/setup', {
      overrides: { ...incomplete, [`POST ${SECRETS}`]: () => EMPTY },
    });
    stillAsked(container);
  });

  it('names the download after what it holds: the new values only', async () => {
    const blobs = [];
    const names = [];
    const { createObjectURL, revokeObjectURL } = URL;
    URL.createObjectURL = (blob) => { blobs.push(blob); return 'blob:secrets'; };
    URL.revokeObjectURL = () => {};
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () { names.push(this.download); });
    try {
      atStep(2, { profile: 'inference-huihui-fp8-dual' });
      const { container, api } = await renderPage('/setup', { overrides: incomplete });
      await click(api, within(container).getByRole('button', { name: /Download New Secrets/ }));
      expect(names).toEqual(['kovati-new-secrets.env']);
      const text = await new Promise((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.readAsText(blobs[0]);
      });
      expect(text).toBe('POSTGRES_PASSWORD=mock-generated-secret');
    } finally {
      Object.assign(URL, { createObjectURL, revokeObjectURL });
      vi.restoreAllMocks();
    }
  });
});
