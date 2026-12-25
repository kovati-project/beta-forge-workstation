// Follow-ups to #548. A role="status" region has to be there, empty, before its
// text arrives, or some screen readers say nothing: each case below takes the
// region first and checks that the same element receives the message. Also the
// setup wizard's and the assistant's busy rendering, and the punctuation of the
// Models tab's restart notice.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { asSentence } from '../../src/utils/apiErrors';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import { renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked } from './dialogHelpers.jsx';

const SWITCHING = 'Profile switch in progress';
const refuse = (message) => () => reply(409, { detail: { message, code: 'busy' } });
const fail = (message) => () => reply(500, { detail: { message } });
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
// The empty status regions under `root` (a LiveStatus with nothing in it).
const emptyStatuses = (root) => [...root.querySelectorAll('.live-empty[role="status"]')];

describe('the setup wizard, when a switch is already running', () => {
  const start = async (answerActivate) => {
    sessionStorage.setItem('setup_step', '6');
    sessionStorage.setItem('setup_data', JSON.stringify({ profile: 'dual-stack' }));
    const view = await renderPage('/setup', {
      overrides: {
        'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
        'POST /activate/dual-stack': answerActivate,
      },
    });
    const q = within(view.container);
    const button = () => q.getByRole('button', { name: 'Start dual-stack' });
    const section = view.container.querySelector('.handoff-section');
    const [region] = emptyStatuses(section);
    expect(region?.textContent).toBe('');
    await click(view.api, button());
    await confirmIfAsked(view.api);
    return { section, region, button };
  };

  it('says so in amber, in the status region that was already there', async () => {
    const { section, region, button } = await start(refuse(SWITCHING));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toBe(`Busy: ${SWITCHING}`);
    expect(region.className).toBe('step-busy');
    expect(section.querySelector('.step-error')).toBeNull();
    expect(button().disabled).toBe(false);
  });

  it('keeps a failure an alert, outside the status region', async () => {
    const { section, region } = await start(fail('broken'));
    expect(region.textContent).toBe('');
    expect(section.querySelector('.step-error[role="alert"]').textContent).toBe('Could not start dual-stack: broken');
  });
});

describe('an assistant proposal', () => {
  const confirmProposal = async (answerConfirm) => {
    const view = await renderPage('/loadout', { overrides: { 'POST /api/assistant/confirm': answerConfirm } });
    const q = within(view.container);
    await act(async () => {
      fireEvent.change(q.getByPlaceholderText(/Ask about or change loadouts/), { target: { value: 'switch' } });
    });
    await click(view.api, q.getByRole('button', { name: 'Send' }));
    const card = view.container.querySelector('.la-proposal');
    const [region] = emptyStatuses(card);
    expect(region?.textContent).toBe('');
    await click(view.api, q.getByRole('button', { name: 'Confirm' }));
    return { card, region, q };
  };

  it('is amber in its status region when busy, and keeps the Confirm button', async () => {
    const { card, region, q } = await confirmProposal(refuse(SWITCHING));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toBe(`Busy: ${SWITCHING}`);
    expect(region.className).toBe('la-action-warn');
    expect(card.querySelector('[role="alert"]')).toBeNull();
    expect(q.getByRole('button', { name: 'Confirm' }).disabled).toBe(false);
  });

  it('keeps a failure an alert, outside the status region', async () => {
    const { card, region } = await confirmProposal(fail('broken'));
    expect(region.textContent).toBe('');
    expect(card.querySelector('[role="alert"]').textContent).toBe('broken');
  });
});

describe('Settings status regions', () => {
  it('a refused secret rotation arrives in the region that was already there', async () => {
    const { container, api } = await renderPage('/settings', {
      overrides: { 'POST /api/secrets/POSTGRES_PASSWORD/rotate': refuse(SWITCHING) },
    });
    const section = container.querySelector('.secrets-section');
    const [region] = emptyStatuses(section);
    await click(api, within(section).getAllByRole('button', { name: 'Rotate' }).find((b) => !b.disabled));
    await confirmIfAsked(api);
    expect(region.textContent).toBe(`Busy: ${SWITCHING}`);
    expect(region.className).toBe('warning-banner');
  });

  it('a refused config save arrives in the region that was already there', async () => {
    const { container, api } = await renderPage('/settings', {
      overrides: { 'PATCH /api/config/HF_TOKEN': refuse(SWITCHING) },
    });
    const section = container.querySelector('.config-section');
    const [region] = emptyStatuses(section);
    await click(api, within(section).getAllByRole('button', { name: /edit|set/i })[0]);
    fireEvent.change(section.querySelector('input'), { target: { value: 'fake-value' } });
    await click(api, within(section).getByRole('button', { name: /save/i }));
    await confirmIfAsked(api);
    expect(region.textContent).toBe(`Busy: ${SWITCHING}`);
    expect(region.className).toBe('warning-banner');
  });
});

describe('Operations status regions', () => {
  const open = async (overrides) => {
    const view = await renderPage('/operations', { overrides });
    await click(view.api, within(view.container).getByRole('button', { name: 'Maintenance' }));
    return view;
  };
  const updateImages = async (view) => {
    await click(view.api, within(view.container).getByRole('button', { name: 'Update Images' }));
    await answer(view.api, 'Update Images');
  };

  it('an action notice arrives in the region that was already there', async () => {
    const view = await open({ 'POST /api/stack/update': refuse('wait your turn') });
    const header = view.container.querySelector('.ops-header');
    const [region] = emptyStatuses(header);
    await updateImages(view);
    expect(region.textContent).toBe('Busy: wait your turn');
    expect(header.querySelector('[role="alert"]')).toBeNull();
  });

  it('a failure is one alert, and the status region stays empty', async () => {
    const view = await open({ 'POST /api/stack/update': fail('broken') });
    const header = view.container.querySelector('.ops-header');
    const [region] = emptyStatuses(header);
    await updateImages(view);
    expect(region.textContent).toBe('');
    expect(header.querySelectorAll('[role="alert"]')).toHaveLength(1);
    expect(header.querySelector('[role="alert"]').textContent).toContain('broken');
  });

  it('the backup result arrives in a region that was there before the run', async () => {
    const view = await open({});
    const card = within(view.container).getByRole('button', { name: 'Start Backup' }).closest('.maintenance-card');
    const [region] = emptyStatuses(card);
    expect(region?.textContent).toBe('');
    expect(card.querySelector('.backup-run')).toBeNull();
    await click(view.api, within(card).getByRole('button', { name: 'Start Backup' }));
    await confirmIfAsked(view.api);
    await vi.waitFor(() => expect(region.textContent).not.toBe(''));
    expect(region.isConnected).toBe(true);
    expect(region.classList.contains('notice-banner')).toBe(true);
  });
});

describe('the Models tab restart notice', () => {
  const restart = async (message) => {
    const mock = createMockApi({ overrides: { 'POST /api/services/vllm-pair-a/start': refuse(message) } });
    const { container, api } = await renderPage('/resources?tab=models', { api: mock });
    await click(api, container.querySelector('.restart-btn'));
    await confirmIfAsked(api);
    // the restart waits a second between stop and start
    return vi.waitFor(() => {
      const notice = container.querySelector('.busy-message[role="status"]');
      expect(notice).not.toBeNull();
      return notice.textContent;
    }, { timeout: 4000 });
  };
  const LEFT = 'This restart stopped vllm-pair-a but did not start it.';

  it('ends the server message with a period before its own sentence', async () => {
    expect(await restart(SWITCHING)).toBe(`Busy: vllm-pair-a: ${SWITCHING}. ${LEFT}`);
  });

  it('adds none where the message has one', async () => {
    const message = 'vllm-pair-a is busy: a start is in progress.';
    expect(await restart(message)).toBe(`Busy: ${message} ${LEFT}`);
  });

  it('knows the other closing marks', () => {
    expect(['a!', 'a?', 'a…', 'a (b.)', 'a "b."', 'a (b)', 'a '].map(asSentence))
      .toEqual(['a!', 'a?', 'a…', 'a (b.)', 'a "b."', 'a (b).', 'a.']);
  });
});
