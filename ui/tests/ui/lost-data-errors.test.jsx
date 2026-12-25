// What is shown when a result or a list cannot be read: a lost backup stream, logs
// or a feed that fail, and a poll that fails and then works again.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FakeEventSource } from './setup.js';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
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
    expect(within(section()).getByRole('button', { name: 'Run Backup Now' }).disabled).toBe(false);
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
  it('Dashboard activity: unreachable is not "No recent activity", and the events come back', async () => {
    fakePollTimers();
    let failing = true;
    const { container, api } = await renderPage('/dashboard', {
      overrides: { 'GET /api/activity': () => (failing ? error(500, 'boom') : d.activity()) },
    });
    const feed = () => container.querySelector('.activity-feed').textContent;
    expect(feed()).toMatch(/API unreachable/);
    expect(feed()).not.toMatch(/No recent activity/);

    failing = false;
    await nextPoll(api, 30000);
    expect(feed()).toMatch(/Activated 'inference-4gpu'/);
    expect(feed()).not.toMatch(/API unreachable/);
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
});
