/* global URL -- Node global; the ESLint config only defines browser globals for js/jsx */
// Every var(--name) the UI uses must be defined somewhere: an undefined custom
// property silently falls back to `inherit`/initial, which is how ServiceCard's
// log export controls lost their colour (--text-dim, #286).
//
// A definition is any `--name:` in a CSS file, or a `'--name':` style key in JSX.

import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const SRC = fileURLToPath(new URL('../src', import.meta.url));

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path) : [path];
  });
}

test('every CSS custom property used in ui/src is defined', () => {
  const files = walk(SRC).filter((f) => /\.(css|jsx?|mjs)$/.test(f));
  const defined = new Set();
  const used = new Map();
  for (const file of files) {
    const text = readFileSync(file, 'utf8');
    for (const m of text.matchAll(/(--[\w-]+)\s*:/g)) defined.add(m[1]);
    for (const m of text.matchAll(/['"](--[\w-]+)['"]\s*:/g)) defined.add(m[1]);
    for (const m of text.matchAll(/var\(\s*(--[\w-]+)/g)) {
      if (!used.has(m[1])) used.set(m[1], new Set());
      used.get(m[1]).add(file.slice(SRC.length + 1).replace(/\\/g, '/'));
    }
  }
  const undefinedVars = [...used]
    .filter(([name]) => !defined.has(name))
    .map(([name, where]) => `${name} (${[...where].join(', ')})`);
  assert.deepEqual(undefinedVars, []);
});

// WCAG relative luminance and contrast ratio of two #rrggbb colours.
const luminance = (hex) => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

test('text tokens are readable (4.5:1) on the background and every surface', () => {
  const tokens = Object.fromEntries(
    [...readFileSync(join(SRC, 'tokens.css'), 'utf8').matchAll(/(--[\w-]+):\s*(#[0-9a-fA-F]{6})\b/g)]
      .map((m) => [m[1], m[2]]),
  );
  const failures = [];
  for (const text of ['--text', '--text2', '--text3']) {
    for (const bg of ['--bg', '--surface', '--surface2', '--surface3']) {
      const ratio = contrast(tokens[text], tokens[bg]);
      if (ratio < 4.5) failures.push(`${text} on ${bg}: ${ratio.toFixed(2)}:1`);
    }
  }
  assert.deepEqual(failures, []);
});
