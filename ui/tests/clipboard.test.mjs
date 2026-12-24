// copyText (#286): navigator.clipboard when there is one, else a hidden textarea
// and execCommand('copy') (plain HTTP has no navigator.clipboard); false, never a
// thrown error, when neither works.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { copyText } from '../src/utils/clipboard.js';

function fakeDoc({ execResult = true, execThrows = false } = {}) {
  const doc = {
    copied: null,
    children: [],
    activeElement: { focused: 0, focus() { this.focused += 1; } },
    body: {
      appendChild: (el) => doc.children.push(el),
      removeChild: (el) => { doc.children = doc.children.filter((c) => c !== el); },
    },
    createElement: () => ({
      value: '', style: {}, setAttribute() {},
      select() { doc.selected = this.value; },
    }),
    execCommand(cmd) {
      if (execThrows) throw new Error('not allowed');
      if (cmd === 'copy' && execResult) doc.copied = doc.selected;
      return execResult;
    },
  };
  return doc;
}

test('uses navigator.clipboard when it is there', async () => {
  const written = [];
  const nav = { clipboard: { writeText: async (t) => { written.push(t); } } };
  const doc = fakeDoc();
  assert.equal(await copyText('abc', { nav, doc }), true);
  assert.deepEqual(written, ['abc']);
  assert.equal(doc.copied, null);
});

test('falls back to execCommand on plain HTTP (no navigator.clipboard)', async () => {
  const doc = fakeDoc();
  assert.equal(await copyText('http://host:8002/v1', { nav: {}, doc }), true);
  assert.equal(doc.copied, 'http://host:8002/v1');
  assert.equal(doc.children.length, 0, 'the textarea is removed again');
  assert.equal(doc.activeElement.focused, 1, 'focus goes back where it was');
});

test('falls back when navigator.clipboard refuses', async () => {
  const nav = { clipboard: { writeText: async () => { throw new Error('denied'); } } };
  const doc = fakeDoc();
  assert.equal(await copyText('tok', { nav, doc }), true);
  assert.equal(doc.copied, 'tok');
});

test('reports failure instead of throwing', async () => {
  assert.equal(await copyText('x', { nav: {}, doc: fakeDoc({ execResult: false }) }), false);
  assert.equal(await copyText('x', { nav: {}, doc: fakeDoc({ execThrows: true }) }), false);
  assert.equal(await copyText('x', { nav: {}, doc: undefined }), false);
});
