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

// ── #354: colours, type scale and scoping ────────────────────────────────────

const rel = (file) => file.slice(SRC.length + 1).replace(/\\/g, '/');
const stripCssComments = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '');
const stripJsComments = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1');
const cssFiles = () => walk(SRC).filter((f) => f.endsWith('.css') && rel(f) !== 'tokens.css');

test('colours come from tokens.css: no raw rgba()/hex/named colours elsewhere', () => {
  const found = [];
  for (const file of cssFiles()) {
    const text = stripCssComments(readFileSync(file, 'utf8'));
    for (const m of text.matchAll(/:[^;{}]*?((?:rgba?|hsla?)\([^)]*\)|#[0-9a-fA-F]{3,8}\b|(?<![\w-])(?:white|black)(?![\w-]))/g)) {
      found.push(`${rel(file)}: ${m[1]}`);
    }
  }
  for (const file of walk(SRC).filter((f) => /\.jsx?$/.test(f) && !/\.test\./.test(f))) {
    const text = stripJsComments(readFileSync(file, 'utf8'));
    for (const m of text.matchAll(/['"`]((?:rgba?|hsla?)\([^)]*\)|#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?(?:[0-9a-fA-F]{2})?)['"`]/g)) {
      found.push(`${rel(file)}: ${m[1]}`);
    }
  }
  assert.deepEqual(found, []);
});

test('every font size is a type-scale token', () => {
  const found = [];
  for (const file of cssFiles()) {
    const text = stripCssComments(readFileSync(file, 'utf8'));
    for (const m of text.matchAll(/font-size:\s*([^;}]+)/g)) {
      if (!/^var\(--fs-[\w-]+\)$|^inherit$/.test(m[1].trim())) found.push(`${rel(file)}: ${m[1].trim()}`);
    }
  }
  for (const file of walk(SRC).filter((f) => /\.jsx?$/.test(f) && !/\.test\./.test(f))) {
    for (const m of readFileSync(file, 'utf8').matchAll(/fontSize[=:]\s*\{?\s*(['"]?[^,}\s]+)/g)) {
      if (!/var\(--fs-/.test(m[1])) found.push(`${rel(file)}: fontSize ${m[1]}`);
    }
  }
  assert.deepEqual(found, []);
});

// Vite bundles every component's CSS into one sheet, so a bare `.loading` in one
// file styles every `.loading` on every page. A class may be styled unscoped
// (as the first part of a selector) by one file only; the others scope it with
// `:where(.component-root) .loading`, which keeps the specificity unchanged.
test('component styles do not leak: no class is styled unscoped in two CSS files', () => {
  // same element, split on purpose: the sidebar layout is in shell.css
  const shared = new Set(['sidebar-nav-item']);
  // tokens.css counts: the shared states (.loading, .empty, ...) live there
  const allCss = walk(SRC).filter((f) => f.endsWith('.css'));
  const owners = new Map();
  const splitTop = (s) => {
    const out = []; let depth = 0; let cur = '';
    for (const ch of s) {
      if (ch === '(') depth += 1;
      if (ch === ')') depth -= 1;
      if (ch === ',' && !depth) { out.push(cur); cur = ''; } else cur += ch;
    }
    return [...out, cur];
  };
  for (const file of allCss) {
    const text = stripCssComments(readFileSync(file, 'utf8'));
    for (const m of text.matchAll(/([^{};]+)\{/g)) {
      const selector = m[1].trim();
      if (selector.startsWith('@') || /^(from|to|\d+%)/.test(selector)) continue;
      for (const part of splitTop(selector)) {
        const first = part.trim().split(/[\s>+~]+/)[0];
        if (first.includes(':where(')) continue; // scoped, or qualified like Unavailable's
        for (const c of first.matchAll(/\.([A-Za-z_][\w-]*)/g)) {
          if (!owners.has(c[1])) owners.set(c[1], new Map());
          owners.get(c[1]).set(rel(file), part.trim());
        }
      }
    }
  }
  // a compound like `.tab.active` is scoped by its most specific class: it leaks
  // only when every class in it is also styled unscoped by another file
  const leaks = [];
  for (const file of allCss) {
    const text = stripCssComments(readFileSync(file, 'utf8'));
    for (const m of text.matchAll(/([^{};]+)\{/g)) {
      const selector = m[1].trim();
      if (selector.startsWith('@') || /^(from|to|\d+%)/.test(selector)) continue;
      for (const part of splitTop(selector)) {
        const first = part.trim().split(/[\s>+~]+/)[0];
        if (first.includes(':where(')) continue; // scoped, or qualified like Unavailable's
        const classes = [...first.matchAll(/\.([A-Za-z_][\w-]*)/g)].map((c) => c[1]);
        // the shared states in tokens.css (.loading, .empty, ...) are meant for
        // everyone: only a second bare definition of one of them is a leak
        const primitive = (c) => owners.get(c).has('tokens.css');
        if (rel(file) !== 'tokens.css' && classes.length === 1 && primitive(classes[0]) && first === `.${classes[0]}`) {
          leaks.push(`${rel(file)}: ${part.trim()} (a shared state in tokens.css)`);
          continue;
        }
        const clash = (c) => !shared.has(c) && !primitive(c) && owners.get(c).size > 1;
        if (classes.length && classes.every(clash)) {
          leaks.push(`${rel(file)}: ${part.trim()} (also in ${[...owners.get(classes[0]).keys()].filter((f) => f !== rel(file)).join(', ')})`);
        }
      }
    }
  }
  assert.deepEqual([...new Set(leaks)], []);
});
