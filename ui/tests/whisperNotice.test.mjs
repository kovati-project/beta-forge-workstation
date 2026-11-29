// Run with `npm test`. The notice a loadout switch leaves about whisper-stt.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { whisperNotice } from '../src/utils/whisperNotice.js';

test('nothing to show when the switch left whisper alone', () => {
  assert.equal(whisperNotice(null), null);
  assert.equal(whisperNotice(undefined), null);
  assert.equal(whisperNotice({}), null);
  assert.equal(whisperNotice({ action: 'exploded' }), null);
});

test('stopped names the GPU and the amount', () => {
  const n = whisperNotice({ action: 'stopped', gpu: 2, held_gb: 2, source: 'estimated', message: 'why' });
  assert.equal(n.tone, 'info');
  assert.match(n.text, /Whisper was stopped to free VRAM on GPU 2 \(~2\.0 GB estimated\) for this switch/);
  assert.equal(n.detail, 'why');
});

test('a measured holding is not marked approximate', () => {
  const n = whisperNotice({ action: 'stopped', gpu: 0, held_gb: 3.5, source: 'measured', message: '' });
  assert.match(n.text, /GPU 0 \(3\.5 GB measured\)/);
  assert.doesNotMatch(n.text, /~/);
});

test('restarted says it is back', () => {
  const n = whisperNotice({ action: 'restarted', gpu: 2, held_gb: 2, source: 'estimated', message: 'm' });
  assert.equal(n.tone, 'info');
  assert.match(n.text, /started again/);
});

test('left_stopped is a warning that points at Services', () => {
  const n = whisperNotice({ action: 'left_stopped', gpu: 2, held_gb: 2, source: 'estimated', message: 'm' });
  assert.equal(n.tone, 'warn');
  assert.match(n.text, /stays stopped/);
  assert.match(n.text, /Services/);
  // A failed switch reports left_stopped too (the backend's message says so).
  assert.equal(whisperNotice({ action: 'left_stopped', message: 'the switch failed' }).detail, 'the switch failed');
});

test('missing gpu / held_gb fields do not break the text', () => {
  const n = whisperNotice({ action: 'left_stopped' });
  assert.equal(n.text.startsWith('Whisper was stopped to free VRAM and stays stopped'), true);
  assert.equal(n.detail, '');
});
