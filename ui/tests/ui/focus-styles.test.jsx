// Keyboard focus stays visible (ui-a11y): tokens.css draws one ring on
// :focus-visible for every control, and a rule that takes the outline away must
// put something in its place, on the rule itself (a :focus rule that changes the
// border or adds a shadow) or in a :focus / :focus-visible rule for the same
// selector. The .schedule-input and .slider rules took it away with nothing in
// its place, so a keyboard user could not see where they were.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = join(process.cwd(), 'src'); // vitest runs from ui/

// Containers that take focus from a script (tabIndex -1), not controls a user tabs to.
const CONTAINERS = new Set(['.main-content:focus', '.modal-box:focus']);

const walk = (dir) => readdirSync(dir).flatMap((name) => {
  const path = join(dir, name);
  return statSync(path).isDirectory() ? walk(path) : [path];
});

// [{ selectors: [...], body }] for each plain rule (media queries are opened up).
function rules(text) {
  const css = text.replace(/\/\*[\s\S]*?\*\//g, '');
  const out = [];
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selector = m[1].trim();
    if (selector.startsWith('@') || /^(from|to|\d+%)/.test(selector)) continue;
    out.push({ selectors: selector.split(',').map((s) => s.trim()).filter(Boolean), body: m[2] });
  }
  return out;
}

const removesOutline = (body) => /(^|;|\s)outline\s*:\s*(none|0)\b/.test(body);
const drawsFocus = (body) => /(^|;|\s)(outline\s*:\s*(?!none|0\b)|border(-color)?\s*:|box-shadow\s*:)/.test(body);

describe('focus styles', () => {
  const files = walk(SRC).filter((f) => f.endsWith('.css'));

  it('tokens.css draws a ring on :focus-visible for every control', () => {
    const global = rules(readFileSync(join(SRC, 'tokens.css'), 'utf8'))
      .find((r) => r.selectors.includes(':focus-visible'));
    expect(global?.body).toMatch(/outline\s*:\s*2px solid/);
  });

  it('a tab draws its ring inside: tab strips scroll sideways and clip what is outside', () => {
    const tab = rules(readFileSync(join(SRC, 'tokens.css'), 'utf8'))
      .find((r) => r.selectors.includes('[role="tab"]:focus-visible'));
    expect(tab?.body).toMatch(/outline-offset\s*:\s*-\d/);
  });

  it('a time range button draws its ring inside: the strip is overflow: hidden', () => {
    const range = rules(readFileSync(join(SRC, 'components/ResourceHistory.css'), 'utf8'))
      .find((r) => r.selectors.includes('.rh-range-btn:focus-visible'));
    expect(range?.body).toMatch(/outline-offset\s*:\s*-\d/);
  });

  it('no rule removes the outline without drawing focus some other way', () => {
    const bare = [];
    for (const file of files) {
      const all = rules(readFileSync(file, 'utf8'));
      const focusRuleFor = (sel) => all.some((r) => drawsFocus(r.body) && r.selectors.some(
        (s) => s === `${sel}:focus` || s === `${sel}:focus-visible`,
      ));
      for (const r of all) {
        if (!removesOutline(r.body)) continue;
        for (const sel of r.selectors) {
          if (CONTAINERS.has(sel)) continue;
          const isFocusRule = /:focus(-visible|-within)?\b/.test(sel);
          if (isFocusRule ? drawsFocus(r.body.replace(/outline\s*:[^;]*;?/g, '')) : focusRuleFor(sel)) continue;
          bare.push(`${file.slice(SRC.length + 1).replace(/\\/g, '/')}: ${sel}`);
        }
      }
    }
    expect(bare).toEqual([]);
  });
});
