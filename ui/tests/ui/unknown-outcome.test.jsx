// An action whose request got no answer (the connection broke, it was aborted,
// or a gateway answered for the API) may have been done all the same: the page
// says so, never that it failed, and reads the state again where that is cheap.
// An HTTP error with the API's reason still shows that reason, and a 401 is
// shown as before.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { error, reply } from '../../tools/mock-api/index.js';
import { renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked } from './dialogHelpers.jsx';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const text = () => document.body.textContent.replace(/\s+/g, ' ');

const row = (status, extra = {}) => ({
  status, status_detail: null, port: null, image: 'img:1', uptime_seconds: 60,
  compose_file: 'compose.x.yml', gpus: [], log_only_reason: null, disabled_reason: null, ...extra,
});
const card = (container, name) => container.querySelector(`#svc-${name}`);
const BACKUP = '20261129-060000';

// Each action: where it is, the request it sends, how it is started, what it is
// called with no answer (`doing`) and what precedes the server's reason (`failed`).
// `reread` is a read that is sent again when the outcome is not known.
const ACTIONS = {
  'Stop all': {
    path: '/dashboard',
    key: 'POST /stop',
    doing: 'stopping the services',
    failed: 'Failed to stop services: ',
    start: async (api) => {
      await click(api, screen.getByRole('button', { name: 'Stop All' }));
      await answer(api, 'Stop all');
    },
  },
  'Activate a loadout': {
    path: '/loadout',
    key: 'POST /activate/my-coder-pair',
    doing: 'activating loadout "my-coder-pair"',
    failed: 'Failed to activate loadout: ',
    start: async (api, container) => {
      const c = [...container.querySelectorAll('.profile-card')]
        .find((el) => el.querySelector('.profile-name')?.textContent.startsWith('my-coder-pair'));
      await click(api, within(c).getByRole('button', { name: 'Activate' }));
      await confirmIfAsked(api);
    },
  },
  'Start a service (Tools)': {
    path: '/tools',
    services: { searxng: row('stopped') },
    key: 'POST /api/services/searxng/start',
    doing: 'starting searxng',
    failed: 'Error starting searxng: ',
    reread: '/api/services',
    start: async (api, container) => {
      await click(api, card(container, 'searxng').querySelector('input[type="checkbox"]'));
    },
  },
  'Stop a service (Tools)': {
    path: '/tools',
    services: { searxng: row('running') },
    key: 'POST /api/services/searxng/stop',
    doing: 'stopping searxng',
    failed: 'Error stopping searxng: ',
    reread: '/api/services',
    start: async (api, container) => {
      await click(api, card(container, 'searxng').querySelector('input[type="checkbox"]'));
      await answer(api, 'Stop');
    },
  },
  'Restart a service (Tools)': {
    path: '/tools',
    services: { searxng: row('running') },
    key: 'POST /api/operations/restart-service',
    doing: 'restarting searxng',
    failed: 'Error restarting searxng: ',
    reread: '/api/services',
    start: async (api, container) => {
      await click(api, within(card(container, 'searxng')).getByRole('button', { name: 'Restart searxng' }));
      await answer(api, 'Restart');
    },
  },
  'Restart a service (Operations)': {
    path: '/operations',
    key: 'POST /api/operations/restart-service',
    doing: 'restarting ',
    failed: ': ',
    reread: '/api/operations/services',
    start: async (api) => {
      await click(api, screen.getByRole('tab', { name: /^Services/ }));
      await click(api, [...document.querySelectorAll('.btn-restart')].find((b) => !b.disabled));
      await answer(api, 'Restart');
    },
  },
  'Roll back a service': {
    path: '/settings',
    key: 'POST /api/stack/rollback/prometheus',
    doing: 'rolling back prometheus',
    failed: 'Rollback failed: prometheus: ',
    reread: '/api/stack/images',
    start: async (api) => {
      await click(api, screen.getByRole('button', { name: 'Roll back prometheus' }));
      await answer(api, 'Roll back');
    },
  },
  'Delete a loadout': {
    path: '/loadout',
    key: 'DELETE /loadouts/my-coder-pair',
    doing: 'deleting loadout "my-coder-pair"',
    failed: 'Could not delete: ',
    reread: '/loadouts',
    start: async (api, container) => {
      const del = within(container).getAllByRole('button', { name: 'Delete' })
        .find((b) => b.closest('.profile-custom-actions') && !b.disabled);
      await click(api, del);
      await answer(api, 'Delete');
    },
  },
  'Delete a backup': {
    path: '/settings',
    key: `DELETE /api/backup/${BACKUP}`,
    doing: 'deleting the backup from 2026-11-29 06:00',
    failed: 'Failed to delete backup: ',
    reread: '/api/backup/history',
    start: async (api) => {
      await click(api, screen.getByRole('button', { name: 'Delete backup from 2026-11-29 06:00' }));
      await answer(api, 'Delete');
    },
  },
  'Stop an MCP server': {
    path: '/expose',
    key: 'POST /api/services/mcp-filesystem/stop',
    doing: 'stopping mcp-filesystem',
    failed: 'Failed to stop mcp-filesystem: ',
    start: async (api, container) => {
      const c = [...container.querySelectorAll('.mcp-card')].find((el) => el.textContent.includes('mcp-filesystem'));
      await click(api, c.querySelector('.toggle-btn'));
      await answer(api, 'Stop');
    },
  },
  'Delete a vector collection': {
    path: '/resources?tab=vectors',
    key: 'DELETE /api/vectors/collections/docs',
    doing: 'deleting collection docs',
    failed: 'Delete of docs failed: ',
    // read again when the dialog is closed (VectorsTab)
    start: async (api, container) => {
      await click(api, within(container).getByRole('button', { name: 'Delete docs' }));
      const dialog = within(screen.getByRole('dialog', { name: 'Delete collection docs?' }));
      await act(async () => {
        fireEvent.change(dialog.getByRole('textbox', { name: 'Collection name' }), { target: { value: 'docs' } });
      });
      await click(api, dialog.getByRole('button', { name: 'Delete' }));
    },
  },
  'Delete a user': {
    path: '/admin/users',
    key: 'DELETE /api/admin/users/2',
    doing: 'deleting user guest',
    failed: 'Delete failed: ',
    reread: '/api/admin/users',
    start: async (api, container) => {
      await click(api, within(container).getByRole('button', { name: 'Delete user guest' }));
      await answer(api, 'Delete');
    },
  },
};

const REASON ='docker compose answered exit 1 for this one';
// The request never got an answer: [what, handler, the words that stand for it].
const NO_ANSWER = [
  ['the connection is lost', () => { throw new TypeError('Failed to fetch'); }, 'no answer came (Failed to fetch).'],
  ['it is aborted', () => { throw new DOMException('The operation was aborted.', 'AbortError'); },
    'no answer came (The operation was aborted).'],
  ['a gateway answers 502 for the API', () => reply(502), 'no answer came ('],
];

async function run(name, handler) {
  const action = ACTIONS[name];
  const overrides = { [action.key]: handler };
  if (action.services) overrides['GET /api/services'] = () => action.services;
  const view = await renderPage(action.path, { overrides });
  const before = action.reread ? view.api.callsTo(action.reread).length : 0;
  await action.start(view.api, view.container);
  await settle(view.api);
  expect(view.api.calls.some((c) => `${c.method} ${c.path}` === action.key)).toBe(true);
  return { ...view, action, reread: () => view.api.callsTo(action.reread).length - before };
}

describe.each(Object.keys(ACTIONS))('%s', (name) => {
  it.each(NO_ANSWER)('when %s, says it may or may not have been done', async (_what, handler, words) => {
    const { action, reread } = await run(name, handler);
    const said = text();
    expect(said).toContain(`Not confirmed, ${action.doing}`);
    expect(said).toContain(words);
    expect(said).toContain('It may or may not have been done.');
    expect(said).not.toContain(action.failed + 'Failed to fetch');
    if (action.reread) expect(reread()).toBeGreaterThan(0);
  });

  it('shows the server\'s reason for an HTTP 500, as a failure', async () => {
    const { action } = await run(name, () => error(500, REASON));
    const said = text();
    expect(said).toContain(`${action.failed}${REASON}`);
    expect(said).not.toContain('Not confirmed');
    expect(said).not.toContain('may or may not');
  });

  it('shows a 401 as before: the API\'s reason, or the status without one', async () => {
    const { action } = await run(name, () => error(401, 'Authentication required'));
    expect(text()).toContain(`${action.failed}Authentication required`);
    expect(text()).not.toContain('Not confirmed');
  });
});

describe('Run Backup Now with no answer', () => {
  it('says the backup may not have started, not that its stream ended', async () => {
    const { container, api } = await renderPage('/settings', {
      overrides: { 'POST /api/backup/run': () => { throw new TypeError('Failed to fetch'); } },
    });
    const section = container.querySelector('.backups-section');
    await click(api, within(section).getByRole('button', { name: 'Run Backup Now' }));
    await confirmIfAsked(api);
    await settle(api);
    const banner = section.querySelector('.backup-run .notice-banner');
    expect(banner.textContent).toContain('The backup may not have started: no answer came (Failed to fetch).');
    expect(text()).not.toMatch(/stream ended without a result|MANIFEST\.txt/);
  });
});
