// Run with `npm test`. How the Voice tab reads GET /api/voice/status.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { sttState, voiceProblems } from '../src/utils/voiceStatus.js';

test('ready', () => {
  assert.deepEqual(sttState({ whisper: 'ready', piper: 'ready' }), { state: 'ready', label: 'Ready', reason: '' });
});

test('a loadout without whisper is unavailable, with the backend reason', () => {
  const s = sttState({ whisper: 'unavailable', whisper_reason: 'unavailable: not in the active loadout (\'x\')', piper: 'ready' });
  assert.equal(s.state, 'unavailable');
  assert.equal(s.label, 'Not in this loadout');
  assert.match(s.reason, /not in the active loadout/);
});

test('unavailable without a reason still explains itself', () => {
  assert.match(sttState({ whisper: 'unavailable' }).reason, /not in the active loadout/);
});

test('errors, missing status and a failed status call are offline, not unavailable', () => {
  assert.equal(sttState({ whisper: 'error: HTTP 500' }).state, 'offline');
  assert.equal(sttState(null).state, 'offline');
  assert.equal(sttState(undefined).state, 'offline');
});

test('only a service that should answer and does not is a problem', () => {
  assert.equal(voiceProblems({ whisper: 'ready', piper: 'ready' }), '');
  assert.equal(voiceProblems({ whisper: 'unavailable', piper: 'ready' }), '');
  assert.equal(voiceProblems({ whisper: 'error: unreachable', piper: 'ready' }), 'Speech-to-text is not ready (unreachable)');
  assert.equal(voiceProblems({ whisper: 'ready' }), 'Text-to-speech is not ready (no answer)');
});
