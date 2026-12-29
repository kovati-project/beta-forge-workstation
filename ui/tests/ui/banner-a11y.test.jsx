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
    sessionStorage.setItem('setup_data', JSON.stringify({ profile: 'inference-huihui-fp8-dual' }));
    const view = await renderPage('/setup', {
      overrides: {
        'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
        'POST /activate/inference-huihui-fp8-dual': answerActivate,
      },
    });
    const q = within(view.container);
    const button = () => q.getByRole('button', { name: 'Start inference-huihui-fp8-dual' });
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
    expect(section.querySelector('.step-error[role="alert"]').textContent).toBe('Could not start inference-huihui-fp8-dual: broken');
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
      overrides: { 'POST /api/secrets/LANGFUSE_DB_PASSWORD/rotate': refuse(SWITCHING) },
    });
    const section = container.querySelector('.secrets-section');
    const [region] = emptyStatuses(section);
    await click(api, within(section).getAllByRole('button', { name: 'Rotate' }).find((b) => !b.disabled));
    await confirmIfAsked(api);
    // a list of rotation outcomes, each with its own dismiss button
    expect(region.querySelector('.warning-banner').textContent).toBe(`Busy: ${SWITCHING}`);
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

describe('Stack management status regions', () => {
  const update = async (overrides) => {
    const view = await renderPage('/settings', { overrides });
    const section = view.container.querySelector('.stack-section');
    const regions = emptyStatuses(section);
    expect(regions.map((r) => r.textContent)).toEqual(['', '', '', '']);
    await click(view.api, within(section).getByRole('button', { name: 'Update Images' }));
    await answer(view.api, 'Update Images');
    return { section, regions };
  };

  it('the update notice arrives in the region that was already there', async () => {
    const { regions: [notice] } = await update({});
    expect(notice.isConnected).toBe(true);
    expect(notice.textContent).toBe('Update complete.');
    expect(notice.className).toBe('success-banner');
  });

  it('a refused update arrives in the region that was already there', async () => {
    const { regions: [, busy] } = await update({ 'POST /api/stack/update': refuse(SWITCHING) });
    expect(busy.isConnected).toBe(true);
    expect(busy.textContent).toBe(`Busy: ${SWITCHING}`);
    expect(busy.className).toBe('warning-banner');
  });
});

describe('Operations status regions', () => {
  const open = async (overrides) => {
    const view = await renderPage('/operations', { overrides });
    await click(view.api, within(view.container).getByRole('tab', { name: 'Maintenance' }));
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

// What finished while its region was not on the page must not be in it when it
// appears: the region is noted as it is inserted, then has to receive the text.
describe('Operations outcomes delivered on return', () => {
  // The first element matching `selector` to be inserted, with its text then.
  const onInsert = (selector) => {
    const seen = {};
    const observer = new MutationObserver(() => {
      const region = document.querySelector(selector);
      if (!region) return;
      Object.assign(seen, { region, text: region.textContent });
      observer.disconnect();
    });
    observer.observe(document.body, { childList: true, subtree: true });
    return seen;
  };
  const go = async (api, hash) => {
    await act(async () => { window.location.hash = hash; });
    await settle(api);
  };

  it('a restart that finished while away arrives in the region after it', async () => {
    let finish;
    const held = new Promise((resolve) => { finish = resolve; });
    const api = createMockApi();
    const mockFetch = api.fetch;
    api.fetch = async (input, init) => {
      if (String(input).includes('/api/operations/restart-service')) await held;
      return mockFetch(input, init);
    };
    const { container } = await renderPage('/operations', { api });
    await click(api, within(container).getByRole('tab', { name: /^Services \(/ }));
    await click(api, [...container.querySelectorAll('.btn-restart')].find((b) => !b.disabled));
    await confirmIfAsked(api);
    await go(api, '#/settings');
    await act(async () => { finish(); });
    await settle(api);

    const seen = onInsert('.ops-header [role="status"][aria-atomic="false"]');
    await go(api, '#/operations');
    expect(seen.text).toBe('');
    await vi.waitFor(() => expect(seen.region.textContent).toContain('restarted'));
    expect(seen.region.isConnected).toBe(true);
  });

  it('a backup that ended on another tab arrives in the region after it', async () => {
    const { container, api } = await renderPage('/operations');
    const tab = (name) => within(container).getByRole('tab', { name });
    await click(api, tab('Maintenance'));
    await click(api, within(container).getByRole('button', { name: 'Start Backup' }));
    await confirmIfAsked(api);
    await vi.waitFor(() => expect(container.querySelector('.backup-run-result')).not.toBeNull());
    const result = container.querySelector('.backup-run-result').textContent;
    await click(api, tab('Health'));

    const seen = onInsert('.backup-run [role="status"]');
    await click(api, tab('Maintenance'));
    expect(seen.text).toBe('');
    await vi.waitFor(() => expect(seen.region.textContent).toBe(result));
    expect(seen.region.isConnected).toBe(true);
  });
});

describe('the Models tab restart notice', () => {
  const restart = async (message) => {
    // pair-a is only stopped and started while its loadout is the active one
    const mock = createMockApi({
      activeProfile: 'inference-pair-a', overrides: { 'POST /api/services/vllm-pair-a/start': refuse(message) },
    });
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

  it.each([
    ['failed:', 'failed.'],
    ['failed; ', 'failed.'],
    ['failed :', 'failed.'],
    ['done.:', 'done.'],
    ['done.”', 'done.”'],
    ['done.’', 'done.’'],
    ['(see the log.)', '(see the log.)'],
    ['failed (“disk full.”)', 'failed (“disk full.”)'],
    ['waiting…', 'waiting…'],
    ['waiting…”', 'waiting…”'],
    ['waiting...', 'waiting...'],
    ['he said “no”', 'he said “no”.'],
    ['exit code (1)', 'exit code (1).'],
    ['at 10:30', 'at 10:30.'],
  ])('turns %j into %j', (text, sentence) => {
    expect(asSentence(text)).toBe(sentence);
  });
});
