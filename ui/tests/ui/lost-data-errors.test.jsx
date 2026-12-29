// What is shown when a result or a list cannot be read: a lost backup stream, logs
// or a feed that fail, and a poll that fails and then works again.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FakeEventSource } from './setup.js';
import { buttonState, fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { answer } from './dialogHelpers.jsx';
import { error, sse } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';

afterEach(() => { vi.useRealTimers(); });

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const nextPoll = async (api, ms) => {
  await act(async () => { vi.advanceTimersByTime(ms); });
  await settle(api);
};

describe('Run Backup Now when the output stops without a result', () => {
  it.each([
    ['the run is still going', { status: 'running' }, 'status', /still running on the server/],
    ['the run has failed since', { status: 'failed', result: '✗ Backup failed: disk full' }, 'alert', /^Backup failed: disk full$/],
    ['nothing is known of the run', null, 'status', /ended without a result/],
  ])('when %s, it does not claim success', async (_, job, role, text) => {
    let started = false;
    const { container, api } = await renderPage('/settings', {
      overrides: {
        'POST /api/backup/run': () => { started = true; return sse(['Running scripts/backup.sh...']); },
        'GET /api/backup/job': () => ({ job: started ? job : null }),
      },
    });
    const section = () => container.querySelector('.backups-section');
    await click(api, within(section()).getByRole('button', { name: 'Run Backup Now' }));
    await answer(api, 'Run backup');

    const result = section().querySelector(`.backup-run-result[role="${role}"]`);
    expect(result.textContent).toMatch(text);
    expect(result.textContent).not.toMatch(/Backup complete/);
    expect(buttonState(within(section()).getByRole('button', { name: 'Run Backup Now' }))).toBe('ready');
  });
});

describe('Tools > service card logs', () => {
  it('says why the logs cannot be read, not "No logs available", until the stream brings lines', async () => {
    const { container, api } = await renderPage('/tools', {
      overrides: { 'GET /api/services/vllm-4gpu/logs': () => error(503, 'Docker not available') },
    });
    await click(api, within(container).getByRole('button', { name: 'vllm-4gpu details' }));
    const logs = () => container.querySelector('#svc-vllm-4gpu .expanded-logs').textContent;
    expect(logs()).toMatch(/Failed to load logs: Docker not available/);
    expect(logs()).not.toMatch(/No logs available/);

    await act(async () => { FakeEventSource.instances.at(-1).emit('2026-11-29T11:00:00Z server started'); });
    expect(logs()).toMatch(/server started/);
    expect(logs()).not.toMatch(/Failed to load logs/);
  });

  it.each([
    ['its logs', ['2026-11-29T11:00:00Z loading weights'], /loading weights/],
    ['an empty log', [], /No logs available/],
  ])('a service without a container is no failure, and shows %s once it has one', async (_, lines, shown) => {
    fakePollTimers();
    let created = false;
    const services = () => {
      const reply = d.services();
      if (!created) Object.assign(reply['vllm-4gpu'], { status: 'stopped', image: null });
      return reply;
    };
    const { container, api } = await renderPage('/tools', {
      overrides: {
        'GET /api/services': services,
        'GET /api/services/vllm-4gpu/logs': () => (created
          ? { logs: lines }
          : error(404, 'Container for vllm-4gpu not found')),
      },
    });
    await click(api, within(container).getByRole('button', { name: 'vllm-4gpu details' }));
    const logs = () => container.querySelector('#svc-vllm-4gpu .expanded-logs').textContent;
    expect(logs()).toMatch(/No logs yet: the service has no container/);
    expect(logs()).not.toMatch(/Failed/);

    created = true;
    await nextPoll(api, 30000);
    expect(logs()).toMatch(shown);
    expect(logs()).not.toMatch(/No logs yet/);
  });
});

describe('a poll that fails and then works', () => {
  it('Dashboard activity: a failed read is not "No recent activity", and the events come back', async () => {
    fakePollTimers();
    let failing = true;
    const { container, api } = await renderPage('/dashboard', {
      overrides: { 'GET /api/activity': () => (failing ? error(500, 'boom') : d.activity()) },
    });
    const feed = () => container.querySelector('.activity-feed').textContent;
    expect(feed()).toMatch(/API error: boom — retrying…/);
    expect(feed()).not.toMatch(/No recent activity/);

    failing = false;
    await nextPoll(api, 30000);
    expect(feed()).toMatch(/switch to 'inference-4gpu'/);
    expect(feed()).not.toMatch(/API error|retrying/);
  });

  it('Loadout: the list comes back on the next poll', async () => {
    fakePollTimers();
    let failing = true;
    const { container, api } = await renderPage('/loadout', {
      overrides: { 'GET /loadouts': () => (failing ? error(500, 'boom') : d.loadouts()) },
    });
    expect(pageText(container)).toMatch(/Failed to load loadouts/);
    expect(container.querySelector('.profile-card')).toBeNull();

    failing = false;
    await nextPoll(api, 60000);
    expect(pageText(container)).not.toMatch(/Failed to load loadouts/);
    expect(container.querySelectorAll('.profile-card').length).toBeGreaterThan(0);
  });

  it.each([
    ['an error answer', () => error(500, 'boom'), /Could not refresh the loadouts \(boom\)/],
    ['no answer', () => { throw new TypeError('Failed to fetch'); }, /Could not refresh the loadouts \(Failed to fetch\)/],
    ['an answer that is not a list', () => [], /Could not refresh the loadouts \(the answer is not a list of loadouts\)/],
  ])('Loadout: with a list on screen, %s keeps it, warns, and leaves an open editor alone', async (_, fail, text) => {
    fakePollTimers();
    let failing = false;
    const { container, api } = await renderPage('/loadout', {
      overrides: { 'GET /loadouts': () => (failing ? fail() : d.loadouts()) },
    });
    const cards = container.querySelectorAll('.profile-card').length;
    expect(cards).toBeGreaterThan(0);
    expect(pageText(container)).not.toMatch(/Could not refresh/);
    await click(api, within(container).getByRole('button', { name: '+ New loadout' }));
    const name = document.querySelector('.modal input, [role="dialog"] input');
    await act(async () => { fireEvent.change(name, { target: { value: 'half-typed' } }); });

    failing = true;
    await nextPoll(api, 60000);
    expect(container.querySelectorAll('.profile-card')).toHaveLength(cards);
    expect(container.querySelector('[role="status"].warning-banner').textContent).toMatch(text);
    expect(name.isConnected && name.value).toBe('half-typed');

    failing = false;
    await nextPoll(api, 60000);
    expect(pageText(container)).not.toMatch(/Could not refresh/);
    expect(container.querySelectorAll('.profile-card')).toHaveLength(cards);
  });

  it.each([
    ['another loadout became active', 'inference-pair-a'],
    ['everything was stopped', null],
  ])('Loadout: when %s and the list cannot be refreshed, ACTIVE follows /status', async (_, now) => {
    fakePollTimers();
    let changed = false;
    const { container, api } = await renderPage('/loadout', {
      overrides: {
        'GET /loadouts': () => (changed ? error(500, 'boom') : d.loadouts()),
        'GET /status': () => ({ ...d.status(), ...(changed ? { active_profile: now } : {}) }),
      },
    });
    const badges = () => [...container.querySelectorAll('.profile-card.active .profile-name')].map((e) => e.textContent);
    const before = d.status().active_profile;
    expect(badges()).toEqual([before]);
    changed = true;
    await nextPoll(api, 60000);
    expect(pageText(container)).toMatch(/Could not refresh the loadouts/);
    expect(badges()).toEqual(now ? [now] : []);
    const card = [...container.querySelectorAll('.profile-card')].find((c) => c.querySelector('.profile-name').textContent === before);
    expect(within(card).queryByRole('button', { name: '✓ Active' })).toBeNull();
    if (!now) expect(buttonState(within(card).getByRole('button', { name: 'Activate' }))).toBe('ready');
  });

  it('Loadout: a custom loadout cannot be edited from a list that is out of date', async () => {
    fakePollTimers();
    let failing = false;
    const { container, api } = await renderPage('/loadout', {
      overrides: { 'GET /loadouts': () => (failing ? error(500, 'boom') : d.loadouts()) },
    });
    const edit = () => within(container).getByRole('button', { name: 'Edit' });
    expect(edit().disabled).toBe(false);
    failing = true;
    await nextPoll(api, 60000);
    expect(edit().disabled).toBe(true);
    failing = false;
    await nextPoll(api, 60000);
    expect(edit().disabled).toBe(false);
  });

  it('Loadout: an empty list that cannot be refreshed says so too', async () => {
    fakePollTimers();
    let failing = false;
    const { container, api } = await renderPage('/loadout', {
      overrides: { 'GET /loadouts': () => (failing ? error(500, 'boom') : {}) },
    });
    failing = true;
    await nextPoll(api, 60000);
    expect(pageText(container)).toMatch(/Could not refresh the loadouts \(boom\).*No loadouts found/);
  });
});
