// Run with `npm test`. The alert channels panel's read-only view of
// GET /api/alerts/channels, and the test call.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { describeChannel, describeLastResult, canTest } from '../src/utils/alertChannels.js';
import { getAlertChannels, sendAlertTest } from '../src/utils/monitorAPI.js';

const webhook = { enabled: true, error: null, last_result: null, host: 'ntfy.example', scheme: 'https', auth: 'bearer', format: 'text' };
const email = { enabled: true, error: null, last_result: null, recipients: 2, smtp_host: 'smtp.example', port: 587, security: 'starttls', auth: true };
const off = { enabled: false, error: null, last_result: null };

test('a configured webhook shows where it goes and how, nothing secret', () => {
  const d = describeChannel(webhook);
  assert.equal(d.kind, 'on');
  assert.equal(d.summary, 'https://ntfy.example, text payload, bearer auth');
});

test('an unauthenticated webhook does not claim auth', () => {
  assert.doesNotMatch(describeChannel({ ...webhook, auth: 'none' }).summary, /auth/);
});

test('a configured email shows recipients and SMTP server', () => {
  assert.equal(describeChannel(email).summary, '2 recipients via smtp.example:587 (starttls, with login)');
  assert.match(describeChannel({ ...email, recipients: 1, auth: false }).summary, /^1 recipient via .*\(starttls\)$/);
});

test('off and misconfigured channels', () => {
  assert.deepEqual(describeChannel(off), { kind: 'off', summary: 'Not configured' });
  assert.deepEqual(describeChannel(undefined), { kind: 'off', summary: 'Not configured' });
  const bad = describeChannel({ enabled: false, error: 'ALERT_SMTP_PORT is not a number' });
  assert.equal(bad.kind, 'error');
  assert.equal(bad.summary, 'ALERT_SMTP_PORT is not a number');
});

test('last delivery result', () => {
  assert.equal(describeLastResult(null), null);
  const at = '2026-11-29T10:00:00Z';
  assert.deepEqual(describeLastResult({ ok: true, at, error: null }),
    { ok: true, text: `Last delivery succeeded at ${new Date(at).toLocaleString()}` });
  const f = describeLastResult({ ok: false, at: 't', error: 'HTTP 401' });
  assert.equal(f.ok, false);
  assert.equal(f.text, 'Last delivery failed at \u2014: HTTP 401');
});

test('the test button needs a configured (or broken) channel', () => {
  assert.equal(canTest({ webhook: off, email: off }), false);
  assert.equal(canTest({ webhook, email: off }), true);
  assert.equal(canTest({ webhook: off, email: { enabled: false, error: 'bad' } }), true);
  assert.equal(canTest(undefined), false);
});

function stubFetch(status, body) {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push([url, init?.method || 'GET']);
    return { ok: status >= 200 && status < 300, status, json: async () => body };
  };
  return calls;
}

test('getAlertChannels returns the body, or why it is unavailable', async () => {
  const calls = stubFetch(200, { min_severity: 'warning', send_resolved: true, channels: { webhook, email: off } });
  const d = await getAlertChannels();
  assert.equal(d.available, true);
  assert.equal(d.min_severity, 'warning');
  assert.deepEqual(calls, [['/api/alerts/channels', 'GET']]);

  stubFetch(403, { detail: 'Admin role required' });
  assert.deepEqual(await getAlertChannels(), { available: false, reason: 'Admin role required' });
});

test('sendAlertTest posts, returns per-channel results, and throws the 409 detail', async () => {
  const calls = stubFetch(200, { results: { webhook: { ok: true, at: 't', error: null } } });
  assert.deepEqual(await sendAlertTest(), { webhook: { ok: true, at: 't', error: null } });
  assert.deepEqual(calls, [['/api/alerts/channels/test', 'POST']]);

  stubFetch(409, { detail: 'No notification channel is configured' });
  await assert.rejects(sendAlertTest(), { message: 'No notification channel is configured' });
});
