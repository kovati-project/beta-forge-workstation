// A button whose own action is running must not throw a keyboard user back to the
// top of the page: a disabled button loses the focus, so it is aria-disabled and
// does nothing. jsdom keeps the focus on a button that becomes disabled, so these
// check `disabled` itself (buttonState) too.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Btn } from '../../src/components/Btn';
import { BusyButton } from '../../src/components/BusyButton';
import { LiveTrainingView } from '../../src/components/LiveTrainingView';
import { AppProvider } from '../../src/context/AppContext';
import { createMockApi, error, reply, sse } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import { style } from '../cssRules.mjs';
import { buttonState, captureConsole, fakePollTimers, renderPage, settle } from './helpers.jsx';
import { openDialog, typeInDialog } from './dialogHelpers.jsx';

afterEach(() => { vi.useRealTimers(); });

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};

// Two clicks before React has rendered anything for the first one.
const twice = (el) => act(async () => { el.click(); el.click(); });
const press = (el) => act(async () => { fireEvent.click(el); });

const expectBusy = (el) => {
  expect(buttonState(el)).toBe('busy');
  expect(el.getAttribute('aria-busy')).toBe('true');
  expect(document.activeElement).toBe(el);
};

describe('BusyButton', () => {
  it('runs once for two clicks, ignores clicks while busy and keeps the focus', async () => {
    const work = deferred();
    const onClick = vi.fn(() => work.promise);
    const { rerender } = render(<Btn busy={false} onClick={onClick}>Go</Btn>);
    const button = screen.getByRole('button', { name: 'Go' });
    button.focus();

    await twice(button);
    expect(onClick).toHaveBeenCalledTimes(1);

    rerender(<Btn busy onClick={onClick}>Go</Btn>);
    expectBusy(button);
    await press(button);
    expect(onClick).toHaveBeenCalledTimes(1);

    await act(async () => { work.resolve(); });
    rerender(<Btn busy={false} onClick={onClick}>Go</Btn>);
    expect(buttonState(button)).toBe('ready');
    await press(button);
    expect(onClick).toHaveBeenCalledTimes(2);
  });

  it('stays really disabled for other reasons, which busy overrides', () => {
    const { rerender } = render(<BusyButton busy={false} disabled>Go</BusyButton>);
    const button = screen.getByRole('button', { name: 'Go' });
    expect(buttonState(button)).toBe('disabled');
    rerender(<BusyButton busy disabled>Go</BusyButton>);
    expect(buttonState(button)).toBe('busy');
  });

  // Enter in a field of a form clicks its submit button, aria-disabled or not.
  it('does not submit its form while busy', () => {
    const submit = vi.fn((e) => e.preventDefault());
    const form = (busy) => <form onSubmit={submit}><BusyButton busy={busy} type="submit">Send</BusyButton></form>;
    const { rerender } = render(form(true));
    fireEvent.click(screen.getByRole('button'));
    expect(submit).not.toHaveBeenCalled();
    rerender(form(false));
    fireEvent.click(screen.getByRole('button'));
    expect(submit).toHaveBeenCalledTimes(1);
  });
});

// Without `disabled` the browser no longer greys a button out by itself.
it.each([
  ['BackupsSection.css', '.run-backup-btn'],
  ['OperationsPanel.css', '.btn-restart'],
  ['StackManagementSection.css', '.update-all-btn'],
  ['SecretsSection.css', '.rotate-btn'],
  ['SecretsSection.css', '.rotate-all-btn'],
  ['ModelsTab.css', '.restart-btn'],
  ['ConfigSection.css', ':where(.config-section) .edit-btn'],
  ['ConfigSection.css', ':where(.config-section) .save-btn'],
  ['APIKeysSection.css', '.revoke-btn'],
  ['PlatformSetupSection.css', '.rerun-wizard-btn'],
  ['ServiceCard.css', '.logs-export'],
  ['VectorsTab.css', '.btn-delete'],
])('%s: a busy %s looks like a disabled one', (file, button) => {
  const busy = style(`components/${file}`, `${button}[aria-disabled="true"]`, '1280');
  const disabled = style(`components/${file}`, `${button}:disabled`, '1280');
  expect(Number(busy.opacity)).toBeLessThan(1);
  expect([busy.opacity, busy.cursor]).toEqual([disabled.opacity, disabled.cursor]);
});

// Renders `route`; after hold(), answers of `endpoint` wait for release().
async function openHeld(route, endpoint, answer, { overrides = {}, mock } = {}) {
  const held = { wait: null };
  const view = await renderPage(route, {
    mock,
    overrides: {
      ...overrides,
      [endpoint]: (req) => (held.wait ? held.wait.promise.then(() => answer(req)) : answer(req)),
    },
  });
  const [method, path] = endpoint.split(' ');
  return Object.assign(view, {
    q: within(view.container),
    sent: () => view.api.callsTo(path, method).length,
    hold: () => { held.wait = deferred(); },
    release: async () => {
      held.wait.resolve();
      held.wait = null;
      await settle(view.api);
    },
  });
}

const go = async (t, el) => { await press(el); await settle(t.api); };
const tab = (name) => (t) => go(t, t.q.getByRole('tab', { name }));
const named = (name) => (t) => t.q.getByRole('button', { name });
const inside = (selector, name) => (t) => within(t.container.querySelector(selector)).getByRole('button', { name });

const HALF = { name: 'half', repo_id: 'org/half', size_gb: 3 };
const withIncomplete = () => ({ ...d.vllmLocal(), incomplete_downloads: [HALF] });
const BACKUP = () => sse(['✓ Backup complete']);
const UPDATE = () => sse(['Update complete']);
const BOOM = () => error(500, 'boom');
const rotated = () => ({ status: 'rotated', services: [] });

// A download's start that the status then reports, as the backend's does.
function startsDownload() {
  let status = {};
  return {
    answer: (req) => {
      const { repo_id, local_name } = req.body;
      status = { status: 'running', repo_id, local_name, phase: 'listing', files: [] };
      return { status: 'started', new_folder: true };
    },
    overrides: { 'GET /api/models/vllm/download/status': () => status },
  };
}

// `confirm`: the label of the confirm dialog's button. `after`: what the button is
// once the request is answered ('ready' unless said).
const CASES = [
  { name: 'Settings > Backups: Run Backup Now', route: '/settings', endpoint: 'POST /api/backup/run', answer: BACKUP,
    button: inside('.backups-section', 'Run Backup Now'), confirm: 'Run backup', busy: '⟳ Backup running...' },
  { name: 'Operations: Start Backup', route: '/operations', endpoint: 'POST /api/backup/run', answer: BACKUP,
    prepare: tab('Maintenance'), button: named('Start Backup'), confirm: 'Run backup', busy: 'Backing up...' },
  { name: 'Storage: Run Backup Now', route: '/resources?tab=storage', endpoint: 'POST /api/backup/run', answer: BACKUP,
    button: named('Run Backup Now'), confirm: 'Run backup', busy: 'Running…' },
  { name: 'Operations: Update Images', route: '/operations', endpoint: 'POST /api/stack/update', answer: UPDATE,
    prepare: tab('Maintenance'), button: named('Update Images'), confirm: 'Update Images', busy: 'Updating...' },
  { name: 'Settings > Stack: Update Images', route: '/settings', endpoint: 'POST /api/stack/update', answer: UPDATE,
    button: inside('.stack-section', 'Update Images'), confirm: 'Update Images', busy: '⟳ Updating images...' },
  { name: 'Settings > Stack: Roll back', route: '/settings', endpoint: 'POST /api/stack/rollback/prometheus',
    answer: () => ({ service: 'prometheus', image: 'prom/prometheus:v3', image_id: 'sha256:cccc', verified: true }),
    button: named('Roll back prometheus'), confirm: 'Roll back', busy: 'Rolling back…' },
  { name: 'Secrets: Rotate', route: '/settings', endpoint: 'POST /api/secrets/LANGFUSE_DB_PASSWORD/rotate', answer: rotated,
    button: (t) => within(t.q.getByText('LANGFUSE_DB_PASSWORD').closest('tr')).getByRole('button'),
    confirm: 'Rotate', busy: '⟳ Rotating...' },
  { name: 'Secrets: Rotate All', route: '/settings', endpoint: 'POST /api/secrets/rotate-all', answer: rotated,
    button: named('Rotate All Secrets'), confirm: 'Rotate All', phrase: 'rotate all', busy: '⟳ Rotating all...' },
  { name: 'Operations: Restart a service', route: '/operations', endpoint: 'POST /api/operations/restart-service',
    answer: () => ({ service: 'x', current_status: 'running' }), prepare: tab(/^Services/),
    button: (t) => [...t.container.querySelectorAll('.btn-restart')].find((b) => !b.disabled),
    confirm: 'Restart', busy: 'Restarting...' },
  { name: 'Models: Restart Service', route: '/resources?tab=models', endpoint: 'POST /api/services/vllm-pair-a/stop',
    answer: BOOM, button: (t) => t.container.querySelector('.restart-btn'), confirm: 'Restart', busy: 'Restarting…' },
  { name: 'Models: Load over another model', route: '/resources?tab=models', endpoint: 'POST /api/models/vllm/activate',
    answer: () => ({ status: 'active' }), button: named('Load huihui-qwen3-coder'), confirm: 'Replace', busy: 'Loading…' },
  { name: 'Models: Register', route: '/resources?tab=models', endpoint: 'POST /api/models/local/register',
    answer: BOOM, button: named('Register'), busy: 'Registering…' },
  { name: 'Models: Rescan', route: '/resources?tab=models', endpoint: 'GET /api/models/local', answer: d.localModels,
    button: named('Rescan'), busy: 'Scanning…' },
  { name: 'Models: Delete an incomplete download', route: '/resources?tab=models',
    endpoint: 'DELETE /api/models/vllm/incomplete/half', answer: BOOM,
    overrides: { 'GET /api/models/vllm/local': withIncomplete },
    button: named('Delete half'), confirm: 'Delete', busy: 'Deleting…' },
  { name: 'Models: Download by repo id', route: '/resources?tab=models', endpoint: 'POST /api/models/vllm/download',
    ...startsDownload(),
    prepare: async (t) => {
      await act(async () => { fireEvent.change(t.q.getByLabelText('Repo ID'), { target: { value: 'org/new' } }); });
    },
    button: named('Download'), busy: 'Starting…', after: 'busy' },
  { name: 'Browse: Download for vLLM', route: '/resources?tab=models', endpoint: 'POST /api/models/vllm/download',
    ...startsDownload(),
    prepare: async (t) => {
      await tab('Browse Hugging Face')(t);
      await go(t, t.q.getByRole('button', { name: 'Search' }));
    },
    button: named('Download for vLLM'), busy: 'Download for vLLM', after: 'busy' },
  { name: 'Browse: Search', route: '/resources?tab=models', endpoint: 'GET /api/models/hf/search',
    answer: () => d.hfSearch('x'), prepare: tab('Browse Hugging Face'), button: named('Search'), busy: 'Searching…' },
  { name: 'Alert channels: Send test', route: '/monitor/alerts', endpoint: 'POST /api/alerts/channels/test',
    answer: d.alertChannelsTest, button: named('Send test'), busy: 'Sending...' },
  { name: 'Settings > Backups: Delete', route: '/settings', endpoint: 'DELETE /api/backup/20261128-060000', answer: BOOM,
    button: named('Delete backup from 2026-11-28 06:00'), confirm: 'Delete', busy: 'Deleting…' },
  { name: 'API keys: Revoke', route: '/expose', endpoint: 'DELETE /api/keys/legacy', answer: BOOM,
    button: named('Revoke API key legacy'), confirm: 'Revoke', busy: 'Revoke' },
  { name: 'Platform setup: Re-run wizard', route: '/settings', endpoint: 'DELETE /api/setup/completion-flag',
    answer: BOOM, button: named('Re-run First-Boot Wizard'), confirm: 'Re-open wizard', busy: 'Re-opening…' },
  { name: 'Dashboard: Stop All', route: '/dashboard', endpoint: 'POST /stop', answer: BOOM,
    button: named('Stop All'), confirm: 'Stop all', busy: 'Stopping…' },
  { name: 'Tools: Export logs', route: '/tools?focus=searxng', endpoint: 'GET /api/services/searxng/logs',
    answer: () => reply(500, { detail: 'boom' }), button: named('Export'), busy: 'Exporting…' },
  { name: 'Monitor > Logs: Download', route: '/monitor/logs', endpoint: 'GET /api/services/loadout-manager/logs',
    answer: (r) => (r.query.get('download') ? error(500, 'boom') : { logs: [] }),
    button: named('Download'), busy: 'Downloading…' },
  { name: 'Loadout editor: Save', route: '/loadout', endpoint: 'PUT /loadouts/my-coder-pair', answer: BOOM,
    prepare: (t) => go(t, t.q.getByRole('button', { name: 'Edit' })),
    button: () => within(openDialog()).getByRole('button', { name: 'Save' }), busy: 'Saving…' },
];

describe('the button that started an action', () => {
  it.each(CASES)('$name: keeps the focus, and a second press sends nothing', async (c) => {
    const t = await openHeld(c.route, c.endpoint, c.answer, { overrides: c.overrides });
    await c.prepare?.(t);
    const button = c.button(t);
    button.focus();
    const before = t.sent();

    t.hold();
    await twice(button);
    if (c.phrase) await typeInDialog(c.phrase);
    if (c.confirm) await press(within(openDialog()).getByRole('button', { name: c.confirm }));
    await settle(t.api, { held: 1 });
    expectBusy(button);
    expect(button.textContent).toBe(c.busy);

    // Enter and Space on a button are clicks
    await press(button);
    await twice(button);
    await settle(t.api, { held: 1 });
    if (c.confirm) expect(openDialog(c.confirm)).toBeNull();
    expect(t.sent()).toBe(before + 1);

    await t.release();
    expect(button.isConnected).toBe(true);
    expect(buttonState(button)).toBe(c.after ?? 'ready');
    expect(document.activeElement).toBe(button);
  });

  it('Download: Cancel sends one request, then keeps the focus while it cancels', async () => {
    const running = { status: 'running', repo_id: 'org/new', local_name: 'new', phase: 'listing', files: [] };
    const t = await openHeld('/resources?tab=models', 'POST /api/models/vllm/download/cancel',
      () => ({ status: 'cancelling' }), { overrides: { 'GET /api/models/vllm/download/status': () => running } });
    const button = t.q.getByRole('button', { name: 'Cancel' });
    button.focus();
    t.hold();
    await twice(button);
    await go(t, within(openDialog('Cancel the download of org/new?')).getByRole('button', { name: 'Cancel download' }));
    await press(button);
    await settle(t.api, { held: 1 });
    expect(openDialog()).toBeNull();
    expect(t.sent()).toBe(1);
    expectBusy(button);                 // before the backend has answered

    await t.release();
    expect(button.textContent).toBe('Cancelling…');
    expectBusy(button);
    await press(button);
    expect(t.sent()).toBe(1);
  });

  it('API keys: Generate Key keeps the focus inside the dialog', async () => {
    const t = await openHeld('/expose', 'POST /api/keys/generate', BOOM);
    await go(t, t.q.getByRole('button', { name: '+ Create New Key' }));
    const dialog = within(openDialog('Create New API Key'));
    await act(async () => { fireEvent.change(dialog.getByLabelText('Key Name'), { target: { value: 'laptop' } }); });
    const button = dialog.getByRole('button', { name: 'Generate Key' });
    button.focus();
    t.hold();
    await twice(button);
    await settle(t.api, { held: 1 });
    expectBusy(button);
    await press(button);
    expect(t.sent()).toBe(1);
    await t.release();
    expect(buttonState(button)).toBe('ready');
    expect(document.activeElement).toBe(button);
  });

  it('Vectors: Delete keeps the focus inside the dialog', async () => {
    const t = await openHeld('/resources?tab=vectors', 'DELETE /api/vectors/collections/docs', BOOM);
    await go(t, t.q.getByRole('button', { name: 'Delete docs' }));
    await act(async () => { fireEvent.change(screen.getByLabelText('Collection name'), { target: { value: 'docs' } }); });
    const button = within(openDialog()).getByRole('button', { name: 'Delete' });
    button.focus();
    t.hold();
    await twice(button);
    await settle(t.api, { held: 1 });
    expectBusy(button);
    await press(button);
    expect(t.sent()).toBe(1);
    await t.release();
    // The refusal uses up the typed name: Delete is disabled, the field has the focus.
    expect(buttonState(button)).toBe('disabled');
    expect(document.activeElement).toBe(screen.getByLabelText('Collection name'));
  });

  it('Assistant configs: Test is busy, the other buttons are disabled', async () => {
    const held = deferred();
    const { container, api } = await renderPage('/loadout');
    await press(within(container).getByRole('button', { name: 'Configs' }));
    await settle(api);
    const form = () => within(container.querySelector('.la-form'));
    const button = form().getByRole('button', { name: 'Test' });
    button.focus();
    let sent = 0;
    const real = window.fetch;
    window.fetch = (url, init) => {
      if (!String(url).endsWith('/test')) return real(url, init);
      sent += 1;
      return held.promise.then(() => real(url, init));
    };
    globalThis.fetch = window.fetch;

    await twice(button);
    expectBusy(button);
    expect(buttonState(form().getByRole('button', { name: 'Save' }))).toBe('disabled');
    await press(button);
    expect(sent).toBe(1);

    await act(async () => { held.resolve(); });
    await settle(api);
    expect(buttonState(button)).toBe('ready');
    expect(document.activeElement).toBe(button);
  });

  it('Assistant: Send hands the focus to the message field', async () => {
    const t = await openHeld('/loadout', 'POST /api/assistant/chat', d.assistantChat);
    const field = t.q.getByLabelText('Message to the loadout assistant');
    await act(async () => { fireEvent.change(field, { target: { value: 'hello' } }); });
    const send = t.q.getByRole('button', { name: 'Send' });
    send.focus();
    t.hold();
    await twice(send);
    expect(document.activeElement).toBe(field);
    await settle(t.api, { held: 1 });
    await act(async () => { fireEvent.keyDown(field, { key: 'Enter' }); });
    expect(t.sent()).toBe(1);
    await t.release();
    expect(document.activeElement).toBe(field);
  });

  it('Configuration: Save keeps the focus when the editor closes', async () => {
    const t = await openHeld('/settings', 'PATCH /api/config/WORKSTATION_HOST', () => ({ status: 'updated' }));
    const row = () => [...t.container.querySelectorAll('.config-entry')]
      .find((r) => r.querySelector('.config-key').textContent === 'WORKSTATION_HOST');
    await go(t, within(row()).getByRole('button', { name: 'Edit' }));
    await act(async () => { fireEvent.change(within(row()).getByRole('textbox'), { target: { value: 'box' } }); });
    const button = within(row()).getByRole('button', { name: 'Save' });
    button.focus();
    t.hold();
    await twice(button);
    if (openDialog()) await press(within(openDialog()).getByRole('button', { name: 'Save' }));
    await settle(t.api, { held: 1 });
    expectBusy(button);
    await press(button);
    expect(t.sent()).toBe(1);

    await t.release();
    expect(button.textContent).toBe('Saved');
    expect(buttonState(button)).toBe('ready');
    expect(document.activeElement).toBe(button);
  });

  it('Loadout: Activate keeps the focus through the switch and as "Active"', async () => {
    fakePollTimers();
    let active = 'inference-4gpu';
    const api = createMockApi({ holdSwitch: true });
    const t = await openHeld('/loadout', 'POST /activate/my-coder-pair',
      () => { api.setSwitching(true); return { status: 'switching' }; });
    const card = [...t.container.querySelectorAll('.profile-card')]
      .find((c) => c.querySelector('.profile-name').textContent.startsWith('my-coder-pair'));
    const button = within(card).getByRole('button', { name: 'Activate' });
    const real = window.fetch;
    let switching = false;
    window.fetch = async (url, init) => (String(url) === '/status'
      ? new Response(JSON.stringify({ ...d.status({ now: Date.now() }), active_profile: active, switching }))
      : real(url, init));
    globalThis.fetch = window.fetch;
    button.focus();
    t.hold();
    await twice(button);
    if (openDialog()) await press(within(openDialog()).getByRole('button', { name: 'Switch' }));
    await settle(t.api, { held: 1 });
    expectBusy(button);
    await press(button);
    expect(t.sent()).toBe(1);

    switching = true;
    await t.release();
    await act(async () => { vi.advanceTimersByTime(10000); });
    await settle(t.api);
    expectBusy(button);

    active = 'my-coder-pair';
    switching = false;
    await act(async () => { vi.advanceTimersByTime(60000); });
    await settle(t.api);
    expect(button.textContent).toBe('✓ Active');
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(button.disabled).toBe(false);
    expect(document.activeElement).toBe(button);
    await press(button);
    expect(openDialog()).toBeNull();
    expect(t.sent()).toBe(1);

    // once the focus has moved on it is disabled like any active card
    await act(async () => { button.blur(); });
    expect(buttonState(button)).toBe('disabled');
  });

  it('Training: Export Checkpoint keeps the focus', async () => {
    const work = deferred();
    const api = createMockApi();
    let sent = 0;
    window.fetch = (url, init) => {
      if (!String(url).endsWith('/api/training/export')) return api.fetch(url, init);
      sent += 1;
      return work.promise.then(() => api.fetch(url, init));
    };
    globalThis.fetch = window.fetch;
    captureConsole();
    render(<AppProvider><LiveTrainingView mode="text" config={{ run_name: 'r' }} /></AppProvider>);
    const button = screen.getByRole('button', { name: 'Export Checkpoint' });
    button.focus();
    await twice(button);
    expectBusy(button);
    await press(button);
    expect(sent).toBe(1);
    await act(async () => { work.resolve(); });
    await settle(api);
    expect(buttonState(button)).toBe('ready');
    expect(document.activeElement).toBe(button);
  });
});
