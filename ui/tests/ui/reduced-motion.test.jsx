// Reduced motion: with the "reduce motion" system setting on, nothing on the page
// moves. tokens.css stops every animation and transition in one rule; motion that
// says something (a switch in progress, a spinner, an NVLink bridge in use) has a
// still look of its own next to the rule that moves it, so the meaning stays when
// the movement goes; a script asks utils/motion.js before it scrolls smoothly.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { prefersReducedMotion, scrollBehavior } from '../../src/utils/motion';
import { renderPage, settle } from './helpers.jsx';

const SRC = join(process.cwd(), 'src'); // vitest runs from ui/
const REDUCE = /@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)\s*\{/g;

const walk = (dir) => readdirSync(dir).flatMap((name) => {
  const path = join(dir, name);
  return statSync(path).isDirectory() ? walk(path) : [path];
});
const rel = (file) => file.slice(SRC.length + 1).replace(/\\/g, '/');
const uncomment = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '');

// Split a stylesheet into its reduced-motion blocks and everything else.
function split(text) {
  const css = uncomment(text);
  const reduced = [];
  let rest = '';
  let at = 0;
  for (const m of css.matchAll(REDUCE)) {
    if (m.index < at) continue;
    let depth = 1;
    let i = m.index + m[0].length;
    for (; i < css.length && depth > 0; i += 1) {
      if (css[i] === '{') depth += 1;
      else if (css[i] === '}') depth -= 1;
    }
    rest += css.slice(at, m.index);
    reduced.push(css.slice(m.index + m[0].length, i - 1));
    at = i;
  }
  rest += css.slice(at);
  return { reduced, rest };
}

// [{ selectors: [...], body }] for each plain rule (other @-blocks are opened up).
function rules(css) {
  const out = [];
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selector = m[1].trim();
    if (selector.startsWith('@') || /^(from|to|\d+%)/.test(selector)) continue;
    out.push({ selectors: selector.split(',').map((s) => s.trim()).filter(Boolean), body: m[2] });
  }
  return out;
}

const loops = (body) => /(^|;|\s)animation\s*:[^;]*\binfinite\b/.test(body);
const stops = (body) => /(^|;|\s)animation\s*:\s*none\b/.test(body);

// Endless animations with no still look of their own, and why that is enough.
// Anything else that loops needs one: a new one fails here until it has.
const NO_FALLBACK_NEEDED = {
  // The global rule runs it once, at once; it then stops as the plain ring, and
  // "Processing audio..." is next to it.
  'components/VoiceChat.css: .voice-loading .spinner': 'text says it',
  // The button turns red and reads "Recording..."; the pulse adds nothing.
  'components/VoiceChat.css: .btn-record.recording': 'text says it',
  'components/VoiceChat.css: .recording-dot': 'text says it',
  // A placeholder card: flat when still, like .skeleton-bar.
  'components/SystemMetrics.css: .skeleton-card': 'placeholder',
  // A decorative dot.
  'shell.css: .status-pulse': 'decorative',
};

describe('reduced motion in the style sheets', () => {
  const sheets = walk(SRC).filter((f) => f.endsWith('.css'));

  it('tokens.css stops every animation, transition and smooth scroll', () => {
    const { reduced } = split(readFileSync(join(SRC, 'tokens.css'), 'utf8'));
    const global = reduced.flatMap(rules).find((r) => ['*', '*::before', '*::after'].every((s) => r.selectors.includes(s)));
    expect(global, 'a @media (prefers-reduced-motion: reduce) rule for *, *::before, *::after').toBeTruthy();
    expect(global.body).toMatch(/animation-duration\s*:\s*0\.01ms\s*!important/);
    expect(global.body).toMatch(/animation-iteration-count\s*:\s*1\s*!important/);
    expect(global.body).toMatch(/transition-duration\s*:\s*0\.01ms\s*!important/);
    expect(global.body).toMatch(/scroll-behavior\s*:\s*auto\s*!important/);
  });

  it('the global rule changes nothing when motion is allowed: it is only in the media query', () => {
    const { rest } = split(readFileSync(join(SRC, 'tokens.css'), 'utf8'));
    expect(rules(rest).filter((r) => r.selectors.includes('*') && /animation-duration|transition-duration/.test(r.body))).toEqual([]);
  });

  it('every endless animation that means something has a still look in the same style sheet', () => {
    const missing = [];
    for (const file of sheets) {
      const { reduced, rest } = split(readFileSync(file, 'utf8'));
      const still = reduced.flatMap(rules).filter((r) => stops(r.body));
      for (const r of rules(rest).filter((x) => loops(x.body))) {
        for (const sel of r.selectors) {
          const key = `${rel(file)}: ${sel}`;
          if (key in NO_FALLBACK_NEEDED) continue;
          if (!still.some((s) => s.selectors.includes(sel))) missing.push(key);
        }
      }
    }
    expect(missing).toEqual([]);
  });

  it('every style sheet with @keyframes for an endless animation has a reduced-motion block', () => {
    const bare = sheets.filter((file) => {
      const text = uncomment(readFileSync(file, 'utf8'));
      return /@keyframes/.test(text) && /\binfinite\b/.test(text) && split(text).reduced.length === 0;
    }).map(rel);
    expect(bare).toEqual([]);
  });

  it('a stopped progress bar is a full striped bar, not a part-filled one that reads as an amount', () => {
    for (const name of ['components/ActiveLoadoutBanner.css', 'components/SwitchingBanner.css']) {
      const { reduced } = split(readFileSync(join(SRC, name), 'utf8'));
      const fill = reduced.flatMap(rules).find((r) => r.selectors.some((s) => /progress-fill$/.test(s)));
      expect(fill?.body, name).toMatch(/width\s*:\s*100%/);
      expect(fill.body, name).toMatch(/repeating-linear-gradient/);
    }
  });

  it('an NVLink bridge in use is drawn solid when it cannot flow, so it still differs from an idle one', () => {
    const { reduced } = split(readFileSync(join(SRC, 'components/NVLinkTopology.css'), 'utf8'));
    const bridge = reduced.flatMap(rules).find((r) => r.selectors.includes('.nvlink-svg .bridge-active'));
    expect(bridge?.body).toMatch(/stroke-dasharray\s*:\s*none/);
  });
});

describe('a spinner never says "busy" on its own', () => {
  it('every spinner in the source has text beside it', () => {
    const bare = [];
    for (const file of walk(SRC).filter((f) => f.endsWith('.jsx'))) {
      const lines = readFileSync(file, 'utf8').split('\n');
      lines.forEach((line, i) => {
        if (!/className="spinner"/.test(line)) return;
        const near = lines.slice(Math.max(0, i - 2), i + 4).join('\n');
        if (!/<p>[^<]+<\/p>|className="visually-hidden">[^<]+</.test(near)) bare.push(`${rel(file)}:${i + 1}`);
      });
    }
    expect(bare).toEqual([]);
  });

  it('the setup page says what it is waiting for while it loads', async () => {
    const overrides = { 'GET /api/setup/status': () => new Promise(() => {}) };
    const { container, api } = await renderPage('/setup', { overrides, wait: false });
    await settle(api, { held: 1 }); // the page's code is loaded (it is lazy), the status request is not answered
    expect(container.querySelector('.setup-status[role="status"]')).not.toBeNull();
    expect(container.querySelector('.setup-status').textContent).toMatch(/Checking setup status/);
  });
});

describe('utils/motion.js', () => {
  const real = window.matchMedia;
  afterEach(() => {
    window.matchMedia = real;
    vi.restoreAllMocks();
  });

  const mockSetting = (reduce) => {
    window.matchMedia = vi.fn((query) => ({
      matches: reduce && query === '(prefers-reduced-motion: reduce)',
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
  };

  it('reads the reduce-motion setting', () => {
    mockSetting(true);
    expect(prefersReducedMotion()).toBe(true);
    expect(window.matchMedia).toHaveBeenCalledWith('(prefers-reduced-motion: reduce)');
    mockSetting(false);
    expect(prefersReducedMotion()).toBe(false);
  });

  it('scrolls smoothly only when motion is allowed', () => {
    mockSetting(false);
    expect(scrollBehavior()).toBe('smooth');
    mockSetting(true);
    expect(scrollBehavior()).toBe('auto');
  });

  it('asks again each time: the setting can change while the page is open', () => {
    let reduce = false;
    window.matchMedia = vi.fn((query) => ({ matches: reduce, media: query }));
    expect(scrollBehavior()).toBe('smooth');
    reduce = true; // the user turns the setting on; the same matchMedia now answers yes
    expect(scrollBehavior()).toBe('auto');
  });

  it('allows motion when the browser cannot say', () => {
    window.matchMedia = undefined;
    expect(prefersReducedMotion()).toBe(false);
    expect(scrollBehavior()).toBe('smooth');
  });

  it('no script asks for smooth motion without it', () => {
    const smooth = walk(SRC)
      .filter((f) => /\.(js|jsx)$/.test(f) && !f.endsWith(join('utils', 'motion.js')))
      .filter((f) => /behavior\s*:\s*['"]smooth['"]/.test(readFileSync(f, 'utf8')))
      .map(rel);
    expect(smooth).toEqual([]);
  });
});
