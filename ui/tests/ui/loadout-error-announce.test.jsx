// When the failure of a switch or stop (/status last_error, on the Dashboard and the
// Loadout page) is an alert: once, when it arrived while the app was open. One that
// was there when the app started, or that was shown before, is page content.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, renderPage, settle } from './helpers.jsx';
import { answer } from './dialogHelpers.jsx';
import * as d from '../../tools/mock-api/data.js';
import { error } from '../../tools/mock-api/index.js';

afterEach(() => { vi.useRealTimers(); });

const FAILED = "Switch to 'my-coder-pair' failed: docker compose up for compose.yml: exit 1; "
  + 'see the loadout-manager log';
const STOP_FAILED = 'Stop failed: compose.yml: exit 1; see the loadout-manager log';
// The /status fields of a failure: `at` tells it from another with the same text.
const failed = (text, at = 100) => ({ last_error: text, last_error_at: at });

// /status with the fields in `now` over the default answer; a test changes them.
// `down` makes it fail.
function statusOf(initial = {}) {
  const status = { now: { ...initial }, down: false };
  status.overrides = {
    'GET /status': (req) => (status.down
      ? error(503, 'Docker is not reachable')
      : { ...d.status({ now: req.now }), ...status.now }),
  };
  return status;
}

// The next /status poll (at most 3 s away).
const nextPoll = async (api) => {
  await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
  await settle(api);
};
const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

async function open(route, status) {
  fakePollTimers();
  const view = await renderPage(route, { overrides: status.overrides });
  const { api, container } = view;
  // Sets /status to `fields` and waits for the app to have it.
  const poll = async (fields = {}) => {
    Object.assign(status.now, fields);
    await nextPoll(api);
  };
  const go = (to) => click(api, container.querySelector(`a[href="#${to}"]`));
  const failure = () => container.querySelector('.loadout-error');
  // [text, role] of each failure on the page.
  const shown = () => [...container.querySelectorAll('.loadout-error')]
    .map((e) => [e.textContent.replace('⚠ ', ''), e.getAttribute('role')]);
  // A switch run by someone else (another tab, the scheduler, the assistant) that
  // ends with `fields`, as the polls see it.
  const otherSwitch = async (fields) => {
    await poll({ switching: true, last_error: null, last_error_at: null });
    await poll({ switching: false, ...fields });
  };
  return { ...view, poll, go, failure, shown, otherSwitch };
}

const asContent = (text) => [[text, null]];
const asAlert = (text) => [[text, 'alert']];

describe('a failure that was there when the app was opened', () => {
  it.each(['/dashboard', '/loadout'])('is page content on %s, and stays so', async (route) => {
    const status = statusOf(failed(FAILED));
    const app = await open(route, status);
    expect(app.shown()).toEqual(asContent(FAILED));
    await app.poll();
    expect(app.shown()).toEqual(asContent(FAILED));
    for (const to of ['/tools', '/loadout', '/dashboard']) {
      await app.go(to);
      expect(app.shown(), to).toEqual(to === '/tools' ? [] : asContent(FAILED));
    }
  });

  it('is page content too when the first /status requests fail', async () => {
    const status = statusOf(failed(FAILED));
    status.down = true;
    const app = await open('/dashboard', status);
    expect(app.shown()).toEqual([]);
    status.down = false;
    await app.poll();
    expect(app.shown()).toEqual(asContent(FAILED));
  });
});

describe('a failure that arrives while the app is open', () => {
  it.each(['/dashboard', '/loadout'])('is announced once on %s', async (route) => {
    const app = await open(route, statusOf());
    await app.otherSwitch(failed(FAILED));
    expect(app.shown()).toEqual(asAlert(FAILED));
    // The same element over further polls: nothing reads it out again.
    const alert = app.failure();
    await app.poll();
    expect(app.failure()).toBe(alert);
    for (const to of ['/tools', '/loadout', '/dashboard', '/loadout']) {
      await app.go(to);
      expect(app.shown(), to).toEqual(to === '/tools' ? [] : asContent(FAILED));
    }
  });

  it.each([
    ['/dashboard', '/loadout'],
    ['/loadout', '/dashboard'],
  ])('while another page is shown, is announced on %s when opened, then not on %s', async (first, second) => {
    const app = await open('/tools', statusOf());
    await app.otherSwitch(failed(FAILED));
    await app.go(first);
    expect(app.shown()).toEqual(asAlert(FAILED));
    await app.go(second);
    expect(app.shown()).toEqual(asContent(FAILED));
    await app.go(first);
    expect(app.shown()).toEqual(asContent(FAILED));
  });

  it('is announced when the app was opened during the switch', async () => {
    const app = await open('/dashboard', statusOf({ switching: true }));
    await app.poll({ switching: false, ...failed(FAILED) });
    expect(app.shown()).toEqual(asAlert(FAILED));
  });

  it('is announced when the switch ran between two polls and left another text', async () => {
    const app = await open('/dashboard', statusOf(failed(FAILED)));
    await app.poll(failed(STOP_FAILED, 200));
    expect(app.shown()).toEqual(asAlert(STOP_FAILED));
  });
});

describe('the same text after another failure', () => {
  it('is announced again after a switch that the polls saw', async () => {
    const app = await open('/dashboard', statusOf(failed(FAILED)));
    await app.otherSwitch(failed(FAILED, 200));
    expect(app.shown()).toEqual(asAlert(FAILED));
    await app.otherSwitch(failed(FAILED, 300));
    expect(app.shown()).toEqual(asAlert(FAILED));
  });

  // Nothing but last_error_at says that it happened: the tab was hidden, or the
  // switch or stop was quicker than the 3 s between two polls.
  it.each([FAILED, STOP_FAILED])('is a new alert when it all fell between two polls: %s', async (text) => {
    const app = await open('/loadout', statusOf());
    await app.otherSwitch(failed(text));
    const before = app.failure();
    await app.poll(failed(text, 200));
    expect(app.shown()).toEqual(asAlert(text));
    // A new element: a second identical text in the old one would not be read.
    expect(app.failure()).not.toBe(before);
  });

  it('is announced after a switch started here that fails before a poll sees it', async () => {
    const status = statusOf(failed(FAILED));
    const app = await open('/loadout', status);
    const card = [...app.container.querySelectorAll('.profile-card')]
      .find((c) => c.querySelector('.profile-name')?.textContent.startsWith('my-coder-pair'));
    await click(app.api, within(card).getByRole('button', { name: 'Activate' }));
    await answer(app.api, 'Switch');
    expect(app.shown()).toEqual([]);
    Object.assign(status.now, failed(FAILED, 200));
    // Past the time a switch counts as running without /status confirming it.
    const now = Date.now.bind(Date);
    const clock = vi.spyOn(Date, 'now').mockImplementation(() => now() + 11000);
    await app.poll();
    clock.mockRestore();
    expect(app.shown()).toEqual(asAlert(FAILED));
  });
});

describe('an old failure is not announced again', () => {
  it.each([
    ['a loadout is active', {}],
    ['no loadout is active', { active_profile: null, running_services: [] }],
  ])('after /status failed for a while, while %s', async (_, fields) => {
    for (const announcedBefore of [false, true]) {
      const status = statusOf(fields);
      if (!announcedBefore) Object.assign(status.now, failed(FAILED));
      const app = await open('/loadout', status);
      if (announcedBefore) await app.otherSwitch(failed(FAILED));
      const before = app.failure();
      status.down = true;
      await app.poll();
      await app.poll();
      status.down = false;
      await app.poll();
      // Either still the element it was, or one without a role.
      expect(app.failure() === before || app.failure().getAttribute('role') === null).toBe(true);
      expect(app.shown()[0][0]).toBe(FAILED);
      app.unmount();
    }
  });

  // main.py _supersede_pending_error rewords the text once docker/.env is written.
  it.each([false, true])('when the backend rewords it (announced before: %s)', async (announcedBefore) => {
    const pending = `${STOP_FAILED}, as a write of docker/.env did not finish`;
    const resolved = `${STOP_FAILED}, as a write of docker/.env was unfinished (resolved since)`;
    const app = await open('/dashboard', statusOf(announcedBefore ? {} : failed(pending)));
    if (announcedBefore) await app.otherSwitch(failed(pending));
    await app.poll({ last_error: resolved });
    expect(app.shown()).toEqual(asContent(resolved));
  });
});

describe('a backend without last_error_at', () => {
  it('shows each failure, without an alert', async () => {
    const app = await open('/dashboard', statusOf({ last_error_at: undefined }));
    await app.poll({ switching: true });
    await app.poll({ switching: false, last_error: FAILED });
    expect(app.shown()).toEqual(asContent(FAILED));
  });
});
