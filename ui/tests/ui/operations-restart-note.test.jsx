// Operations > Restart on a database restarts the container without recreating it;
// the API says so in `note`, and the page has to show it.
import { act, fireEvent } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { confirmIfAsked } from './dialogHelpers.jsx';

const NOTE = 'It holds a database, so it was not recreated.';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe('Operations > Restart', () => {
  it('shows the note of a restart that did not recreate the container', async () => {
    const { container, api } = await renderPage('/operations', {
      overrides: {
        'POST /api/operations/restart-service': () => ({
          service: 'caddy', current_status: 'running', note: NOTE,
        }),
      },
    });
    const tab = [...container.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith('Services ('));
    await click(api, tab);
    const restart = [...container.querySelectorAll('.btn-restart')].find((b) => !b.disabled);
    await click(api, restart);
    await confirmIfAsked(api);
    expect(pageText(container)).toContain(`caddy restarted (running). ${NOTE}`);
  });

  // The active loadout's Activate button is disabled, so "activate a loadout" is not enough.
  it('says on a GPU service to stop the active loadout before activating it again', async () => {
    const { container, api } = await renderPage('/operations', {
      overrides: {
        'GET /api/operations/services': () => ({
          available: true,
          services: [{ name: 'kohya', container: 'kohya', status: 'running', port: null, gpu: true }],
        }),
      },
    });
    const tab = [...container.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith('Services ('));
    await click(api, tab);
    const restart = container.querySelector('.btn-restart');
    expect(restart.disabled).toBe(true);
    expect(reasonOf(restart)).toContain('If the active one does, stop it and activate it again');
  });
});

// What the card says about its Restart button, to the eye and to a screen reader.
const reasonOf = (button) => {
  const id = button.getAttribute('aria-describedby');
  if (!id) return null;
  return button.closest('.service-card').querySelector(`[id="${id}"]`).textContent;
};

// POST /api/operations/restart-service: what it accepts is offered, what it
// refuses is off and says why.
describe('Operations > Restart, by state', () => {
  const row = (container, status, extra = {}) => ({
    name: container, container, status, port: null, gpu: false, ...extra,
  });
  const open = async (rows, known = {}) => {
    const view = await renderPage('/operations', {
      overrides: {
        'GET /api/operations/services': () => ({ available: true, services: rows }),
        'GET /api/services': () => known,
        'POST /api/operations/restart-service': () => ({ service: 'n8n', current_status: 'running' }),
      },
    });
    const tab = [...view.container.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith('Services ('));
    await click(view.api, tab);
    return view;
  };
  const cardButton = (container, name) => [...container.querySelectorAll('.service-card')]
    .find((c) => c.querySelector('h3').textContent === name).querySelector('.btn-restart');

  it.each([
    ['has stopped', row('n8n', 'exited')],
    ['keeps restarting', row('n8n', 'restarting')],
    ['was never started', row('n8n', 'created')],
    ['is paused', row('n8n', 'paused')],
    ['is a stopped system service', row('authentik', 'exited')],
    ['is a stopped database', row('postgres', 'dead')],
  ])('can be restarted when the service %s', async (_, svc) => {
    const { container, api } = await open([svc]);
    const button = cardButton(container, svc.name);
    expect(button.disabled).toBe(false);
    expect(reasonOf(button)).toBeNull();
    await click(api, button);
    await confirmIfAsked(api);
    expect(api.callsTo('/api/operations/restart-service').map((c) => c.body))
      .toEqual([{ service: svc.container }]);
  });

  const optedOut = {
    langfuse: { container: 'langfuse', status: 'running', disabled_reason: 'langfuse is listed in DISABLED_SERVICES' },
  };
  const logOnly = {
    cadvisor: { container: 'cadvisor', status: 'running', log_only_reason: 'monitoring depends on it' },
  };

  it.each([
    ['a stopped GPU service', row('kohya', 'exited', { gpu: true }), {}, /^GPU services are run by loadouts/],
    ['a GPU service that keeps restarting', row('kohya', 'restarting', { gpu: true }), {}, /^GPU services/],
    ['a GPU service never deployed', row('kohya', 'not_deployed', { gpu: true }), {}, /^GPU services/],
    ['a service never deployed', row('n8n', 'not_deployed'), {}, /^Not deployed: there is no container/],
    ['loadout-manager', row('loadout-manager', 'running'), {}, /^loadout-manager cannot restart itself/],
    ['an opted-out service that runs', row('langfuse', 'running'), optedOut,
      /^Opted out: langfuse is listed in DISABLED_SERVICES\.$/],
    ['a stopped log-only service', row('cadvisor', 'exited'), logOnly,
      /^It is not started from here: monitoring depends on it\.$/],
    ['a one-shot that has finished', row('minio-init-permissions', 'exited'), {}, /^A one-time setup step/],
  ])('is off and says why for %s', async (_, svc, known, reason) => {
    const { container } = await open([svc], known);
    const button = cardButton(container, svc.name);
    expect(button.disabled).toBe(true);
    expect(reasonOf(button)).toMatch(reason);
  });

  // A restart takes the container down and up, so a poll can see it between states.
  it('gives no reason while its own restart runs', async () => {
    let status = 'running';
    let release;
    const { container, api } = await renderPage('/operations', {
      overrides: {
        'GET /api/operations/services': () => ({ available: true, services: [row('n8n', status)] }),
        'GET /api/services': () => ({}),
        'POST /api/operations/restart-service': () => new Promise((r) => { release = r; }),
      },
    });
    const tab = [...container.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith('Services ('));
    await click(api, tab);
    await act(async () => { fireEvent.click(cardButton(container, 'n8n')); });
    await confirmIfAsked(api);
    status = 'not_deployed';
    const refresh = [...container.querySelectorAll('button')].find((b) => /refresh/i.test(b.getAttribute('aria-label') ?? b.textContent));
    await act(async () => { fireEvent.click(refresh); });
    await settle(api, { held: 1 });
    expect(container.querySelector('.service-card').textContent).toMatch(/not_deployed|not deployed/i);
    expect(reasonOf(cardButton(container, 'n8n'))).toBeNull();
    await act(async () => { release({ service: 'n8n', current_status: 'running' }); });
    await settle(api);
    expect(reasonOf(cardButton(container, 'n8n'))).toMatch(/^Not deployed/);
  });

  it.each(['running', 'restarting'])('restarts a log-only service that is %s', async (status) => {
    const { container } = await open([row('cadvisor', status)], logOnly);
    expect(cardButton(container, 'cadvisor').disabled).toBe(false);
  });
});
