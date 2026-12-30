/* global Response, DOMException, ReadableStream, TextEncoder -- Node globals; the ESLint config only defines browser globals for js/jsx */
// Run with `npm test`. An action whose request got no answer is "not confirmed",
// never "failed" (utils/apiErrors.js noAnswer, errorNotice), and a backup whose
// start got no answer is not described as a run whose stream broke
// (utils/backupRun.js).

import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';

import { apiError, errorNotice, markFetchFailure, noAnswer, noticeKind, withFailureMark } from '../src/utils/apiErrors.js';
import { runBackup } from '../src/utils/backupRun.js';
import { CONNECTION_LOST, fetchWithProgress } from '../src/utils/progress.js';

const json = (status, body) => new Response(body === undefined ? null : JSON.stringify(body), {
  status, headers: { 'Content-Type': 'application/json' },
});
// What fetch() itself rejects with when no answer comes, as utils/http.js marks it.
const lost = () => markFetchFailure(new TypeError('Failed to fetch'));
const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });

test('no answer: a rejected fetch, an abort, a time-out, a request given up on, a gateway without a reason', async () => {
  assert.equal(noAnswer(lost()), true);
  assert.equal(noAnswer(new DOMException('The operation was aborted.', 'AbortError')), true);
  assert.equal(noAnswer(new DOMException('signal timed out', 'TimeoutError')), true);
  assert.equal(noAnswer(Object.assign(new Error('No answer from the server after 60 seconds.'), { unanswered: true })), true);
  assert.equal(noAnswer(await apiError(json(502), 'HTTP 502')), true);
  assert.equal(noAnswer(await apiError(json(504), 'HTTP 504')), true);
});

test('an answer: an HTTP error with the API\'s reason, a 500 or 401 without one', async () => {
  assert.equal(noAnswer(await apiError(json(502, { detail: { message: 'vLLM is down' } }), 'HTTP 502')), false);
  assert.equal(noAnswer(await apiError(json(500, { detail: { message: 'boom' } }), 'HTTP 500')), false);
  assert.equal(noAnswer(await apiError(json(500), 'HTTP 500')), false);
  assert.equal(noAnswer(await apiError(json(401), 'HTTP 401')), false);
  assert.equal(noAnswer(new Error('plain')), false);
  assert.equal(noAnswer(null), false);
});

test('errorNotice: "not confirmed" with no answer, the server\'s reason otherwise', async () => {
  assert.equal(errorNotice('stopping the services', lost(), 'Failed to stop services'),
    'Not confirmed, stopping the services: no answer came (Failed to fetch). It may or may not have been done.');
  assert.equal(errorNotice('deleting x', new DOMException('The operation was aborted.', 'AbortError')),
    'Not confirmed, deleting x: no answer came (The operation was aborted). It may or may not have been done.');
  assert.equal(errorNotice('deleting x', await apiError(json(504), 'HTTP 504')),
    'Not confirmed, deleting x: no answer came (HTTP 504). It may or may not have been done.');
  // a request given up on says it in its own words
  const late = Object.assign(new Error('No answer after 60 seconds. It is not known whether the change was made.'),
    { unanswered: true });
  assert.equal(errorNotice('saving x', late), `Not confirmed, saving x: ${late.message}`);
  // an answer: the lead and the reason, as before
  const refused = await apiError(json(500, { detail: { message: 'compose failed' } }), 'HTTP 500');
  assert.equal(errorNotice('stopping the services', refused, 'Failed to stop services'),
    'Failed to stop services: compose failed');
  assert.equal(errorNotice('deleting user ana', refused), 'Error deleting user ana: compose failed');
  assert.equal(noticeKind(refused), 'error');
  assert.equal(noticeKind(lost()), 'warning');
});

// A TypeError thrown by the page's own code (a bug) is not a lost connection:
// only fetch()'s own rejection, which utils/http.js marks, is no answer.
test('a TypeError that did not come from fetch is an answer, not "not confirmed"', async () => {
  const bug = new TypeError("Cannot read properties of undefined (reading 'name')");
  assert.equal(noAnswer(bug), false);
  assert.equal(noticeKind(bug), 'error');
  assert.equal(errorNotice('deleting x', bug), "Error deleting x: Cannot read properties of undefined (reading 'name')");
  // even with fetch's own words, an unmarked one: the mark decides, not the text
  assert.equal(noAnswer(new TypeError('Failed to fetch')), false);
  // a mark on something that is not a TypeError is not taken either
  assert.equal(noAnswer(Object.assign(new Error('x'), { fetchFailed: true })), false);
});

test('withFailureMark marks what fetch rejects with, and nothing else', async () => {
  const marked = withFailureMark(async () => { throw new TypeError('Failed to fetch'); });
  await assert.rejects(marked('/x'), (e) => noAnswer(e) && e.message === 'Failed to fetch');
  // an answer passes untouched, an HTTP error too
  const answered = withFailureMark(async () => json(500, { detail: { message: 'boom' } }));
  assert.equal((await answered('/x')).status, 500);
  // an abort keeps its name and is no answer, as before
  const aborted = withFailureMark(async () => { throw new DOMException('The operation was aborted.', 'AbortError'); });
  await assert.rejects(aborted('/x'), (e) => e.name === 'AbortError' && noAnswer(e));
  // the arguments reach fetch as given
  let seen;
  await withFailureMark(async (...args) => { seen = args; return json(200, {}); })('/y', { method: 'POST' });
  assert.deepEqual(seen, ['/y', { method: 'POST' }]);
  // a bug in what reads the answer afterwards is not marked
  const read = withFailureMark(async () => json(200, {}));
  await assert.rejects(read('/x').then((r) => r.missing.field), (e) => e instanceof TypeError && !noAnswer(e));
});

// A 200 whose connection drops in the body: the read rejects with a TypeError.
const cutOff = (status = 200) => new Response(new ReadableStream({
  start(c) { c.error(new TypeError('terminated')); },
}), { status, headers: { 'Content-Type': 'application/json' } });

test('withFailureMark marks a body read cut off, but not a body read twice', async () => {
  for (const read of ['json', 'text', 'arrayBuffer', 'blob']) {
    const response = await withFailureMark(async () => cutOff())('/x');
    await assert.rejects(response[read](), (e) => e instanceof TypeError && noAnswer(e) && e.message === 'terminated', read);
  }
  // errorNotice says it may have been done, not that it failed
  const response = await withFailureMark(async () => cutOff())('/x');
  const error = await response.json().catch((e) => e);
  assert.equal(errorNotice('deleting user ana', error),
    'Not confirmed, deleting user ana: no answer came (terminated). It may or may not have been done.');
  // a body read whole is the answer
  assert.deepEqual(await (await withFailureMark(async () => json(200, { ok: 1 }))('/x')).json(), { ok: 1 });
  // a body that is not JSON is an answer: its SyntaxError is not marked
  const notJson = await withFailureMark(async () => new Response('<html>', { status: 200 }))('/x');
  await assert.rejects(notJson.json(), (e) => e.name === 'SyntaxError' && !noAnswer(e));
  // reading a body a second time is the page's own mistake
  const twice = await withFailureMark(async () => json(200, {}))('/x');
  await twice.json();
  await assert.rejects(twice.json(), (e) => e instanceof TypeError && !noAnswer(e));
});

test('a progress stream cut off before its result is marked as not answered', async () => {
  globalThis.fetch = async () => new Response('data: waiting for postgres\n\n', {
    status: 200, headers: { 'Content-Type': 'text/event-stream' },
  });
  await assert.rejects(fetchWithProgress('/x', { method: 'POST' }, () => {}), (error) => {
    assert.equal(error.message, CONNECTION_LOST);
    assert.equal(noAnswer(error), true);
    return true;
  });
});

// A fetch for runBackup(): `run` is what POST /api/backup/run does, `job` the
// answer of GET /api/backup/job.
function backend({ run, job = { job: null } }) {
  const asked = [];
  globalThis.fetch = async (url, init) => {
    asked.push(`${init?.method || 'GET'} ${String(url).replace(/\?.*/, '')}`);
    if (String(url).startsWith('/api/backup/run')) return run();
    if (String(url).startsWith('/api/backup/job')) return json(200, job);
    return json(404, { detail: { message: 'not here' } });
  };
  return asked;
}

test('Run backup with no answer: it may not have started, no run is claimed', async () => {
  const asked = backend({ run: () => { throw new TypeError('Failed to fetch'); } });
  let started = false;
  const { notice, lines } = await runBackup({ onStarted: () => { started = true; } });
  assert.equal(started, false);
  assert.deepEqual(lines, []);
  assert.equal(notice.text,
    'The backup may not have started: no answer came (Failed to fetch). Check Backups for a new run before running it again.');
  assert.doesNotMatch(notice.text, /stream ended|MANIFEST/);
  assert.equal(notice.unknown, true);
  // the server is asked whether a run is going all the same
  assert.ok(asked.includes('GET /api/backup/job'));
});

test('Run backup with no answer, while the server runs one: said to be running', async () => {
  backend({ run: () => { throw new TypeError('Failed to fetch'); }, job: { job: { status: 'running' } } });
  const { notice } = await runBackup();
  assert.match(notice.text, /^A backup is running on the server/);
});

test('Run backup with no answer: an earlier run\'s result is not taken for this one', async () => {
  backend({ run: () => { throw new TypeError('Failed to fetch'); }, job: { job: { status: 'done', result: '✗ disk full' } } });
  const { notice } = await runBackup();
  assert.match(notice.text, /^The backup may not have started/);
});

test('Run backup whose stream breaks after it started: still the lost-stream notice', async () => {
  backend({ run: () => new Response(new ReadableStream({
    start(c) { c.enqueue(new TextEncoder().encode('data: Running\n\n')); c.error(new TypeError('network error')); },
  }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } }) });
  let started = false;
  const { notice, lines } = await runBackup({ onStarted: () => { started = true; } });
  assert.equal(started, true);
  assert.match(lines.at(-1), /^\(connection lost: /);
  assert.match(notice.text, /stream ended without a result/);
});

test('Run backup refused with a reason: the reason, as before', async () => {
  backend({ run: () => json(409, { detail: { message: 'A backup is already running' } }) });
  const { notice } = await runBackup();
  assert.equal(notice.text, 'Backup not started: A backup is already running');
});
