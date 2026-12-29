// A confirm dialog does not outlive the place that asked it, and the failure of a
// confirmed action still running when that place is left is said as an app-wide
// notice.
import { StrictMode, useEffect, useRef, useState } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AppProvider } from '../../src/context/AppContext';
import { App } from '../../src/App';
import { DialogProvider } from '../../src/components/Dialogs';
import { useDialogs } from '../../src/hooks/useDialogs';
import { createMockApi, error, sse } from '../../tools/mock-api/index.js';
import * as data from '../../tools/mock-api/data.js';
import { renderPage, settle } from './helpers.jsx';
import { answer, notices, openDialog, typeInDialog } from './dialogHelpers.jsx';

// The Voice page's code arrives when a test says so (only the last test of the
// late questions opens that page).
const voiceChunk = vi.hoisted(() => {
  let arrive;
  const wait = new Promise((resolve) => { arrive = resolve; });
  return { wait, arrive: () => arrive() };
});
vi.mock('../../src/pages/Voice', async (importOriginal) => {
  await voiceChunk.wait;
  return importOriginal();
});

// A click focuses the button, which jsdom leaves out: the dialog remembers it.
const click = async (api, el, opts) => {
  await act(async () => { el.focus(); fireEvent.click(el); });
  await settle(api, opts);
};
const type = async (label, value) => {
  await act(async () => { fireEvent.change(screen.getByLabelText(label), { target: { value } }); });
};
const go = async (api, path, opts) => {
  await act(async () => { window.location.hash = `#${path}`; });
  await settle(api, opts);
};
const back = async (api) => {
  await act(async () => { window.history.back(); });
  await settle(api);
};
const button = (name) => screen.getByRole('button', { name });
const writes = (api) => api.calls.filter((c) => c.method !== 'GET').map((c) => `${c.method} ${c.path}`);
const main = () => document.getElementById('main-content');
const noticesOf = (kind) => [...document.querySelectorAll(`.notice-${kind} .notice-text`)].map((n) => n.textContent);

// A request that is answered when the test says so.
function held(result) {
  let release;
  const wait = new Promise((resolve) => { release = resolve; });
  return {
    reply: () => wait.then(() => result),
    release: async (api, opts) => {
      await act(async () => { release(); });
      await settle(api, opts);
    },
  };
}

const HALF = { name: 'half', repo_id: 'org/half', size_gb: 3 };
const withIncomplete = () => ({ ...data.vllmLocal(), incomplete_downloads: [HALF] });

describe('an open question when the user leaves', () => {
  const ASKS = {
    'Rotate All, its words already typed': async (api) => {
      await click(api, button('Rotate All Secrets'));
      await typeInDialog('rotate all');
    },
    'rotating one secret': async (api) => {
      await click(api, screen.getAllByRole('button', { name: 'Rotate' })[0]);
    },
  };
  const LEAVE = {
    'a changed hash': (api) => go(api, '/help'),
    Back: back,
  };

  it.each(Object.keys(ASKS).flatMap((asked) => Object.keys(LEAVE).map((how) => [asked, how])))(
    '%s is closed by %s, with nothing sent and focus on the page', async (asked, how) => {
      const { api } = await renderPage('/help');
      await go(api, '/settings');
      await ASKS[asked](api);
      expect(openDialog()).toBeTruthy();

      await LEAVE[how](api);

      expect(window.location.hash).toMatch(/^#\/help/);
      expect(openDialog()).toBeNull();
      expect(writes(api)).toEqual([]);
      expect(document.activeElement).toBe(main());
      await go(api, '/settings');
      expect(openDialog()).toBeNull();
      expect(writes(api)).toEqual([]);
    },
  );

  it('is closed when another tab of Resources takes the place of the one that asked', async () => {
    const { api } = await renderPage('/resources', { overrides: { 'GET /api/models/vllm/local': withIncomplete } });
    await click(api, button('Delete half'));
    expect(openDialog('Delete half?')).toBeTruthy();

    await go(api, '/resources?tab=datasets');

    expect(openDialog()).toBeNull();
    expect(writes(api)).toEqual([]);
    expect(document.activeElement).toBe(main());
  });

  it('is closed by Back to another Admin tab, though the Admin page itself stays', async () => {
    const { api } = await renderPage('/admin/users');
    await go(api, '/admin/keys');
    await click(api, screen.getAllByRole('button', { name: /^Revoke/ })[0]);
    expect(openDialog()).toBeTruthy();

    await back(api);

    expect(window.location.hash).toBe('#/admin/users');
    expect(openDialog()).toBeNull();
    expect(writes(api)).toEqual([]);
    expect(document.activeElement).toBe(main());
  });

  it('stays, and still works, when only the query changes and the page that asked stays', async () => {
    const { api } = await renderPage('/tools');
    await click(api, screen.getByRole('switch', { name: 'qdrant running' }));
    expect(openDialog('Stop qdrant?')).toBeTruthy();

    await go(api, '/tools?focus=qdrant');

    await answer(api, 'Stop', 'Stop qdrant?');
    expect(writes(api)).toEqual(['POST /api/services/qdrant/stop']);
  });
});

describe('a question that would come up after the user has left', () => {
  // Download asks to replace a model only after it has read the list again.
  async function download() {
    let list = null;
    const view = await renderPage('/resources', {
      overrides: { 'GET /api/models/vllm/local': () => (list ? list.reply() : data.vllmLocal()) },
    });
    await type('Repo ID', 'org/model');
    await type('Save as', 'qwen3.8-27b');
    list = held(data.vllmLocal());
    await click(view.api, button('Download'), { held: 1 });
    return { ...view, list };
  }

  it('asks while the user is still there', async () => {
    const { api, list } = await download();
    await list.release(api);
    expect(openDialog('Replace qwen3.8-27b?')).toBeTruthy();
  });

  it('is not asked on the next page', async () => {
    const { api, list } = await download();
    await go(api, '/help', { held: 1 });
    await list.release(api);

    expect(openDialog()).toBeNull();
    expect(writes(api)).toEqual([]);
  });

  it('is not asked while the next page is still loading', async () => {
    const { api, list } = await download();
    await act(async () => { window.location.hash = '#/voice'; });
    // jsdom reports the new hash in a later task: wait until the app has moved.
    await waitFor(() => expect(document.querySelector('.page-loading')).toBeTruthy());
    await list.release(api, { limitMs: 500 });
    expect(document.querySelector('.page-loading')).toBeTruthy();
    expect(openDialog()).toBeNull();
    expect(writes(api)).toEqual([]);

    await act(async () => { voiceChunk.arrive(); });
    await settle(api);
  });
});

describe('under StrictMode, which runs every effect twice', () => {
  it('a question asked on a page is shown and can be confirmed', async () => {
    const api = createMockApi();
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    window.location.hash = '#/settings';
    render(<StrictMode><AppProvider><App /></AppProvider></StrictMode>);
    await settle(api);

    await click(api, screen.getAllByRole('button', { name: 'Rotate' })[0]);
    await answer(api, 'Rotate', 'Rotate LANGFUSE_DB_PASSWORD?');

    expect(writes(api)).toEqual(['POST /api/secrets/LANGFUSE_DB_PASSWORD/rotate']);
  });

  it('a question a component asks once, as it appears, is not taken back', async () => {
    function AsksAtOnce() {
      const { confirm } = useDialogs();
      const asked = useRef(false);
      const [said, setSaid] = useState('nothing yet');
      useEffect(() => {
        if (asked.current) return;
        asked.current = true;
        confirm({ title: 'Ready?' }).then((yes) => setSaid(yes ? 'yes' : 'no'));
      }, [confirm]);
      return <p>{said}</p>;
    }
    render(<StrictMode><DialogProvider><AsksAtOnce /></DialogProvider></StrictMode>);
    await act(async () => {});

    const dialog = screen.getByRole('dialog', { name: 'Ready?' });
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' })); });
    expect(screen.getByText('yes')).toBeTruthy();
  });
});

it('a question stays when some other component that could ask goes away', async () => {
  function Bystander() {
    useDialogs();
    return null;
  }
  function Page() {
    const { confirm } = useDialogs();
    const [bystander, setBystander] = useState(true);
    return (
      <>
        <button type="button" onClick={() => confirm({ title: 'Ready?' })}>ask</button>
        <button type="button" onClick={() => setBystander(false)}>remove</button>
        {bystander && <Bystander />}
      </>
    );
  }
  render(<DialogProvider><Page /></DialogProvider>);
  await act(async () => { fireEvent.click(button('ask')); });
  await act(async () => { fireEvent.click(button('remove')); });

  expect(screen.getByRole('dialog', { name: 'Ready?' })).toBeTruthy();
});

// The confirmed actions. `start` leaves the request `key` waiting for its answer.
const confirmed = async (api, open, label) => {
  await click(api, open);
  await answer(api, label);
};
const press = (name, label) => (api) => confirmed(api, button(name), label);
const stackUpdate = [
  'Manual update needed: postgres has a new image',
  'Update finished with errors: prometheus',
];
const BUSY = error(409, 'a stack update or rollback is already running', { code: 'busy' });
const startSaving = async (api) => {
  await click(api, screen.getAllByRole('button', { name: 'Edit' })[0]);
  await type('New value for HF_TOKEN', 'hf_new');
  await confirmed(api, button('Save'), 'Save');
};
const updateOnOperations = async (api) => {
  await click(api, screen.getByRole('tab', { name: 'Maintenance' }));
  await confirmed(api, button('Update Images'), 'Update Images');
};
const ACTIONS = [
  {
    what: 'rotating one secret',
    route: '/settings',
    key: 'POST /api/secrets/LANGFUSE_DB_PASSWORD/rotate',
    result: error(502, 'compose failed'),
    start: (api) => confirmed(api, screen.getAllByRole('button', { name: 'Rotate' })[0], 'Rotate'),
    error: ['Failed to rotate LANGFUSE_DB_PASSWORD: compose failed'],
    here: 'Failed to rotate LANGFUSE_DB_PASSWORD: compose failed',
  },
  {
    what: 'an incomplete Rotate All with a database left to do by hand',
    route: '/settings',
    key: 'POST /api/secrets/rotate-all',
    result: {
      status: 'partial', failed: [{ key: 'MCP_AUTH_TOKEN' }], services: [],
      recreate_by_hand: [{ container: 'postgres', command: 'docker compose up -d postgres' }],
    },
    start: async (api) => {
      await click(api, button('Rotate All Secrets'));
      await typeInDialog('rotate all');
      await answer(api, 'Rotate All');
    },
    error: ['Rotation incomplete (not rotated: MCP_AUTH_TOKEN).'],
    warning: ['A database password was rotated and already works. Not recreated, because they hold a database: postgres. On the host, in the repository directory, '
      + 'back up first (bash scripts/backup.sh volumes), then run: docker compose up -d postgres'],
    here: 'Rotation incomplete (not rotated: MCP_AUTH_TOKEN).',
  },
  {
    what: 'a failed Rotate All',
    route: '/settings',
    key: 'POST /api/secrets/rotate-all',
    result: error(502, 'compose failed'),
    start: async (api) => {
      await click(api, button('Rotate All Secrets'));
      await typeInDialog('rotate all');
      await answer(api, 'Rotate All');
    },
    error: ['Failed to rotate all secrets: compose failed'],
    here: 'Failed to rotate all secrets: compose failed',
  },
  {
    what: 'an image update from Settings that fails to start',
    route: '/settings',
    key: 'POST /api/stack/update',
    result: error(500, 'no docker'),
    start: press('Update Images', 'Update Images'),
    error: ['Update failed: no docker'],
    here: 'Update failed: no docker',
  },
  {
    what: 'an image update from Settings without a result',
    route: '/settings',
    key: 'POST /api/stack/update',
    result: sse([]),
    start: press('Update Images', 'Update Images'),
    error: ['Update failed: the stream ended without a result'],
    here: 'Update failed: the stream ended without a result',
  },
  {
    what: 'a refused Rotate All',
    route: '/settings',
    key: 'POST /api/secrets/rotate-all',
    result: error(409, 'a profile switch is in progress', { code: 'busy' }),
    start: async (api) => {
      await click(api, button('Rotate All Secrets'));
      await typeInDialog('rotate all');
      await answer(api, 'Rotate All');
    },
    warning: ['No secrets were rotated. Busy: a profile switch is in progress'],
    here: 'Busy: a profile switch is in progress',
  },
  {
    what: 'saving a setting that recreates services',
    route: '/settings',
    key: 'PATCH /api/config/HF_TOKEN',
    result: error(500, 'recreate failed'),
    start: startSaving,
    error: ['HF_TOKEN may not have been saved: recreate failed'],
    here: 'HF_TOKEN may not have been saved: recreate failed',
  },
  {
    what: 'saving a setting, refused while something runs',
    route: '/settings',
    key: 'PATCH /api/config/HF_TOKEN',
    result: BUSY,
    start: startSaving,
    warning: ['HF_TOKEN was not saved. Busy: a stack update or rollback is already running'],
    here: 'Busy: a stack update or rollback is already running',
  },
  {
    what: 'an image update from Settings, refused while one runs',
    route: '/settings',
    key: 'POST /api/stack/update',
    result: BUSY,
    start: press('Update Images', 'Update Images'),
    warning: ['Images were not updated. Busy: a stack update or rollback is already running'],
    here: 'Busy: a stack update or rollback is already running',
  },
  {
    what: 'an image update from Operations, refused while one runs',
    route: '/operations',
    key: 'POST /api/stack/update',
    result: BUSY,
    start: updateOnOperations,
    warning: ['Images were not updated. Busy: a stack update or rollback is already running'],
    here: 'Busy: a stack update or rollback is already running',
  },
  {
    what: 'an image update from Settings, with a database to update by hand',
    route: '/settings',
    key: 'POST /api/stack/update',
    result: sse(stackUpdate),
    start: press('Update Images', 'Update Images'),
    error: ['Update finished with errors: prometheus'],
    warning: ['Manual update needed: postgres has a new image'],
    here: 'Update finished with errors: prometheus',
  },
  {
    what: 'an image update from Operations, with a database to update by hand',
    route: '/operations',
    key: 'POST /api/stack/update',
    result: sse(stackUpdate),
    start: updateOnOperations,
    error: ['Image update failed: Update finished with errors: prometheus'],
    warning: ['Manual update needed: postgres has a new image'],
    here: 'Update finished with errors: prometheus',
  },
  {
    what: 'an image update from Operations',
    route: '/operations',
    key: 'POST /api/stack/update',
    result: sse(['✗ pull failed']),
    start: updateOnOperations,
    error: ['Image update failed: pull failed'],
    here: 'pull failed',
  },
  {
    what: 'deleting a backup',
    route: '/settings',
    key: 'DELETE /api/backup/20261128-060000',
    result: error(500, 'permission denied'),
    start: press('Delete backup from 2026-11-28 06:00', 'Delete'),
    error: ['Failed to delete the backup from 2026-11-28 06:00: permission denied'],
    here: 'Failed to delete backup: permission denied',
  },
  {
    what: 'a failed backup run',
    route: '/settings',
    key: 'POST /api/backup/run',
    result: sse(['✗ Backup failed: disk full']),
    start: press('Run Backup Now', 'Run backup'),
    error: ['Backup failed: disk full'],
    here: 'Backup failed: disk full',
  },
  {
    what: 'a backup that skipped something',
    route: '/settings',
    key: 'POST /api/backup/run',
    result: sse(['✓ Backup complete']),
    start: press('Run Backup Now', 'Run backup'),
    warning: ['Backup completed with 2 skipped (not backed up): '
      + 'langfuse-clickhouse (container not running); dify volumes (not present)'],
    here: 'Backup completed with 2 skipped',
  },
  {
    what: 'deleting an assistant config',
    route: '/loadout',
    key: 'DELETE /api/assistant/configs/spare',
    result: error(500, 'file is read-only'),
    start: async (api) => {
      await click(api, button('Configs'));
      await act(async () => {
        fireEvent.change(screen.getByLabelText('Edit config'), { target: { value: '__new__' } });
      });
      await type('Config name', 'spare');
      await click(api, button('Create'));
      const editor = within(document.querySelector('.la-settings'));
      await confirmed(api, editor.getByRole('button', { name: 'Delete' }), 'Delete');
    },
    error: ['Could not delete assistant config "spare": file is read-only'],
    here: 'file is read-only',
  },
  {
    what: 'a switch the assistant proposed',
    route: '/loadout',
    key: 'POST /api/assistant/confirm',
    result: error(500, 'the switch failed'),
    start: async (api) => {
      await type('Message to the loadout assistant', 'switch to pair a');
      await click(api, button('Send'));
      // This one asks in the chat, not in a dialog.
      await click(api, button('Confirm'));
    },
    error: ["Assistant action failed (Switch to loadout 'inference-pair-a' (stops inference-4gpu first)): the switch failed"],
    here: 'the switch failed',
  },
  {
    what: 'loading a model over another',
    route: '/resources',
    key: 'POST /api/models/vllm/activate',
    result: error(409, 'not enough VRAM'),
    start: press('Load huihui-qwen3-coder', 'Replace'),
    error: ['Load failed: huihui-qwen3-coder → 4-GPU: not enough VRAM'],
    here: 'Load failed: huihui-qwen3-coder → 4-GPU: not enough VRAM',
  },
  {
    what: 'deleting an incomplete download',
    route: '/resources',
    overrides: { 'GET /api/models/vllm/local': withIncomplete },
    key: 'DELETE /api/models/vllm/incomplete/half',
    result: error(500, 'in use'),
    start: press('Delete half', 'Delete'),
    error: ['Delete failed: half: in use'],
    here: 'Delete failed: half: in use',
  },
  {
    what: 'a download that replaces a model',
    route: '/resources',
    key: 'POST /api/models/vllm/download',
    result: error(507, 'no space left'),
    start: async (api) => {
      await type('Repo ID', 'org/model');
      await type('Save as', 'qwen3.8-27b');
      await confirmed(api, button('Download'), 'Replace');
    },
    error: ['Download of org/model not started: no space left'],
    here: 'no space left',
  },
  {
    what: 'restarting a model slot',
    route: '/resources',
    key: 'POST /api/services/vllm-pair-a/stop',
    result: error(500, 'compose timed out'),
    start: (api) => confirmed(api, screen.getAllByRole('button', { name: 'Restart Service' })[0], 'Restart'),
    error: ['Restart of vllm-pair-a failed: stop failed: compose timed out'],
    here: 'Restart of vllm-pair-a failed: stop failed: compose timed out',
  },
  {
    what: 'stopping a service on Tools',
    route: '/tools',
    key: 'POST /api/services/qdrant/stop',
    result: error(500, 'compose timed out'),
    start: (api) => confirmed(api, screen.getByRole('switch', { name: 'qdrant running' }), 'Stop'),
    error: ['Error stopping qdrant: compose timed out'],
    here: 'Error stopping qdrant: compose timed out',
  },
  {
    what: 're-opening the setup wizard',
    route: '/settings',
    key: 'DELETE /api/setup/completion-flag',
    result: error(403, 'admin role required'),
    start: press('Re-run First-Boot Wizard', 'Re-open wizard'),
    error: ['Could not re-open the setup wizard: admin role required'],
    here: 'admin role required',
  },
];

async function running({ route, key, result, start, overrides }) {
  const request = held(result);
  const view = await renderPage(route, { overrides: { ...overrides, [key]: request.reply } });
  // Every settle() while the request waits must expect it in flight.
  await start({ ...view.api, get inflight() { return view.api.inflight ? view.api.inflight - 1 : 0; } });
  expect(view.api.inflight, `${key} is waiting`).toBe(1);
  return { ...view, request };
}

describe('a confirmed action still running when the user leaves', () => {
  it.each(ACTIONS)('$what: what went wrong is said on the page they went to', async (action) => {
    const { api, request } = await running(action);
    await go(api, '/help', { held: 1 });
    await request.release(api);

    expect(noticesOf('error')).toEqual(action.error ?? []);
    expect(noticesOf('warning')).toEqual(action.warning ?? []);
    expect(notices()).toHaveLength((action.error ?? []).length + (action.warning ?? []).length);
  });

  it.each(ACTIONS)('$what: on the page that asked it is said once, there', async (action) => {
    const { api, request, container } = await running(action);
    await request.release(api);

    expect(notices()).toEqual([]);
    expect(container.textContent).toContain(action.here);
  });

  const WORKED = {
    'a rotation': { ...ACTIONS[0], result: { status: 'rotated', affects: [], services: [] } },
    'a backup with nothing skipped': {
      route: '/settings',
      overrides: { 'GET /api/backup/history': () => ({ backups: [data.backupHistory().backups[1]] }) },
      key: 'POST /api/backup/run',
      result: sse(['✓ Backup complete']),
      start: press('Run Backup Now', 'Run backup'),
    },
  };

  it.each(Object.keys(WORKED))('says nothing about %s that worked', async (name) => {
    const { api, request } = await running(WORKED[name]);
    await go(api, '/help', { held: 1 });
    await request.release(api);

    expect(notices()).toEqual([]);
  });
});

// A page opened while a backup runs follows it too, on a tab or view of its own.
describe('a backup followed from a second page', () => {
  async function leftOnce(to = '/operations', followed = sse(['✗ Backup failed: disk full']), result = '✗ Backup failed: disk full') {
    const run = held(sse([result]));
    const follow = held(followed);
    let job = null;
    const view = await renderPage('/settings', {
      overrides: {
        'POST /api/backup/run': run.reply,
        'GET /api/backup/job': () => ({ job }),
        'GET /api/backup/job/stream': follow.reply,
      },
    });
    await click(view.api, button('Run Backup Now'));
    await answer({ ...view.api, get inflight() { return view.api.inflight - 1; } }, 'Run backup');
    job = { status: 'running' };
    await go(view.api, to, { held: 2 });
    return { ...view, run, follow };
  }

  it('is reported by that page alone while the run is on screen there', async () => {
    const { api, run, follow } = await leftOnce();
    await click(api, screen.getByRole('tab', { name: 'Maintenance' }), { held: 2 });
    await run.release(api, { held: 1 });
    await follow.release(api);

    expect(notices()).toEqual([]);
    expect(screen.getByRole('alert').textContent).toContain('Backup failed: disk full');
  });

  it.each([
    ['Operations, with another tab open', '/operations'],
    ['Storage, with an item open', '/resources?tab=storage&detail=postgres:langfuse'],
  ])('is reported by a notice on %s, where the run is not on screen', async (_, to) => {
    const { api, run, follow } = await leftOnce(to);
    expect(screen.queryByTestId('backup-run')).toBeNull();
    await run.release(api, { held: 1 });
    await follow.release(api);

    expect(notices()).toEqual(['Backup failed: disk full']);
  });

  it('is reported by a notice on a page whose backup output does not follow the run', async () => {
    const run = held(sse(['✗ Backup failed: disk full']));
    const { api } = await renderPage('/settings', { overrides: {
      'POST /api/backup/run': run.reply, 'GET /api/backup/job': () => ({ job: null }),
    } });
    await click(api, button('Run Backup Now'));
    await answer({ ...api, get inflight() { return api.inflight - 1; } }, 'Run backup');
    await go(api, '/resources?tab=storage', { held: 1 });
    expect(button(/Backup/)).toBeTruthy();
    await run.release(api);
    expect(notices()).toEqual(['Backup failed: disk full']);
  });

  it('is reported by a notice when the other page could not follow the run', async () => {
    const { api, run, follow } = await leftOnce('/operations', error(500, 'boom'), '✗ disk full');
    await click(api, screen.getByRole('tab', { name: 'Maintenance' }), { held: 2 });
    await follow.release(api, { held: 1 });
    expect(screen.getByRole('alert').textContent).toContain('Could not follow the running backup: boom');
    await run.release(api);

    expect(notices()).toEqual(['Backup: disk full']);
  });

  it('that nobody here asked for is not reported after leaving', async () => {
    const follow = held(sse(['✗ Backup failed: disk full']));
    const { api } = await renderPage('/settings', { held: 1,
      overrides: { 'GET /api/backup/job': () => ({ job: { status: 'running' } }), 'GET /api/backup/job/stream': follow.reply } });
    await go(api, '/help', { held: 1 });
    await follow.release(api);
    expect(notices()).toEqual([]);
  });

  // A reload keeps only the tab's storage, so each test starts from that.
  describe('after a reload', () => {
    const MINE = '2026-12-26T01:00:00+00:00';
    const reloaded = async (started, reply = sse(['✗ Backup failed: disk full'])) => {
      sessionStorage.setItem('backup_started', MINE);
      const follow = held(reply);
      const { api } = await renderPage('/settings', { held: 1, overrides: {
        'GET /api/backup/job': () => ({ job: { status: 'running', started } }), 'GET /api/backup/job/stream': follow.reply } });
      return { api, follow };
    };

    it('is reported when the user who started it leaves, once', async () => {
      const { api, follow } = await reloaded(MINE);
      await go(api, '/operations', { held: 2 });
      await go(api, '/help', { held: 2 });
      await follow.release(api);
      expect(notices()).toEqual(['Backup failed: disk full']);
    });

    it('is not reported when it is a later run, which someone else started', async () => {
      const { api, follow } = await reloaded('2026-12-26T02:00:00+00:00');
      await go(api, '/help', { held: 1 });
      await follow.release(api);
      expect(notices()).toEqual([]);
    });

    it('that cannot be followed is not called "not started"', async () => {
      const { api, follow } = await reloaded(MINE, error(502, 'bad gateway'));
      await go(api, '/help', { held: 1 });
      await follow.release(api);
      expect(notices()).toEqual(['Backup: Could not follow the running backup: bad gateway']);
    });
  });

  it.each([
    ['is remembered for a reload while it runs', sse(['✓ Backup complete']), 'then'],
    ['is not remembered when the start was refused', error(409, 'A backup is already running'), null],
  ])('%s', async (_, reply, stored) => {
    let job = null;
    const { api } = await renderPage('/settings', { overrides: {
      'GET /api/backup/job': () => ({ job }),
      'POST /api/backup/run': () => { job = { status: 'running', started: 'then' }; return reply; },
    } });
    await click(api, button('Run Backup Now'));
    await answer(api, 'Run backup');
    expect(sessionStorage.getItem('backup_started')).toBe(stored);
  });

  it('is reported once when that page is left as well', async () => {
    const { api, run, follow } = await leftOnce();
    await go(api, '/help', { held: 2 });
    await run.release(api, { held: 1 });
    await follow.release(api);

    expect(notices()).toEqual(['Backup failed: disk full']);
  });
});

// A page takes the result of the run it speaks for while it cannot show it yet: it
// says only that it is loading, or the output is on a tab or view that is not open.
describe('a backup that ends while its page does not show the output', () => {
  const FAILED = sse(['✗ Backup failed: disk full']);
  const MINE = '2026-12-26T01:00:00+00:00';
  const maintenance = (api) => click(api, screen.getByRole('tab', { name: 'Maintenance' }));
  // the last column: requests still held once the run has ended (Settings reads its
  // config again then, which is the request held for its load)
  const PAGES = [
    ['Operations', '/operations', 'GET /api/operations/runbook', data.opsRunbook, maintenance, 1],
    ['Settings > Backups', '/settings', 'GET /api/backup/config', data.backupConfig, async () => {}, 2],
    ['Storage', '/resources?tab=storage', 'GET /api/storage/summary', data.storageSummary, async () => {}, 1],
  ];
  const output = () => screen.queryByTestId('backup-run');

  // The page as a reload during the user's own run leaves it: it follows that run,
  // and its load is held until `load.release()`.
  async function reloaded(route, key, answered, result = FAILED, overrides = {}) {
    sessionStorage.setItem('backup_started', MINE);
    const load = held(answered());
    const follow = held(result);
    const { api } = await renderPage(route, { wait: false, overrides: {
      ...overrides,
      [key]: load.reply,
      'GET /api/backup/job': () => ({ job: { status: 'running', started: MINE } }),
      'GET /api/backup/job/stream': follow.reply,
    } });
    await settle(api, { held: 2 }); // the load and the followed run
    return { api, load, follow };
  }

  it.each(PAGES)('%s, still loading: a failure is a notice once the page is left', async (_, route, key, answered, show, held) => {
    const { api, follow } = await reloaded(route, key, answered);
    await follow.release(api, { held });
    expect(output()).toBeNull();
    expect(notices()).toEqual([]); // the page can still show it

    await go(api, '/help', { held });

    expect(notices()).toEqual(['Backup failed: disk full']);
  });

  it.each(PAGES)('%s, still loading: shown once it has loaded, it is not said again', async (_, route, key, answered, show, held) => {
    const { api, load, follow } = await reloaded(route, key, answered);
    await follow.release(api, { held });
    await load.release(api);
    await show(api);
    expect(output().textContent).toContain('Backup failed: disk full');

    await go(api, '/help');

    expect(notices()).toEqual([]);
  });

  it.each(PAGES)('%s, still loading: a run that worked is not said', async (_, route, key, answered, show, held) => {
    const { api, follow } = await reloaded(route, key, answered, sse(['✓ Backup complete']),
      { 'GET /api/backup/history': () => ({ backups: [data.backupHistory().backups[1]] }) });
    await follow.release(api, { held });
    await go(api, '/help', { held });

    expect(notices()).toEqual([]);
  });

  it('Settings > Backups that cannot show the section: a failure is a notice once it is left', async () => {
    const { api, load, follow } = await reloaded('/settings', 'GET /api/backup/config', () => error(500, 'boom'));
    await load.release(api, { held: 1 });
    await follow.release(api);
    expect(output()).toBeNull();

    await go(api, '/help');

    expect(notices()).toEqual(['Backup failed: disk full']);
  });

  // The user's own click, then another tab or view of the same page.
  async function startedAndHidden(route, start, hide) {
    const run = held(FAILED);
    const { api } = await renderPage(route, { overrides: { 'POST /api/backup/run': run.reply } });
    const waiting = { ...api, get inflight() { return api.inflight - 1; } };
    await start(api, waiting);
    await hide(waiting);
    expect(output()).toBeNull();
    await run.release(api);
    return api;
  }
  const HIDDEN = [
    ['Operations with another tab open', '/operations',
      async (api, waiting) => { await maintenance(api); await click(api, button('Start Backup')); await answer(waiting, 'Run backup'); },
      (api) => click(api, screen.getByRole('tab', { name: 'Health' })),
      maintenance],
    ['Storage with an item open', '/resources?tab=storage',
      async (api, waiting) => { await click(api, button('Run Backup Now')); await answer(waiting, 'Run backup'); },
      (api) => go(api, '/resources?tab=storage&detail=postgres:langfuse'),
      (api) => go(api, '/resources?tab=storage')],
  ];

  it.each(HIDDEN)('%s: a failure is a notice once the page is left', async (_, route, start, hide) => {
    const api = await startedAndHidden(route, start, hide);
    expect(notices()).toEqual([]);

    await go(api, '/help');

    expect(notices()).toEqual(['Backup failed: disk full']);
  });

  it.each(HIDDEN)('%s: opened again, the result is shown and not said', async (_, route, start, hide, show) => {
    const api = await startedAndHidden(route, start, hide);
    await show(api);
    expect(output().textContent).toContain('Backup failed: disk full');

    await go(api, '/help');

    expect(notices()).toEqual([]);
  });

  it('is said once under StrictMode, which runs every effect twice', async () => {
    const run = held(FAILED);
    const api = createMockApi({ overrides: { 'POST /api/backup/run': run.reply } });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    window.location.hash = '#/operations';
    render(<StrictMode><AppProvider><App /></AppProvider></StrictMode>);
    await settle(api);
    const waiting = { ...api, get inflight() { return api.inflight - 1; } };
    await maintenance(api);
    await click(api, button('Start Backup'));
    await answer(waiting, 'Run backup');
    await click(waiting, screen.getByRole('tab', { name: 'Health' }));
    await run.release(api);

    await go(api, '/help');

    expect(notices()).toEqual(['Backup failed: disk full']);
  });
});

it('a question that is closed for the user answers "no" to the component that asked', async () => {
  const answers = [];
  function Asker() {
    const { confirm } = useDialogs();
    return <button onClick={async () => { answers.push(await confirm({ title: 'Sure?' })); }}>Ask</button>;
  }
  const page = (here) => <DialogProvider>{here ? <Asker /> : null}</DialogProvider>;
  const { rerender } = render(page(true));
  await act(async () => { fireEvent.click(button('Ask')); });
  expect(openDialog('Sure?')).toBeTruthy();
  await act(async () => { rerender(page(false)); });
  expect(openDialog()).toBeNull();
  expect(answers).toEqual([false]);
});
