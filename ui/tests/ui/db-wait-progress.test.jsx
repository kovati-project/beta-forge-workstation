// Rollback, Operations restart and a service start can wait minutes for a
// database. The API streams that wait (loadout-manager/api/progress.py): the
// page shows the latest line where the action was clicked, then the outcome.
import { act, fireEvent } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createMockApi } from '../../tools/mock-api/index.js';
import { CONNECTION_LOST, fetchWithProgress } from '../../src/utils/progress.js';
import {
  SERVICE_ACTION_TIMEOUT_MS, isPageActionRunning, pageActionsSnapshot, runPageAction, serviceProgress,
  takeOutcomes, withService,
} from '../../src/utils/serviceActions.js';
import { buttonState, pageText, renderPage, settle } from './helpers.jsx';
import { answer } from './dialogHelpers.jsx';

const FIRST = 'Waiting for postgres to be healthy (up to 180 s)…';
const SECOND = 'Still waiting for postgres to be healthy (16 s of up to 180 s)…';
const HELD = 'not running and healthy (check: docker logs postgres)';

// A text/event-stream answer that the test writes to while it is open.
function openStream(signal) {
  const encoder = new TextEncoder();
  let controller;
  const body = new ReadableStream({ start(c) { controller = c; } });
  signal?.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')));
  const send = (text) => controller.enqueue(encoder.encode(text));
  return {
    response: new Response(body, { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } }),
    line: (text) => send(`data: ${text}\n\n`),
    result: (outcome) => { send(`event: result\ndata: ${JSON.stringify(outcome)}\n\n`); controller.close(); },
    close: () => controller.close(),
    drop: () => controller.error(new TypeError('network error')),
  };
}

// The mock API, except that a POST to `path` answers with a stream held open.
async function open(route, path, overrides) {
  const mock = createMockApi({ overrides });
  const sent = [];
  const api = {
    get calls() { return mock.calls; },
    get inflight() { return mock.inflight; },
    fetch: async (url, init) => {
      if (init?.method === 'POST' && String(url) === path) {
        const stream = openStream(init.signal);
        sent.push({ init, ...stream });
        return stream.response;
      }
      return mock.fetch(url, init);
    },
  };
  const view = await renderPage(route, { api });
  const push = async (fn) => {
    await act(async () => { fn(sent.at(-1)); });
    await settle(api);
  };
  return { api, sent, push, ...view };
}

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
// Leave the page (another route) and come back to it.
const leaveAndReturn = async (api, route, meanwhile) => {
  await act(async () => { window.location.hash = '#/help'; });
  await settle(api);
  if (meanwhile) await meanwhile();
  await act(async () => { window.location.hash = `#${route}`; });
  await settle(api);
};
const BUSY = 'langfuse is busy: a restart is in progress. Try again when it has finished.';
// The element matching `selector` as it is first inserted, with its text then.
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
// Every change to what `region` holds, as a screen reader would hear of it.
const watch = (region) => {
  const changes = [];
  const observer = new MutationObserver((records) => {
    changes.push(...records.map(() => region.textContent));
  });
  observer.observe(region, { childList: true, characterData: true, subtree: true });
  return changes;
};
// What the status regions say; an empty one is waiting for its line.
const statuses = (container) => [...container.querySelectorAll('[role="status"]')]
  .map((el) => el.textContent).filter(Boolean);

afterEach(() => { vi.useRealTimers(); });

describe('Tools > start a service that waits for its database', () => {
  const row = (status) => ({
    status, status_detail: null, port: null, image: 'img:1', uptime_seconds: 0,
    compose_file: 'compose.storage.yml', gpus: [], log_only_reason: null, disabled_reason: null,
  });
  const start = async () => {
    const view = await open('/tools', '/api/services/langfuse/start',
      { 'GET /api/services': () => ({ langfuse: row('stopped') }) });
    await click(view.api, view.container.querySelector('#svc-langfuse input[type="checkbox"]'));
    return view;
  };
  const card = (container) => container.querySelector('#svc-langfuse');

  it('shows the latest line on the card until the outcome arrives', async () => {
    const { container, sent, push } = await start();
    expect(sent[0].init.headers.Accept).toBe('text/event-stream, application/json');
    await push((s) => s.line(FIRST));
    expect(statuses(card(container))).toContain(FIRST);
    await push((s) => s.line(SECOND));
    expect(statuses(card(container))).toContain(SECOND);
    expect(statuses(card(container))).not.toContain(FIRST);
    await push((s) => s.result({ status: 200, body: { status: 'starting', service: 'langfuse' } }));
    expect(card(container).textContent).not.toContain('postgres');
    expect(card(container).querySelector('input[type="checkbox"]').hasAttribute('aria-busy')).toBe(false);
    expect(container.querySelector('.tools-error')).toBeNull();
  });

  it('shows the line again on a card that is mounted again', async () => {
    const { container, api, push } = await start();
    await push((s) => s.line(FIRST));
    for (const route of ['/help', '/tools']) {
      await act(async () => { window.location.hash = `#${route}`; });
      await settle(api);
    }
    expect(statuses(card(container))).toContain(FIRST);
    await push((s) => s.result({ status: 200, body: {} }));
    expect(card(container).textContent).not.toContain('postgres');
  });

  it('reports a streamed refusal like a plain one', async () => {
    const { container, push } = await start();
    await push((s) => s.line(FIRST));
    await push((s) => s.result({ status: 409, detail: { message: `Cannot start langfuse, ${HELD}` } }));
    expect(container.querySelector('.tools-error').textContent).toContain(`Cannot start langfuse, ${HELD}`);
    expect(card(container).textContent).not.toContain(FIRST);
  });

  it('says so when the stream is lost before the outcome', async () => {
    const { container, push } = await start();
    await push((s) => s.line(FIRST));
    await push((s) => s.drop());
    expect(container.querySelector('.tools-error').textContent).toContain(CONNECTION_LOST);
    expect(serviceProgress('langfuse')).toBeNull();
  });
});

describe('a start that is still reporting', () => {
  it('is not given up on while lines keep coming', async () => {
    vi.useFakeTimers();
    let stream;
    let signal;
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      signal = init.signal;
      stream = openStream(init.signal);
      return stream.response;
    }));
    let response;
    const done = withService('dify-api', async (send) => { response = await send('start'); });
    for (let i = 0; i < 3; i += 1) {
      await vi.advanceTimersByTimeAsync(SERVICE_ACTION_TIMEOUT_MS - 1000);
      stream.line(SECOND);
      await vi.advanceTimersByTimeAsync(0);
    }
    expect(signal.aborted).toBe(false);
    stream.result({ status: 200, body: { status: 'starting' } });
    await done;
    expect(response.ok).toBe(true);
    vi.unstubAllGlobals();
  });

  it('is given up on when the lines stop', async () => {
    vi.useFakeTimers();
    let stream;
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      stream = openStream(init.signal);
      return stream.response;
    }));
    const failed = withService('dify-web', (send) => send('start')).catch((e) => e);
    await vi.advanceTimersByTimeAsync(0);
    stream.line(FIRST);
    await vi.advanceTimersByTimeAsync(SERVICE_ACTION_TIMEOUT_MS + 1000);
    expect((await failed).message).toMatch(/^no answer after 11 minutes/);
    expect(serviceProgress('dify-web')).toBeNull();
    vi.unstubAllGlobals();
  });

  it('a stop does not ask for a stream', async () => {
    const fetch = vi.fn(async () => new Response('{}'));
    vi.stubGlobal('fetch', fetch);
    await withService('langfuse', (send) => send('stop'));
    expect(fetch.mock.calls[0][1].headers).toBeUndefined();
    vi.unstubAllGlobals();
  });
});

describe('a restart or rollback that stops answering', () => {
  it('is given up on only after the lines stop, and is busy no more', async () => {
    vi.useFakeTimers();
    let stream;
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      stream = openStream(init.signal);
      return stream.response;
    }));
    const done = runPageAction('idle', 'x', (onProgress, signal) => fetchWithProgress('/x', { signal }, onProgress));
    const busy = () => isPageActionRunning(pageActionsSnapshot(), 'idle', 'x');
    for (let i = 0; i < 3; i += 1) {
      await vi.advanceTimersByTimeAsync(SERVICE_ACTION_TIMEOUT_MS - 1000);
      stream.line(SECOND);
      await vi.advanceTimersByTimeAsync(0);
    }
    expect(busy()).toBe(true);
    await vi.advanceTimersByTimeAsync(SERVICE_ACTION_TIMEOUT_MS + 1000);
    await done;
    expect(busy()).toBe(false);
    expect(takeOutcomes('idle')[0].error.message).toMatch(/^no answer after 11 minutes/);
    vi.unstubAllGlobals();
  });
});

describe('fetchWithProgress', () => {
  it('passes a plain answer through, with its status', async () => {
    const plain = new Response('{"detail": {"message": "no"}}', { status: 409, headers: { 'Content-Type': 'application/json' } });
    vi.stubGlobal('fetch', vi.fn(async () => plain));
    const onProgress = vi.fn();
    expect(await fetchWithProgress('/x', { method: 'POST' }, onProgress)).toBe(plain);
    expect(onProgress).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });

  it('takes a stream that ends without an outcome for a lost connection', async () => {
    const stream = openStream();
    vi.stubGlobal('fetch', vi.fn(async () => stream.response));
    const failed = fetchWithProgress('/x', { method: 'POST' }, () => {}).catch((e) => e);
    stream.line(FIRST);
    stream.close();
    expect((await failed).message).toBe(CONNECTION_LOST);
    vi.unstubAllGlobals();
  });
});

describe('Operations > Restart that waits for a database', () => {
  const service = (name) => ({
    name, container: name, compose_file: 'compose.storage.yml', port: null, ports: [], profiles: [], gpu: false, status: 'running',
  });
  const restart = async () => {
    const view = await open('/operations', '/api/operations/restart-service', {
      'GET /api/operations/services': () => ({ available: true, services: [service('langfuse'), service('caddy')] }),
    });
    await click(view.api, [...view.container.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith('Services (')));
    await click(view.api, view.container.querySelector('.btn-restart'));
    await answer(view.api, 'Restart');
    return view;
  };
  const cards = (container) => [...container.querySelectorAll('.services-grid .service-card')];

  it('shows the line on that card and keeps its button busy', async () => {
    const { container, sent, push } = await restart();
    expect(sent[0].init.headers.Accept).toBe('text/event-stream, application/json');
    expect(sent[0].init.headers['Content-Type']).toBe('application/json');
    await push((s) => s.line(FIRST));
    const [langfuse, caddy] = cards(container);
    expect(statuses(langfuse)).toEqual([FIRST]);
    expect(statuses(caddy)).toEqual([]);
    expect(buttonState(langfuse.querySelector('.btn-restart'))).toBe('busy');
    expect(langfuse.querySelector('.btn-restart').textContent).toBe('Restarting...');
    await push((s) => s.result({ status: 200, body: { service: 'langfuse', current_status: 'running' } }));
    expect(pageText(container)).toContain('langfuse restarted (running).');
    expect(statuses(cards(container)[0])).toEqual([]);
    expect(buttonState(cards(container)[0].querySelector('.btn-restart'))).toBe('ready');
  });

  it('stays busy when another service is restarted meanwhile', async () => {
    const { container, api, sent, push } = await restart();
    await push((s) => s.line(FIRST));
    await click(api, cards(container)[1].querySelector('.btn-restart'));
    await answer(api, 'Restart');
    await act(async () => { sent[1].result({ status: 200, body: { service: 'caddy', current_status: 'running' } }); });
    await settle(api);
    expect(buttonState(cards(container)[0].querySelector('.btn-restart'))).toBe('busy');
    expect(statuses(cards(container)[0])).toEqual([FIRST]);
    await act(async () => { sent[0].result({ status: 200, body: { service: 'langfuse', current_status: 'running' } }); });
    await settle(api);
  });

  it('shows a streamed refusal', async () => {
    const { container, push } = await restart();
    await push((s) => s.line(FIRST));
    await push((s) => s.result({ status: 409, detail: { message: `langfuse was not recreated, ${HELD}` } }));
    expect(container.querySelector('.error-banner').textContent).toBe(`langfuse was not recreated, ${HELD}`);
    expect(statuses(cards(container)[0])).toEqual([]);
  });

  const servicesTab = async (api, container) => click(api,
    [...container.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith('Services (')));
  const done = { status: 200, body: { service: 'langfuse', current_status: 'running' } };

  it('is still busy, with the latest line, after leaving and coming back', async () => {
    const { container, api, sent, push } = await restart();
    await push((s) => s.line(FIRST));
    await leaveAndReturn(api, '/operations', () => push((s) => s.line(SECOND)));
    await servicesTab(api, container);
    const [langfuse, caddy] = cards(container);
    expect(statuses(langfuse)).toEqual([SECOND]);
    expect(buttonState(langfuse.querySelector('.btn-restart'))).toBe('busy');
    expect(langfuse.querySelector('.btn-restart').textContent).toBe('Restarting...');
    expect(buttonState(caddy.querySelector('.btn-restart'))).toBe('ready');
    await push((s) => s.result(done));
    expect(pageText(container)).toContain('langfuse restarted (running).');
    expect(buttonState(cards(container)[0].querySelector('.btn-restart'))).toBe('ready');
    expect(statuses(cards(container)[0])).toEqual([]);
    expect(sent).toHaveLength(1);
  });

  it('shows once the outcome that arrived while the page was left', async () => {
    const { container, api, push } = await restart();
    await push((s) => s.line(FIRST));
    await leaveAndReturn(api, '/operations', () => push((s) => s.result(done)));
    expect(pageText(container)).toContain('langfuse restarted (running).');
    await servicesTab(api, container);
    expect(buttonState(cards(container)[0].querySelector('.btn-restart'))).toBe('ready');
    await leaveAndReturn(api, '/operations');
    expect(pageText(container)).not.toContain('langfuse restarted');
  });

  it('shows the failure that arrived while the page was left', async () => {
    const { container, api, push } = await restart();
    await push((s) => s.line(FIRST));
    await leaveAndReturn(api, '/operations',
      () => push((s) => s.result({ status: 409, detail: { message: `langfuse was not recreated, ${HELD}` } })));
    expect(container.querySelector('.error-banner').textContent)
      .toMatch(new RegExp(`^langfuse was not recreated, .* \\(finished at .+\\)$`));
  });

  it('shows every restart outcome that arrived while the page was left', async () => {
    await runPageAction('restart', 'langfuse', async () => { throw new Error('langfuse FAILED'); });
    await runPageAction('restart', 'grafana', async () => { throw new Error('connection lost'); });
    await runPageAction('restart', 'postgres', async () => ({
      service: 'postgres', current_status: 'running', note: 'Not recreated.' }));
    const { container } = await renderPage('/operations');
    const banners = [...container.querySelectorAll('.error-banner, .notice-banner')].map((el) => el.textContent);
    expect(banners).toEqual([
      expect.stringMatching(/^langfuse FAILED \(finished at .+\)$/),
      expect.stringMatching(/^grafana: connection lost \(finished at /),
      expect.stringMatching(/^postgres restarted \(running\)\. Not recreated\. \(finished at /),
    ]);
  });

  it('takes the code of a 409 for "busy", whatever its text', async () => {
    const { container, push } = await restart();
    await push((s) => s.result({ status: 409, detail: { message: 'langfuse: wait your turn', code: 'busy' } }));
    expect(container.querySelector('.notice-banner.warn').textContent).toBe('Busy: langfuse: wait your turn');
  });

  it('calls a busy refusal "busy", not an error', async () => {
    const { container, push } = await restart();
    await push((s) => s.result({ status: 409, detail: { message: BUSY } }));
    expect(container.querySelector('.error-banner')).toBeNull();
    expect(container.querySelector('.notice-banner.warn').textContent).toBe(`Busy: ${BUSY}`);
  });
});

describe('the progress line of a restart, in its status region', () => {
  const restart = async () => {
    const view = await open('/operations', '/api/operations/restart-service');
    const tab = () => [...view.container.querySelectorAll('button.tab')]
      .find((b) => b.textContent.startsWith('Services ('));
    await click(view.api, tab());
    const card = () => [...view.container.querySelectorAll('.service-card')]
      .find((c) => buttonState(c.querySelector('.btn-restart')) === 'ready');
    const target = card();
    const region = target.querySelector('[role="status"]');
    expect(region.textContent).toBe('');
    await click(view.api, target.querySelector('.btn-restart'));
    await answer(view.api, 'Restart');
    return { ...view, tab, target, region };
  };

  it('fills the empty region, and changes it only when the line does', async () => {
    const { container, api, push, region } = await restart();
    await push((s) => s.line(FIRST));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toBe(FIRST);
    expect(region.className).toBe('restart-progress');
    const changes = watch(region);
    await push((s) => s.line(FIRST));
    await click(api, container.querySelector('.btn-refresh'));
    expect(changes).toEqual([]);
    await push((s) => s.line(SECOND));
    expect(changes).toEqual([SECOND]);
    await push((s) => s.result({ status: 200, body: {} }));
  });

  it('puts a line that is already there into the region after it appears', async () => {
    const { container, api, push, tab, target } = await restart();
    await push((s) => s.line(FIRST));
    const name = target.querySelector('h3').textContent;
    await click(api, [...container.querySelectorAll('button.tab')].find((b) => b.textContent === 'Health'));
    const seen = onInsert('.service-card [role="status"]');
    await click(api, tab());
    const region = [...container.querySelectorAll('.service-card')]
      .find((c) => c.querySelector('h3').textContent === name).querySelector('[role="status"]');
    expect(seen.text).toBe('');
    await vi.waitFor(() => expect(region.textContent).toBe(FIRST));
    await push((s) => s.result({ status: 200, body: {} }));
  });
});

describe('Settings > Stack rollback that waits for a database', () => {
  const rollback = async () => {
    const view = await open('/settings', '/api/stack/rollback/prometheus');
    await click(view.api, view.container.querySelector('button[aria-label="Roll back prometheus"]'));
    await answer(view.api, 'Roll back');
    return view;
  };
  const waitRow = (container) => container.querySelector('.stack-table .rollback-progress');

  it('shows the line under the service until the outcome arrives', async () => {
    const { container, sent, push } = await rollback();
    expect(sent[0].init.headers.Accept).toBe('text/event-stream, application/json');
    expect(waitRow(container)).toBeNull();
    await push((s) => s.line(FIRST));
    expect(waitRow(container).textContent).toBe(FIRST);
    expect(waitRow(container).previousElementSibling.textContent).toContain('prometheus');
    await push((s) => s.line(SECOND));
    expect(waitRow(container).textContent).toBe(SECOND);
    await push((s) => s.result({ status: 200, body: {
      service: 'prometheus', image: 'prom/prometheus:v3.14.0', image_id: 'sha256:cccccccccccc3333', verified: true,
    } }));
    expect(waitRow(container)).toBeNull();
    expect(pageText(container)).toMatch(/prometheus rolled back to prom\/prometheus:v3\.14\.0/);
  });

  it('does not call an unconfirmed rollback done', async () => {
    const { container, push } = await rollback();
    const message = 'prometheus is still starting on the previous image, so the rollback is not confirmed yet.';
    await push((s) => s.result({ status: 200, body: {
      service: 'prometheus', image: 'prom/prometheus:v3.14.0', image_id: 'sha256:cccccccccccc3333',
      status: 'not confirmed', verified: false, message,
    } }));
    expect(container.querySelector('.stack-results .warning-banner').textContent).toBe(message);
    expect(pageText(container)).not.toMatch(/rolled back to/);
  });

  it('shows a streamed refusal', async () => {
    const { container, push } = await rollback();
    await push((s) => s.line(FIRST));
    await push((s) => s.result({ status: 409, detail: { message: `prometheus was not rolled back, ${HELD}` } }));
    expect(waitRow(container)).toBeNull();
    expect(pageText(container)).toContain(`Rollback failed: prometheus was not rolled back, ${HELD}`);
  });

  const button = (container) => container.querySelector('button[aria-label="Roll back prometheus"]');
  const done = { status: 200, body: {
    service: 'prometheus', image: 'prom/prometheus:v3.14.0', image_id: 'sha256:cccccccccccc3333', verified: true,
  } };

  it('is still busy, with the latest line, after leaving and coming back', async () => {
    const { container, api, sent, push } = await rollback();
    await push((s) => s.line(FIRST));
    await leaveAndReturn(api, '/settings', () => push((s) => s.line(SECOND)));
    expect(waitRow(container).textContent).toBe(SECOND);
    expect(buttonState(button(container))).toBe('busy');
    expect(button(container).textContent).toBe('Rolling back…');
    await push((s) => s.result(done));
    expect(waitRow(container)).toBeNull();
    expect(buttonState(button(container))).toBe('ready');
    expect(pageText(container)).toMatch(/prometheus rolled back to/);
    expect(sent).toHaveLength(1);
  });

  it('shows once the outcome that arrived while the page was left', async () => {
    const { container, api, push } = await rollback();
    await push((s) => s.line(FIRST));
    await leaveAndReturn(api, '/settings', () => push((s) => s.result(done)));
    expect(pageText(container)).toMatch(/prometheus rolled back to/);
    expect(buttonState(button(container))).toBe('ready');
    await leaveAndReturn(api, '/settings');
    expect(pageText(container)).not.toMatch(/prometheus rolled back to/);
  });

  it.each([
    'prometheus is busy: a stack rollback of prometheus is in progress. Try again when it has finished.',
    'A stack update or rollback is already running; try again when it finishes',
  ])('calls "%s" busy, not a failure', async (message) => {
    const { container, push } = await rollback();
    await push((s) => s.result({ status: 409, detail: { message } }));
    expect(container.querySelector('.stack-section .error-banner')).toBeNull();
    const named = message.includes('prometheus') ? message : `prometheus: ${message}`;
    expect(container.querySelector('.stack-section .warning-banner').textContent).toBe(`Busy: ${named}`);
  });

  it('takes the code of a 409 for "busy", whatever its text', async () => {
    const { container, push } = await rollback();
    await push((s) => s.result({ status: 409, detail: { message: 'prometheus: wait your turn', code: 'busy' } }));
    expect(container.querySelector('.stack-section .warning-banner').textContent)
      .toBe('Busy: prometheus: wait your turn');
  });

  it('shows every rollback outcome that arrived while the page was left', async () => {
    await runPageAction('rollback', 'prometheus', async () => { throw new Error('prometheus FAILED'); });
    await runPageAction('rollback', 'grafana', async () => { throw new Error('grafana FAILED'); });
    const { container } = await renderPage('/settings');
    expect([...container.querySelectorAll('.stack-section .error-banner')].map((el) => el.textContent)).toEqual([
      expect.stringMatching(/^Rollback failed: prometheus FAILED \(finished at /),
      expect.stringMatching(/^Rollback failed: grafana FAILED \(finished at /),
    ]);
  });

  const results = '.stack-section [role="status"][aria-atomic="false"]';

  it('puts an outcome into the region that was already there', async () => {
    const { container, push } = await rollback();
    const region = container.querySelector(results);
    expect(region.textContent).toBe('');
    await push((s) => s.result(done));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toMatch(/prometheus rolled back to/);
  });

  it('puts an outcome that arrived while away into the region after it appears', async () => {
    const { api, push } = await rollback();
    let seen;
    await leaveAndReturn(api, '/settings', async () => {
      await push((s) => s.result(done));
      seen = onInsert(results);
    });
    expect(seen.text).toBe('');
    await vi.waitFor(() => expect(seen.region.textContent).toMatch(/prometheus rolled back to/));
    expect(seen.region.isConnected).toBe(true);
  });

  it('says the line in a region that was already there, not in the table row', async () => {
    const { container, push } = await rollback();
    const region = container.querySelector('.stack-section .rollback-announcer[role="status"]');
    expect(region.textContent).toBe('');
    const changes = watch(region);
    await push((s) => s.line(FIRST));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toBe(FIRST);
    expect(waitRow(container).querySelector('[role="status"]')).toBeNull();
    const seen = changes.length;
    await push((s) => s.line(FIRST));
    expect(changes).toHaveLength(seen);
    await push((s) => s.result(done));
    expect(region.textContent).toBe('');
  });
});

describe('the progress line of a start, on its service card', () => {
  it('arrives in the region that was already there', async () => {
    const { container, api, push } = await open('/tools', '/api/services/langfuse/start', {
      'GET /api/services': () => ({ langfuse: {
        status: 'stopped', status_detail: null, port: null, image: 'img:1', uptime_seconds: 0,
        compose_file: 'compose.storage.yml', gpus: [], log_only_reason: null, disabled_reason: null,
      } }),
    });
    const region = container.querySelector('#svc-langfuse [role="status"]');
    expect(region?.textContent).toBe('');
    await click(api, container.querySelector('#svc-langfuse input[type="checkbox"]'));
    await push((s) => s.line(FIRST));
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toBe(FIRST);
    expect(region.className).toBe('service-reason');
    await push((s) => s.result({ status: 200, body: { status: 'starting', service: 'langfuse' } }));
    expect(region.textContent).toBe('');
  });
});
