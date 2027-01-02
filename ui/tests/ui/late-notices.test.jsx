// An action still running when the user leaves says its failure in an app-wide
// notice; while they stay, the page says it and no notice is added.
import { useState } from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { AppProvider } from '../../src/context/AppContext';
import { DialogProvider } from '../../src/components/Dialogs';
import { LiveTrainingView } from '../../src/components/LiveTrainingView';
import { createMockApi, error, reply } from '../../tools/mock-api/index.js';
import * as data from '../../tools/mock-api/data.js';
import { captureConsole, pageText, renderPage, settle } from './helpers.jsx';
import { answer, notices } from './dialogHelpers.jsx';

const click = async (api, el) => {
  await act(async () => { el.focus(); fireEvent.click(el); });
  await settle(api);
};
const change = async (label, value) => {
  await act(async () => { fireEvent.change(screen.getByLabelText(label), { target: { value } }); });
};
const button = (name) => screen.getByRole('button', { name });
const noticesOf = (kind) => [...document.querySelectorAll(`.notice-${kind} .notice-text`)].map((n) => n.textContent);
const confirmed = async (api, name, label) => {
  await click(api, button(name));
  await answer(api, label);
};

// A request that is answered when the test says so; an Error result is a lost
// connection.
function held(result) {
  let release;
  const wait = new Promise((resolve) => { release = resolve; });
  return {
    reply: () => wait.then(() => {
      if (result instanceof Error) throw result;
      return result;
    }),
    release: async (api) => {
      await act(async () => { release(); });
      await settle(api);
    },
  };
}

// The api as settle() should see it while one request is held.
const whileHeld = (api) => ({ calls: api.calls, get inflight() { return api.inflight - (api.inflight ? 1 : 0); } });

const step7 = {
  route: '/setup',
  storage: { setup_step: '6', setup_data: JSON.stringify({ profile: 'image-studio' }), setup_gate_done: '1' },
  overrides: { 'GET /api/setup/status': () => ({ complete: false, source: 'none' }) },
  key: 'POST /activate/image-studio',
  start: (api) => confirmed(api, 'Start image-studio', 'Switch'),
};
const assistantSend = async (api) => {
  await change('Message to the loadout assistant', 'make a loadout');
  await click(api, button('Send'));
};

const ACTIONS = [
  {
    what: 'deleting a user',
    route: '/admin/users',
    key: 'DELETE /api/admin/users/2',
    result: error(502, 'Authentik is unreachable'),
    start: (api) => confirmed(api, 'Delete user guest', 'Delete'),
    error: 'Error deleting user guest: Authentik is unreachable',
    here: 'Delete failed: Authentik is unreachable',
  },
  {
    what: 'promoting a user',
    route: '/admin/users',
    key: 'POST /api/admin/users/2/promote',
    result: error(502, 'Authentik is unreachable'),
    start: (api) => confirmed(api, 'Promote guest', 'Promote'),
    error: 'Error promoting guest: Authentik is unreachable',
    here: 'Could not promote guest: Authentik is unreachable',
  },
  {
    what: 'demoting a user',
    route: '/admin/users',
    key: 'POST /api/admin/users/1/demote',
    result: error(409, 'kasem is the only active admin'),
    start: (api) => confirmed(api, 'Demote kasem', 'Demote'),
    error: 'Error demoting kasem: kasem is the only active admin',
    here: 'Could not demote kasem: kasem is the only active admin',
  },
  {
    what: 'revoking an API key',
    route: '/admin/keys',
    key: `DELETE /api/keys/${data.keys().keys[0].name}`,
    result: error(500, 'file is read-only'),
    start: (api) => confirmed(api, `Revoke API key ${data.keys().keys[0].name}`, 'Revoke'),
    error: `Error revoking API key "${data.keys().keys[0].name}": file is read-only`,
    here: 'Revoke key failed: file is read-only',
  },
  {
    ...step7,
    what: 'starting the loadout in the setup wizard',
    result: error(503, 'docker/.env cannot be read'),
    error: 'Error starting "image-studio": docker/.env cannot be read',
    here: 'Could not start image-studio: docker/.env cannot be read',
  },
  {
    ...step7,
    what: 'starting the loadout in the setup wizard, refused while one switches',
    result: error(409, 'a profile switch is in progress', { code: 'busy' }),
    warning: '"image-studio" was not started. Busy: a profile switch is in progress',
    here: 'Busy: a profile switch is in progress',
  },
  {
    ...step7,
    what: 'starting the loadout in the setup wizard, the connection lost',
    result: new TypeError('Failed to fetch'),
    warning: 'Not confirmed, starting "image-studio": no answer came (Failed to fetch). It may or may not have been done.',
    here: 'Not confirmed, starting image-studio: no answer came (Failed to fetch). It may or may not have been done.',
  },
  {
    what: 'registering a local model',
    route: '/resources',
    key: 'POST /api/models/local/register',
    result: error(409, 'run-7-final already exists'),
    start: (api) => click(api, button('Register')),
    error: 'Error registering "run-7-final": run-7-final already exists',
    here: 'run-7-final already exists',
  },
  {
    what: 'a message to the loadout assistant',
    route: '/loadout',
    key: 'POST /api/assistant/chat',
    result: error(502, 'Assistant backend unavailable'),
    start: assistantSend,
    error: 'The loadout assistant did not answer: Assistant backend unavailable. It may already have changed a loadout.',
    here: 'Assistant backend unavailable',
  },
  {
    what: 'a message to the loadout assistant, the connection lost',
    route: '/loadout',
    key: 'POST /api/assistant/chat',
    result: new TypeError('Failed to fetch'),
    start: assistantSend,
    warning: 'The loadout assistant: no answer came (Failed to fetch). It may already have changed a loadout.',
    here: 'No answer came (Failed to fetch). The assistant may already have changed a loadout: check the loadouts before you ask again.',
  },
  {
    what: 'a message to the loadout assistant, answered by the gateway',
    route: '/loadout',
    key: 'POST /api/assistant/chat',
    result: reply(502, {}),
    start: assistantSend,
    warning: 'The loadout assistant: no answer came (HTTP 502). It may already have changed a loadout.',
    here: 'No answer came (HTTP 502). The assistant may already have changed a loadout: check the loadouts before you ask again.',
  },
  {
    what: 'picking another assistant config',
    route: '/loadout',
    key: 'POST /api/assistant/configs/claude/activate',
    result: error(500, 'file is read-only'),
    start: async (api) => {
      await change('Active config', 'claude');
      await settle(api);
    },
    error: 'Error switching the assistant to config "claude": file is read-only',
    here: 'file is read-only',
  },
  {
    what: 'saving an assistant config',
    route: '/loadout',
    key: 'PUT /api/assistant/configs/default',
    result: error(500, 'file is read-only'),
    start: async (api) => {
      await click(api, button('Configs'));
      await click(api, button('Save'));
    },
    error: 'Error saving assistant config "default": file is read-only',
    here: 'file is read-only',
  },
  {
    what: 'creating an assistant config',
    route: '/loadout',
    key: 'POST /api/assistant/configs',
    result: error(500, 'file is read-only'),
    start: async (api) => {
      await click(api, button('Configs'));
      await change('Edit config', '__new__');
      await change('Config name', 'spare');
      await click(api, button('Create'));
    },
    error: 'Error saving assistant config "spare": file is read-only',
    here: 'file is read-only',
  },
];

async function running({ route, key, result, start, overrides, storage = {} }) {
  Object.entries(storage).forEach(([k, v]) => sessionStorage.setItem(k, v));
  const request = held(result);
  const view = await renderPage(route, { overrides: { ...overrides, [key]: request.reply } });
  await start(whileHeld(view.api));
  expect(view.api.inflight, `${key} is waiting`).toBe(1);
  return { ...view, request };
}

describe('the failure of an action', () => {
  it.each(ACTIONS)('$what: said on the page the user went to', async (action) => {
    const { api, request } = await running(action);
    await act(async () => { window.location.hash = '#/help'; });
    await settle(whileHeld(api));
    expect(notices()).toEqual([]);

    await request.release(api);

    expect(noticesOf('error')).toEqual(action.error ? [action.error] : []);
    expect(noticesOf('warning')).toEqual(action.warning ? [action.warning] : []);
  });

  it.each(ACTIONS)('$what: only on its own page while the user stays', async (action) => {
    const { api, container, request } = await running(action);

    await request.release(api);

    expect(pageText(container)).toContain(action.here);
    expect(notices()).toEqual([]);
  });
});

// The live view opens only for a job the backend started, which no backend does
// yet, so it is rendered on its own.
describe.each([
  ['stopping training', '/api/training/stop', /Stop Training/, 'Stop failed: no answer from the job', 'Error stopping training: no answer from the job'],
  ['exporting a checkpoint', '/api/training/export', /Export Checkpoint/, 'Export failed: no answer from the job', 'Error exporting the checkpoint: no answer from the job'],
])('%s', (what, path, name, here, notice) => {
  async function run() {
    const request = held(error(500, 'no answer from the job'));
    const api = createMockApi({ overrides: { [`POST ${path}`]: request.reply } });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    captureConsole();
    function Host() {
      const [shown, setShown] = useState(true);
      return (
        <>
          <button type="button" onClick={() => setShown(false)}>leave</button>
          {shown && <LiveTrainingView mode="text" config={{ job: {} }} />}
        </>
      );
    }
    const view = render(<AppProvider><DialogProvider><Host /></DialogProvider></AppProvider>);
    await settle(api);
    await act(async () => { fireEvent.click(button(name)); });
    const dialog = screen.queryByRole('dialog');
    if (dialog) {
      await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Stop training' })); });
    }
    await settle(whileHeld(api));
    expect(api.inflight, `${path} is waiting`).toBe(1);
    return { api, request, ...view };
  }

  it('its failure is said after the view is left', async () => {
    const { api, request } = await run();
    await act(async () => { fireEvent.click(button('leave')); });

    await request.release(api);

    expect(noticesOf('error')).toEqual([notice]);
  });

  it('its failure is only in the view while the user stays', async () => {
    const { api, request, container } = await run();

    await request.release(api);

    expect(pageText(container)).toContain(here);
    expect(notices()).toEqual([]);
  });
});
