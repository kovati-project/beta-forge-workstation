// The long actions can take minutes, so they get no short time limit
// (utils/saveLimit.js). After 30 seconds without an answer they say "No answer
// yet; the server may still be working on it" (components/NoAnswerYet.jsx), the
// button stays busy, and an answer that comes later is shown as usual, with the
// line gone. A stream counts as answered with its first line.
//
// Also: starting or stopping an MCP server says so in words (its button is only
// a dot), an answer cut off in its body is "not confirmed", the wizard's network
// step keeps the user's choice after a save with no answer, and a configuration
// value whose entry has no `affects` is not given up on after 60 seconds.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer, confirmIfAsked, openDialog, typeInDialog } from './dialogHelpers.jsx';
import { createMockApi } from '../../tools/mock-api/index.js';
import { NO_ANSWER_YET } from '../../src/hooks/useNoAnswerYet.js';

afterEach(() => { vi.useRealTimers(); });

const text = () => document.body.textContent.replace(/\s+/g, ' ');
const button = (name) => screen.getByRole('button', { name });
const press = async (api, el) => {
  await act(async () => { el.focus(); fireEvent.click(el); });
  await settle(api);
};
const type = async (el, value) => { await act(async () => { fireEvent.change(el, { target: { value } }); }); };
const advance = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const busy = (el) => el?.getAttribute('aria-busy') === 'true';
const busyNamed = (name) => busy(screen.queryByRole('button', { name }));
const said = () => text().includes(NO_ANSWER_YET);
const atStep = (step, data = { profile: 'inference-huihui-fp8-dual' }) => {
  sessionStorage.setItem('setup_step', String(step));
  sessionStorage.setItem('setup_data', JSON.stringify(data));
};
const incomplete = { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) };
const keyOf = (input, init = {}) => `${String(init.method || 'GET').toUpperCase()} ${new URL(String(input), 'http://localhost').pathname}`;

// The mock API with the requests `key` for which `hold(n)` is true (n counts
// them from 1) held: no answer until `release()` sends one on to the mock.
// Giving its signal up rejects it, as fetch does.
function holding(key, mock = {}, hold = () => true) {
  const api = createMockApi(mock);
  const send = api.fetch;
  const held = [];
  let n = 0;
  api.fetch = (input, init = {}) => {
    if (keyOf(input, init) !== key || !hold(++n)) return send(input, init);
    return new Promise((resolve, reject) => {
      held.push({ signal: init.signal, release: () => send(input, init).then(resolve, reject) });
      init.signal?.addEventListener('abort', () => reject(init.signal.reason));
    });
  };
  return { api, held };
}

const row = (selector, name) => [...document.querySelectorAll(selector)].find((r) => r.textContent.includes(name));
const secretRow = (key) => [...document.querySelectorAll('.secrets-table tbody tr')]
  .find((r) => r.querySelector('.key-name')?.textContent === key);
const configRow = (key) => [...document.querySelectorAll('.config-entry')]
  .find((r) => r.querySelector('.config-key').textContent === key);
const editConfig = async (api, key, value) => {
  await press(api, within(configRow(key)).getByText('Edit'));
  await type(configRow(key).querySelector('input'), value);
  await press(api, within(configRow(key)).getByRole('button', { name: 'Save' }));
};
const chat = async (api, message = 'switch to pair a') => {
  await type(screen.getByLabelText('Message to the loadout assistant'), message);
  await press(api, button('Send'));
};

const stoppedService = {
  status: 'stopped', status_detail: null, port: null, image: 'img:1', uptime_seconds: null,
  compose_file: 'compose.mcp.yml', gpus: [], log_only_reason: null, disabled_reason: null,
};

// Each long action: where it is (`path`, `at`: a wizard step), the request that
// gets no answer (`key`), how it is started, how its busy state is seen, and what
// its answer shows (`done`).
const ACTIONS = {
  'Activate a loadout': {
    path: '/loadout',
    key: 'POST /activate/my-coder-pair',
    start: async (api) => {
      await press(api, within(row('.profile-card', 'my-coder-pair')).getByRole('button', { name: 'Activate' }));
      await confirmIfAsked(api);
    },
    busy: () => busy(within(row('.profile-card', 'my-coder-pair')).getByRole('button', { name: 'Activate' })),
    // the answer starts the switch, and the button stays busy while it runs
    busyAfter: true,
    done: () => expect(text()).not.toMatch(/Failed to activate|Error activating/),
  },
  'Stop all': {
    path: '/dashboard',
    key: 'POST /stop',
    start: async (api) => {
      await press(api, button('Stop All'));
      await answer(api, 'Stop all');
    },
    busy: () => busyNamed('Stopping…'),
    done: () => expect(text()).not.toMatch(/stop services|stopping services/),
  },
  'Rotate one secret': {
    path: '/settings',
    key: 'POST /api/secrets/LANGFUSE_DB_PASSWORD/rotate',
    start: async (api) => {
      await press(api, within(secretRow('LANGFUSE_DB_PASSWORD')).getByRole('button', { name: 'Rotate' }));
      await answer(api, 'Rotate');
    },
    busy: () => busyNamed('⟳ Rotating...'),
    done: () => expect(text()).toContain('LANGFUSE_DB_PASSWORD was rotated.'),
  },
  'Rotate all secrets': {
    path: '/settings',
    key: 'POST /api/secrets/rotate-all',
    start: async (api) => {
      await press(api, button('Rotate All Secrets'));
      await typeInDialog('rotate all');
      await answer(api, 'Rotate All');
    },
    busy: () => busyNamed('⟳ Rotating all...'),
    done: () => expect(text()).not.toContain('may or may not have been done'),
  },
  'Update images': {
    path: '/settings',
    key: 'POST /api/stack/update',
    start: async (api) => {
      await press(api, button('Update Images'));
      await confirmIfAsked(api);
    },
    busy: () => busyNamed('⟳ Updating images...'),
    done: () => expect(text()).toContain('Update complete'),
  },
  'Update images (Operations page)': {
    path: '/operations',
    key: 'POST /api/stack/update',
    start: async (api) => {
      await press(api, screen.getByRole('tab', { name: 'Maintenance' }));
      await press(api, button('Update Images'));
      await confirmIfAsked(api);
    },
    busy: () => busyNamed('Updating...'),
    done: () => expect(text()).toContain('Image update complete.'),
  },
  'Run a backup': {
    path: '/settings',
    key: 'POST /api/backup/run',
    start: async (api) => {
      await press(api, button('Run Backup Now'));
      await answer(api, 'Run backup');
    },
    busy: () => busyNamed('⟳ Backup running...'),
    done: () => expect(text()).toContain('✓ Backup complete'),
  },
  'Start a model download': {
    path: '/resources?tab=models',
    key: 'POST /api/models/vllm/download',
    start: async (api) => {
      await type(screen.getByLabelText('Repo ID'), 'Qwen/Qwen2.5-7B-Instruct');
      await type(screen.getByLabelText('Save as'), 'qwen2.5-7b');
      await press(api, button('Download'));
      await confirmIfAsked(api);
    },
    busy: () => busyNamed('Starting…'),
    done: () => expect(text()).not.toMatch(/not started|Not confirmed/),
  },
  'Change a configuration value that recreates services': {
    path: '/settings',
    key: 'PATCH /api/config/LANGFUSE_PUBLIC_KEY',
    start: async (api) => {
      await editConfig(api, 'LANGFUSE_PUBLIC_KEY', 'pk-new');
      await answer(api, 'Save');
    },
    busy: () => busy(within(configRow('LANGFUSE_PUBLIC_KEY')).queryByRole('button', { name: 'Saving...' })),
    done: () => expect(text()).not.toMatch(/may not have been saved|Failed to save/),
  },
  'Chat with the assistant': {
    path: '/loadout',
    key: 'POST /api/assistant/chat',
    start: (api) => chat(api),
    busy: () => text().includes('Thinking…'),
    done: () => expect(text()).toContain('I can switch to inference-pair-a.'),
  },
  'Confirm what the assistant proposed': {
    path: '/loadout',
    key: 'POST /api/assistant/confirm',
    start: async (api) => {
      await chat(api);
      await press(api, button('Confirm'));
    },
    busy: () => busy(screen.queryByRole('button', { name: 'Confirm' })) && text().includes('Working…'),
    // given up on after 60 s (#1032): the line comes before that
    limited: true,
    done: () => expect(text()).toContain("✓ Switching to 'inference-pair-a'"),
  },
  'Pull the images (setup wizard)': {
    path: '/setup',
    at: 4,
    key: 'POST /api/setup/provision',
    start: async () => {},   // on opening the step
    busy: () => !text().includes('Next: Validate'),
    done: () => expect(text()).toContain('Next: Validate'),
  },
  'Run the checks (setup wizard)': {
    path: '/setup',
    at: 5,
    key: 'POST /api/setup/validate',
    start: async () => {},   // on opening the step
    busy: () => text().includes('Checking…'),
    done: () => expect(text()).toContain('Next: Complete'),
  },
  'Start the loadout (setup wizard)': {
    path: '/setup',
    at: 6,
    key: 'POST /activate/inference-huihui-fp8-dual',
    start: async (api) => {
      await press(api, button('Start inference-huihui-fp8-dual'));
      await confirmIfAsked(api);
    },
    busy: () => busyNamed('Starting…'),
    done: () => expect(text()).not.toMatch(/Could not start|Not confirmed/),
  },
  'Start an MCP server': {
    path: '/expose',
    key: 'POST /api/services/mcp-fetch/start',
    overrides: { 'GET /api/services': () => ({ 'mcp-fetch': stoppedService }) },
    start: async (api) => {
      await press(api, row('.mcp-card', 'mcp-fetch').querySelector('.toggle-btn'));
    },
    busy: () => busy(row('.mcp-card', 'mcp-fetch').querySelector('.toggle-btn'))
      && row('.mcp-card', 'mcp-fetch').querySelector('.card-busy')?.textContent === 'Starting…',
    done: () => expect(row('.mcp-card', 'mcp-fetch').querySelector('.card-busy')).toBeNull(),
  },
  'Stop an MCP server': {
    path: '/expose',
    key: 'POST /api/services/mcp-filesystem/stop',
    start: async (api) => {
      await press(api, row('.mcp-card', 'mcp-filesystem').querySelector('.toggle-btn'));
      await answer(api, 'Stop');
    },
    busy: () => busy(row('.mcp-card', 'mcp-filesystem').querySelector('.toggle-btn'))
      && row('.mcp-card', 'mcp-filesystem').querySelector('.card-busy')?.textContent === 'Stopping…',
    done: () => expect(row('.mcp-card', 'mcp-filesystem').querySelector('.card-busy')).toBeNull(),
  },
};


async function open(name) {
  const action = ACTIONS[name];
  if (action.at !== undefined) atStep(action.at);
  const overrides = { ...(action.at !== undefined && incomplete), ...action.overrides };
  const { api, held } = holding(action.key, { overrides });
  fakePollTimers();
  const view = await renderPage(action.path, { api, wait: action.at === undefined });
  if (action.at !== undefined) await settle(api);
  await action.start(api);
  await confirmIfAsked(api);
  return { ...view, action, held };
}

describe.each(Object.keys(ACTIONS))('%s', (name) => {
  it('says after 30 s that no answer came yet, stays busy, and shows the answer that comes later', async () => {
    const { api, action, held } = await open(name);
    expect(held).toHaveLength(1);
    await advance(29000);
    expect(action.busy()).toBe(true);
    expect(said()).toBe(false);
    await advance(1000);
    expect(action.busy()).toBe(true);
    expect(said()).toBe(true);
    expect(document.querySelector('.no-answer-yet').getAttribute('role')).toBe('status');
    if (!action.limited) {
      // not given up on: still waiting after two minutes more
      await advance(120000);
      expect(held[0].signal?.aborted ?? false).toBe(false);
      expect(action.busy()).toBe(true);
      expect(said()).toBe(true);
    }

    await act(async () => { held[0].release(); });
    await settle(api);
    // a switch that the answer started shows in the next status poll
    await advance(5000);
    await settle(api);
    expect(said()).toBe(false);
    expect(action.busy()).toBe(Boolean(action.busyAfter));
    expect(text()).not.toContain('Not confirmed');
    action.done();
  });
});

// ── #1040's review ─────────────────────────────────────────────────────────

// The mock API with the request `key` answered at once (200, a stream) whose
// lines come when the test sends them.
function streaming(key, mock = {}) {
  const api = createMockApi(mock);
  const send = api.fetch;
  const encoder = new TextEncoder();
  let stream;
  api.fetch = (input, init = {}) => {
    if (keyOf(input, init) !== key) return send(input, init);
    const body = new ReadableStream({ start: (c) => { stream = c; } });
    return Promise.resolve(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }));
  };
  const put = (lines) => act(async () => {
    lines.forEach((line) => stream.enqueue(encoder.encode(`data: ${line}\n\n`)));
  });
  return {
    api,
    send: async (...lines) => { await put(lines); await settle(api); },
    end: async (...lines) => {
      await put(lines);
      await act(async () => { stream.close(); });
      await settle(api);
    },
  };
}

const maintenance = (api) => press(api, screen.getByRole('tab', { name: 'Maintenance' }));

// Each stream: where it is, how it is started, how its busy state is seen, the
// line it ends with and what that shows.
const STREAMS = {
  'Run a backup (Settings)': {
    path: '/settings',
    key: 'POST /api/backup/run',
    start: async (api) => { await press(api, button('Run Backup Now')); },
    busy: () => busyNamed('⟳ Backup running...'),
    last: '✓ Backup complete',
    done: () => expect(text()).toContain('✓ Backup complete'),
  },
  'Run a backup (Operations)': {
    path: '/operations',
    key: 'POST /api/backup/run',
    start: async (api) => { await maintenance(api); await press(api, button('Start Backup')); },
    busy: () => busyNamed('Backing up...'),
    last: '✓ Backup complete',
    done: () => expect(text()).toContain('✓ Backup complete'),
  },
  'Update images (Settings)': {
    path: '/settings',
    key: 'POST /api/stack/update',
    start: async (api) => { await press(api, button('Update Images')); },
    busy: () => busyNamed('⟳ Updating images...'),
    last: 'Update complete',
    done: () => expect(text()).toContain('Update complete.'),
  },
  'Update images (Operations)': {
    path: '/operations',
    key: 'POST /api/stack/update',
    start: async (api) => { await maintenance(api); await press(api, button('Update Images')); },
    busy: () => busyNamed('Updating...'),
    last: 'Update complete',
    done: () => expect(text()).toContain('Image update complete.'),
  },
};

describe.each(Object.keys(STREAMS))('%s', (name) => {
  it('says "No answer yet" until the stream\'s first line, not after it', async () => {
    const s = STREAMS[name];
    const { api, send, end } = streaming(s.key);
    fakePollTimers();
    await renderPage(s.path, { api });
    await s.start(api);
    await confirmIfAsked(api);
    // the stream is open (200), with no line yet
    await advance(30000);
    expect(s.busy()).toBe(true);
    expect(said()).toBe(true);

    await send('Starting...');
    expect(s.busy()).toBe(true);
    expect(said()).toBe(false);
    // the next lines can be minutes apart: the line does not come back
    await advance(120000);
    expect(s.busy()).toBe(true);
    expect(said()).toBe(false);

    await end(s.last);
    expect(s.busy()).toBe(false);
    expect(said()).toBe(false);
    s.done();
  });
});

describe.each(['Update images', 'Run a backup', 'Rotate one secret'])('%s, run a second time', (name) => {
  it('counts its 30 s from the start again', async () => {
    const { api, action, held } = await open(name);
    await advance(30000);
    expect(said()).toBe(true);
    await act(async () => { held[0].release(); });
    await settle(api);
    expect(said()).toBe(false);
    expect(action.busy()).toBe(false);

    await action.start(api);
    await confirmIfAsked(api);
    expect(held).toHaveLength(2);
    expect(action.busy()).toBe(true);
    expect(said()).toBe(false);
    await advance(29000);
    expect(said()).toBe(false);
    await advance(1000);
    expect(said()).toBe(true);
    await act(async () => { held[1].release(); });
    await settle(api);
    expect(said()).toBe(false);
  });
});

describe('the setup wizard\'s Start', () => {
  it('counts only the request: not the time its confirm dialog is open', async () => {
    atStep(6);
    const { api, held } = holding('POST /activate/inference-huihui-fp8-dual', { overrides: incomplete });
    fakePollTimers();
    await renderPage('/setup', { api, wait: false });
    await settle(api);
    await press(api, button('Start inference-huihui-fp8-dual'));
    expect(openDialog()).toBeTruthy();
    // the user reads the dialog for a minute: nothing has been sent yet
    await advance(60000);
    expect(held).toHaveLength(0);
    expect(said()).toBe(false);

    await confirmIfAsked(api);
    expect(held).toHaveLength(1);
    expect(busyNamed('Starting…')).toBe(true);
    expect(said()).toBe(false);
    await advance(29000);
    expect(said()).toBe(false);
    await advance(1000);
    expect(said()).toBe(true);
    await act(async () => { held[0].release(); });
    await settle(api);
    expect(said()).toBe(false);
  });
});

// ── #1032's review ─────────────────────────────────────────────────────────

describe('an answer cut off in its body', () => {
  it('is "not confirmed", not an error, and the users are read again', async () => {
    const api = createMockApi();
    const send = api.fetch;
    api.fetch = (input, init = {}) => {
      if (keyOf(input, init) !== 'DELETE /api/admin/users/2') return send(input, init);
      // the server said yes, and the connection dropped in the body
      return Promise.resolve(new Response(new ReadableStream({
        start(c) { c.error(new TypeError('terminated')); },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    };
    await renderPage('/admin/users', { api });
    const before = api.callsTo('/api/admin/users').length;
    await press(api, button('Delete user guest'));
    await answer(api, 'Delete');
    await settle(api);
    expect(text()).toContain('Not confirmed, deleting user guest: no answer came (terminated). It may or may not have been done.');
    expect(text()).not.toContain('Delete failed');
    expect(api.callsTo('/api/admin/users').length).toBeGreaterThan(before);
  });
});

describe('setup wizard, network step, after a save with no answer', () => {
  const box = () => screen.getByRole('checkbox', { name: /Enable Caddy reverse proxy/ });
  const sent = (api) => api.calls.filter((c) => `${c.method} ${c.path}` === 'POST /api/setup/network')
    .map((c) => c.body.enable_caddy);

  async function lose(savedNow, { holdReread = false } = {}) {
    atStep(3);
    let saved = true;
    let lost = true;
    const { api, held } = holding('GET /api/setup/network', {
      overrides: {
        ...incomplete,
        'GET /api/setup/network': () => ({ caddy_enabled: saved }),
        'POST /api/setup/network': (r) => {
          if (lost) {
            lost = false;
            saved = savedNow ?? r.body.enable_caddy;
            throw new TypeError('Failed to fetch');
          }
          saved = r.body.enable_caddy;
          return { caddy_enabled: saved, wireguard_pubkey: 'wg-pub-key', configured: true };
        },
      },
    }, (n) => holdReread && n === 2);
    await renderPage('/setup', { api, wait: false });
    await settle(api);
    expect(box().checked).toBe(true);
    await act(async () => { fireEvent.click(box()); });   // unticked: Caddy off
    expect(box().checked).toBe(false);
    await press(api, button('Continue →'));
    expect(text()).toContain('Not confirmed, saving the network settings');
    return { api, held };
  }

  it('keeps the box as the user left it, says what is saved, and sends the user\'s choice again', async () => {
    // the server did not save it: the saved choice is still "on"
    const { api } = await lose(true);
    expect(box().checked).toBe(false);
    expect(text()).toContain('Saved on the server now: Caddy enabled. The box keeps your choice (disabled); Continue saves it.');
    await press(api, button('Continue →'));
    expect(sent(api)).toEqual([false, false]);
    expect(text()).toContain('Network configured successfully');
  });

  it('says nothing more when what is saved is the user\'s choice', async () => {
    const { api } = await lose(undefined);
    expect(box().checked).toBe(false);
    expect(text()).not.toContain('Saved on the server now');
    await press(api, button('Continue →'));
    expect(sent(api)).toEqual([false, false]);
  });

  it('keeps a click made while the saved choice is read again', async () => {
    // the server saved "off"; while it is read again, the user ticks the box
    const { api, held } = await lose(undefined, { holdReread: true });
    expect(held).toHaveLength(1);
    await act(async () => { fireEvent.click(box()); });
    expect(box().checked).toBe(true);
    await act(async () => { held[0].release(); });
    await settle(api);
    expect(box().checked).toBe(true);
    expect(text()).toContain('Saved on the server now: Caddy disabled. The box keeps your choice (enabled); Continue saves it.');
    await press(api, button('Continue →'));
    expect(sent(api)).toEqual([false, true]);
  });
});

describe('setup wizard, network step, the saved choice read again', () => {
  const box = () => screen.getByRole('checkbox', { name: /Enable Caddy reverse proxy/ });
  const SAVED_NOW = 'Saved on the server now';

  it('is no longer said once Continue is pressed again', async () => {
    atStep(3);
    let posts = 0;
    let release;
    const api = createMockApi({
      overrides: {
        ...incomplete,
        'GET /api/setup/network': () => ({ caddy_enabled: true }),
        'POST /api/setup/network': () => {
          posts += 1;
          if (posts === 1) throw new TypeError('Failed to fetch');   // not saved: still "on"
          return new Promise((resolve) => {
            release = () => resolve({ caddy_enabled: false, wireguard_pubkey: 'wg-pub-key', configured: true });
          });
        },
      },
    });
    await renderPage('/setup', { api, wait: false });
    await settle(api);
    await act(async () => { fireEvent.click(box()); });   // unticked: Caddy off
    await press(api, button('Continue →'));
    expect(text()).toContain(`${SAVED_NOW}: Caddy enabled.`);

    // the second save has no answer yet: what was read before is out of date
    await act(async () => { fireEvent.click(button('Continue →')); });
    await settle(api, { held: 1 });
    expect(posts).toBe(2);
    expect(busyNamed('Configuring...')).toBe(true);
    expect(text()).not.toContain(SAVED_NOW);
    await act(async () => { release(); });
    await settle(api);
    expect(text()).toContain('Network configured successfully');
  });

  it('shows the saved choice when it could not be read at first', async () => {
    atStep(3);
    let reads = 0;
    const api = createMockApi({
      overrides: {
        ...incomplete,
        'GET /api/setup/network': () => {
          reads += 1;
          if (reads === 1) throw new TypeError('Failed to fetch');
          return { caddy_enabled: false };
        },
        'POST /api/setup/network': () => { throw new TypeError('Failed to fetch'); },
      },
    });
    await renderPage('/setup', { api, wait: false });
    await settle(api);
    expect(box().indeterminate).toBe(true);
    expect(text()).toContain('Could not read the saved choice.');

    // not clicked: nothing is sent for the box, and the save gets no answer
    await press(api, button('Continue →'));
    expect(text()).toContain('Not confirmed, saving the network settings');
    expect(reads).toBe(2);
    expect(box().indeterminate).toBe(false);
    expect(box().checked).toBe(false);
    expect(text()).not.toContain('Could not read the saved choice.');
  });
});

describe('a configuration value whose entry does not say what it recreates', () => {
  it('may recreate services: it is not given up on after 60 s, and says after 30 s that no answer came yet', async () => {
    const { api, held } = holding('PATCH /api/config/OLD_SETTING', {
      overrides: {
        'GET /api/config': () => ({
          config: [{ key: 'OLD_SETTING', category: 'Network', description: 'From an older server', sensitive: false, value_set: true, current_value: 'a' }],
        }),
      },
    });
    fakePollTimers();
    await renderPage('/settings', { api });
    await editConfig(api, 'OLD_SETTING', 'b');
    await confirmIfAsked(api);
    expect(held).toHaveLength(1);
    const saving = () => busy(within(configRow('OLD_SETTING')).queryByRole('button', { name: 'Saving...' }));
    await advance(30000);
    expect(said()).toBe(true);
    await advance(60000);
    expect(held[0].signal?.aborted ?? false).toBe(false);
    expect(saving()).toBe(true);
    expect(text()).not.toContain('may not have been saved');
    await act(async () => { held[0].release(); });
    await settle(api);
    expect(saving()).toBe(false);
    expect(said()).toBe(false);
  });
});
