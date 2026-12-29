// #282: the setup wizard stores the profile the user picks, keeps the generated secrets out of
// sessionStorage, has Back, resumes steps 5/6 without starting over, shows the real stack status on
// Complete (with Retry when completing fails), and a new install is sent to /setup.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked } from './dialogHelpers.jsx';
import { reply, sse } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

const incomplete = { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) };
const atStep = (step, data = {}) => {
  sessionStorage.setItem('setup_step', String(step));
  sessionStorage.setItem('setup_data', JSON.stringify(data));
};
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe('Step 2: profile choice', () => {
  it('stores the profile the user picked, not the recommended one', async () => {
    atStep(1, { hardware: { total_vram_gb: 96, gpus: [{}, {}, {}, {}] } });
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    const radios = within(container).getAllByRole('radio');
    expect(radios.map((r) => r.value)).not.toContain('inference-small');
    // the recommended one starts selected
    expect(within(container).getByRole('radio', { name: 'All 4 GPUs' }).checked).toBe(true);
    await click(api, within(container).getByRole('radio', { name: 'Two Models' }));
    await click(api, within(container).getByRole('button', { name: /Next: Secrets/ }));
    expect(JSON.parse(sessionStorage.getItem('setup_data')).profile).toBe('inference-huihui-fp8-dual');
  });
});

describe('Step 2: no recommendation', () => {
  const none = /No loadout recommendation could be made/;
  const open = async (answer) => {
    atStep(1, { hardware: { total_vram_gb: 96, gpus: [{}, {}, {}, {}] } });
    const page = await renderPage('/setup', {
      overrides: { ...incomplete, 'POST /api/setup/recommend': answer },
    });
    return { ...page, q: within(page.container) };
  };

  it.each([
    ['the request fails', () => reply(500, { detail: 'probe data unusable' }), /made: probe data unusable/],
    ['the answer has none', () => ({ reason: 'unknown hardware' }), /made\./],
    ['it names a loadout with no card', () => ({ recommended: 'inference-small' }), /made\./],
  ])('says so when %s, and lets the user pick', async (_name, answer, said) => {
    const { container, api, q } = await open(answer);
    expect(q.getByRole('alert').textContent).toMatch(none);
    expect(q.getByRole('alert').textContent).toMatch(said);
    expect(pageText(container)).not.toMatch(/we recommend|★/);
    const next = () => q.getByRole('button', { name: /Next: Secrets/ });
    expect(next().disabled).toBe(true);
    await click(api, q.getByRole('radio', { name: 'Idle' }));
    expect(next().disabled).toBe(false);
  });

  it('says nothing of the kind when there is one', async () => {
    const { container } = await open(() => d.setupRecommend());
    expect(pageText(container)).not.toMatch(none);
    expect(pageText(container)).toMatch(/we recommend the starred loadout/);
  });
});

describe('Step 3: secrets', () => {
  it('are never written to sessionStorage', async () => {
    atStep(2, { profile: 'inference-huihui-fp8-dual' });
    const { container } = await renderPage('/setup', { overrides: incomplete });
    expect(pageText(container)).toMatch(/Next: Network/);
    expect(sessionStorage.getItem('setup_data')).not.toMatch(/"secrets"|mock-generated-secret/);
  });

  it('a tab that stored them before is cleaned on load', async () => {
    atStep(3, { profile: 'inference-huihui-fp8-dual', secrets: { LANGFUSE_DB_PASSWORD: 'plaintext-secret' } });
    await renderPage('/setup', { overrides: incomplete });
    expect(sessionStorage.getItem('setup_data')).not.toMatch(/plaintext-secret/);
    expect(JSON.parse(sessionStorage.getItem('setup_data')).profile).toBe('inference-huihui-fp8-dual');
  });
});

describe('Back and resume', () => {
  it('Back goes to the previous step and keeps the earlier choice', async () => {
    atStep(2, { profile: 'inference-huihui-fp8-dual', hardware: { total_vram_gb: 96, gpus: [{}] } });
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    await click(api, within(container).getByRole('button', { name: /Back: Loadout/ }));
    expect(pageText(container)).toMatch(/Step 2/);
    expect(within(container).getByRole('radio', { name: 'Two Models' }).checked).toBe(true);
    expect(sessionStorage.getItem('setup_step')).toBe('1');
  });

  it('remembers the finished steps across a reload', async () => {
    atStep(2, { profile: 'inference-huihui-fp8-dual' });
    sessionStorage.setItem('setup_completed', JSON.stringify([0, 1]));
    const { container } = await renderPage('/setup', { overrides: incomplete });
    const text = pageText(container);
    expect(text).toMatch(/✓Hardwarecompleted✓Loadoutcompleted/);
  });
});

describe('Steps 5/6 resume', () => {
  it('a finished pull is not started again on resume', async () => {
    atStep(4, { profile: 'inference-huihui-fp8-dual', provisioned: true });
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    expect(api.callsTo('/api/setup/provision')).toEqual([]);
    expect(pageText(container)).toMatch(/Next: Validate/);
  });

  it('a pull that finishes is remembered', async () => {
    atStep(4, { profile: 'inference-huihui-fp8-dual' });
    const { api } = await renderPage('/setup', {
      overrides: { ...incomplete, 'POST /api/setup/provision': () => sse(['Progress: 1/1', '✓ All images provisioned']) },
    });
    expect(api.callsTo('/api/setup/provision')).toHaveLength(1);
    expect(JSON.parse(sessionStorage.getItem('setup_data')).provisioned).toBe(true);
  });

  it('lists a service the host opted out of, not as passed, and lets the step pass', async () => {
    atStep(5, { profile: 'inference-huihui-fp8-dual', provisioned: true });
    const line = '◇ langfuse: opted out in DISABLED_SERVICES, not checked';
    const { container } = await renderPage('/setup', {
      overrides: { ...incomplete, 'POST /api/setup/validate': () => sse(
        ['✓ Secrets', line, 'Progress: 1/1', '✓ Validation complete']) },
    });
    const item = [...container.querySelectorAll('.check-item')].find((el) => el.textContent === line);
    expect(item.classList.contains('passed')).toBe(false);
    expect(pageText(container)).toMatch(/1 \/ 1 checks passing/);
    expect(within(container).getByRole('button', { name: /Next: Complete/ })).toBeTruthy();
  });

  it('a passed validation is not run again on resume', async () => {
    atStep(5, { profile: 'inference-huihui-fp8-dual', provisioned: true, validated: true });
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    expect(api.callsTo('/api/setup/validate')).toEqual([]);
    expect(pageText(container)).toMatch(/Next: Complete/);
  });
});

describe('Step 1 Retry', () => {
  it('probes again in place instead of reloading the page', async () => {
    let failing = true;
    atStep(0);
    const { container, api } = await renderPage('/setup', {
      overrides: { ...incomplete, 'POST /api/setup/probe': () => (failing ? reply(500, { detail: 'nvidia-smi missing' }) : d.setupProbe()) },
    });
    expect(pageText(container)).toMatch(/GPU detection failed/);
    failing = false;
    const before = api.callsTo('/api/setup/probe').length;
    await click(api, within(container).getByRole('button', { name: 'Retry' }));
    expect(api.callsTo('/api/setup/probe').length).toBe(before + 1);
  });
});

describe('Step 4: the saved network choice', () => {
  const box = (container) => within(container).getByRole('checkbox', { name: /Enable Caddy reverse proxy/ });
  const post = async (overrides, tick = false) => {
    atStep(3, { profile: 'inference-huihui-fp8-dual' });
    const page = await renderPage('/setup', { overrides: { ...incomplete, ...overrides } });
    if (tick) await click(page.api, box(page.container));
    const checked = box(page.container).checked;
    await click(page.api, within(page.container).getByRole('button', { name: /Continue/ }));
    return { ...page, checked, body: page.api.callsTo('/api/setup/network', 'POST')[0].body };
  };
  const off = { 'GET /api/setup/network': () => ({ caddy_enabled: false }) };
  const answerOff = { 'POST /api/setup/network': () => ({ wireguard_pubkey: 'key=', caddy_enabled: false }) };

  it('is shown and sent back, not replaced by "on"', async () => {
    const { container, checked, body } = await post({ ...off, ...answerOff });
    expect(checked).toBe(false);
    expect(body).toEqual({ enable_caddy: false });
    expect(pageText(container)).toMatch(/Caddy Reverse ProxyDisabled/);
  });

  it('can be changed', async () => {
    const { checked, body } = await post(off, true);
    expect(checked).toBe(true);
    expect(body).toEqual({ enable_caddy: true });
  });

  const unreadable = {
    'GET /api/setup/network': () => reply(503, { detail: { message: 'docker/.env cannot be read' } }),
  };
  const note = /Could not read the saved choice/;

  it('is left alone when it cannot be read: nothing is sent, the answer is shown', async () => {
    const { container, body } = await post({ ...unreadable, ...answerOff });
    expect(body).toEqual({});
    expect(pageText(container)).toMatch(/Caddy Reverse ProxyDisabled/);
  });

  it('is shown as unknown, not ticked, when it cannot be read; a click decides it', async () => {
    atStep(3, { profile: 'inference-huihui-fp8-dual' });
    const { container, api } = await renderPage('/setup', { overrides: { ...incomplete, ...unreadable } });
    expect(box(container).checked).toBe(false);
    expect(box(container).indeterminate).toBe(true);
    expect(pageText(container)).toMatch(note);
    await click(api, box(container));
    expect(box(container).checked).toBe(true);
    expect(box(container).indeterminate).toBe(false);
    expect(pageText(container)).not.toMatch(note);
  });
});

describe('sizes are binary', () => {
  it('Step 1 and Step 2 label what the probe reports GiB', async () => {
    atStep(0);
    const first = await renderPage('/setup', { overrides: incomplete });
    expect(pageText(first.container)).toMatch(/251\.6 GiB RAM/);
    expect(pageText(first.container)).toMatch(/24 GiB/);
    expect(pageText(first.container)).toMatch(/6800 GiB total · 1950 GiB free/);
    await click(first.api, within(first.container).getByRole('button', { name: /Next: Loadout/ }));
    expect(pageText(first.container)).toMatch(/96 GiB VRAM, 4 GPUs/);
    expect(pageText(first.container)).not.toMatch(/\d ?GB\b(?!\/s)/);
  });
});

describe('Step 4 Copy without navigator.clipboard (plain HTTP)', () => {
  it('does not throw', async () => {
    const saved = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    try {
      atStep(3, { profile: 'inference-huihui-fp8-dual' });
      const { container, api, con } = await renderPage('/setup', { overrides: incomplete });
      await click(api, within(container).getByRole('button', { name: /Continue/ }));
      await click(api, within(container).getByRole('button', { name: 'Copy WireGuard public key' }));
      // jsdom has no execCommand('copy'): the fallback reports it instead of throwing
      expect(pageText(container)).toMatch(/Copied|Could not copy here/);
      expect(con.unexpected()).toEqual([]);
    } finally {
      if (saved) Object.defineProperty(navigator, 'clipboard', saved);
      else delete navigator.clipboard;
    }
  });
});

describe('Step 7: Complete', () => {
  it('shows the real /status and no invented numbers or localhost links', async () => {
    atStep(6, { profile: 'inference-huihui-fp8-dual' });
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    const text = pageText(container);
    expect(text).toMatch(/Setup is complete/);
    expect(text).not.toMatch(/23 services running/);
    expect(text).toMatch(/Active now: inference-4gpu/);
    expect(api.callsTo('/status')).not.toEqual([]);
    expect(container.querySelector('a[href*="localhost"]')).toBeNull();
    // the chosen profile can be started from here
    await click(api, within(container).getByRole('button', { name: 'Start inference-huihui-fp8-dual' }));
    await confirmIfAsked(api);   // another loadout is active (#399)
    expect(api.callsTo('/activate/inference-huihui-fp8-dual', 'POST')).toHaveLength(1);
  });

  it('shows the error with Retry when marking complete fails, and does not say it is done', async () => {
    let failing = true;
    atStep(6, { profile: 'inference-huihui-fp8-dual' });
    const { container, api } = await renderPage('/setup', {
      overrides: { ...incomplete, 'POST /api/setup/complete': () => (failing ? reply(500, { detail: 'flag not writable' }) : { status: 'complete' }) },
    });
    expect(pageText(container)).toMatch(/Could not mark setup complete: flag not writable/);
    expect(pageText(container)).not.toMatch(/Setup is complete/);
    failing = false;
    await click(api, within(container).getByRole('button', { name: 'Retry' }));
    expect(pageText(container)).toMatch(/Setup is complete/);
    expect(sessionStorage.getItem('setup_step')).toBeNull();
  });
});

describe('first-run gate', () => {
  it('sends a new install to /setup on the first page of the session', async () => {
    const { container } = await renderPage('/dashboard', { overrides: incomplete });
    expect(window.location.hash).toBe('#/setup');
    expect(pageText(container)).toMatch(/Step 1: Hardware Detection/);
  });

  it('"Skip for now" leaves the wizard without marking setup complete, and it stays left', async () => {
    const { container, api } = await renderPage('/dashboard', { overrides: incomplete });
    expect(window.location.hash).toBe('#/setup');
    await click(api, within(container).getByRole('button', { name: /Skip for now/ }));
    expect(window.location.hash).toBe('#/dashboard');
    expect(api.callsTo('/api/setup/complete')).toEqual([]);
    // later navigation is not sent back to the wizard
    await act(async () => { window.location.hash = '#/settings'; });
    await settle(api);
    await act(async () => { window.location.hash = '#/dashboard'; });
    await settle(api);
    expect(window.location.hash).toBe('#/dashboard');
    expect(pageText(container)).not.toMatch(/Hardware Detection/);
  });

  it('checks only once per session: a later page load is not redirected', async () => {
    const { unmount } = await renderPage('/dashboard', { overrides: incomplete });
    expect(window.location.hash).toBe('#/setup');
    unmount();
    // the same tab loads the app again (reload) on another page
    const { api } = await renderPage('/loadout', { overrides: incomplete });
    expect(window.location.hash).toBe('#/loadout');
    expect(api.callsTo('/api/setup/status')).toEqual([]);
  });

  it('a re-run from Settings can be left', async () => {
    let reset = false;
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const { container, api } = await renderPage('/settings', {
      overrides: {
        'DELETE /api/setup/completion-flag': () => { reset = true; return { status: 'deleted' }; },
        'GET /api/setup/status': () => ({ complete: !reset, source: reset ? 'reset' : 'flag', flag_path: '/data/.setup-complete' }),
      },
    });
    await click(api, within(container).getByRole('button', { name: /Re-run First-Boot Wizard/ }));
    await confirmIfAsked(api);   // the in-page confirm (#286)
    expect(pageText(container)).toMatch(/Step 1: Hardware Detection/);
    await click(api, within(container).getByRole('button', { name: /Skip for now/ }));
    expect(window.location.hash).toBe('#/dashboard');
    await act(async () => { window.location.hash = '#/settings'; });
    await settle(api);
    expect(window.location.hash).toBe('#/settings');
    expect(pageText(container)).not.toMatch(/Hardware Detection/);
    confirm.mockRestore();
  });

  it('leaves a set-up install on its page', async () => {
    await renderPage('/dashboard');
    expect(window.location.hash).toBe('#/dashboard');
  });

  it('does not block the app when the status cannot be read', async () => {
    await renderPage('/dashboard', { overrides: { 'GET /api/setup/status': () => reply(500, { detail: 'boom' }) } });
    expect(window.location.hash).toBe('#/dashboard');
  });

  it('no exit on Complete (setup is already marked done there)', async () => {
    atStep(6, { profile: 'inference-huihui-fp8-dual' });
    const { container } = await renderPage('/setup', { overrides: incomplete });
    expect(within(container).queryByRole('button', { name: /Skip for now/ })).toBeNull();
  });
});

describe('Step 4 labels (#286)', () => {
  it('the Caddy checkbox and the key copy button have names', async () => {
    atStep(3, { profile: 'inference-huihui-fp8-dual' });
    const { container, api } = await renderPage('/setup', { overrides: incomplete });
    const caddy = within(container).getByRole('checkbox', { name: /Enable Caddy reverse proxy/ });
    expect(caddy.checked).toBe(true);
    // The heading above it is not a <label> that labels nothing.
    expect(container.querySelector('.form-group > label:not(.checkbox-label)')).toBeNull();
    await click(api, within(container).getByRole('button', { name: /Continue/ }));
    expect(within(container).getByRole('button', { name: 'Copy WireGuard public key' })).toBeTruthy();
  });
});
